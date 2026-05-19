"""
AI Trade Manager — manages open positions with full market and portfolio context.
"""

import json
import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from config import settings
from data.feature_engineering import SignalFeatures
from exchange.mexc_futures_client import Position
from agents.decision_agent import build_llm_client
from agents.decision_agent import completion_token_param
from agents.decision_agent import effective_llm_model
from agents.decision_agent import llm_provider
from agents.decision_agent import llm_unavailable_reason
from agents.decision_agent import response_format_param
from agents.decision_agent import sampling_params

logger = logging.getLogger(__name__)


MANAGER_PROMPT = """You are the live trade manager for a MEXC USDT perpetual futures agent.
You manage already-open positions. You do not open new trades.

Return ONLY valid JSON:
{
  "action": "hold | close",
  "confidence": <float 0.0-1.0>,
  "reason": "<short precise reason>"
}

Decision policy:
- HOLD when the original thesis is still valid, price is between TP and SL, and evidence is mixed.
- CLOSE when the trade thesis is invalidated, opposite evidence is strong, current edge disappeared, or risk/reward is no longer acceptable.
- CLOSE to protect gains when most of the planned profit is already captured and momentum is fading.
- CLOSE to protect capital when unrealized loss is approaching the hard max loss or indicators strongly oppose the position.
- Never keep a losing trade open just because it might recover.
- Never close only because the position is slightly red; require evidence or risk deterioration.
- Respect that hard safety rules outside you can close positions regardless of your answer.
"""


@dataclass
class TradeManagerDecision:
    action: str
    confidence: float
    reason: str
    raw_response: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "action": self.action,
            "confidence": round(self.confidence, 3),
            "reason": self.reason,
        }


class TradeManagerAgent:
    """Uses AI plus deterministic fallbacks to manage open positions."""

    def __init__(self):
        self.client = build_llm_client()
        self.status = "idle"
        self.last_decision: Optional[TradeManagerDecision] = None

    async def manage(
        self,
        *,
        position: Position,
        trade: Dict[str, Any],
        features: SignalFeatures,
        higher_timeframe: Optional[SignalFeatures],
        performance: Dict[str, Any],
        recent_trades: List[Dict[str, Any]],
        mark_price: float,
        max_loss_amount: float,
        contract_size: float,
    ) -> TradeManagerDecision:
        self.status = "running"
        context = self._build_context(
            position=position,
            trade=trade,
            features=features,
            higher_timeframe=higher_timeframe,
            performance=performance,
            recent_trades=recent_trades,
            mark_price=mark_price,
            max_loss_amount=max_loss_amount,
            contract_size=contract_size,
        )
        try:
            decision = await self._call_openai(context)
            decision = self._apply_safety_floor(decision, context)
            self.last_decision = decision
            self.status = "ok"
            return decision
        except Exception as exc:
            self.status = "error"
            logger.warning("AI trade manager failed; using deterministic fallback: %s", exc)
            decision = self._deterministic_decision(context, f"manager fallback: {exc}")
            self.last_decision = decision
            return decision

    async def _call_openai(self, context: Dict[str, Any]) -> TradeManagerDecision:
        if self.client is None:
            return self._deterministic_decision(context, llm_unavailable_reason())

        response = await self.client.chat.completions.create(
            model=effective_llm_model(),
            **completion_token_param(700),
            **sampling_params(0.15),
            **response_format_param(),
            messages=[
                {"role": "system", "content": MANAGER_PROMPT},
                {"role": "user", "content": json.dumps(context, indent=2)},
            ],
        )
        raw = (response.choices[0].message.content or "").strip()
        if not raw:
            finish_reason = getattr(response.choices[0], "finish_reason", None)
            logger.warning("AI trade manager returned empty content; finish_reason=%s", finish_reason)
            return self._deterministic_decision(context, f"empty OpenAI response, finish_reason={finish_reason}")
        if raw.startswith("```"):
            raw = raw.split("```")[1]
            if raw.startswith("json"):
                raw = raw[4:]
            raw = raw.strip()
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            logger.warning("AI trade manager returned invalid JSON; using deterministic fallback: %s raw=%r", exc, raw[:300])
            return self._deterministic_decision(context, f"invalid OpenAI JSON: {exc}")
        action = str(parsed.get("action", "hold")).lower()
        if action not in {"hold", "close"}:
            action = "hold"
        confidence = max(0.0, min(1.0, float(parsed.get("confidence", 0.0))))
        reason = str(parsed.get("reason", "")).strip()[:240]
        return TradeManagerDecision(action=action, confidence=confidence, reason=reason, raw_response=raw)

    def _deterministic_decision(self, context: Dict[str, Any], reason: str) -> TradeManagerDecision:
        progress_to_tp = float(context.get("progress_to_tp", 0.0) or 0.0)
        loss_used = float(context.get("loss_used_pct", 0.0) or 0.0)
        side = context.get("side")
        f = context.get("features", {})
        htf = context.get("higher_timeframe", {})
        momentum = float(f.get("momentum", 0.0) or 0.0)
        macd_hist = float(f.get("macd_hist", 0.0) or 0.0)
        price_above_vwap = bool(f.get("price_above_vwap", False))
        htf_price_above_vwap = bool(htf.get("price_above_vwap", price_above_vwap))

        opposite = False
        if side == "long":
            opposite = momentum < 0 and macd_hist < 0 and not price_above_vwap and not htf_price_above_vwap
        elif side == "short":
            opposite = momentum > 0 and macd_hist > 0 and price_above_vwap and htf_price_above_vwap

        if loss_used >= 0.75:
            return TradeManagerDecision("close", 0.82, f"Loss used {loss_used:.0%}; {reason}")
        if progress_to_tp >= 0.85 and opposite:
            return TradeManagerDecision("close", 0.76, f"Profit mostly captured and momentum faded; {reason}")
        if opposite and float(context.get("unrealised_pnl", 0.0) or 0.0) <= 0:
            return TradeManagerDecision("close", 0.72, f"Opposite evidence invalidated thesis; {reason}")
        return TradeManagerDecision("hold", 0.60, f"Thesis not invalidated; {reason}")

    def _apply_safety_floor(
        self,
        decision: TradeManagerDecision,
        context: Dict[str, Any],
    ) -> TradeManagerDecision:
        fallback = self._deterministic_decision(context, "safety floor")
        if fallback.action == "close" and fallback.confidence >= 0.75:
            return fallback
        if decision.action == "close" and decision.confidence < 0.65:
            return TradeManagerDecision("hold", decision.confidence, f"Close confidence too low: {decision.reason}", decision.raw_response)
        return decision

    def _build_context(
        self,
        *,
        position: Position,
        trade: Dict[str, Any],
        features: SignalFeatures,
        higher_timeframe: Optional[SignalFeatures],
        performance: Dict[str, Any],
        recent_trades: List[Dict[str, Any]],
        mark_price: float,
        max_loss_amount: float,
        contract_size: float,
    ) -> Dict[str, Any]:
        side = "long" if position.side == 1 else "short"
        entry = float(trade.get("entry_price") or position.avg_price or 0.0)
        size = float(trade.get("size") or position.vol or 0.0)
        tp = float(trade.get("tp_price") or 0.0)
        sl = float(trade.get("sl_price") or 0.0)
        side_mult = 1 if side == "long" else -1
        unrealised = float(position.unrealised_pnl or 0.0)
        if unrealised == 0.0 and entry > 0:
            unrealised = (mark_price - entry) * size * contract_size * side_mult
        planned_profit = abs(tp - entry) * size * contract_size if tp > 0 and entry > 0 else 0.0
        planned_loss = abs(entry - sl) * size * contract_size if sl > 0 and entry > 0 else 0.0
        progress_to_tp = max(0.0, unrealised / planned_profit) if planned_profit > 0 else 0.0
        loss_used_pct = max(0.0, abs(unrealised) / max_loss_amount) if unrealised < 0 and max_loss_amount > 0 else 0.0

        recent = [
            {
                "symbol": t.get("symbol"),
                "side": t.get("side") or t.get("action"),
                "outcome": t.get("outcome"),
                "pnl": round(float(t.get("pnl") or 0.0), 4),
                "pnl_pct": round(float(t.get("pnl_pct") or 0.0), 5),
            }
            for t in recent_trades[-10:]
        ]
        return {
            "symbol": position.symbol,
            "side": side,
            "entry_price": entry,
            "mark_price": mark_price,
            "size": size,
            "leverage": position.leverage,
            "tp_price": tp,
            "sl_price": sl,
            "unrealised_pnl": round(unrealised, 4),
            "planned_profit": round(planned_profit, 4),
            "planned_loss": round(planned_loss, 4),
            "progress_to_tp": round(progress_to_tp, 4),
            "loss_used_pct": round(loss_used_pct, 4),
            "max_loss_amount": round(max_loss_amount, 4),
            "original_reason": trade.get("reason", ""),
            "confidence_at_entry": trade.get("confidence", 0.0),
            "features": features.to_dict(),
            "higher_timeframe": higher_timeframe.to_dict() if higher_timeframe else {},
            "performance": {
                "win_rate": performance.get("win_rate", 0.0),
                "total_pnl": performance.get("total_pnl", 0.0),
                "trade_count": performance.get("trade_count", 0),
                "max_drawdown": performance.get("max_drawdown", 0.0),
            },
            "recent_symbol_trades": recent,
        }

    def get_status(self) -> Dict[str, Any]:
        return {
            "name": "TradeManagerAgent",
            "status": self.status,
            "provider": llm_provider(),
            "model": effective_llm_model(),
            "local_base_url": settings.local_openai_base_url if llm_provider() == "local" else None,
            "last_action": self.last_decision.action if self.last_decision else None,
            "last_confidence": self.last_decision.confidence if self.last_decision else None,
            "last_reason": self.last_decision.reason if self.last_decision else None,
        }
