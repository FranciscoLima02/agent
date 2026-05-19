"""
StrategySelector — selects the safest strategy regime per MEXC futures symbol.

Phase 1 integration is dry-run only: decisions are logged and exposed to the UI,
but they do not open or close positions.
"""

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Literal

import numpy as np
import pandas as pd

from config import settings

logger = logging.getLogger(__name__)

StrategyName = Literal["grid", "funding_arb", "momentum", "cash"]


@dataclass
class MarketData:
    symbol: str
    candles_1h: Any
    current_price: float
    funding_rate: float = 0.0
    open_interest: float = 0.0
    volume_24h: float = 0.0
    orderbook_bids: List[Any] = field(default_factory=list)
    orderbook_asks: List[Any] = field(default_factory=list)
    daily_pnl_pct: float = 0.0


@dataclass
class StrategyDecision:
    symbol: str
    strategy: StrategyName
    confidence: int
    reason: str
    params: Dict[str, Any]
    scores: Dict[str, int] = field(default_factory=dict)
    regime: Dict[str, float] = field(default_factory=dict)
    dry_run: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "symbol": self.symbol,
            "strategy": self.strategy,
            "confidence": self.confidence,
            "reason": self.reason,
            "params": self.params,
            "scores": self.scores,
            "regime": self.regime,
            "dry_run": self.dry_run,
        }


class StrategySelector:
    def __init__(self, dry_run: bool = True):
        self.dry_run = dry_run

    def select(self, market: MarketData) -> StrategyDecision:
        regime = self.compute_regime(market.candles_1h, market.current_price)

        override = self._override(market, regime)
        if override:
            strategy, reason = override
            params = self._params(strategy, market, regime)
            params.update(self._setup_quality(strategy, market, regime))
            decision = StrategyDecision(
                symbol=market.symbol,
                strategy=strategy,
                confidence=100 if strategy != "cash" else 95,
                reason=reason,
                params=params,
                scores=self._scores(regime, market),
                regime=regime,
                dry_run=self.dry_run,
            )
            self._log(decision)
            return decision

        scores = self._scores(regime, market)
        best_strategy = max(scores, key=scores.get)
        best_score = scores[best_strategy]

        if best_score < 55:
            strategy: StrategyName = "cash"
            confidence = max(30, best_score)
            reason = f"No strategy has enough edge; best={best_strategy} score={best_score}"
        else:
            strategy = best_strategy  # type: ignore[assignment]
            confidence = best_score
            reason = self._reason(strategy, regime, market, scores)

        decision = StrategyDecision(
            symbol=market.symbol,
            strategy=strategy,
            confidence=int(confidence),
            reason=reason,
            params={
                **self._params(strategy, market, regime),
                **self._setup_quality(strategy, market, regime),
            },
            scores=scores,
            regime=regime,
            dry_run=self.dry_run,
        )
        self._log(decision)
        return decision

    def compute_regime(self, candles: Any, current_price: float) -> Dict[str, float]:
        df = self._to_dataframe(candles)
        if df is None or len(df) < 50 or current_price <= 0:
            return {
                "adx_14": 0.0,
                "atr_14": 0.0,
                "atr_pct": 0.0,
                "bb_width": 0.0,
                "ema20_vs_50": 0.0,
                "volume_surge": 0.0,
            }

        high = df["high"].astype(float)
        low = df["low"].astype(float)
        close = df["close"].astype(float)
        volume = df["volume"].astype(float)

        atr = self._atr(high, low, close, 14)
        adx = self._adx(high, low, close, 14)
        ema20 = close.ewm(span=20, adjust=False).mean().iloc[-1]
        ema50 = close.ewm(span=50, adjust=False).mean().iloc[-1]
        mid = close.rolling(20).mean().iloc[-1]
        std = close.rolling(20).std().iloc[-1]
        avg_hourly_volume = volume.tail(24).mean()
        volume_surge = volume.iloc[-1] / avg_hourly_volume if avg_hourly_volume > 0 else 0.0

        return {
            "adx_14": round(float(adx), 4),
            "atr_14": round(float(atr), 8),
            "atr_pct": round(float(atr / current_price), 8),
            "bb_width": round(float((std / mid) if mid > 0 else 0.0), 8),
            "ema20_vs_50": round(float((ema20 - ema50) / ema50) if ema50 > 0 else 0.0, 8),
            "volume_surge": round(float(volume_surge), 4),
        }

    def score_grid(self, regime: Dict[str, float], market: MarketData) -> int:
        score = 0
        oi_ratio = self._open_interest_ratio(market)
        if regime["adx_14"] < 25:
            score += 35
        if 0.015 <= regime["atr_pct"] <= 0.06:
            score += 25
        elif 0.004 <= regime["atr_pct"] < 0.015:
            score += 10
        if market.volume_24h > 50_000_000:
            score += 25
        if abs(market.funding_rate) < 0.0003:
            score += 15
        if settings.open_interest_gate_enabled and oi_ratio >= settings.open_interest_min_ratio:
            score += 8
        return int(min(100, score))

    def score_funding_arb(self, market: MarketData) -> int:
        score = abs(market.funding_rate) * 150_000
        oi_ratio = self._open_interest_ratio(market)
        if settings.open_interest_gate_enabled:
            if oi_ratio >= settings.open_interest_strong_ratio:
                score += 15
            elif oi_ratio >= settings.open_interest_funding_min_ratio:
                score += 8
        return int(min(100, score))

    def score_momentum(self, regime: Dict[str, float], market: MarketData) -> int:
        score = 0
        oi_ratio = self._open_interest_ratio(market)
        if regime["adx_14"] > 30:
            score += 40
        elif regime["adx_14"] > 25:
            score += 20
        if regime["volume_surge"] > 1.5:
            score += 25
        if abs(regime["ema20_vs_50"]) > 0.003:
            score += 20
        if 0.002 <= regime["atr_pct"] <= 0.04:
            score += 15
        if settings.open_interest_gate_enabled:
            if oi_ratio >= settings.open_interest_strong_ratio:
                score += 15
            elif oi_ratio >= settings.open_interest_min_ratio:
                score += 8
        return int(min(100, score))

    def _scores(self, regime: Dict[str, float], market: MarketData) -> Dict[str, int]:
        return {
            "grid": self.score_grid(regime, market),
            "funding_arb": self.score_funding_arb(market),
            "momentum": self.score_momentum(regime, market),
        }

    def _override(self, market: MarketData, regime: Dict[str, float]) -> tuple[StrategyName, str] | None:
        if market.daily_pnl_pct < -0.03:
            return "cash", "Daily drawdown > 3%, no new positions"
        if regime["atr_pct"] > 0.08:
            return "cash", "Volatility too high (ATR > 8%), waiting"
        if abs(market.funding_rate) > 0.001:
            return "funding_arb", "Funding rate extreme, arb opportunity"
        return None

    def _params(self, strategy: StrategyName, market: MarketData, regime: Dict[str, float]) -> Dict[str, Any]:
        atr = regime["atr_14"]
        if strategy == "grid":
            return {
                "leverage": 3,
                "grid_levels": 20,
                "range_upper": market.current_price + (atr * 1.5),
                "range_lower": market.current_price - (atr * 1.5),
                "position_size_pct": 0.15,
            }
        if strategy == "funding_arb":
            return {
                "leverage": 1,
                "position_size_pct": 0.20,
                "side": "short" if market.funding_rate > 0 else "long",
                "exit_threshold": 0.0002,
            }
        if strategy == "momentum":
            return {
                "leverage": 5,
                "position_size_pct": 0.10,
                "min_rr_ratio": 1.5,
                "stop_loss_pct": 0.01,
            }
        return {"action": "close_all_positions_for_symbol"}

    def _setup_quality(
        self,
        strategy: StrategyName,
        market: MarketData,
        regime: Dict[str, float],
    ) -> Dict[str, Any]:
        """Score whether this regime is executable, not just statistically present."""
        notes: List[str] = []
        quality = 0.0

        atr_pct = float(regime.get("atr_pct", 0.0) or 0.0)
        adx = float(regime.get("adx_14", 0.0) or 0.0)
        volume_surge = float(regime.get("volume_surge", 0.0) or 0.0)
        ema_bias = float(regime.get("ema20_vs_50", 0.0) or 0.0)
        volume_24h = float(market.volume_24h or 0.0)
        funding_abs = abs(float(market.funding_rate or 0.0))
        oi_ratio = self._open_interest_ratio(market)

        if strategy == "funding_arb":
            funding_component = min(1.0, funding_abs / 0.001)
            liquidity_component = min(1.0, volume_24h / 50_000_000)
            volatility_component = 1.0 if atr_pct <= 0.06 else max(0.2, 1.0 - ((atr_pct - 0.06) / 0.04))
            oi_component = min(1.0, oi_ratio / max(settings.open_interest_funding_min_ratio, 0.000001))
            quality = (
                funding_component * 0.45
                + liquidity_component * 0.20
                + volatility_component * 0.15
                + oi_component * 0.20
            )
            if funding_abs < 0.0005:
                notes.append("funding edge below 0.05%")
            if volume_24h < 25_000_000:
                notes.append("24h volume below 25M")
            if atr_pct > 0.06:
                notes.append("volatility high for funding entry")
            if settings.open_interest_gate_enabled and oi_ratio < settings.open_interest_funding_min_ratio:
                notes.append("open interest participation weak for funding setup")

        elif strategy == "momentum":
            trend_component = min(1.0, max(0.0, (adx - 20.0) / 20.0))
            surge_component = min(1.0, volume_surge / 1.8)
            ema_component = min(1.0, abs(ema_bias) / 0.006)
            volatility_component = 1.0 if 0.002 <= atr_pct <= 0.04 else 0.35
            liquidity_component = min(1.0, volume_24h / 30_000_000)
            oi_component = min(1.0, oi_ratio / max(settings.open_interest_strong_ratio, 0.000001))
            quality = (
                trend_component * 0.25
                + surge_component * 0.20
                + ema_component * 0.18
                + volatility_component * 0.15
                + liquidity_component * 0.10
                + oi_component * 0.12
            )
            if adx < 25:
                notes.append("trend strength below ADX 25")
            if volume_surge < 1.0:
                notes.append("no 1h volume expansion")
            if abs(ema_bias) < 0.0015:
                notes.append("EMA20/50 direction weak")
            if not (0.002 <= atr_pct <= 0.04):
                notes.append("ATR outside momentum range")
            if settings.open_interest_gate_enabled and oi_ratio < settings.open_interest_min_ratio:
                notes.append("open interest participation weak for momentum setup")

        elif strategy == "grid":
            range_component = 1.0 if adx < 25 else max(0.0, 1.0 - ((adx - 25.0) / 15.0))
            volatility_component = 1.0 if 0.004 <= atr_pct <= 0.06 else 0.40
            liquidity_component = min(1.0, volume_24h / 50_000_000)
            funding_component = 1.0 if funding_abs < 0.0003 else 0.45
            oi_component = min(1.0, oi_ratio / max(settings.open_interest_min_ratio, 0.000001))
            quality = (
                range_component * 0.30
                + volatility_component * 0.25
                + liquidity_component * 0.20
                + funding_component * 0.15
                + oi_component * 0.10
            )
            notes.append("grid regime is non-directional in current execution engine")

        else:
            notes.append("cash regime")

        return {
            "setup_quality": round(float(max(0.0, min(1.0, quality))), 4),
            "open_interest_ratio": round(oi_ratio, 4),
            "setup_notes": notes,
        }

    def _reason(
        self,
        strategy: StrategyName,
        regime: Dict[str, float],
        market: MarketData,
        scores: Dict[str, int],
    ) -> str:
        if strategy == "grid":
            return (
                f"Ranging regime: ADX={regime['adx_14']:.1f}, "
                f"ATR={regime['atr_pct']:.2%}, funding={market.funding_rate:.4%}"
            )
        if strategy == "funding_arb":
            return (
                f"Funding edge: funding={market.funding_rate:.4%}, "
                f"oi/vol={self._open_interest_ratio(market):.2%}, score={scores['funding_arb']}"
            )
        if strategy == "momentum":
            return (
                f"Trending regime: ADX={regime['adx_14']:.1f}, "
                f"volume_surge={regime['volume_surge']:.2f}x, "
                f"EMA20/50={regime['ema20_vs_50']:.3%}, "
                f"oi/vol={self._open_interest_ratio(market):.2%}"
            )
        return "Unsafe or low-edge conditions"

    @staticmethod
    def _open_interest_ratio(market: MarketData) -> float:
        volume_24h = float(market.volume_24h or 0.0)
        open_interest = float(market.open_interest or 0.0)
        if volume_24h <= 0 or open_interest <= 0:
            return 0.0
        return open_interest / volume_24h

    def _to_dataframe(self, candles: Any) -> pd.DataFrame | None:
        if candles is None:
            return None
        if isinstance(candles, pd.DataFrame):
            return candles.copy()
        rows = []
        for candle in candles:
            if isinstance(candle, dict):
                rows.append(candle)
            elif isinstance(candle, (list, tuple)) and len(candle) >= 6:
                rows.append({
                    "timestamp": candle[0],
                    "open": candle[1],
                    "high": candle[2],
                    "low": candle[3],
                    "close": candle[4],
                    "volume": candle[5],
                })
        return pd.DataFrame(rows) if rows else None

    def _atr(self, high: pd.Series, low: pd.Series, close: pd.Series, window: int) -> float:
        prev_close = close.shift(1)
        tr = pd.concat([
            high - low,
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ], axis=1).max(axis=1)
        return float(tr.rolling(window).mean().iloc[-1])

    def _adx(self, high: pd.Series, low: pd.Series, close: pd.Series, window: int) -> float:
        up_move = high.diff()
        down_move = -low.diff()
        plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
        minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)

        prev_close = close.shift(1)
        tr = pd.concat([
            high - low,
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ], axis=1).max(axis=1)
        atr = tr.rolling(window).mean()
        plus_di = 100 * pd.Series(plus_dm, index=close.index).rolling(window).mean() / atr
        minus_di = 100 * pd.Series(minus_dm, index=close.index).rolling(window).mean() / atr
        dx = ((plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)) * 100
        adx = dx.rolling(window).mean().iloc[-1]
        return float(0.0 if pd.isna(adx) else adx)

    def _log(self, decision: StrategyDecision) -> None:
        logger.info(
            "%s strategy=%s confidence=%s dry_run=%s reason=%s",
            decision.symbol,
            decision.strategy,
            decision.confidence,
            decision.dry_run,
            decision.reason,
        )
