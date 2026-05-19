"""
Execution Agent — Places, tracks, and closes positions on MEXC Futures.
"""

import asyncio
import logging
import math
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
    exchange_order_id: Optional[str] = None
    depth_source: Optional[str] = None
    fill_quality: Optional[str] = None
    expected_entry_price: Optional[float] = None
    slippage_bps: Optional[float] = None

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
            "exchange_order_id": self.exchange_order_id,
            "depth_source": self.depth_source,
            "fill_quality": self.fill_quality,
            "expected_entry_price": self.expected_entry_price,
            "slippage_bps": self.slippage_bps,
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

    @staticmethod
    def _round_down_to_unit(value: float, unit: float) -> float:
        if value <= 0:
            return 0.0
        safe_unit = unit if unit > 0 else 1.0
        return math.floor((value / safe_unit) + 1e-9) * safe_unit

    async def _normalize_entry_order_vol(
        self,
        *,
        symbol: str,
        requested_vol: float,
        reference_price: float,
    ) -> tuple[float, Optional[str]]:
        # Hard-stop execution from silently increasing size above the approved risk.
        spec = await self.client.get_contract_spec(symbol)
        unit = spec.vol_unit if spec.vol_unit > 0 else 1.0
        min_vol = spec.min_vol if spec.min_vol > 0 else unit
        normalized_down = self._round_down_to_unit(float(requested_vol or 0.0), unit)
        if normalized_down < min_vol:
            return 0.0, (
                f"Position too small after exchange min volume "
                f"(approved={requested_vol:.4f}, min_vol={min_vol:g}, unit={unit:g})"
            )

        max_notional_usdt = float(getattr(settings, "max_trade_notional_usdt", 0.0) or 0.0)
        contract_size = float(getattr(spec, "contract_size", 1.0) or 1.0)
        if max_notional_usdt > 0 and reference_price > 0 and contract_size > 0:
            max_cap_vol = self._round_down_to_unit(
                max_notional_usdt / (reference_price * contract_size),
                unit,
            )
            if max_cap_vol < min_vol:
                return 0.0, (
                    f"Exchange min volume breaches hard USDT cap "
                    f"(min_vol={min_vol:g}, cap={max_notional_usdt:.2f}, "
                    f"one_contract={reference_price * contract_size:.4f})"
                )
            normalized_down = min(normalized_down, max_cap_vol)

        return normalized_down, None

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
                exchange_order_id=None,
            )

    async def _execute(self, decision: Decision, risk: RiskParameters) -> ExecutionResult:
        action = decision.action
        order_vol = risk.position_size
        spec = None
        try:
            spec = await self.client.get_contract_spec(self.symbol)
            order_vol, volume_error = await self._normalize_entry_order_vol(
                symbol=self.symbol,
                requested_vol=order_vol,
                reference_price=float(risk.entry_price or 0.0),
            )
            if volume_error:
                return ExecutionResult(
                    success=False,
                    order_id=None,
                    action=decision.action,
                    symbol=self.symbol,
                    side=None,
                    size=0.0,
                    price=risk.entry_price,
                    tp_price=risk.tp_price,
                    sl_price=risk.sl_price,
                    leverage=risk.leverage,
                    timestamp=time.time(),
                    error=volume_error,
                    exchange_order_id=None,
                )
        except Exception as exc:
            logger.warning(f"contract spec lookup failed (continuing): {exc}")

        # ── Set leverage first ─────────────────────────────────────────────
        try:
            await self.client.set_leverage(self.symbol, risk.leverage)
        except Exception as exc:
            logger.warning(f"set_leverage failed (continuing): {exc}")

        # ── Determine order side ───────────────────────────────────────────
        if action == "long":
            side = OrderSide.OPEN_LONG
            side_str = "long"
        elif action == "short":
            side = OrderSide.OPEN_SHORT
            side_str = "short"
        elif action == "close":
            return await self._close_all_positions()
        else:
            raise ValueError(f"Unexpected action: {action}")

        # ── Place order (passive entry first, fallback to market on timeout) ─
        use_limit = bool(getattr(settings, "use_limit_orders", False))
        limit_price = None

        if use_limit:
            try:
                ticker = await self.client.get_ticker(self.symbol)
                price_scale = int(getattr(spec, "price_scale", 4) or 4)
                tick_size = 10 ** (-price_scale)
                passive_ticks = max(1, int(getattr(settings, "limit_order_passive_ticks", 2) or 2))
                if side == OrderSide.OPEN_LONG:
                    reference_price = ticker.bid if ticker.bid > 0 else ticker.last_price
                    limit_price = max(tick_size, reference_price - passive_ticks * tick_size)
                elif side == OrderSide.OPEN_SHORT:
                    reference_price = ticker.ask if ticker.ask > 0 else ticker.last_price
                    limit_price = reference_price + passive_ticks * tick_size
                if limit_price is not None:
                    limit_price = round(limit_price, price_scale)
            except Exception:
                use_limit = False

        limit_order_type = OrderType.LIMIT if settings.paper_trading else OrderType.POST_ONLY_MAKER
        req = PlaceOrderRequest(
            symbol=self.symbol,
            side=side,
            open_type=OpenType.ISOLATED,
            order_type=limit_order_type if (use_limit and limit_price) else OrderType.MARKET,
            vol=order_vol,
            leverage=risk.leverage,
            price=limit_price,
            take_profit_price=risk.tp_price,
            stop_loss_price=risk.sl_price,
        )
        market_req = PlaceOrderRequest(
            symbol=self.symbol,
            side=side,
            open_type=OpenType.ISOLATED,
            order_type=OrderType.MARKET,
            vol=order_vol,
            leverage=risk.leverage,
            take_profit_price=risk.tp_price,
            stop_loss_price=risk.sl_price,
        )
        order: OrderResponse = await self._place_entry_order(req, market_req)

        if order.order_id:
            self._active_order_ids.append(order.order_id)
        fill_price = float(order.raw.get("fillPrice") or risk.entry_price)
        tp_price, sl_price = self._reanchor_exit_prices(
            action=action,
            planned_entry_price=float(risk.entry_price or 0.0),
            actual_entry_price=fill_price,
            planned_tp_price=float(risk.tp_price or 0.0),
            planned_sl_price=float(risk.sl_price or 0.0),
        )

        return ExecutionResult(
            success=order.success,
            order_id=order.order_id,
            action=action,
            symbol=self.symbol,
            side=side_str,
            size=order_vol,
            price=fill_price,
            tp_price=tp_price,
            sl_price=sl_price,
            leverage=risk.leverage,
            timestamp=time.time(),
            exchange_order_id=order.order_id,
            depth_source=order.raw.get("depth_source"),
            fill_quality=order.raw.get("fill_quality"),
            expected_entry_price=order.raw.get("expectedEntryPrice"),
            slippage_bps=order.raw.get("slippage_bps"),
        )

    def _reanchor_exit_prices(
        self,
        *,
        action: str,
        planned_entry_price: float,
        actual_entry_price: float,
        planned_tp_price: float,
        planned_sl_price: float,
    ) -> tuple[float, float]:
        if planned_entry_price <= 0 or actual_entry_price <= 0:
            return planned_tp_price, planned_sl_price

        tp_distance_pct = (
            abs(planned_tp_price - planned_entry_price) / planned_entry_price
            if planned_tp_price > 0
            else 0.0
        )
        sl_distance_pct = (
            abs(planned_sl_price - planned_entry_price) / planned_entry_price
            if planned_sl_price > 0
            else 0.0
        )

        if action == "long":
            tp_price = actual_entry_price * (1 + tp_distance_pct) if tp_distance_pct > 0 else planned_tp_price
            sl_price = actual_entry_price * (1 - sl_distance_pct) if sl_distance_pct > 0 else planned_sl_price
        elif action == "short":
            tp_price = actual_entry_price * (1 - tp_distance_pct) if tp_distance_pct > 0 else planned_tp_price
            sl_price = actual_entry_price * (1 + sl_distance_pct) if sl_distance_pct > 0 else planned_sl_price
        else:
            tp_price = planned_tp_price
            sl_price = planned_sl_price

        return tp_price, sl_price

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

    async def _place_entry_order(
        self,
        preferred_req: PlaceOrderRequest,
        fallback_market_req: PlaceOrderRequest,
    ) -> OrderResponse:
        order = await self._place_with_retry(preferred_req)
        if not order.order_id:
            return order

        if preferred_req.order_type == OrderType.MARKET:
            initial_state = int(order.raw.get("state", 0) or 0)
            if initial_state != 2:
                return order
            deadline = time.time() + 5.0
            while time.time() < deadline:
                await asyncio.sleep(0.5)
                try:
                    order_state = await self.client.get_order(order.order_id)
                except Exception as exc:
                    logger.warning("Market order status poll failed for %s: %s", order.order_id, exc)
                    continue
                state = int(order_state.get("state", 0) or 0)
                if state == 3:
                    order.raw.update(order_state)
                    fill_price = float(order_state.get("dealAvgPrice") or order_state.get("fillPrice") or 0.0)
                    if fill_price > 0:
                        order.raw["fillPrice"] = fill_price
                    return order
                if state in (4, 5):
                    order.raw.update(order_state)
                    return order
            return order

        timeout_seconds = max(1, int(getattr(settings, "limit_order_timeout_seconds", 30) or 30))
        deadline = time.time() + timeout_seconds

        while time.time() < deadline:
            await asyncio.sleep(1.0)
            try:
                order_state = await self.client.get_order(order.order_id)
            except Exception as exc:
                logger.warning("Order status poll failed for %s: %s", order.order_id, exc)
                continue

            state = int(order_state.get("state", 0) or 0)
            fill_price = float(order_state.get("dealAvgPrice") or order_state.get("price") or 0.0)
            if state == 2:
                order.raw.update(order_state)
                if fill_price > 0:
                    order.raw["fillPrice"] = fill_price
                continue
            if state == 3:
                order.raw.update(order_state)
                if fill_price > 0:
                    order.raw["fillPrice"] = fill_price
                return order
            if state in (4, 5):
                logger.info("Passive entry %s ended with state=%s; falling back to market", order.order_id, state)
                break

        try:
            await self.client.cancel_order(order.order_id)
        except Exception as exc:
            logger.warning("Cancel limit order failed for %s: %s", order.order_id, exc)

        market_order = await self._place_with_retry(fallback_market_req)
        if market_order.raw.get("fallbackFromOrderId") is None:
            market_order.raw["fallbackFromOrderId"] = order.order_id
        market_order.raw["fallbackFromOrderType"] = preferred_req.order_type.value
        return market_order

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
                exchange_order_id=None,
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
            exchange_order_id="multi-close",
        )

    async def sync_positions(self) -> List[Position]:
        """Fetch and return current open positions."""
        try:
            positions = await self.client.get_positions(self.symbol)
            open_ids = [str(p.position_id) for p in positions if p.position_id]
            self._active_order_ids = open_ids
            return positions
        except Exception as exc:
            logger.error(f"sync_positions error: {exc}")
            return []

    def mark_order_closed(self, order_id: Optional[str]) -> None:
        """Remove a completed entry order from the active execution list."""
        if not order_id:
            return
        self._active_order_ids = [
            active_id for active_id in self._active_order_ids
            if str(active_id) != str(order_id)
        ]

    def get_status(self) -> Dict[str, Any]:
        return {
            "name": "ExecutionAgent",
            "status": self.status,
            "last_action": self.last_result.action if self.last_result else None,
            "last_success": self.last_result.success if self.last_result else None,
            "active_orders": len(self._active_order_ids),
        }
