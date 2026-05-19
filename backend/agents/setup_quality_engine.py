"""
SetupQualityEngine — historical quality gate for candidate trades.

This layer evaluates the proposed symbol/action/strategy against the full
closed-trade history before risk sizing. Its job is to improve or downsize an
action using evidence from similar past setups, not to replace the signal,
decision, or risk agents.
"""

import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from agents.decision_agent import Decision
from data.feature_engineering import SignalFeatures
from db.database import get_closed_trades
from config import settings


@dataclass
class SetupQualityResult:
    approved: bool
    quality_score: float
    historical_win_rate: float
    expectancy: float
    sample_count: int
    matched_scope: str
    risk_multiplier: float
    confidence_adjustment: float
    reason: str
    profile: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "approved": self.approved,
            "quality_score": round(self.quality_score, 4),
            "historical_win_rate": round(self.historical_win_rate, 4),
            "expectancy": round(self.expectancy, 6),
            "sample_count": self.sample_count,
            "matched_scope": self.matched_scope,
            "risk_multiplier": round(self.risk_multiplier, 4),
            "confidence_adjustment": round(self.confidence_adjustment, 4),
            "reason": self.reason,
            "profile": self.profile,
        }


class SetupQualityEngine:
    def __init__(self, cache_ttl_seconds: float = 60.0):
        self.cache_ttl_seconds = cache_ttl_seconds
        self._cache_loaded_at = 0.0
        self._closed_trades: List[Dict[str, Any]] = []
        self.last_result: Optional[SetupQualityResult] = None

    async def evaluate(
        self,
        *,
        symbol: str,
        decision: Decision,
        features: SignalFeatures,
        strategy_decision: Any,
    ) -> SetupQualityResult:
        trades = await self._load_closed_trades()
        profile = self._profile(
            symbol=symbol,
            action=decision.action,
            features=features,
            strategy_decision=strategy_decision,
        )

        candidates = self._candidate_scopes(profile)
        best_scope = "no_history"
        matched: List[Dict[str, Any]] = []
        for scope_name, scope_matcher in candidates:
            scoped = [trade for trade in trades if scope_matcher(self._trade_profile(trade))]
            min_samples = 8 if "symbol" in scope_name else 12
            if len(scoped) >= min_samples:
                best_scope = scope_name
                matched = scoped
                break

        if not matched:
            action_matches = [
                trade for trade in trades
                if str(trade.get("action") or "").lower() == decision.action
            ]
            matched = action_matches if action_matches else trades
            best_scope = "action_fallback" if action_matches else "global_fallback"

        result = self._score_matches(profile, matched, best_scope)
        self.last_result = result
        return result

    async def _load_closed_trades(self) -> List[Dict[str, Any]]:
        now = time.time()
        if now - self._cache_loaded_at > self.cache_ttl_seconds:
            all_trades = await get_closed_trades()
            current_timeframe = settings.kronos_timeframe
            self._closed_trades = [
                trade
                for trade in all_trades
                if (trade.get("timeframe") or "5m") == current_timeframe
            ]
            self._cache_loaded_at = now
        return self._closed_trades

    def _profile(
        self,
        *,
        symbol: str,
        action: str,
        features: SignalFeatures,
        strategy_decision: Any,
    ) -> Dict[str, Any]:
        strategy = str(getattr(strategy_decision, "strategy", "") or "unknown").lower()
        regime = getattr(strategy_decision, "regime", {}) or {}
        setup_quality = float((getattr(strategy_decision, "params", {}) or {}).get("setup_quality", 0.0) or 0.0)
        price_above_vwap = bool(features.price_above_vwap)
        return {
            "symbol": symbol.upper(),
            "action": action.lower(),
            "strategy": strategy,
            "volume_bucket": self._volume_bucket(float(features.volume_ratio or 0.0)),
            "atr_bucket": self._atr_bucket(float(features.atr_pct or 0.0)),
            "trend_bucket": self._trend_bucket(features),
            "vwap_alignment": self._vwap_alignment(action, price_above_vwap),
            "rsi_bucket": self._rsi_bucket(float(features.rsi or 50.0)),
            "selector_quality": setup_quality,
            "selector_confidence": int(getattr(strategy_decision, "confidence", 0) or 0),
            "adx_bucket": self._adx_bucket(float(regime.get("adx_14", 0.0) or 0.0)),
        }

    def _trade_profile(self, trade: Dict[str, Any]) -> Dict[str, Any]:
        indicators = trade.get("indicators") or {}
        action = str(trade.get("action") or "").lower()
        price_above_vwap = bool(indicators.get("price_above_vwap"))
        return {
            "symbol": str(trade.get("symbol") or "").upper(),
            "action": action,
            "strategy": self._infer_strategy(indicators),
            "volume_bucket": self._volume_bucket(float(indicators.get("volume_ratio") or 0.0)),
            "atr_bucket": self._atr_bucket(float(indicators.get("atr_pct") or 0.0)),
            "trend_bucket": self._trend_bucket_from_indicators(indicators),
            "vwap_alignment": self._vwap_alignment(action, price_above_vwap),
            "rsi_bucket": self._rsi_bucket(float(indicators.get("rsi") or 50.0)),
            "outcome": trade.get("outcome"),
            "pnl": float(trade.get("pnl") or 0.0),
            "entry_timing_issue": int(trade.get("post_close_entry_timing_issue") or 0) == 1,
        }

    def _candidate_scopes(self, profile: Dict[str, Any]) -> List[Tuple[str, Any]]:
        return [
            (
                "symbol_action_strategy_regime",
                lambda p: p["symbol"] == profile["symbol"]
                and p["action"] == profile["action"]
                and p["strategy"] == profile["strategy"]
                and p["volume_bucket"] == profile["volume_bucket"]
                and p["atr_bucket"] == profile["atr_bucket"]
                and p["vwap_alignment"] == profile["vwap_alignment"],
            ),
            (
                "action_strategy_regime",
                lambda p: p["action"] == profile["action"]
                and p["strategy"] == profile["strategy"]
                and p["volume_bucket"] == profile["volume_bucket"]
                and p["atr_bucket"] == profile["atr_bucket"]
                and p["vwap_alignment"] == profile["vwap_alignment"],
            ),
            (
                "symbol_action",
                lambda p: p["symbol"] == profile["symbol"] and p["action"] == profile["action"],
            ),
            (
                "action_strategy",
                lambda p: p["action"] == profile["action"] and p["strategy"] == profile["strategy"],
            ),
        ]

    def _score_matches(
        self,
        profile: Dict[str, Any],
        matched: List[Dict[str, Any]],
        scope: str,
    ) -> SetupQualityResult:
        sample_count = len(matched)
        if sample_count == 0:
            return SetupQualityResult(
                approved=True,
                quality_score=0.50,
                historical_win_rate=0.50,
                expectancy=0.0,
                sample_count=0,
                matched_scope=scope,
                risk_multiplier=0.75,
                confidence_adjustment=-0.02,
                reason="No closed trade history for this setup; allowing reduced-size discovery in paper.",
                profile=profile,
            )

        wins = [t for t in matched if t.get("outcome") == "win"]
        pnl_values = [float(t.get("pnl") or 0.0) for t in matched]
        win_rate = len(wins) / sample_count
        expectancy = sum(pnl_values) / sample_count
        avg_abs_pnl = sum(abs(v) for v in pnl_values) / sample_count if sample_count else 0.0
        gross_profit = sum(v for v in pnl_values if v > 0)
        gross_loss = abs(sum(v for v in pnl_values if v < 0))
        profit_factor = gross_profit / gross_loss if gross_loss > 0 else (2.0 if gross_profit > 0 else 0.0)
        expectancy_score = 0.5 if avg_abs_pnl <= 0 else max(0.0, min(1.0, 0.5 + expectancy / (2 * avg_abs_pnl)))
        profit_factor_score = max(0.0, min(1.0, profit_factor / 2.0))
        timing_issues = sum(1 for t in matched if t.get("entry_timing_issue"))
        timing_penalty = min(0.15, (timing_issues / sample_count) * 0.20)
        selector_bonus = max(0.0, min(0.08, (float(profile.get("selector_quality") or 0.0) - 0.65) * 0.12))

        quality = (
            win_rate * 0.45
            + expectancy_score * 0.35
            + profit_factor_score * 0.20
            + selector_bonus
            - timing_penalty
        )
        quality = max(0.0, min(1.0, quality))

        approved = True
        risk_multiplier = 1.0
        confidence_adjustment = 0.0
        label = "neutral"

        if scope == "action_fallback" and expectancy < 0:
            if sample_count >= settings.setup_quality_action_fallback_hard_veto_min_samples:
                approved = False
                risk_multiplier = 0.0
                confidence_adjustment = -0.20
                label = "blocked"
            else:
                approved = True
                risk_multiplier = 0.20
                confidence_adjustment = -0.05
                label = "cautious_action_fallback"
        elif sample_count >= 8 and quality < 0.25 and expectancy < 0:
            approved = False
            risk_multiplier = 0.0
            confidence_adjustment = -0.20
            label = "blocked"
        elif quality < 0.40:
            risk_multiplier = 0.35
            confidence_adjustment = -0.08
            label = "reduced"
        elif quality < 0.55:
            risk_multiplier = 0.65
            confidence_adjustment = -0.03
            label = "cautious"
        elif quality > 0.68 and expectancy > 0:
            risk_multiplier = 1.10
            confidence_adjustment = 0.03
            label = "favored"

        reason = (
            f"Setup quality {label}: scope={scope}, samples={sample_count}, "
            f"win_rate={win_rate:.1%}, expectancy={expectancy:.4f}, "
            f"profit_factor={profit_factor:.2f}"
        )
        if timing_issues:
            reason += f", timing_issues={timing_issues}"

        return SetupQualityResult(
            approved=approved,
            quality_score=quality,
            historical_win_rate=win_rate,
            expectancy=expectancy,
            sample_count=sample_count,
            matched_scope=scope,
            risk_multiplier=risk_multiplier,
            confidence_adjustment=confidence_adjustment,
            reason=reason,
            profile={
                **profile,
                "profit_factor": round(profit_factor, 4),
                "timing_issue_count": timing_issues,
            },
        )

    @staticmethod
    def _volume_bucket(volume_ratio: float) -> str:
        if volume_ratio < 0.50:
            return "low"
        if volume_ratio < 1.50:
            return "normal"
        return "surge"

    @staticmethod
    def _atr_bucket(atr_pct: float) -> str:
        if atr_pct < 0.002:
            return "compressed"
        if atr_pct <= settings.max_quality_atr_pct:
            return "normal"
        return "high"

    @staticmethod
    def _adx_bucket(adx: float) -> str:
        if adx < 20:
            return "range"
        if adx < 30:
            return "transition"
        return "trend"

    @staticmethod
    def _rsi_bucket(rsi: float) -> str:
        if rsi < 35:
            return "oversold"
        if rsi > 65:
            return "overbought"
        return "neutral"

    @staticmethod
    def _vwap_alignment(action: str, price_above_vwap: bool) -> str:
        if action == "long":
            return "aligned" if price_above_vwap else "against"
        if action == "short":
            return "aligned" if not price_above_vwap else "against"
        return "neutral"

    @staticmethod
    def _trend_bucket(features: SignalFeatures) -> str:
        if features.ema_fast > features.ema_slow and features.macd_hist >= 0:
            return "bull"
        if features.ema_fast < features.ema_slow and features.macd_hist <= 0:
            return "bear"
        return "mixed"

    @staticmethod
    def _trend_bucket_from_indicators(indicators: Dict[str, Any]) -> str:
        ema_fast = float(indicators.get("ema_fast") or 0.0)
        ema_slow = float(indicators.get("ema_slow") or 0.0)
        macd_hist = float(indicators.get("macd_hist") or 0.0)
        if ema_fast > ema_slow and macd_hist >= 0:
            return "bull"
        if ema_fast < ema_slow and macd_hist <= 0:
            return "bear"
        return "mixed"

    def _infer_strategy(self, indicators: Dict[str, Any]) -> str:
        atr_pct = float(indicators.get("atr_pct") or 0.0)
        volume_ratio = float(indicators.get("volume_ratio") or 0.0)
        ema_fast = float(indicators.get("ema_fast") or 0.0)
        ema_slow = float(indicators.get("ema_slow") or 0.0)
        macd_hist = float(indicators.get("macd_hist") or 0.0)
        bb_width = float(indicators.get("bb_width") or 0.0)
        trend_bias = abs(ema_fast - ema_slow) / max(abs(float(indicators.get("last_price") or 0.0)), 0.00000001)

        if atr_pct > settings.max_quality_atr_pct:
            return "cash"
        if volume_ratio >= 1.5 and (trend_bias > 0.0015 or abs(macd_hist) > 0):
            return "momentum"
        if bb_width > 0 and trend_bias < 0.0015:
            return "grid"
        return "momentum"
