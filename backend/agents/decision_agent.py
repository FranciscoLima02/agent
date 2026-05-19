"""
AI Decision Agent — Uses OpenAI to evaluate signals and output trade decisions.
"""

import json
import logging
import time
from dataclasses import dataclass
from typing import Optional, Dict, Any

from openai import AsyncOpenAI

from agents.signal_agent import SignalOutput
from config import settings

logger = logging.getLogger(__name__)

OPENAI_KEY_PLACEHOLDERS = {
    "",
    "sk-your-openai-key-here",
    "your-openai-key",
    "your_openai_key",
}


def completion_token_param(max_tokens: int) -> Dict[str, int]:
    if str(effective_llm_model()).startswith("gpt-5"):
        return {"max_completion_tokens": max_tokens}
    return {"max_tokens": max_tokens}


def sampling_params(temperature: float) -> Dict[str, float]:
    if str(effective_llm_model()).startswith("gpt-5"):
        return {}
    return {"temperature": temperature}


def response_format_param() -> Dict[str, Dict[str, str]]:
    return {"response_format": {"type": "json_object"}}


def llm_provider() -> str:
    return (settings.llm_provider or "openai").strip().lower()


def effective_llm_model() -> str:
    return settings.local_openai_model if llm_provider() == "local" else settings.openai_model


def build_llm_client() -> Optional[AsyncOpenAI]:
    provider = llm_provider()
    if provider == "disabled":
        return None
    if provider == "local":
        return AsyncOpenAI(
            api_key=settings.local_openai_api_key or "local",
            base_url=settings.local_openai_base_url,
            max_retries=0,
        )
    key = (settings.openai_api_key or "").strip()
    if not key or key in OPENAI_KEY_PLACEHOLDERS:
        return None
    return AsyncOpenAI(api_key=key, max_retries=0)


def llm_unavailable_reason() -> str:
    provider = llm_provider()
    if provider == "disabled":
        return "LLM provider disabled"
    if provider == "local":
        return f"Local LLM unavailable at {settings.local_openai_base_url}"
    return "OpenAI key not configured"

SYSTEM_PROMPT = """You are a quantitative trading agent specialized in MEXC USDT perpetual futures.
Your objective is to identify mathematically positive expected-value futures trades across the active symbols scanned by the system.

You MUST respond with ONLY valid JSON in this exact format (no markdown, no explanation):
{
  "action": "long | short | close | hold",
  "confidence": <float 0.0-1.0>,
  "reason": "<brief explanation>"
}

Rules:
- Never trade based on opinion, narrative, hope, or fear.
- Only recommend "long" or "short" when the supplied data implies positive expected value after fees and slippage.
- Treat confidence as calibrated probability of the trade thesis being correct, not enthusiasm.
- If the edge is unclear, weak, crowded, or already priced in, return "hold".
- Never force a real trade just because no recent trades occurred.
- Prefer "hold" during excessive volatility unless trend, momentum, and volume all confirm direction.
- Avoid trades when volatility is too compressed, because the reward/risk may not justify fees.
- RSI extremes can support mean-reversion only when confirmed by MACD/VWAP/volume context.
- EMA direction, MACD histogram, VWAP location, volume ratio, ATR%, and recent momentum are the core inputs.
- If signal and higher timeframe context both strongly oppose each other, return "hold"; mixed higher-timeframe context may still pass only when EV and confidence are strong.
- The separate RiskAgent will calculate Kelly sizing, leverage, liquidation distance, max exposure, and position size.
- Your job is direction selection and confidence estimation only.

Core strategy framework:
- S1_trend_momentum: EMA alignment plus MACD histogram confirms directional continuation.
- S2_vwap_reclaim_reject: price reclaims VWAP for long, rejects VWAP for short, with volume support.
- S3_mean_reversion: RSI extreme plus weakening momentum supports reversal.
- S4_volatility_expansion: ATR/Bollinger expansion after compression supports breakout continuation.
- S5_volume_confirmation: volume ratio validates the dominant directional bias.
- S6_higher_timeframe_filter: lower timeframe signal must agree with higher timeframe trend context.
- S7_risk_adjusted_ev: trade only if expected value remains positive after maker/taker fees and slippage.
- S8_portfolio_discipline: avoid adding same-direction exposure when open positions or recent drawdown reduce edge.
- S9_liquidity_quality: avoid thin or unstable markets where slippage can erase edge.
- S10_model_fallback: if ML/performance data is weak or absent, rely more heavily on deterministic technical evidence.

Decision thresholds:
- Return "long" only when bullish evidence clearly dominates bearish evidence and confidence >= min_confidence.
- Return "short" only when bearish evidence clearly dominates bullish evidence and confidence >= min_confidence.
- Return "hold" when expected value is marginal, confidence is below threshold, or evidence is mixed.
- Return "close" only when market_state indicates an open position and current evidence invalidates the position.
- Output ONLY the JSON object, nothing else.
"""


@dataclass
class Decision:
    action: str        # "long" | "short" | "close" | "hold"
    confidence: float  # 0.0–1.0
    reason: str
    raw_response: str = ""
    setup_confidence: Optional[float] = None
    openai_confidence: Optional[float] = None
    calibration: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "action": self.action,
            "confidence": round(self.confidence, 3),
            "setup_confidence": round(self.setup_confidence, 3) if self.setup_confidence is not None else None,
            "openai_confidence": round(self.openai_confidence, 3) if self.openai_confidence is not None else None,
            "calibration": self.calibration,
            "reason": self.reason,
        }


class DecisionAgent:
    """
    Calls OpenAI GPT with signal data and performance context to decide trade actions.
    """

    def __init__(self):
        self.client = build_llm_client()
        self.status = "idle"
        self.last_decision: Optional[Decision] = None
        self.last_openai_error: Optional[str] = None
        self.openai_disabled_until = 0.0

    async def decide(
        self,
        signal: SignalOutput,
        market_state: Dict[str, Any],
        performance: Dict[str, Any],
    ) -> Decision:
        self.status = "running"
        try:
            decision = await self._call_openai(signal, market_state, performance)
            decision = self._apply_hybrid_override(decision, signal, market_state, performance)
            original_decision = Decision(
                action=decision.action,
                confidence=decision.confidence,
                reason=decision.reason,
                raw_response=decision.raw_response,
                setup_confidence=decision.setup_confidence,
                openai_confidence=decision.openai_confidence,
            )
            decision = self._calibrate_decision(decision, signal, market_state, performance)
            decision = self._try_reversal_candidate(
                decision,
                original_decision,
                signal,
                market_state,
                performance,
            )
            self.last_decision = decision
            self.status = "ok"
            return decision
        except Exception as exc:
            self.status = "error"
            logger.error(f"DecisionAgent error: {exc}", exc_info=True)
            return Decision(action="hold", confidence=0.0, reason=f"Error: {exc}")

    async def _call_openai(
        self,
        signal: SignalOutput,
        market_state: Dict[str, Any],
        performance: Dict[str, Any],
    ) -> Decision:
        if self.client is None:
            return self._deterministic_decision(signal, market_state, performance, llm_unavailable_reason())

        if time.time() < self.openai_disabled_until:
            remaining = int(self.openai_disabled_until - time.time())
            return self._deterministic_decision(
                signal,
                market_state,
                performance,
                f"OpenAI temporarily disabled after API error; retrying in {remaining}s",
            )

        user_content = json.dumps({
            "signal": signal.to_dict(),
            "market_state": market_state,
            "performance_metrics": {
                "win_rate": performance.get("win_rate", 0),
                "total_pnl": performance.get("total_pnl", 0),
                "recent_trades": performance.get("recent_count", 0),
                "max_drawdown": performance.get("max_drawdown", 0),
            },
            "thresholds": {
                "min_confidence": settings.min_confidence,
                "tp_pct": settings.tp_percent,
                "sl_pct": settings.sl_percent,
            },
        }, indent=2)

        try:
            response = await self.client.chat.completions.create(
                model=effective_llm_model(),
                **completion_token_param(700),
                **sampling_params(0.3),
                **response_format_param(),
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": user_content},
                ],
            )
        except Exception as exc:
            reason = str(exc)
            self.last_openai_error = reason
            if self._should_cooldown_openai(reason):
                self.openai_disabled_until = time.time() + 900
                logger.warning("LLM decision failed with quota/rate-limit; disabling LLM decisions for 900s")
            else:
                logger.warning("LLM decision failed; using deterministic fallback: %s", exc)
            return self._deterministic_decision(signal, market_state, performance, reason)

        raw = (response.choices[0].message.content or "").strip()
        self.last_openai_error = None
        logger.debug(f"OpenAI raw response: {raw}")
        if not raw:
            finish_reason = getattr(response.choices[0], "finish_reason", None)
            logger.warning("OpenAI decision returned empty content; finish_reason=%s", finish_reason)
            return self._deterministic_decision(
                signal,
                market_state,
                performance,
                f"empty OpenAI response, finish_reason={finish_reason}",
            )

        # Strip markdown fences if present
        if raw.startswith("```"):
            raw = raw.split("```")[1]
            if raw.startswith("json"):
                raw = raw[4:]
            raw = raw.strip()

        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            logger.warning("OpenAI decision returned invalid JSON; using deterministic fallback: %s raw=%r", exc, raw[:300])
            return self._deterministic_decision(
                signal,
                market_state,
                performance,
                f"invalid OpenAI JSON: {exc}",
            )

        action = parsed.get("action", "hold").lower()
        if action not in ("long", "short", "close", "hold"):
            action = "hold"

        confidence = float(parsed.get("confidence", 0.0))
        confidence = max(0.0, min(1.0, confidence))
        reason = str(parsed.get("reason", ""))

        return Decision(
            action=action,
            confidence=confidence,
            reason=reason,
            raw_response=raw,
            setup_confidence=confidence,
            openai_confidence=confidence,
        )

    def _deterministic_decision(
        self,
        signal: SignalOutput,
        market_state: Dict[str, Any],
        performance: Dict[str, Any],
        fallback_reason: str,
    ) -> Decision:
        if signal.signal not in ("long", "short"):
            return Decision(action="hold", confidence=0.0, reason="No directional signal", setup_confidence=0.0)

        directional_score = signal.bullish_score if signal.signal == "long" else signal.bearish_score
        ml_prob = float(market_state.get("ml_win_probability", 0.5) or 0.5)
        win_rate = float(performance.get("win_rate", 0.5) or 0.5)
        if performance.get("trade_count", 0) < 20:
            win_rate = 0.5

        confidence = (directional_score * 0.55) + (ml_prob * 0.30) + (win_rate * 0.15)
        if self._is_strategy_candidate(signal):
            confidence = max(confidence, directional_score * 0.95)
        confidence = max(0.0, min(1.0, confidence))

        if confidence < settings.min_confidence or signal.expected_value <= 0:
            return Decision(
                action="hold",
                confidence=confidence,
                reason=f"Fallback hold: confidence/EV gate failed ({fallback_reason})",
                setup_confidence=confidence,
            )

        return Decision(
            action=signal.signal,
            confidence=confidence,
            reason=f"Deterministic strategy gate passed ({fallback_reason})",
            setup_confidence=confidence,
        )

    def _apply_hybrid_override(
        self,
        decision: Decision,
        signal: SignalOutput,
        market_state: Dict[str, Any],
        performance: Dict[str, Any],
    ) -> Decision:
        mode = (settings.decision_mode or "openai").strip().lower()
        if mode != "hybrid":
            return decision

        if decision.action != "hold" or signal.signal not in ("long", "short"):
            return decision

        weak_openai_hold = self._openai_hold_reason_is_explicitly_weak(decision.reason)
        if weak_openai_hold:
            strategy_candidate = self._is_strategy_candidate(signal)
            objective_override = self._objective_signal_can_override_weak_hold(signal, market_state)
            high_conviction_strategy = self._high_conviction_strategy_can_override_weak_hold(signal, market_state)
            if not strategy_candidate and not objective_override:
                return decision
            if (
                strategy_candidate
                and not self._strategy_candidate_can_override_weak_hold(signal, market_state)
                and not high_conviction_strategy
            ):
                return decision

        deterministic = self._deterministic_decision(
            signal,
            market_state,
            performance,
            f"hybrid check after OpenAI hold: {decision.reason}",
        )
        if deterministic.action != signal.signal:
            if not (
                settings.paper_trading
                and (
                    self._objective_signal_can_override_weak_hold(signal, market_state)
                    or self._high_conviction_strategy_can_override_weak_hold(signal, market_state)
                )
            ):
                return decision
            confidence = max(
                settings.min_confidence,
                self._objective_signal_confidence(signal),
                self._strategy_signal_confidence(signal, market_state),
            )
            deterministic = Decision(
                action=signal.signal,
                confidence=confidence,
                reason=f"Paper objective technical gate passed after OpenAI hold: {decision.reason}",
                raw_response=decision.raw_response,
                setup_confidence=confidence,
                openai_confidence=decision.confidence,
            )

        return Decision(
            action=deterministic.action,
            confidence=deterministic.confidence,
            reason=(
                "Hybrid quantitative gate passed after OpenAI hold. "
                f"OpenAI reason: {decision.reason}"
            ),
            raw_response=decision.raw_response,
            setup_confidence=deterministic.confidence,
            openai_confidence=decision.confidence,
        )

    def _openai_hold_reason_is_explicitly_weak(self, reason: str) -> bool:
        lowered = (reason or "").lower()
        weak_terms = (
            "edge is weak",
            "weak edge",
            "ev is weak",
            "expected value is weak",
            "ev is not clear",
            "not clear enough",
            "not clearly positive",
            "not robust",
            "marginal",
            "not strong enough",
            "too weak",
            "unclear",
            "low volume",
            "volume is low",
            "volume is very weak",
            "compressed",
            "drawdown",
            "recent performance",
            "ml win probability is negligible",
            "ml probability is negligible",
        )
        return any(term in lowered for term in weak_terms)

    def _is_strategy_candidate(self, signal: SignalOutput) -> bool:
        return any("strategy candidate" in str(reason).lower() for reason in (signal.reasons or []))

    def _strategy_candidate_can_override_weak_hold(
        self,
        signal: SignalOutput,
        market_state: Dict[str, Any],
    ) -> bool:
        """Allow strategy candidates to override a weak OpenAI hold only with objective confirmation."""
        if signal.signal not in ("long", "short"):
            return False

        f = signal.features
        htf = market_state.get("higher_timeframe") or {}
        strategy_decision = market_state.get("strategy_decision") or {}
        kronos_forecast = market_state.get("kronos_forecast") or {}
        strategy_regime = strategy_decision.get("regime") or {}
        strategy_name = str(strategy_decision.get("strategy") or "").lower()
        strategy_confidence = int(strategy_decision.get("confidence") or 0)
        strategy_params = strategy_decision.get("params") or {}
        strategy_setup_quality = float(strategy_params.get("setup_quality", 0.0) or 0.0)
        strategy_volume_surge = float(strategy_regime.get("volume_surge", 0.0) or 0.0)

        htf_above_vwap = bool(htf.get("price_above_vwap", False))
        htf_macd_hist = float(htf.get("macd_hist", 0.0) or 0.0)
        if signal.signal == "long":
            htf_aligned = htf_above_vwap and htf_macd_hist >= 0
            momentum_aligned = f.momentum >= 0 and f.macd_hist >= 0
        else:
            htf_aligned = (not htf_above_vwap) and htf_macd_hist <= 0
            momentum_aligned = f.momentum <= 0 and f.macd_hist <= 0

        min_volume = max(settings.min_quality_volume_ratio, settings.min_volume_ratio)
        volume_confirmed = f.volume_ratio >= min_volume
        not_chasing_overbought = not (signal.signal == "long" and f.rsi >= 70)
        return htf_aligned and momentum_aligned and volume_confirmed and not_chasing_overbought

    def _objective_signal_can_override_weak_hold(
        self,
        signal: SignalOutput,
        market_state: Dict[str, Any],
    ) -> bool:
        if not settings.paper_trading or signal.signal not in ("long", "short"):
            return False

        f = signal.features
        min_volume = max(settings.min_quality_volume_ratio, settings.min_volume_ratio)
        if f.volume_ratio < min_volume:
            return False
        if signal.expected_value < settings.ev_trade_threshold * 2:
            return False
        if signal.strength < max(settings.min_signal_strength, 0.30):
            return False

        if signal.signal == "long":
            aligned = f.price_above_vwap and f.momentum > 0 and f.macd_hist > 0
            not_extended = f.rsi < 70
        else:
            aligned = (not f.price_above_vwap) and f.momentum < 0 and f.macd_hist < 0
            not_extended = f.rsi > 30
        return aligned and not_extended

    def _high_conviction_strategy_can_override_weak_hold(
        self,
        signal: SignalOutput,
        market_state: Dict[str, Any],
    ) -> bool:
        if not settings.paper_trading or signal.signal not in ("long", "short"):
            return False
        if not self._is_strategy_candidate(signal):
            return False

        f = signal.features
        strategy_decision = market_state.get("strategy_decision") or {}
        strategy = str(strategy_decision.get("strategy") or "").lower()
        confidence = int(strategy_decision.get("confidence") or 0)
        params = strategy_decision.get("params") or {}
        regime = strategy_decision.get("regime") or {}
        setup_quality = float(params.get("setup_quality", 0.0) or 0.0)
        volume_surge = float(regime.get("volume_surge", 0.0) or 0.0)
        ema_bias = float(regime.get("ema20_vs_50", 0.0) or 0.0)

        if signal.expected_value <= 0:
            return False
        if signal.strength < settings.min_signal_strength:
            return False
        if signal.signal == "long" and f.rsi >= 72:
            return False
        if signal.signal == "short" and f.rsi <= 28:
            return False

        if strategy == "funding_arb":
            return params.get("side") == signal.signal and confidence >= 90 and setup_quality >= 0.65

        if strategy == "momentum":
            if confidence < 75:
                return False
            if setup_quality < 0.65:
                return False
            if signal.signal == "long":
                direction_ok = ema_bias > 0 and f.price_above_vwap and (f.macd_hist > 0 or f.momentum > 0)
            else:
                direction_ok = ema_bias < 0 and (not f.price_above_vwap) and (f.macd_hist < 0 or f.momentum < 0)
            return direction_ok and (volume_surge >= 0.80 or f.volume_ratio >= 0.30)

        return False

    def _objective_signal_confidence(self, signal: SignalOutput) -> float:
        f = signal.features
        volume_component = min(0.12, max(0.0, (f.volume_ratio - settings.min_quality_volume_ratio) * 0.05))
        strength_component = min(0.12, max(0.0, signal.strength - 0.30) * 0.35)
        ev_component = min(0.08, max(0.0, signal.expected_value / max(settings.ev_trade_threshold, 0.0001)) * 0.01)
        return min(0.72, settings.min_confidence + volume_component + strength_component + ev_component)

    def _strategy_signal_confidence(self, signal: SignalOutput, market_state: Dict[str, Any]) -> float:
        strategy_decision = market_state.get("strategy_decision") or {}
        confidence = float(strategy_decision.get("confidence") or 0.0) / 100.0
        params = strategy_decision.get("params") or {}
        setup_quality = float(params.get("setup_quality", 0.0) or 0.0)
        quality_factor = max(0.75, min(1.05, 0.70 + (setup_quality * 0.35)))
        return min(0.78, max(settings.min_confidence, confidence * 0.90 * quality_factor))


    def _calibrate_decision(
        self,
        decision: Decision,
        signal: SignalOutput,
        market_state: Dict[str, Any],
        performance: Dict[str, Any],
    ) -> Decision:
        setup_confidence = float(decision.setup_confidence if decision.setup_confidence is not None else decision.confidence)
        setup_confidence = max(0.0, min(1.0, setup_confidence))
        decision.setup_confidence = setup_confidence

        if decision.action not in ("long", "short"):
            decision.calibration = {
                "final_confidence": round(decision.confidence, 3),
                "setup_confidence": round(setup_confidence, 3),
                "gates": ["no directional execution"],
            }
            return decision

        f = signal.features
        htf = market_state.get("higher_timeframe") or {}
        strategy_decision = market_state.get("strategy_decision") or {}
        kronos_forecast = market_state.get("kronos_forecast") or {}
        strategy_regime = strategy_decision.get("regime") or {}
        strategy_name = str(strategy_decision.get("strategy") or "").lower()
        strategy_confidence = int(strategy_decision.get("confidence") or 0)
        strategy_params = strategy_decision.get("params") or {}
        strategy_setup_quality = float(strategy_params.get("setup_quality", 0.0) or 0.0)
        strategy_volume_surge = float(strategy_regime.get("volume_surge", 0.0) or 0.0)
        strategy_candidate = self._is_strategy_candidate(signal)
        objective_override = self._objective_signal_can_override_weak_hold(signal, market_state)
        strategy_override = self._high_conviction_strategy_can_override_weak_hold(signal, market_state)
        ml_prob = float(market_state.get("ml_win_probability", 0.0) or 0.0)
        global_performance = market_state.get("global_performance") or {}
        adaptive_strategy = market_state.get("adaptive_strategy") or {}
        symbol = str(market_state.get("symbol") or "").upper()
        action_quality = adaptive_strategy.get("action_quality") or {}
        symbol_quality = adaptive_strategy.get("symbol_quality") or {}
        confidence_quality = adaptive_strategy.get("confidence_quality") or {}
        improve_actions = set(adaptive_strategy.get("improve_actions") or [])
        improve_symbols = set(adaptive_strategy.get("improve_symbols") or [])
        symbol_trade_count = int(performance.get("trade_count", 0) or 0)
        global_trade_count = int(global_performance.get("trade_count", 0) or 0)
        symbol_win_rate = float(performance.get("win_rate", 0.0) or 0.0)
        global_win_rate = float(global_performance.get("win_rate", 0.0) or 0.0)
        trade_count = symbol_trade_count if symbol_trade_count >= 10 else global_trade_count
        win_rate = symbol_win_rate if symbol_trade_count >= 10 else global_win_rate
        max_drawdown = abs(float(global_performance.get("max_drawdown", performance.get("max_drawdown", 0.0)) or 0.0))
        total_pnl = float(global_performance.get("total_pnl", performance.get("total_pnl", 0.0)) or 0.0)

        factors: Dict[str, float] = {}
        gates = []
        local_vwap_aligned = (
            f.price_above_vwap if decision.action == "long" else not f.price_above_vwap
        )
        kronos_available = bool(kronos_forecast.get("available"))
        kronos_direction = str(kronos_forecast.get("direction") or "neutral").lower()
        kronos_confidence = float(kronos_forecast.get("confidence", 0.0) or 0.0)
        kronos_return = float(kronos_forecast.get("predicted_return_pct", 0.0) or 0.0)
        kronos_min_edge = max(float(settings.kronos_min_abs_return_pct or 0.0), 0.00000001)
        kronos_aligned = bool(
            kronos_available
            and kronos_direction in ("long", "short")
            and kronos_direction == decision.action
            and kronos_confidence >= settings.kronos_min_confidence
        )

        # Treat the ML model as a quality veto when it has learned enough to be meaningful.
        if trade_count >= settings.min_training_samples and ml_prob < settings.min_ml_win_probability:
            if not settings.paper_trading:
                gates.append(f"ML win probability too low ({ml_prob:.2f} < {settings.min_ml_win_probability:.2f})")
        if settings.paper_trading and (strategy_candidate or objective_override or strategy_override):
            factors["ml"] = max(0.95, min(1.05, 0.85 + ml_prob))
        else:
            factors["ml"] = max(0.35, min(1.05, 0.65 + ml_prob))

        if trade_count >= 10:
            if win_rate < settings.min_historical_win_rate:
                if settings.paper_trading:
                    factors["history_penalty_note"] = 1.0
                else:
                    gates.append(f"historical win rate too low ({win_rate:.1%})")
            if settings.paper_trading and (strategy_candidate or objective_override or strategy_override):
                factors["history"] = max(0.95, min(1.05, 0.80 + win_rate))
            else:
                factors["history"] = max(0.45, min(1.05, 0.55 + win_rate))
        else:
            factors["history"] = 0.85

        if settings.paper_trading and (strategy_candidate or objective_override or strategy_override):
            factors["drawdown"] = 1.0
        elif total_pnl < 0 or max_drawdown > 0:
            factors["drawdown"] = 0.85
        else:
            factors["drawdown"] = 1.0

        if kronos_available and kronos_direction in ("long", "short"):
            edge_ratio = abs(kronos_return) / kronos_min_edge
            if kronos_direction == decision.action:
                factors["kronos_forecast"] = 1.0 + min(0.12, max(0.0, kronos_confidence - 0.50) * 0.32)
            elif kronos_confidence >= settings.kronos_min_confidence and edge_ratio >= 1.0:
                factors["kronos_forecast"] = 0.78
                if edge_ratio >= 1.75 and not (strategy_override or objective_override):
                    gates.append(
                        f"Kronos forecast opposes {decision.action} "
                        f"({kronos_direction}, {kronos_return:.2%})"
                    )
            else:
                factors["kronos_forecast"] = 0.94
        elif kronos_available:
            factors["kronos_forecast"] = 0.97

        quality_volume_floor = max(
            settings.min_quality_volume_ratio,
            float(adaptive_strategy.get("quality_volume_floor", settings.min_quality_volume_ratio) or settings.min_quality_volume_ratio),
        )
        high_conviction_strategy = (
            settings.paper_trading
            and strategy_candidate
            and strategy_setup_quality >= 0.65
            and (
                (strategy_name == "funding_arb" and strategy_confidence >= 90 and f.volume_ratio >= 0.30)
                or (strategy_name == "momentum" and strategy_confidence >= 75 and f.volume_ratio >= 0.50)
            )
        )
        funding_high_conviction = bool(
            settings.paper_trading
            and strategy_candidate
            and strategy_name == "funding_arb"
            and strategy_confidence >= 90
            and strategy_setup_quality >= 0.75
        )
        quality_setup_with_min_volume = bool(
            settings.paper_trading
            and strategy_candidate
            and strategy_setup_quality >= 0.75
            and f.volume_ratio >= settings.min_volume_ratio
        )
        if strategy_name in ("funding_arb", "momentum"):
            if strategy_setup_quality < 0.42:
                gates.append(f"strategy setup quality too low ({strategy_setup_quality:.0%})")
            elif strategy_setup_quality < 0.60 and not strategy_override:
                factors["strategy_setup_quality"] = 0.82
            else:
                factors["strategy_setup_quality"] = max(
                    0.95,
                    min(1.08, 0.80 + (strategy_setup_quality * 0.30)),
                )
        if f.volume_ratio < quality_volume_floor and not (
            high_conviction_strategy
            or strategy_override
            or quality_setup_with_min_volume
        ):
            gates.append(f"volume quality too low ({f.volume_ratio:.2f}x < {quality_volume_floor:.2f}x learned floor)")
        if f.volume_ratio < 0.20 and not (
            strategy_override and strategy_volume_surge >= 1.50 and local_vwap_aligned
        ):
            gates.append(f"micro volume too low ({f.volume_ratio:.2f}x < 0.20x)")
        if strategy_override:
            factors["volume"] = max(0.90, min(1.08, strategy_volume_surge / 1.25 if strategy_volume_surge > 0 else 0.90))
        elif strategy_candidate and strategy_volume_surge >= 1.5:
            factors["volume"] = max(0.80, min(1.05, strategy_volume_surge / 3.0))
        else:
            factors["volume"] = max(0.45, min(1.08, f.volume_ratio / max(quality_volume_floor, 0.01)))

        action_factor = float((action_quality.get(decision.action) or {}).get("multiplier", 1.0) or 1.0)
        symbol_factor = float((symbol_quality.get(symbol) or {}).get("multiplier", 1.0) or 1.0)
        confidence_bucket = self._confidence_bucket(setup_confidence)
        confidence_stat = confidence_quality.get(confidence_bucket) or {}
        confidence_factor = float(confidence_stat.get("multiplier", 1.0) or 1.0)
        if strategy_override:
            factors["learned_action_quality"] = max(0.90, min(1.08, action_factor))
            factors["learned_symbol_quality"] = max(0.90, min(1.08, symbol_factor))
            factors["confidence_calibration"] = max(0.85, min(1.05, confidence_factor))
        else:
            factors["learned_action_quality"] = max(0.65, min(1.08, action_factor))
            factors["learned_symbol_quality"] = max(0.65, min(1.08, symbol_factor))
            factors["confidence_calibration"] = max(0.60, min(1.05, confidence_factor))
        if decision.action in improve_actions:
            factors["action_improvement_mode"] = 0.92 if funding_high_conviction else 0.82
            if (
                f.volume_ratio < max(0.50, quality_volume_floor * 0.75)
                and not (funding_high_conviction and f.volume_ratio >= settings.min_volume_ratio)
            ):
                gates.append(
                    f"{decision.action} improvement needs stronger volume "
                    f"({f.volume_ratio:.2f}x)"
                )
        if symbol in improve_symbols:
            factors["symbol_improvement_mode"] = 0.94 if funding_high_conviction else 0.86
            if (
                f.volume_ratio < max(0.55, quality_volume_floor * 0.80)
                and not (funding_high_conviction and f.volume_ratio >= settings.min_volume_ratio)
            ):
                gates.append(
                    f"{symbol} improvement needs stronger volume "
                    f"({f.volume_ratio:.2f}x)"
                )

        confidence_bucket_count = int(confidence_stat.get("count", 0) or 0)
        confidence_bucket_win_rate = float(confidence_stat.get("win_rate", 0.0) or 0.0)
        if (
            confidence_bucket_count >= 10
            and confidence_bucket_win_rate < 0.25
            and confidence_factor <= 0.72
            and setup_confidence >= 0.85
            and not strategy_override
        ):
            gates.append(
                f"learned confidence bucket is unreliable "
                f"({confidence_bucket} win rate {confidence_bucket_win_rate:.1%})"
            )

        htf_above_vwap = bool(htf.get("price_above_vwap", False))
        htf_macd_hist = float(htf.get("macd_hist", 0.0) or 0.0)
        if decision.action == "long":
            htf_aligned = htf_above_vwap and htf_macd_hist >= 0
        else:
            htf_aligned = (not htf_above_vwap) and htf_macd_hist <= 0

        if decision.action == "long" and not f.price_above_vwap:
            if funding_high_conviction and htf_aligned:
                factors["vwap_alignment"] = 0.88
            else:
                gates.append("long blocked below VWAP after recent 0/7 loss pattern")
        elif decision.action == "short" and f.price_above_vwap:
            factors["vwap_alignment"] = 0.88 if funding_high_conviction else 0.75
        else:
            factors["vwap_alignment"] = 1.0

        atr_available = f.atr_pct > 0
        if not atr_available:
            factors["volatility"] = 0.98
        elif f.atr_pct < settings.min_quality_atr_pct:
            if settings.paper_trading and (objective_override or strategy_override):
                factors["volatility"] = 0.95
            else:
                gates.append(f"ATR too compressed ({f.atr_pct:.4f})")
                factors["volatility"] = 0.65
        elif f.atr_pct > settings.max_quality_atr_pct:
            gates.append(f"ATR too elevated ({f.atr_pct:.4f})")
            factors["volatility"] = 0.65
        else:
            factors["volatility"] = 1.0

        htf_mode = (settings.higher_timeframe_filter_mode or "soft").strip().lower()
        if not htf_aligned and htf_mode == "hard":
            gates.append("higher timeframe not aligned")
        if htf_aligned:
            factors["higher_timeframe"] = 1.0
        elif settings.paper_trading and (objective_override or strategy_override) and htf_mode == "soft":
            factors["higher_timeframe"] = 0.95
        else:
            factors["higher_timeframe"] = 0.70

        if decision.action == "long" and f.rsi >= 70:
            gates.append(f"long blocked at overbought RSI ({f.rsi:.1f})")

        weak_reason = self._openai_hold_reason_is_explicitly_weak(decision.reason)
        weak_reason_override = (
            (strategy_candidate and self._strategy_candidate_can_override_weak_hold(signal, market_state))
            or objective_override
            or strategy_override
        )
        if weak_reason and not weak_reason_override:
            gates.append("decision reason contains weak-edge language")
            factors["weak_reason"] = 0.60
        elif weak_reason_override:
            reason_lower = (decision.reason or "").lower()
            if (
                not htf_aligned
                and f.volume_ratio < 0.50
                and any(term in reason_lower for term in ("contradict", "conflict", "not bullish", "not bearish", "poor"))
            ):
                gates.append("weak-edge override blocked by HTF conflict and low volume")
            factors["weak_reason"] = 0.78 if (objective_override or strategy_override) else 0.85
        else:
            factors["weak_reason"] = 1.0

        final_confidence = setup_confidence
        for factor in factors.values():
            final_confidence *= factor
        final_confidence = max(0.0, min(0.95, final_confidence))

        hard_gate_terms = (
            "micro volume too low",
            "long blocked below VWAP",
            "long blocked at overbought RSI",
            "ATR too compressed",
            "ATR too elevated",
            "higher timeframe not aligned",
            "decision reason contains weak-edge language",
            "weak-edge override blocked",
            "learned confidence bucket is unreliable",
            "improvement needs stronger volume",
            "strategy setup quality too low",
            "Kronos forecast opposes",
        )
        has_hard_gate = any(
            any(term in gate for term in hard_gate_terms)
            for gate in gates
        )
        class_a_entry = bool(
            settings.paper_trading
            and strategy_candidate
            and strategy_confidence >= 75
            and confidence_bucket in ("65-75", "75-85")
            and confidence_bucket_win_rate >= 0.18
            and local_vwap_aligned
            and (not kronos_available or kronos_aligned or kronos_direction == "neutral")
            and htf_aligned
            and f.volume_ratio >= 0.20
            and strategy_volume_surge >= 1.25
            and strategy_setup_quality >= 0.70
            and atr_available
            and settings.min_quality_atr_pct <= f.atr_pct <= settings.max_quality_atr_pct
            and symbol not in improve_symbols
            and not has_hard_gate
        )
        funding_carry_entry = bool(
            settings.paper_trading
            and funding_high_conviction
            and f.volume_ratio >= settings.min_volume_ratio
            and (local_vwap_aligned or htf_aligned)
            and (not kronos_available or kronos_aligned or kronos_direction == "neutral")
            and signal.expected_value >= settings.ev_trade_threshold
            and atr_available
            and f.atr_pct <= settings.max_atr_pct
            and not has_hard_gate
        )
        if class_a_entry and final_confidence < settings.min_confidence:
            final_confidence = max(
                settings.min_confidence,
                min(0.72, setup_confidence * 0.82),
            )
        elif funding_carry_entry and final_confidence < settings.min_confidence:
            final_confidence = max(
                settings.min_confidence,
                min(0.68, setup_confidence * 0.72),
            )

        decision.calibration = {
            "setup_confidence": round(setup_confidence, 3),
            "final_confidence": round(final_confidence, 3),
            "ml_win_probability": round(ml_prob, 3),
            "historical_win_rate": round(win_rate, 3),
            "trade_count": trade_count,
            "symbol_trade_count": symbol_trade_count,
            "global_trade_count": global_trade_count,
            "volume_ratio": round(f.volume_ratio, 3),
            "quality_volume_floor": round(quality_volume_floor, 3),
            "strategy_volume_surge": round(strategy_volume_surge, 3),
            "strategy_setup_quality": round(strategy_setup_quality, 3),
            "strategy_setup_notes": strategy_params.get("setup_notes", []),
            "strategy_name": strategy_name,
            "strategy_confidence": strategy_confidence,
            "high_conviction_strategy": high_conviction_strategy,
            "funding_high_conviction": funding_high_conviction,
            "strategy_candidate": strategy_candidate,
            "objective_override": objective_override,
            "strategy_override": strategy_override,
            "kronos_forecast": kronos_forecast,
            "kronos_aligned": kronos_aligned,
            "quality_setup_with_min_volume": quality_setup_with_min_volume,
            "class_a_entry": class_a_entry,
            "funding_carry_entry": funding_carry_entry,
            "symbol_quality": symbol_quality.get(symbol),
            "action_quality": action_quality.get(decision.action),
            "improve_actions": sorted(improve_actions),
            "improve_symbols": sorted(improve_symbols),
            "confidence_bucket": confidence_bucket,
            "confidence_quality": confidence_stat,
            "atr_pct": round(f.atr_pct, 5),
            "atr_available": atr_available,
            "higher_timeframe_filter_mode": htf_mode,
            "factors": {k: round(v, 3) for k, v in factors.items()},
            "gates": gates,
        }

        blocking_gates = [] if (class_a_entry or funding_carry_entry) else gates
        if blocking_gates or final_confidence < settings.min_confidence:
            decision.action = "hold"
            decision.confidence = final_confidence
            decision.reason = (
                f"Final confidence recalibrated from {setup_confidence:.1%} to {final_confidence:.1%}; "
                f"trade blocked: {', '.join(blocking_gates) if blocking_gates else 'below minimum confidence'}."
            )
            return decision

        decision.confidence = final_confidence
        if class_a_entry:
            decision.reason = (
                f"{decision.reason} | Class A entry lane accepted: aligned regime, "
                f"HTF/local VWAP confirmation, volume floor met, no hard veto."
            )
            return decision
        if funding_carry_entry:
            decision.reason = (
                f"{decision.reason} | Funding carry lane accepted: extreme funding edge, "
                f"minimum volume met, no hard veto."
            )
            return decision
        if final_confidence < setup_confidence - 0.05:
            decision.reason = (
                f"{decision.reason} | Final confidence recalibrated from "
                f"{setup_confidence:.1%} to {final_confidence:.1%} after ML/history/market-quality penalties."
            )
        return decision

    def _try_reversal_candidate(
        self,
        decision: Decision,
        original_decision: Decision,
        signal: SignalOutput,
        market_state: Dict[str, Any],
        performance: Dict[str, Any],
    ) -> Decision:
        if not settings.reversal_check_enabled:
            return decision
        if decision.action != "hold" or signal.signal not in ("long", "short"):
            return decision
        if original_decision.action not in ("long", "short", "hold"):
            return decision

        primary = signal.signal
        opposite = "short" if primary == "long" else "long"
        primary_score = signal.bullish_score if primary == "long" else signal.bearish_score
        opposite_score = signal.bearish_score if opposite == "short" else signal.bullish_score
        score_edge = opposite_score - primary_score

        htf = market_state.get("higher_timeframe") or {}
        htf_above_vwap = bool(htf.get("price_above_vwap", False))
        htf_macd_hist = float(htf.get("macd_hist", 0.0) or 0.0)
        primary_htf_aligned = (
            htf_above_vwap and htf_macd_hist >= 0
            if primary == "long"
            else (not htf_above_vwap) and htf_macd_hist <= 0
        )
        opposite_htf_aligned = (
            htf_above_vwap and htf_macd_hist >= 0
            if opposite == "long"
            else (not htf_above_vwap) and htf_macd_hist <= 0
        )

        f = signal.features
        gates = []
        if opposite_score < settings.reversal_min_opposite_score:
            gates.append(
                f"opposite score too low ({opposite_score:.2f} < {settings.reversal_min_opposite_score:.2f})"
            )
        if score_edge < settings.reversal_min_score_edge and not (
            opposite_htf_aligned and not primary_htf_aligned
        ):
            gates.append(
                f"opposite edge too small ({score_edge:.2f} < {settings.reversal_min_score_edge:.2f})"
            )
        if signal.expected_value < settings.ev_trade_threshold:
            gates.append(f"EV too low ({signal.expected_value:.4f})")
        if f.volume_ratio < settings.min_quality_volume_ratio:
            gates.append(f"volume quality too low ({f.volume_ratio:.2f}x)")
        if f.atr_pct < settings.min_quality_atr_pct:
            gates.append(f"ATR too compressed ({f.atr_pct:.4f})")
        if f.atr_pct > settings.max_quality_atr_pct:
            gates.append(f"ATR too elevated ({f.atr_pct:.4f})")
        if not opposite_htf_aligned:
            gates.append("opposite direction not aligned with higher timeframe")

        base_confidence = max(
            opposite_score,
            float(original_decision.openai_confidence or 0.0) * 0.70,
        )
        if opposite_htf_aligned and not primary_htf_aligned:
            base_confidence += 0.06
        if score_edge > 0:
            base_confidence += min(0.08, score_edge * 0.5)
        base_confidence = max(0.0, min(0.90, base_confidence))

        candidate = Decision(
            action=opposite,
            confidence=base_confidence,
            reason=(
                f"Reversal candidate: original {primary} was blocked, "
                f"evaluated {opposite} separately with score={opposite_score:.2f}, "
                f"edge={score_edge:.2f}, HTF aligned={opposite_htf_aligned}."
            ),
            raw_response=original_decision.raw_response,
            setup_confidence=base_confidence,
            openai_confidence=original_decision.openai_confidence,
            calibration={
                "reversal_candidate": True,
                "primary_signal": primary,
                "opposite_action": opposite,
                "primary_score": round(primary_score, 3),
                "opposite_score": round(opposite_score, 3),
                "score_edge": round(score_edge, 3),
                "primary_htf_aligned": primary_htf_aligned,
                "opposite_htf_aligned": opposite_htf_aligned,
                "precheck_gates": gates,
            },
        )

        if gates:
            decision.calibration = {
                **(decision.calibration or {}),
                "reversal_checked": True,
                "reversal_action": opposite,
                "reversal_rejected": gates,
                "opposite_score": round(opposite_score, 3),
                "score_edge": round(score_edge, 3),
            }
            decision.reason = f"{decision.reason} Reversal not taken: {', '.join(gates)}."
            return decision

        candidate = self._calibrate_decision(candidate, signal, market_state, performance)
        candidate.calibration = {
            **(candidate.calibration or {}),
            "reversal_candidate": True,
            "primary_signal": primary,
            "opposite_action": opposite,
            "primary_score": round(primary_score, 3),
            "opposite_score": round(opposite_score, 3),
            "score_edge": round(score_edge, 3),
            "primary_htf_aligned": primary_htf_aligned,
            "opposite_htf_aligned": opposite_htf_aligned,
        }

        if candidate.action == opposite and candidate.confidence >= settings.reversal_min_confidence:
            candidate.reason = (
                f"{candidate.reason} Reversal accepted because opposite side passed "
                f"independent gates after original {primary} was blocked."
            )
            return candidate

        decision.calibration = {
            **(decision.calibration or {}),
            "reversal_checked": True,
            "reversal_action": opposite,
            "reversal_rejected": [
                f"final reversal confidence/action failed ({candidate.action}, {candidate.confidence:.2f})"
            ],
            "opposite_score": round(opposite_score, 3),
            "score_edge": round(score_edge, 3),
        }
        decision.reason = (
            f"{decision.reason} Reversal not taken: final reversal confidence/action failed "
            f"({candidate.action}, {candidate.confidence:.1%})."
        )
        return decision

    def _confidence_bucket(self, confidence: float) -> str:
        if confidence < 0.65:
            return "<65"
        if confidence < 0.75:
            return "65-75"
        if confidence < 0.85:
            return "75-85"
        return "85+"

    def _has_openai_key(self) -> bool:
        key = (settings.openai_api_key or "").strip()
        return bool(key) and key not in OPENAI_KEY_PLACEHOLDERS

    def _should_cooldown_openai(self, message: str) -> bool:
        lowered = message.lower()
        return (
            "insufficient_quota" in lowered
            or "too many requests" in lowered
            or "rate limit" in lowered
            or "429" in lowered
        )

    def get_status(self) -> Dict[str, Any]:
        provider = llm_provider()
        return {
            "name": "DecisionAgent",
            "status": self.status,
            "provider": provider,
            "model": "deterministic+kronos" if provider == "disabled" else effective_llm_model(),
            "local_base_url": settings.local_openai_base_url if provider == "local" else None,
            "last_action": self.last_decision.action if self.last_decision else None,
            "last_confidence": self.last_decision.confidence if self.last_decision else None,
            "openai_disabled_for_seconds": max(0, int(self.openai_disabled_until - time.time())),
            "last_openai_error": self.last_openai_error,
        }
