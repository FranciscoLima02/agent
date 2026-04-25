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

SYSTEM_PROMPT = """You are an expert crypto futures micro-scalping trader AI.
You receive technical signal data and market context, then decide whether to trade.

You MUST respond with ONLY valid JSON in this exact format (no markdown, no explanation):
{
  "action": "long | short | close | hold",
  "confidence": <float 0.0-1.0>,
  "reason": "<brief explanation>"
}

Rules:
- Only recommend "long" or "short" if confidence >= 0.60
- Prefer "hold" during high volatility (atr_pct > 0.008)
- Consider RSI extremes as strong reversal signals
- EMA crossovers are high-confidence directional signals
- Volume spikes confirm momentum
- MACD histogram direction adds confirmation
- Output ONLY the JSON object, nothing else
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
