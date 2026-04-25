"""
Execution Agent — Places, tracks, and closes positions on MEXC Futures.
"""

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Optional, List, Dict, Any

from exchange.mexc_futures_client import (
    MexcFuturesClient,
    PlaceOrderRequest,
    OrderResponse,
    Position,
    OrderSide,
    OrderType,
    OpenType,
)
from agents.decision_agent import Decision
from agents.risk_agent import RiskParameters
from config import settings

logger = logging.getLogger(__name__)


@dataclass
class ExecutionResult:
    success: bool
    order_id: Optional[str]
    action: str
    symbol: str
    side: Optional[str]
    size: float
    price: float
    tp_price: float
    sl_price: float
    leverage: int
    timestamp: float
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "success": self.success,
            "order_id": self.order_id,
            "action": self.action,
            "symbol": self.symbol,
            "side": self.side,
            "size": round(self.size, 4),
            "price": round(self.price, 4),
            "tp_price": round(self.tp_price, 4),
            "sl_price": round(self.sl_price, 4),
            "leverage": self.leverage,
            "timestamp": self.timestamp,
            "error": self.error,
        }


class ExecutionAgent:
    """
    Handles order placement, TP/SL setup, position sync, and retry logic.
    """

    def __init__(self, client: MexcFuturesClient, symbol: str):
        self.client = client
        self.symbol = symbol
        self.status = "idle"
        self.last_result: Optional[ExecutionResult] = None
        self._active_order_ids: List[str] = []

    async def execute(self, decision: Decision, risk: RiskParameters) -> ExecutionResult:
        self.status = "running"
        try:
            result = await self._execute(decision, risk)
            self.last_result = result
            self.status = "ok"
            return result
        except Exception as exc:
            self.status = "error"
            logger.error(f"ExecutionAgent error: {exc}", exc_info=True)
            return ExecutionResult(
                success=False,
                order_id=None,
                action=decision.action,
                symbol=self.symbol,
                side=None,
                size=0,
                price=risk.tp_price,
                tp_price=risk.tp_price,
                sl_price=risk.sl_price,
                leverage=risk.leverage,
                timestamp=time.time(),
                error=str(exc),
            )

    async def _execute(self, decision: Decision, risk: RiskParameters) -> ExecutionResult:
        action = decision.action
        order_vol = risk.position_size
        try:
            spec = await self.client.get_contract_spec(self.symbol)
            unit = spec.vol_unit if spec.vol_unit > 0 else 1.0
            order_vol = max(spec.min_vol, round(order_vol / unit) * unit)
        except Exception as exc:
            logger.warning(f"contract spec lookup failed (continuing): {exc}")

        # ── Set leverage first ─────────────────────────────────────────────
        try:
            await self.client.set_leverage(self.symbol, risk.leverage)
        except Exception as exc:
            logger.warning(f"set_leverage failed (continuing): {exc}")

        # ── Determine order side ───────────────────────────────────────────
        if action == "long":
            side = OrderSide.BUY
            side_str = "long"
        elif action == "short":
            side = OrderSide.SELL
            side_str = "short"
        elif action == "close":
            return await self._close_all_positions()
        else:
            raise ValueError(f"Unexpected action: {action}")

        # ── Place market order ─────────────────────────────────────────────
        req = PlaceOrderRequest(
            symbol=self.symbol,
            side=side,
            open_type=OpenType.ISOLATED,
            order_type=OrderType.MARKET,
            vol=order_vol,
            leverage=risk.leverage,
            take_profit_price=risk.tp_price,
            stop_loss_price=risk.sl_price,
        )

        order: OrderResponse = await self._place_with_retry(req)

        if order.order_id:
            self._active_order_ids.append(order.order_id)
        fill_price = float(order.raw.get("fillPrice") or risk.entry_price)

        return ExecutionResult(
            success=order.success,
            order_id=order.order_id,
            action=action,
            symbol=self.symbol,
            side=side_str,
            size=order_vol,
            price=fill_price,
            tp_price=risk.tp_price,
            sl_price=risk.sl_price,
            leverage=risk.leverage,
            timestamp=time.time(),
        )

    async def _place_with_retry(self, req: PlaceOrderRequest, retries: int = 3) -> OrderResponse:
        last_exc = None
        for attempt in range(retries):
            try:
                return await self.client.place_order(req)
            except Exception as exc:
                last_exc = exc
                logger.warning(f"Order attempt {attempt + 1} failed: {exc}")
                await asyncio.sleep(0.5 * (attempt + 1))
        raise RuntimeError(f"Order failed after {retries} attempts: {last_exc}")

    async def _close_all_positions(self) -> ExecutionResult:
        positions: List[Position] = await self.client.get_positions(self.symbol)
        if not positions:
            return ExecutionResult(
                success=True,
                order_id=None,
                action="close",
                symbol=self.symbol,
                side=None,
                size=0,
                price=0,
                tp_price=0,
                sl_price=0,
                leverage=1,
                timestamp=time.time(),
                error="No positions to close",
            )

        total_size = 0.0
        for pos in positions:
            try:
                resp = await self.client.close_position(pos)
                total_size += pos.vol
                logger.info(f"Closed position {pos.position_id}: {resp.order_id}")
            except Exception as exc:
                logger.error(f"Failed to close position {pos.position_id}: {exc}")

        return ExecutionResult(
            success=True,
            order_id="multi-close",
            action="close",
            symbol=self.symbol,
            side=None,
            size=total_size,
            price=0,
            tp_price=0,
            sl_price=0,
            leverage=1,
            timestamp=time.time(),
        )

    async def sync_positions(self) -> List[Position]:
        """Fetch and return current open positions."""
        try:
            return await self.client.get_positions(self.symbol)
        except Exception as exc:
            logger.error(f"sync_positions error: {exc}")
            return []

    def get_status(self) -> Dict[str, Any]:
        return {
            "name": "ExecutionAgent",
            "status": self.status,
            "last_action": self.last_result.action if self.last_result else None,
            "last_success": self.last_result.success if self.last_result else None,
            "active_orders": len(self._active_order_ids),
        }
