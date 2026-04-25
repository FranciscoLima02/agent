"""
AI Decision Agent — Uses OpenAI to evaluate signals and output trade decisions.
"""

import json
import logging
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
- If signal and higher timeframe context conflict, return "hold".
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

    def to_dict(self) -> Dict[str, Any]:
        return {
            "action": self.action,
            "confidence": round(self.confidence, 3),
            "reason": self.reason,
        }


class DecisionAgent:
    """
    Calls OpenAI GPT with signal data and performance context to decide trade actions.
    """

    def __init__(self):
        self.client = AsyncOpenAI(api_key=settings.openai_api_key) if self._has_openai_key() else None
        self.status = "idle"
        self.last_decision: Optional[Decision] = None

    async def decide(
        self,
        signal: SignalOutput,
        market_state: Dict[str, Any],
        performance: Dict[str, Any],
    ) -> Decision:
        self.status = "running"
        try:
            decision = await self._call_openai(signal, market_state, performance)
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
        if not self._has_openai_key() or self.client is None:
            return self._deterministic_decision(signal, market_state, performance, "OpenAI key not configured")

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
                model=settings.openai_model,
                max_tokens=150,
                temperature=0.3,
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": user_content},
                ],
            )
        except Exception as exc:
            logger.warning("OpenAI decision failed; using deterministic fallback: %s", exc)
            return self._deterministic_decision(signal, market_state, performance, str(exc))

        raw = response.choices[0].message.content.strip()
        logger.debug(f"OpenAI raw response: {raw}")

        # Strip markdown fences if present
        if raw.startswith("```"):
            raw = raw.split("```")[1]
            if raw.startswith("json"):
                raw = raw[4:]
            raw = raw.strip()

        parsed = json.loads(raw)

        action = parsed.get("action", "hold").lower()
        if action not in ("long", "short", "close", "hold"):
            action = "hold"

        confidence = float(parsed.get("confidence", 0.0))
        confidence = max(0.0, min(1.0, confidence))
        reason = str(parsed.get("reason", ""))

        return Decision(action=action, confidence=confidence, reason=reason, raw_response=raw)

    def _deterministic_decision(
        self,
        signal: SignalOutput,
        market_state: Dict[str, Any],
        performance: Dict[str, Any],
        fallback_reason: str,
    ) -> Decision:
        if signal.signal not in ("long", "short"):
            return Decision(action="hold", confidence=0.0, reason="No directional signal")

        directional_score = signal.bullish_score if signal.signal == "long" else signal.bearish_score
        ml_prob = float(market_state.get("ml_win_probability", 0.5) or 0.5)
        win_rate = float(performance.get("win_rate", 0.5) or 0.5)
        if performance.get("trade_count", 0) < 20:
            win_rate = 0.5

        confidence = (directional_score * 0.55) + (ml_prob * 0.30) + (win_rate * 0.15)
        confidence = max(0.0, min(1.0, confidence))

        if confidence < settings.min_confidence or signal.expected_value <= 0:
            return Decision(
                action="hold",
                confidence=confidence,
                reason=f"Fallback hold: confidence/EV gate failed ({fallback_reason})",
            )

        return Decision(
            action=signal.signal,
            confidence=confidence,
            reason=f"Deterministic strategy gate passed ({fallback_reason})",
        )

    def _has_openai_key(self) -> bool:
        key = (settings.openai_api_key or "").strip()
        return bool(key) and key not in OPENAI_KEY_PLACEHOLDERS

    def get_status(self) -> Dict[str, Any]:
        return {
            "name": "DecisionAgent",
            "status": self.status,
            "last_action": self.last_decision.action if self.last_decision else None,
            "last_confidence": self.last_decision.confidence if self.last_decision else None,
        }
