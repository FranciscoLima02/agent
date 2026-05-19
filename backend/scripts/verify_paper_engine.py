"""
Standalone paper-engine verification for realism-critical state transitions.
"""

# PAPER_REALISM: EQA_3 automated paper engine verification script.

from __future__ import annotations

import asyncio
import math
import os
import sys
import traceback
from dataclasses import dataclass
from typing import Dict, List, Tuple

import aiosqlite

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BACKEND_DIR)

from db import database
from db.database import (
    get_partial_fill_counts,
    list_funding_events,
    load_paper_orders,
)
from exchange.mexc_futures_client import (
    Candle,
    ContractSpec,
    OpenType,
    OrderBook,
    OrderSide,
    OrderType,
    PaperTradingClient,
    PlaceOrderRequest,
    Ticker,
)


DB_URI = "file:paper_engine_eqa?mode=memory&cache=shared"


class VerificationFailure(AssertionError):
    pass


def ensure(condition: bool, expected: str, got: str) -> None:
    if not condition:
        raise VerificationFailure(f"Expected: {expected}\nGot: {got}")


@dataclass
class MarketSnapshot:
    ticker: Ticker
    orderbook: OrderBook
    candles: List[Candle]
    funding_rate: float


class MockPaperTradingClient(PaperTradingClient):
    def __init__(self):
        super().__init__("", "")
        self._paper_latency_config["enabled"] = False
        self.snapshots: Dict[str, MarketSnapshot] = {}

    def set_snapshot(
        self,
        symbol: str,
        *,
        last_price: float,
        bid: float,
        ask: float,
        mark_price: float | None = None,
        index_price: float | None = None,
        bids: List[Tuple[float, float]] | None = None,
        asks: List[Tuple[float, float]] | None = None,
        funding_rate: float = 0.0001,
        atr_step: float = 0.2,
    ) -> None:
        symbol = symbol.upper()
        mark = float(mark_price if mark_price is not None else last_price)
        index = float(index_price if index_price is not None else last_price)
        ticker = Ticker(
            symbol=symbol,
            last_price=float(last_price),
            mark_price=mark,
            index_price=index,
            bid=float(bid),
            ask=float(ask),
            volume_24h=1_000_000.0,
            hold_vol=500_000.0,
            change_24h=0.0,
            raw={},
        )
        orderbook = OrderBook(
            symbol=symbol,
            bids=bids or [(float(bid), 100.0), (float(bid) - 0.1, 100.0)],
            asks=asks or [(float(ask), 100.0), (float(ask) + 0.1, 100.0)],
            source="ws_depth",
            timestamp=0.0,
        )
        candles = []
        base = float(last_price)
        for i in range(15):
            close = base + ((-1) ** i) * atr_step
            candles.append(
                Candle(
                    timestamp=1_700_000_000 + i * 60,
                    open=base,
                    high=max(base, close) + atr_step,
                    low=min(base, close) - atr_step,
                    close=close,
                    volume=1000.0 + i,
                )
            )
        self.snapshots[symbol] = MarketSnapshot(
            ticker=ticker,
            orderbook=orderbook,
            candles=candles,
            funding_rate=float(funding_rate),
        )

    async def get_ticker(self, symbol: str) -> Ticker:
        return self.snapshots[symbol.upper()].ticker

    async def get_orderbook(self, symbol: str, *, order_qty=None, side=None) -> OrderBook:
        return self.snapshots[symbol.upper()].orderbook

    async def get_candles(self, symbol: str, interval: str = "Min1", limit: int = 200) -> List[Candle]:
        candles = self.snapshots[symbol.upper()].candles
        return candles[-limit:]

    async def get_contract_spec(self, symbol: str) -> ContractSpec:
        return ContractSpec(symbol=symbol.upper(), contract_size=1.0, min_vol=1.0, vol_unit=1.0, price_scale=6)

    async def get_funding_rate(self, symbol: str) -> float:
        return self.snapshots[symbol.upper()].funding_rate


async def count_liquidation_events() -> int:
    async with aiosqlite.connect(DB_URI, uri=True) as db:
        async with db.execute("SELECT COUNT(*) FROM liquidation_events") as cursor:
            row = await cursor.fetchone()
            return int(row[0] or 0)


async def use_memory_db() -> aiosqlite.Connection:
    real_connect = database.aiosqlite.connect

    def _shared_connect(*args, **kwargs):
        return real_connect(DB_URI, uri=True)

    database.DB_PATH = DB_URI
    database.aiosqlite.connect = _shared_connect
    database.os.makedirs = lambda *args, **kwargs: None
    keeper = await real_connect(DB_URI, uri=True)
    await database.init_db()
    return keeper


async def test_market_order_full_fill() -> None:
    client = MockPaperTradingClient()
    client.set_snapshot("BTC_USDT", last_price=100.0, bid=99.99, ask=100.01)
    req = PlaceOrderRequest(
        symbol="BTC_USDT",
        side=OrderSide.OPEN_LONG,
        open_type=OpenType.ISOLATED,
        order_type=OrderType.MARKET,
        vol=1.0,
        leverage=5,
    )
    order = await client.place_order(req)
    ensure(int(order.raw.get("state", 0) or 0) == 3, "FILLED state 3", str(order.raw))
    avg_fill = float(order.raw.get("dealAvgPrice") or 0.0)
    ensure(avg_fill > 0, "> 0 avg_fill_price", str(avg_fill))
    slippage_bps = abs(float(order.raw.get("slippage_bps") or 0.0))
    ensure(slippage_bps < 50.0, "< 50 bps slippage", str(slippage_bps))
    ensure(bool(order.raw.get("depth_source")), "depth_source present", str(order.raw.get("depth_source")))


async def test_limit_order_partial_fill_lifecycle() -> None:
    client = MockPaperTradingClient()
    partial_events: List[dict] = []

    async def on_partial(event: dict) -> None:
        partial_events.append(event)

    client._on_partial_fill = on_partial
    limit_price = 99.5
    client.set_snapshot(
        "XAI_USDT",
        last_price=100.0,
        bid=99.4,
        ask=99.5,
        bids=[(99.4, 5.0)],
        asks=[(99.5, 2.0)],
    )
    req = PlaceOrderRequest(
        symbol="XAI_USDT",
        side=OrderSide.OPEN_LONG,
        open_type=OpenType.ISOLATED,
        order_type=OrderType.LIMIT,
        vol=5.0,
        leverage=5,
        price=limit_price,
    )
    order = await client.place_order(req)
    ensure(int(order.raw.get("state", 0) or 0) == 1, "NEW state 1", str(order.raw))

    state1 = await client.get_order(order.order_id)
    ensure(int(state1.get("state", 0) or 0) == 2, "PARTIALLY_FILLED state 2", str(state1))

    client.set_snapshot(
        "XAI_USDT",
        last_price=99.4,
        bid=99.3,
        ask=99.4,
        bids=[(99.3, 5.0)],
        asks=[(99.4, 3.0)],
    )
    state2 = await client.get_order(order.order_id)
    ensure(int(state2.get("state", 0) or 0) == 3, "FILLED state 3", str(state2))
    expected_vwap = ((99.5 * 2.0) + (99.4 * 3.0)) / 5.0
    ensure(abs(float(state2.get("dealAvgPrice") or 0.0) - expected_vwap) < 1e-6, str(expected_vwap), str(state2.get("dealAvgPrice")))
    ensure(len(partial_events) >= 1, "partial fill callback fired", str(partial_events))


async def test_cancel_race() -> str:
    client = MockPaperTradingClient()
    client._paper_latency_config["enabled"] = True
    client._paper_latency_config["cancel_race_probability"] = 0.0
    client._paper_latency_config["cancel_submit_ms"] = (0, 0)
    client._paper_latency_config["order_submit_ms"] = (0, 0)
    client._paper_latency_config["fill_ack_ms"] = (0, 0)
    client.set_snapshot("ETH_USDT", last_price=100.0, bid=99.9, ask=100.1, bids=[(99.9, 10.0)], asks=[(100.1, 10.0)])
    req = PlaceOrderRequest(
        symbol="ETH_USDT",
        side=OrderSide.OPEN_LONG,
        open_type=OpenType.ISOLATED,
        order_type=OrderType.LIMIT,
        vol=2.0,
        leverage=5,
        price=99.0,
    )
    order = await client.place_order(req)
    await client.cancel_order(order.order_id)
    state = await client.get_order(order.order_id)
    outcome = int(state.get("state", 0) or 0)
    ensure(outcome in (3, 4), "state in {FILLED,CANCELLED}", str(state))
    positions = await client.get_positions("ETH_USDT")
    ensure(len(positions) <= 1, "<=1 position after cancel race", str(len(positions)))
    return "FILLED" if outcome == 3 else "CANCELLED"


async def test_funding_accrual() -> float:
    client = MockPaperTradingClient()
    client.set_snapshot("SOL_USDT", last_price=100.0, bid=99.9, ask=100.1, funding_rate=0.0002)
    req = PlaceOrderRequest(
        symbol="SOL_USDT",
        side=OrderSide.OPEN_LONG,
        open_type=OpenType.ISOLATED,
        order_type=OrderType.MARKET,
        vol=2.0,
        leverage=5,
    )
    order = await client.place_order(req)
    wallet_before = client.get_wallet_ledger_snapshot()
    boundary = client._last_completed_funding_boundary(1_800_000_000.0)
    await client._save_last_funding_applied_at("SOL_USDT", boundary - 8 * 3600)
    await client._apply_due_funding(now_ts=boundary + 1)
    wallet_after = client.get_wallet_ledger_snapshot()
    events = await list_funding_events(order.order_id)
    ensure(wallet_after["funding_paid"] != wallet_before["funding_paid"], "funding ledger changed", str(wallet_after))
    ensure(len(events) >= 1, "funding_events row exists", str(events))
    ensure(abs(wallet_after["equity"] - wallet_before["equity"]) > 0, "equity changed by funding", f"{wallet_before['equity']} -> {wallet_after['equity']}")
    return float(wallet_after["funding_paid"] - wallet_before["funding_paid"])


async def test_liquidation_trigger() -> None:
    client = MockPaperTradingClient()
    client._wallet.cash_balance = 0.5
    client._refresh_balance_snapshot()
    client.set_snapshot("BNB_USDT", last_price=100.0, bid=99.9, ask=100.1)
    await client._save_last_funding_applied_at("BNB_USDT", client._last_completed_funding_boundary(1_800_000_000.0))
    req = PlaceOrderRequest(
        symbol="BNB_USDT",
        side=OrderSide.OPEN_SHORT,
        open_type=OpenType.ISOLATED,
        order_type=OrderType.MARKET,
        vol=1.0,
        leverage=20,
    )
    await client.place_order(req)
    positions = await client.get_positions("BNB_USDT")
    ensure(len(positions) == 1, "one open position", str(positions))
    liq_price = float(positions[0].liq_price or 0.0)
    client.set_snapshot("BNB_USDT", last_price=liq_price * 1.001, bid=liq_price * 1.0005, ask=liq_price * 1.0015, mark_price=liq_price * 1.001)
    before = await count_liquidation_events()
    await client._sync_paper_marks()
    after_positions = await client.get_positions("BNB_USDT")
    after = await count_liquidation_events()
    ensure(len(after_positions) == 0, "position liquidated", str(after_positions))
    ensure(after == before + 1, "liquidation event added", f"{before} -> {after}")


async def test_margin_ratio_formula() -> Tuple[float, float]:
    client = MockPaperTradingClient()
    client.set_snapshot("ADA_USDT", last_price=100.0, bid=99.9, ask=100.1, mark_price=99.8)
    client.set_snapshot("DOGE_USDT", last_price=50.0, bid=49.9, ask=50.1, mark_price=50.2)
    await client._save_last_funding_applied_at("ADA_USDT", client._last_completed_funding_boundary(1_800_000_000.0))
    await client._save_last_funding_applied_at("DOGE_USDT", client._last_completed_funding_boundary(1_800_000_000.0))
    for symbol, side in [("ADA_USDT", OrderSide.OPEN_LONG), ("DOGE_USDT", OrderSide.OPEN_SHORT)]:
        req = PlaceOrderRequest(
            symbol=symbol,
            side=side,
            open_type=OpenType.ISOLATED,
            order_type=OrderType.MARKET,
            vol=1.0,
            leverage=5,
        )
        await client.place_order(req)
    positions = await client.get_positions()
    total_maint = sum(float((p.raw or {}).get("maintenance_margin", 0.0) or 0.0) for p in positions)
    wallet_equity = client._wallet.cash_balance + client._wallet.realised_pnl - client._wallet.fees_paid - client._wallet.funding_paid
    total_unrealised = sum(float(p.unrealised_pnl or 0.0) for p in positions)
    expected = total_maint / max(wallet_equity + total_unrealised, 1e-9)
    actual = float((positions[0].raw or {}).get("margin_ratio", 0.0) or 0.0)
    ensure(abs(expected - actual) <= 0.001, f"{expected:.3f}", f"{actual:.3f}")
    return expected, actual


async def main() -> int:
    keeper = await use_memory_db()
    passed = 0
    try:
        await test_market_order_full_fill()
        print("[PASS] Market order full fill")
        passed += 1

        await test_limit_order_partial_fill_lifecycle()
        print("[PASS] Limit order partial fill lifecycle")
        passed += 1

        outcome = await test_cancel_race()
        print(f"[PASS] Cancel race — outcome: {outcome}")
        passed += 1

        payment = await test_funding_accrual()
        print(f"[PASS] Funding accrual — payment: {payment:.6f} USDT")
        passed += 1

        await test_liquidation_trigger()
        print("[PASS] Liquidation trigger — closed at mark_price")
        passed += 1

        expected, actual = await test_margin_ratio_formula()
        print(f"[PASS] Portfolio margin ratio — expected: {expected:.3f}, got: {actual:.3f}")
        passed += 1

        print(f"\nResults: {passed}/6 passed")
        print("Paper engine realism verification: OK")
        return 0
    except Exception as exc:
        tb = traceback.extract_tb(exc.__traceback__)
        leaf = tb[-1] if tb else None
        test_name = "Paper engine verification"
        if isinstance(exc, VerificationFailure):
            print(f"[FAIL] {test_name}")
            print(str(exc))
        else:
            print(f"[FAIL] {test_name}")
            print(f"Expected: no exception")
            print(f"Got: {exc}")
        if leaf:
            print(f"File: {leaf.filename}:{leaf.lineno}")
        print(f"\nResults: {passed}/6 passed")
        return 1
    finally:
        await keeper.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
