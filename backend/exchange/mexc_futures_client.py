"""
MEXC Futures Client
Inspired by py-clob-client's clean client abstraction pattern.
Provides typed request/response models and deterministic HMAC signing.
"""

import hashlib
import hmac
import json
import time
import asyncio
import logging
from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any, Tuple, Callable, Awaitable
from enum import Enum
from datetime import datetime, timezone
import random

import aiohttp

from config import (
    ACTIVE_FEE_PROFILE,
    PAPER_LATENCY_CONFIG,
    fee_profile_value,
    get_active_fee_profile,
    settings,
)
from db.database import (
    insert_funding_event,
    insert_liquidation_event,
    insert_partial_fill_event,
    load_active_paper_orders,
    load_agent_param,
    save_agent_param,
    upsert_paper_order,
)

logger = logging.getLogger(__name__)

WS_TICKER_MAX_AGE_MS = 10_000
WS_ORDERBOOK_MAX_AGE_MS = 10_000
WS_FUNDING_MAX_AGE_MS = 60_000
WS_KLINE_MAX_AGE_MS = 70_000

MEXC_FUTURES_BASE_URL = "https://contract.mexc.com"


# ─── Enums ────────────────────────────────────────────────────────────────────

class OrderSide(str, Enum):
    OPEN_LONG = "1"
    CLOSE_SHORT = "2"
    OPEN_SHORT = "3"
    CLOSE_LONG = "4"


class OrderType(str, Enum):
    LIMIT = "1"
    POST_ONLY_MAKER = "2"
    MARKET = "5"
    STOP = "3"


class PositionSide(str, Enum):
    LONG = "1"
    SHORT = "2"


class OpenType(str, Enum):
    ISOLATED = "1"
    CROSS = "2"


# ─── Request / Response Models ────────────────────────────────────────────────

@dataclass
class PlaceOrderRequest:
    symbol: str
    side: OrderSide          # 1=open long, 2=close short, 3=open short, 4=close long
    open_type: OpenType      # 1=isolated, 2=cross
    order_type: OrderType    # 5=market
    vol: float               # quantity in contracts
    leverage: int = 5
    price: Optional[float] = None
    stop_loss_price: Optional[float] = None
    take_profit_price: Optional[float] = None
    position_id: Optional[str] = None
    reduce_only: Optional[bool] = None

    def to_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {
            "symbol": self.symbol,
            "side": int(self.side.value),
            "openType": int(self.open_type.value),
            "type": int(self.order_type.value),
            "vol": str(self.vol),
            "leverage": self.leverage,
        }
        if self.price is not None:
            d["price"] = str(self.price)
        if self.stop_loss_price is not None:
            d["stopLossPrice"] = str(self.stop_loss_price)
        if self.take_profit_price is not None:
            d["takeProfitPrice"] = str(self.take_profit_price)
        if self.position_id is not None:
            d["positionId"] = self.position_id
        if self.reduce_only is not None:
            d["reduceOnly"] = self.reduce_only
        return d


@dataclass
class OrderResponse:
    order_id: str
    symbol: str
    success: bool
    raw: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "OrderResponse":
        return cls(
            order_id=str(data.get("orderId", data.get("data", ""))),
            symbol=data.get("symbol", ""),
            success=data.get("success", False),
            raw=data,
        )


@dataclass
class Position:
    position_id: str
    symbol: str
    side: int            # 1=long, 2=short
    vol: float           # size
    avg_price: float
    unrealised_pnl: float
    leverage: int
    liq_price: float
    margin: float
    raw: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Position":
        return cls(
            position_id=str(d.get("positionId", "")),
            symbol=d.get("symbol", ""),
            side=int(d.get("positionType", 1)),
            vol=float(d.get("vol", 0)),
            avg_price=float(d.get("openAvgPrice", 0)),
            unrealised_pnl=float(d.get("unrealisedPnl", 0)),
            leverage=int(d.get("leverage", 1)),
            liq_price=float(d.get("liquidatePrice", 0)),
            margin=float(d.get("im", 0)),
            raw=d,
        )


@dataclass
class Balance:
    currency: str
    equity: float
    available: float
    unrealised_pnl: float
    raw: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Balance":
        return cls(
            currency=d.get("currency", "USDT"),
            equity=float(d.get("equity", 0)),
            available=float(d.get("availableBalance", 0)),
            unrealised_pnl=float(d.get("unrealisedPnl", 0)),
            raw=d,
        )


@dataclass
class Ticker:
    symbol: str
    last_price: float
    mark_price: float
    index_price: float
    bid: float
    ask: float
    volume_24h: float
    hold_vol: float
    change_24h: float
    raw: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Ticker":
        return cls(
            symbol=d.get("symbol", ""),
            # PAPER_REALISM: PATCH_9
            # price_source: last_price (execution fill reference)
            last_price=float(d.get("lastPrice", 0)),
            # PAPER_REALISM: PATCH_9
            # price_source: mark_price (margin/liquidation/unrealised_pnl)
            mark_price=float(d.get("fairPrice", d.get("markPrice", d.get("lastPrice", 0))) or 0),
            # PAPER_REALISM: PATCH_9
            # price_source: index_price (reference/index display)
            index_price=float(d.get("indexPrice", d.get("lastPrice", 0)) or 0),
            bid=float(d.get("bid1", 0)),
            ask=float(d.get("ask1", 0)),
            volume_24h=float(d.get("volume24", 0)),
            hold_vol=float(d.get("holdVol", 0)),
            change_24h=float(d.get("riseFallRate", 0)),
            raw=d,
        )


@dataclass
class Candle:
    timestamp: int
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass
class ContractSpec:
    symbol: str
    contract_size: float = 1.0
    min_vol: float = 1.0
    vol_unit: float = 1.0
    price_scale: int = 4
    amount_scale: int = 4

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "ContractSpec":
        return cls(
            symbol=str(d.get("symbol", "")),
            contract_size=float(d.get("contractSize", 1.0) or 1.0),
            min_vol=float(d.get("minVol", 1.0) or 1.0),
            vol_unit=float(d.get("volUnit", 1.0) or 1.0),
            price_scale=int(d.get("priceScale", 4) or 4),
            amount_scale=int(d.get("amountScale", 4) or 4),
        )


@dataclass
class FillSlice:
    price: float
    qty: float


@dataclass
class WalletLedger:
    cash_balance: float
    realised_pnl: float = 0.0
    fees_paid: float = 0.0
    funding_paid: float = 0.0
    unrealised_pnl: float = 0.0
    margin_used: float = 0.0

    @property
    def equity(self) -> float:
        return self.cash_balance + self.realised_pnl - self.fees_paid - self.funding_paid + self.unrealised_pnl

    @property
    def available(self) -> float:
        return self.equity - self.margin_used


@dataclass
class OrderBook:
    symbol: str
    bids: List[Tuple[float, float]] = field(default_factory=list)
    asks: List[Tuple[float, float]] = field(default_factory=list)
    source: str = "estimated_depth"
    timestamp: float = 0.0


# PAPER_REALISM: FIX_3 maintenance/liquidation model
def calc_liq_price(
    entry: float,
    qty: float,
    side: int,
    wallet_margin: float,
    mm_rate: float,
    contract_size: float = 1.0,
    open_fee_rate: float = 0.0006,
) -> float:
    position_value = entry * qty * contract_size
    open_fee = position_value * open_fee_rate
    maint = position_value * mm_rate
    denominator = max(qty * contract_size, 1e-9)
    if side == 1:
        return entry - (wallet_margin - maint - open_fee) / denominator
    return entry + (wallet_margin - maint - open_fee) / denominator


# PAPER_REALISM: FIX_5 depth-aware fills
def simulate_market_fill(
    side: str,
    qty: float,
    book_levels: List[Tuple[float, float]],
    symbol: str = "",
) -> List[FillSlice]:
    remaining = qty
    fills: List[FillSlice] = []
    for level_price, level_qty in book_levels:
        if remaining <= 0:
            break
        take = min(remaining, level_qty)
        if take <= 0:
            continue
        fills.append(FillSlice(level_price, take))
        remaining -= take
    if remaining > 0:
        worst = book_levels[-1][0] if book_levels else 0.0
        penalty = worst * 0.0008
        beyond_price = worst + penalty if side == "buy" else worst - penalty
        fills.append(FillSlice(beyond_price, remaining))
    return fills


def vwap_from_fills(fills: List[FillSlice]) -> float:
    total_qty = sum(f.qty for f in fills)
    return sum(f.price * f.qty for f in fills) / total_qty if total_qty else 0.0


def estimate_book_depth_from_atr(
    last_price: float,
    atr_14: float,
    order_qty: float,
    side: str,
) -> List[Tuple[float, float]]:
    """
    Synthesize conservative book levels from ATR when real depth is unavailable.
    """
    # PAPER_REALISM: PATCH_5 ATR-based synthetic depth proxy.
    tick_size = last_price * 0.0001
    base_qty_per_level = max(order_qty * 0.3, 1.0)
    atr_pct = atr_14 / last_price if last_price > 0 else 0.001
    liquidity_multiplier = max(0.3, 1.0 - (atr_pct * 10.0))

    levels: List[Tuple[float, float]] = []
    for i in range(5):
        offset = tick_size * (i + 1) * (1 + atr_pct * 2.0)
        price = last_price + offset if side == "buy" else last_price - offset
        qty = base_qty_per_level * liquidity_multiplier * (0.8 ** i)
        levels.append((round(price, 6), round(qty, 4)))
    return levels


# ─── MEXC Futures Client ──────────────────────────────────────────────────────

class MexcFuturesClient:
    """
    Clean client abstraction for MEXC Futures API interaction.
    Inspired by py-clob-client architecture.
    """

    def __init__(self, api_key: str, api_secret: str, base_url: str = MEXC_FUTURES_BASE_URL):
        self.api_key = api_key
        self.api_secret = api_secret
        self.base_url = base_url
        self._session: Optional[aiohttp.ClientSession] = None
        self._max_retries = max(1, int(settings.mexc_max_retries or 1))
        self._retry_delay = max(0.0, float(settings.mexc_retry_delay_seconds or 0.0))
        self._contract_specs: Dict[str, ContractSpec] = {}
        self._ws_feed = None

    def attach_ws_feed(self, feed: Any) -> None:
        self._ws_feed = feed

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=max(1.0, float(settings.mexc_request_timeout_seconds or 5.0)))
            self._session = aiohttp.ClientSession(timeout=timeout)
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    # ── Signing ───────────────────────────────────────────────────────────────

    def sign_request(self, params: str) -> str:
        """
        HMAC-SHA256 signing.
        Deterministic signing as per py-clob-client pattern.
        """
        return hmac.new(
            self.api_secret.encode("utf-8"),
            params.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

    def _build_auth_headers(self, params: str = "") -> Dict[str, str]:
        timestamp = str(int(time.time() * 1000))
        sign_str = self.api_key + timestamp + params
        signature = self.sign_request(sign_str)
        return {
            "ApiKey": self.api_key,
            "Request-Time": timestamp,
            "Signature": signature,
            "Content-Type": "application/json",
        }

    # ── HTTP helpers ──────────────────────────────────────────────────────────

    async def _request(
        self,
        method: str,
        path: str,
        params: Optional[Dict] = None,
        json_body: Optional[Dict] = None,
        signed: bool = True,
    ) -> Dict[str, Any]:
        session = await self._get_session()
        url = f"{self.base_url}{path}"

        sign_payload = ""
        if params:
            sign_payload = "&".join(f"{k}={v}" for k, v in sorted(params.items()))
        body_payload = ""
        if json_body is not None:
            body_payload = json.dumps(json_body, separators=(",", ":"), ensure_ascii=False)
            if method == "POST":
                sign_payload = body_payload

        headers = self._build_auth_headers(sign_payload) if signed else {"Content-Type": "application/json"}

        for attempt in range(self._max_retries):
            try:
                if method == "GET":
                    async with session.get(url, params=params, headers=headers) as resp:
                        data = await resp.json()
                elif method == "POST":
                    async with session.post(url, data=body_payload, headers=headers) as resp:
                        data = await resp.json()
                elif method == "DELETE":
                    async with session.delete(url, params=params, headers=headers) as resp:
                        data = await resp.json()
                else:
                    raise ValueError(f"Unsupported HTTP method: {method}")

                if isinstance(data, dict) and data.get("code") not in (None, 0, 200):
                    raise RuntimeError(f"MEXC API error {data.get('code')}: {data.get('msg')}")
                return data

            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                if attempt < self._max_retries - 1:
                    await asyncio.sleep(self._retry_delay * (attempt + 1))
                    continue
                raise RuntimeError(f"Request failed after {self._max_retries} attempts: {exc}") from exc

        return {}

    # ── Public API ────────────────────────────────────────────────────────────

    async def get_ticker(self, symbol: str) -> Ticker:
        if self._ws_feed is not None:
            try:
                ws_ticker = self._ws_feed.get_ticker(symbol)
                if ws_ticker is not None and not self._ws_feed.is_stale(symbol, max_age_ms=WS_TICKER_MAX_AGE_MS):
                    return ws_ticker
                if self._ws_feed.is_stale(symbol, max_age_ms=WS_TICKER_MAX_AGE_MS):
                    self._warn_ws_degraded(symbol)
            except Exception:
                pass
        try:
            data = await self._request("GET", f"/api/v1/contract/ticker", params={"symbol": symbol}, signed=False)
            ticker_data = data.get("data", data)
            if isinstance(ticker_data, list):
                ticker_data = ticker_data[0] if ticker_data else {}
            return Ticker.from_dict(ticker_data)
        except Exception:
            candles = await self.get_candles(symbol, interval="Min1", limit=1)
            if not candles:
                raise
            last_close = float(candles[-1].close or 0.0)
            return Ticker(
                symbol=symbol.upper(),
                last_price=last_close,
                mark_price=last_close,
                index_price=last_close,
                bid=last_close,
                ask=last_close,
                volume_24h=0.0,
                hold_vol=0.0,
                change_24h=0.0,
                raw={"fallback": "kline_close"},
            )

    async def get_funding_rate(self, symbol: str) -> float:
        if self._ws_feed is not None:
            try:
                ws_rate = self._ws_feed.get_funding_rate(symbol)
                if ws_rate is not None and not self._ws_feed.is_stale(symbol, max_age_ms=WS_FUNDING_MAX_AGE_MS):
                    return float(ws_rate)
                if self._ws_feed.is_stale(symbol, max_age_ms=WS_FUNDING_MAX_AGE_MS):
                    self._warn_ws_degraded(symbol)
            except Exception:
                pass
        data = await self._request("GET", f"/api/v1/contract/funding_rate/{symbol}", signed=False)
        payload = data.get("data", {})
        if isinstance(payload, dict):
            value = payload.get("fundingRate") or payload.get("rate") or 0
        else:
            value = 0
        try:
            return float(value or 0)
        except Exception:
            return 0.0

    async def get_contract_symbols(self, quote_coin: str = "USDT") -> List[str]:
        specs = await self.get_contract_specs(quote_coin=quote_coin)
        return list(specs.keys())

    async def get_contract_specs(self, quote_coin: str = "USDT") -> Dict[str, ContractSpec]:
        if self._contract_specs:
            return self._contract_specs

        data = await self._request("GET", "/api/v1/contract/detail", signed=False)
        contracts = data.get("data", [])
        if not isinstance(contracts, list):
            return {}

        specs: Dict[str, ContractSpec] = {}
        for contract in contracts:
            if not contract.get("apiAllowed", True):
                continue
            if contract.get("state") != 0:
                continue
            if contract.get("quoteCoin") != quote_coin:
                continue
            if contract.get("isHidden"):
                continue
            symbol = contract.get("symbol")
            if symbol:
                spec = ContractSpec.from_dict(contract)
                specs[spec.symbol.upper()] = spec
        self._contract_specs = specs
        return specs

    async def get_contract_spec(self, symbol: str) -> ContractSpec:
        specs = await self.get_contract_specs()
        return specs.get(symbol.upper(), ContractSpec(symbol=symbol.upper()))

    async def get_candles(self, symbol: str, interval: str = "Min1", limit: int = 200) -> List[Candle]:
        if self._ws_feed is not None and limit <= 1:
            try:
                ws_candle = self._ws_feed.get_last_kline(symbol, interval)
                if ws_candle is not None and not self._ws_feed.is_stale(symbol, max_age_ms=WS_KLINE_MAX_AGE_MS):
                    return [ws_candle]
                if self._ws_feed.is_stale(symbol, max_age_ms=WS_KLINE_MAX_AGE_MS):
                    self._warn_ws_degraded(symbol)
            except Exception:
                pass
        data = await self._request(
            "GET",
            f"/api/v1/contract/kline/{symbol}",
            params={"interval": interval, "limit": limit},
            signed=False,
        )
        candles = []
        raw_list = data.get("data", {})
        if isinstance(raw_list, dict):
            times = raw_list.get("time", [])
            opens = raw_list.get("open", [])
            highs = raw_list.get("high", [])
            lows = raw_list.get("low", [])
            closes = raw_list.get("close", [])
            vols = raw_list.get("vol", [])
            for i in range(len(times)):
                candles.append(Candle(
                    timestamp=int(times[i]),
                    open=float(opens[i]),
                    high=float(highs[i]),
                    low=float(lows[i]),
                    close=float(closes[i]),
                    volume=float(vols[i]),
                ))
        return candles

    async def get_orderbook(
        self,
        symbol: str,
        *,
        order_qty: Optional[float] = None,
        side: Optional[str] = None,
    ) -> OrderBook:
        if self._ws_feed is not None:
            try:
                ws_book = self._ws_feed.get_orderbook(symbol)
                if ws_book is not None and not self._ws_feed.is_stale(symbol, max_age_ms=WS_ORDERBOOK_MAX_AGE_MS):
                    return ws_book
                if self._ws_feed.is_stale(symbol, max_age_ms=WS_ORDERBOOK_MAX_AGE_MS):
                    self._warn_ws_degraded(symbol)
            except Exception:
                pass
        # PAPER_REALISM: FIX_5 conservative estimated depth when no exchange depth feed exists.
        ticker = await self.get_ticker(symbol)
        last_price = max(float(ticker.last_price or 0.0), 1e-9)
        spread = max(float(ticker.ask or 0.0) - float(ticker.bid or 0.0), last_price * 0.0002)
        atr_14: Optional[float] = None
        try:
            candles = await self.get_candles(symbol, interval="Min1", limit=15)
            if len(candles) >= 15:
                true_ranges: List[float] = []
                prev_close = float(candles[0].close or 0.0)
                for candle in candles[1:15]:
                    high = float(candle.high or 0.0)
                    low = float(candle.low or 0.0)
                    tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
                    true_ranges.append(tr)
                    prev_close = float(candle.close or prev_close)
                if true_ranges:
                    atr_14 = sum(true_ranges) / len(true_ranges)
        except Exception:
            atr_14 = None

        requested_qty = float(order_qty or 0.0)
        if requested_qty <= 0:
            logger.warning("[PAPER_REALISM] EQA-1: order_qty unavailable at depth build, using 1.0")
            requested_qty = 1.0

        if atr_14 is not None and atr_14 > 0:
            bids = estimate_book_depth_from_atr(float(ticker.bid or last_price), atr_14, order_qty=requested_qty, side="sell")
            asks = estimate_book_depth_from_atr(float(ticker.ask or last_price), atr_14, order_qty=requested_qty, side="buy")
            return OrderBook(symbol=symbol.upper(), bids=bids, asks=asks, source="atr_synthetic_depth", timestamp=time.time())

        symbol_key = str(symbol or "").upper()
        if symbol_key not in self._atr_depth_warned_symbols:
            logger.warning(
                "[PAPER_REALISM] ATR unavailable for %s synthetic depth; using heuristic fallback.",
                symbol_key,
            )
            self._atr_depth_warned_symbols.add(symbol_key)

        bids = []
        asks = []
        base_depth = max(last_price * 250.0, 1000.0)
        for level in range(5):
            level_mult = 1 + level * 0.35
            px_bid = max(1e-9, (ticker.bid or last_price) - spread * level)
            px_ask = (ticker.ask or last_price) + spread * level
            qty = base_depth / max(last_price, 1e-9) / level_mult
            bids.append((px_bid, qty))
            asks.append((px_ask, qty))
        return OrderBook(symbol=symbol.upper(), bids=bids, asks=asks, source="heuristic_fallback", timestamp=time.time())

    # ── Private API ───────────────────────────────────────────────────────────

    async def get_balance(self, currency: str = "USDT") -> Balance:
        data = await self._request("GET", f"/api/v1/private/account/assets/{currency}")
        asset_data = data.get("data", {})
        return Balance.from_dict(asset_data)

    async def get_positions(self, symbol: Optional[str] = None) -> List[Position]:
        path = "/api/v1/private/position/open_positions"
        params = {}
        if symbol:
            params["symbol"] = symbol
        data = await self._request("GET", path, params=params if params else None)
        positions_data = data.get("data", [])
        if not isinstance(positions_data, list):
            positions_data = []
        return [Position.from_dict(p) for p in positions_data]

    async def place_order(self, request: PlaceOrderRequest) -> OrderResponse:
        body = request.to_dict()
        data = await self._request("POST", "/api/v1/private/order/submit", json_body=body)
        data["symbol"] = request.symbol
        return OrderResponse.from_dict(data)

    async def cancel_order(self, order_id: str) -> bool:
        data = await self._request(
            "DELETE",
            "/api/v1/private/order/cancel",
            params={"orderId": order_id},
        )
        return data.get("success", False)

    async def cancel_all_orders(self, symbol: str) -> bool:
        data = await self._request(
            "DELETE",
            "/api/v1/private/order/cancel_all",
            params={"symbol": symbol},
        )
        return data.get("success", False)

    async def set_leverage(self, symbol: str, leverage: int, position_type: int = 1) -> bool:
        """Set leverage. position_type: 1=isolated, 2=cross."""
        data = await self._request(
            "POST",
            "/api/v1/private/position/change_leverage",
            json_body={
                "symbol": symbol,
                "leverage": leverage,
                "openType": position_type,
                "positionType": 1,
            },
        )
        return data.get("success", False)

    async def get_position_mode(self) -> Optional[int]:
        data = await self._request("GET", "/api/v1/private/position/position_mode")
        value = data.get("data")
        try:
            return int(value)
        except Exception:
            return None

    async def close_position(self, position: Position) -> OrderResponse:
        """Close a position with MEXC close-side semantics, never an open-side order."""
        close_side = OrderSide.CLOSE_LONG if position.side == 1 else OrderSide.CLOSE_SHORT
        reduce_only = None
        try:
            reduce_only = True if await self.get_position_mode() == 2 else None
        except Exception:
            reduce_only = None
        req = PlaceOrderRequest(
            symbol=position.symbol,
            side=close_side,
            open_type=OpenType.ISOLATED,
            order_type=OrderType.MARKET,
            vol=position.vol,
            leverage=position.leverage,
            position_id=position.position_id,
            reduce_only=reduce_only,
        )
        return await self.place_order(req)

    async def get_order(self, order_id: str) -> Dict[str, Any]:
        data = await self._request("GET", f"/api/v1/private/order/get/{order_id}")
        return data.get("data", {})

    async def get_active_order_ids(self) -> List[str]:
        return []

    async def get_funding_records(
        self,
        symbol: Optional[str] = None,
        position_id: Optional[str] = None,
        page_num: int = 1,
        page_size: int = 100,
    ) -> List[Dict[str, Any]]:
        params: Dict[str, Any] = {"page_num": page_num, "page_size": page_size}
        if symbol:
            params["symbol"] = symbol
        if position_id:
            params["position_id"] = position_id
        data = await self._request("GET", "/api/v1/private/position/funding_records", params=params)
        payload = data.get("data", {})
        records = payload.get("resultList", []) if isinstance(payload, dict) else []
        return records if isinstance(records, list) else []

    async def get_history_positions(
        self,
        symbol: Optional[str] = None,
        position_id: Optional[str] = None,
        page_num: int = 1,
        page_size: int = 100,
    ) -> List[Dict[str, Any]]:
        params: Dict[str, Any] = {"page_num": page_num, "page_size": page_size}
        if symbol:
            params["symbol"] = symbol
        data = await self._request("GET", "/api/v1/private/position/list/history_positions", params=params)
        records = data.get("data", [])
        if isinstance(records, dict):
            records = records.get("resultList", [])
        if not isinstance(records, list):
            records = []
        if position_id:
            wanted = str(position_id)
            records = [record for record in records if str(record.get("positionId", "")) == wanted]
        return records


# ─── Paper Trading Client ─────────────────────────────────────────────────────

class PaperTradingClient(MexcFuturesClient):
    """
    Simulated client for paper trading.
    All order operations are simulated; market data is real.
    """

    def __init__(self, api_key: str, api_secret: str):
        super().__init__(api_key, api_secret)
        # PAPER_REALISM: FIX_10 explicit wallet ledger replaces implicit balance mutation.
        self._wallet = WalletLedger(cash_balance=float(settings.paper_initial_equity or 0.0))
        self._paper_balance = Balance(
            currency="USDT",
            equity=float(settings.paper_initial_equity or 0.0),
            available=float(settings.paper_initial_equity or 0.0),
            unrealised_pnl=0.0,
        )
        self._paper_positions: List[Position] = []
        self._paper_orders: Dict[str, Dict[str, Any]] = {}
        self._paper_closed_events: List[Dict[str, Any]] = []
        self._order_counter = int(time.time() * 1000)
        self._fee_profile_name = ACTIVE_FEE_PROFILE
        self._mm_rate = float(settings.mexc_default_maintenance_margin_rate or 0.004)
        self._liquidation_fee_rate = fee_profile_value("liquidation", float(settings.mexc_liquidation_fee_rate or 0.005))
        self._funding_interval_hours = int(get_active_fee_profile().get("funding_interval_hours", 8) or 8)
        self._last_funding_applied_at: Dict[str, float] = {}
        self._paper_latency_config = dict(PAPER_LATENCY_CONFIG)
        self._on_partial_fill: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None
        self._degraded_mode_warned_at: Dict[str, float] = {}
        self._atr_depth_warned_symbols: set[str] = set()

    def _funding_checkpoint_key(self, symbol: str) -> str:
        return f"paper_last_funding_applied_at:{str(symbol or '').upper()}"

    async def _load_last_funding_applied_at(self, symbol: str) -> float:
        symbol_key = str(symbol or "").upper()
        if symbol_key not in self._last_funding_applied_at:
            self._last_funding_applied_at[symbol_key] = float(
                await load_agent_param(self._funding_checkpoint_key(symbol_key), 0.0) or 0.0
            )
        return float(self._last_funding_applied_at.get(symbol_key, 0.0) or 0.0)

    async def _save_last_funding_applied_at(self, symbol: str, value: float) -> None:
        symbol_key = str(symbol or "").upper()
        self._last_funding_applied_at[symbol_key] = float(value or 0.0)
        await save_agent_param(self._funding_checkpoint_key(symbol_key), float(value or 0.0))

    def _refresh_balance_snapshot(self) -> None:
        self._paper_balance = Balance(
            currency="USDT",
            equity=round(self._wallet.equity, 4),
            available=round(max(0.0, self._wallet.available), 4),
            unrealised_pnl=round(self._wallet.unrealised_pnl, 4),
        )

    async def _simulate_latency(self, key: str) -> None:
        cfg = self._paper_latency_config
        if not cfg.get("enabled"):
            return
        low, high = cfg.get(key, (0, 0))
        await asyncio.sleep(random.uniform(low, high) / 1000.0)

    def _warn_ws_degraded(self, symbol: str) -> None:
        # PAPER_REALISM: PATCH_7 throttle degraded-mode warnings to avoid log spam.
        if not self._ws_feed:
            return
        now = time.time()
        symbol_key = str(symbol or "").upper()
        if now - float(self._degraded_mode_warned_at.get(symbol_key, 0.0) or 0.0) <= 30.0:
            return
        health = self._ws_feed.health_check()
        last_msg_at = (health.get("symbols") or {}).get(symbol_key, "never")
        logger.warning(
            "[PAPER_REALISM] WS feed stale for %s (last_msg: %s). Falling back to REST — fill quality degraded.",
            symbol_key,
            last_msg_at,
        )
        self._degraded_mode_warned_at[symbol_key] = now

    async def _emit_partial_fill_event(self, order: Dict[str, Any]) -> None:
        event = {
            "order_id": order.get("orderId"),
            "symbol": order.get("symbol"),
            "filled_qty": float(order.get("filledQty", 0.0) or 0.0),
            "remaining_qty": float(order.get("remainingQty", 0.0) or 0.0),
            "avg_fill_price": float(order.get("dealAvgPrice", 0.0) or 0.0),
            "timestamp": time.time(),
        }
        await insert_partial_fill_event(event)
        if self._on_partial_fill is None:
            return
        # PAPER_REALISM: PATCH_4 explicit partial-fill callback into orchestrator tracking.
        await self._on_partial_fill(event)

    def _is_major_symbol(self, symbol: str) -> bool:
        return any(symbol.upper().startswith(prefix) for prefix in ("BTC_", "ETH_"))

    def _funding_boundaries_between(self, start_ts: float, end_ts: float) -> List[float]:
        if end_ts <= 0:
            return []
        interval = max(1, self._funding_interval_hours) * 3600
        windows: List[float] = []
        start = int(start_ts // interval) * interval
        cursor = start
        while cursor <= end_ts:
            if cursor > start_ts:
                dt = datetime.fromtimestamp(cursor, tz=timezone.utc)
                if dt.hour in (0, 8, 16):
                    windows.append(float(cursor))
            cursor += interval
        return windows

    async def restore_pending_orders(self) -> int:
        # PAPER_REALISM: FIX_7 restore active paper orders after crash/restart.
        active_orders = await load_active_paper_orders()
        restored = 0
        for row in active_orders:
            order_id = str(row.get("order_id") or "")
            if not order_id:
                continue
            self._paper_orders[order_id] = {
                "orderId": order_id,
                "symbol": row.get("symbol", ""),
                "state": int(row.get("state", 1) or 1),
                "price": float(row.get("price") or 0.0),
                "fillPrice": float(row.get("avg_fill_price") or 0.0),
                "dealAvgPrice": float(row.get("avg_fill_price") or 0.0),
                "dealVol": float(row.get("filled_qty") or 0.0),
                "origQty": float(row.get("orig_qty") or 0.0),
                "filledQty": float(row.get("filled_qty") or 0.0),
                "remainingQty": max(float(row.get("orig_qty") or 0.0) - float(row.get("filled_qty") or 0.0), 0.0),
                "createdAt": float(row.get("created_at") or time.time()),
                "updatedAt": float(row.get("updated_at") or time.time()),
                "request": None,
                "raw": row.get("raw", {}),
                "order_type": str(row.get("order_type") or ""),
                "side": int(row.get("side", 0) or 0),
                "open_type": int(row.get("open_type", 1) or 1),
                "leverage": int(row.get("leverage", 1) or 1),
            }
            restored += 1
        return restored

    async def _persist_order(self, order: Dict[str, Any], request: Optional[PlaceOrderRequest] = None) -> None:
        raw = dict(order.get("raw", {}))
        if request is not None:
            raw["request"] = request.to_dict()
        await upsert_paper_order({
            "orderId": order.get("orderId"),
            "symbol": order.get("symbol"),
            "state": order.get("state"),
            "order_type": order.get("order_type") or (request.order_type.value if request else ""),
            "side": order.get("side") or (int(request.side.value) if request else 0),
            "price": order.get("price"),
            "stop_price": order.get("stop_price"),
            "orig_qty": order.get("origQty"),
            "filled_qty": order.get("filledQty", 0.0),
            "avg_fill_price": order.get("dealAvgPrice", 0.0),
            "open_type": order.get("open_type") or (int(request.open_type.value) if request else 1),
            "leverage": order.get("leverage") or (request.leverage if request else 1),
            "createdAt": order.get("createdAt"),
            "updatedAt": time.time(),
            "raw": raw,
        })

    async def _apply_due_funding(self, now_ts: Optional[float] = None) -> None:
        # PAPER_REALISM: FIX_2 scheduled funding accrual for open paper positions.
        if not self._paper_positions:
            return

        now_ts = float(now_ts or time.time())
        positions_by_symbol: Dict[str, List[Position]] = {}
        for position in list(self._paper_positions):
            positions_by_symbol.setdefault(position.symbol.upper(), []).append(position)

        for symbol, positions in positions_by_symbol.items():
            last_applied = await self._load_last_funding_applied_at(symbol)
            if last_applied <= 0:
                # PAPER_REALISM: PATCH_2 fallback backfill window when no checkpoint exists.
                fallback_start = now_ts - 24 * 3600
                opened_at = min(float((position.raw or {}).get("opened_at", now_ts) or now_ts) for position in positions)
                last_applied = max(fallback_start, opened_at)
                logger.warning("[PAPER_REALISM] No funding checkpoint for %s, backfilling from 24h ago", symbol)
                # PAPER_REALISM: NOTE_7 persist the fallback checkpoint immediately so we do not
                # spam the same warning every tick before the next real funding boundary exists.
                await self._save_last_funding_applied_at(symbol, last_applied)

            for boundary in self._funding_boundaries_between(last_applied, now_ts):
                try:
                    rate = await self.get_funding_rate(symbol)
                except Exception:
                    rate = 0.0
                for position in list(positions):
                    try:
                        spec = await self.get_contract_spec(position.symbol)
                    except Exception:
                        spec = ContractSpec(symbol=position.symbol)
                    notional = abs(position.avg_price * position.vol * spec.contract_size)
                    direction_multiplier = -1.0 if position.side == 1 else 1.0
                    payment = notional * rate * direction_multiplier
                    # PAPER_REALISM: PATCH_3 direct funding mutation at accrual time.
                    self._wallet.funding_paid += payment
                    await insert_funding_event(
                        position_id=position.position_id,
                        symbol=position.symbol,
                        funding_rate=rate,
                        notional=notional,
                        payment=payment,
                        applied_at=boundary,
                    )
                await self._save_last_funding_applied_at(symbol, boundary)

    def _last_completed_funding_boundary(self, now_ts: float) -> float:
        dt = datetime.fromtimestamp(now_ts, tz=timezone.utc)
        hour = dt.hour
        boundary_hour = 16 if hour >= 16 else 8 if hour >= 8 else 0
        boundary = dt.replace(hour=boundary_hour, minute=0, second=0, microsecond=0).timestamp()
        if boundary > now_ts:
            boundary -= self._funding_interval_hours * 3600
        return boundary

    async def _paper_notional(self, symbol: str, price: float, vol: float) -> float:
        spec = await self.get_contract_spec(symbol)
        return price * vol * spec.contract_size

    async def _normalize_order_vol(self, symbol: str, vol: float) -> float:
        spec = await self.get_contract_spec(symbol)
        unit = spec.vol_unit if spec.vol_unit > 0 else 1.0
        normalized = max(spec.min_vol, vol)
        normalized = round(normalized / unit) * unit
        return max(spec.min_vol, normalized)

    async def restore_open_positions(
        self,
        trades: List[Dict[str, Any]],
        realised_pnl: float = 0.0,
        initial_equity: float = 10000.0,
    ) -> int:
        restored: List[Position] = []
        total_margin = 0.0
        entry_fee_rate = fee_profile_value("maker", settings.maker_fee)

        self._wallet = WalletLedger(cash_balance=float(initial_equity or settings.paper_initial_equity or 0.0))
        self._wallet.realised_pnl = float(realised_pnl or 0.0)

        for trade in trades:
            action = str(trade.get("action") or "").lower()
            if action not in {"long", "short"}:
                continue

            symbol = str(trade.get("symbol") or "")
            order_id = str(trade.get("order_id") or trade.get("entry_order_id") or "")
            entry_price = float(trade.get("entry_price") or 0.0)
            vol = float(trade.get("size") or 0.0)
            leverage = max(1, int(trade.get("leverage") or 1))
            if not symbol or not order_id or entry_price <= 0 or vol <= 0:
                continue

            try:
                spec = await self.get_contract_spec(symbol)
            except Exception:
                spec = ContractSpec(symbol=symbol)

            initial_margin = (entry_price * vol * spec.contract_size) / leverage
            total_margin += initial_margin
            liq_price = calc_liq_price(
                entry=entry_price,
                qty=vol,
                side=1 if action == "long" else 2,
                wallet_margin=initial_margin,
                mm_rate=self._mm_rate,
                contract_size=spec.contract_size,
                open_fee_rate=entry_fee_rate,
            )
            restored.append(Position(
                position_id=order_id,
                symbol=symbol,
                side=1 if action == "long" else 2,
                vol=vol,
                avg_price=entry_price,
                unrealised_pnl=0.0,
                leverage=leverage,
                liq_price=liq_price,
                margin=initial_margin,
                raw={
                    "restored_from_db": True,
                    "trade_id": trade.get("id"),
                    "opened_at": float(trade.get("timestamp") or time.time()),
                    "maintenance_margin_rate": self._mm_rate,
                    "open_type": int(OpenType.ISOLATED.value),
                },
            ))

        self._paper_positions = restored
        self._wallet.margin_used = total_margin
        self._wallet.unrealised_pnl = 0.0
        await self.restore_pending_orders()
        await self._sync_paper_marks()
        return len(restored)

    async def get_balance(self, currency: str = "USDT") -> Balance:
        await self._sync_paper_marks()
        return self._paper_balance

    async def get_positions(self, symbol: Optional[str] = None) -> List[Position]:
        await self._sync_paper_marks()
        if symbol:
            return [p for p in self._paper_positions if p.symbol == symbol]
        return list(self._paper_positions)

    async def _close_existing_position(self, target_side: int, request: PlaceOrderRequest, price: float) -> Optional[OrderResponse]:
        for p in list(self._paper_positions):
            if p.symbol != request.symbol or p.side != target_side:
                continue
            if request.position_id and str(p.position_id) != str(request.position_id):
                continue
            spec = await self.get_contract_spec(request.symbol)
            side_mult = -1 if p.side == 1 else 1
            gross_pnl = (price - p.avg_price) * p.vol * spec.contract_size * side_mult
            exit_fee = abs(price * p.vol * spec.contract_size) * fee_profile_value("taker", settings.taker_fee)
            self._wallet.realised_pnl += gross_pnl
            self._wallet.fees_paid += exit_fee
            self._wallet.margin_used = max(0.0, self._wallet.margin_used - float(p.margin or 0.0))
            self._paper_positions.remove(p)
            return OrderResponse(
                order_id=str(request.position_id or p.position_id),
                symbol=request.symbol,
                success=True,
                raw={
                    "fillPrice": price,
                    "closed": True,
                    "positionId": p.position_id,
                    "closedVol": p.vol,
                    "realisedPnl": gross_pnl - exit_fee,
                    "grossPnl": gross_pnl,
                    "fee": exit_fee,
                    "state": 3,
                },
            )
        return None

    async def _open_or_expand_position(self, order_id: str, request: PlaceOrderRequest, fill_qty: float, fill_price: float) -> None:
        spec = await self.get_contract_spec(request.symbol)
        initial_margin = (fill_price * fill_qty * spec.contract_size) / max(request.leverage, 1)
        position_side = 1 if request.side == OrderSide.OPEN_LONG else 2
        existing = next((p for p in self._paper_positions if p.position_id == order_id), None)
        if existing:
            total_qty = existing.vol + fill_qty
            existing.avg_price = ((existing.avg_price * existing.vol) + (fill_price * fill_qty)) / max(total_qty, 1e-9)
            existing.vol = total_qty
            existing.margin += initial_margin
            wallet_margin = existing.margin
            existing.liq_price = calc_liq_price(
                entry=existing.avg_price,
                qty=existing.vol,
                side=existing.side,
                wallet_margin=wallet_margin,
                mm_rate=self._mm_rate,
                contract_size=spec.contract_size,
                open_fee_rate=fee_profile_value("maker", settings.maker_fee),
            )
        else:
            liq_price = calc_liq_price(
                entry=fill_price,
                qty=fill_qty,
                side=position_side,
                wallet_margin=initial_margin,
                mm_rate=self._mm_rate,
                contract_size=spec.contract_size,
                open_fee_rate=fee_profile_value("maker", settings.maker_fee),
            )
            self._paper_positions.append(Position(
                position_id=order_id,
                symbol=request.symbol,
                side=position_side,
                vol=fill_qty,
                avg_price=fill_price,
                unrealised_pnl=0.0,
                leverage=request.leverage,
                liq_price=liq_price,
                margin=initial_margin,
                raw={
                    "opened_at": time.time(),
                    "maintenance_margin_rate": self._mm_rate,
                    "open_type": int(request.open_type.value),
                },
            ))
        self._wallet.margin_used += initial_margin

    async def _apply_fill_to_book(
        self,
        order_id: str,
        request: PlaceOrderRequest,
        fills: List[FillSlice],
        *,
        depth_source: str = "unknown",
        reference_price: float = 0.0,
    ) -> OrderResponse:
        total_qty = sum(fill.qty for fill in fills)
        avg_fill = vwap_from_fills(fills)
        if total_qty <= 0 or avg_fill <= 0:
            return OrderResponse(order_id=order_id, symbol=request.symbol, success=False, raw={"state": 5, "error": "No fill quantity"})
        fill_quality = "estimated" if depth_source != "ws_depth" else "real"
        side_mult = 1.0 if request.side in (OrderSide.OPEN_LONG, OrderSide.CLOSE_SHORT) else -1.0
        slippage_bps = (
            ((avg_fill - reference_price) / max(reference_price, 1e-9)) * 10000.0 * side_mult
            if reference_price > 0
            else 0.0
        )
        logger.info(
            "[PAPER_FILL] %s",
            {
                "order_id": order_id,
                "avg_fill_price": avg_fill,
                "slippage_bps": round(slippage_bps, 4),
                # PAPER_REALISM: PATCH_6 propagate fill provenance into logs.
                "depth_source": depth_source,
                "fill_quality": fill_quality,
            },
        )

        closed = None
        if request.side == OrderSide.CLOSE_SHORT:
            closed = await self._close_existing_position(2, request, avg_fill)
        elif request.side == OrderSide.CLOSE_LONG:
            closed = await self._close_existing_position(1, request, avg_fill)
        if closed is not None:
            closed.raw["depth_source"] = depth_source
            closed.raw["fill_quality"] = fill_quality
            closed.raw["slippage_bps"] = slippage_bps
            closed.raw["expectedEntryPrice"] = reference_price
            return closed

        if request.side in (OrderSide.OPEN_LONG, OrderSide.OPEN_SHORT):
            await self._open_or_expand_position(order_id, request, total_qty, avg_fill)
            entry_fee_rate = fee_profile_value("maker", settings.maker_fee) if request.order_type in (OrderType.LIMIT, OrderType.POST_ONLY_MAKER) else fee_profile_value("taker", settings.taker_fee)
            notional = abs(avg_fill * total_qty * (await self.get_contract_spec(request.symbol)).contract_size)
            self._wallet.fees_paid += notional * entry_fee_rate
        else:
            return OrderResponse(order_id=order_id, symbol=request.symbol, success=False, raw={"state": 5, "error": f"Unsupported side {request.side}"})

        return OrderResponse(
            order_id=order_id,
            symbol=request.symbol,
            success=True,
            raw={
                "fillPrice": avg_fill,
                "dealAvgPrice": avg_fill,
                "dealVol": total_qty,
                "fills": [{"price": fill.price, "qty": fill.qty} for fill in fills],
                "depth_source": depth_source,
                "fill_quality": fill_quality,
                "slippage_bps": slippage_bps,
                "expectedEntryPrice": reference_price,
                # PAPER_REALISM: FIX_4 execution lifecycle state is finalized by the caller
                # after it updates filled/remaining quantities on the persisted paper order.
                "state": 3,
            },
        )

    async def _sync_paper_marks(self) -> None:
        await self._apply_due_funding()
        total_margin = 0.0
        total_unrealised = 0.0
        total_maintenance_margin = 0.0
        liquidations: List[Tuple[Position, float, ContractSpec, float, float]] = []
        position_snapshots: List[Tuple[Position, float, ContractSpec, float]] = []
        for position in list(self._paper_positions):
            try:
                ticker = await self.get_ticker(position.symbol)
                # PAPER_REALISM: FIX_1 / PATCH_9
                # price_source: mark_price (margin/liquidation/unrealised_pnl)
                mark_price = float(ticker.mark_price or ticker.last_price or position.avg_price)
                spec = await self.get_contract_spec(position.symbol)
            except Exception:
                mark_price = position.avg_price
                spec = ContractSpec(symbol=position.symbol)

            side_mult = 1 if position.side == 1 else -1
            pnl = (mark_price - position.avg_price) * position.vol * spec.contract_size * side_mult
            position.unrealised_pnl = pnl
            position.raw["mark_price"] = mark_price
            position.raw["index_price"] = float(getattr(ticker, "index_price", mark_price) if 'ticker' in locals() else mark_price)
            maintenance_margin = abs(mark_price * position.vol * spec.contract_size) * self._mm_rate
            position.raw["maintenance_margin"] = maintenance_margin
            position.liq_price = calc_liq_price(
                entry=position.avg_price,
                qty=position.vol,
                side=position.side,
                wallet_margin=max(position.margin, maintenance_margin),
                mm_rate=self._mm_rate,
                contract_size=spec.contract_size,
                open_fee_rate=fee_profile_value("maker", settings.maker_fee),
            )
            total_margin += position.margin
            total_unrealised += pnl
            total_maintenance_margin += maintenance_margin
            position_snapshots.append((position, mark_price, spec, maintenance_margin))

        self._wallet.margin_used = total_margin
        self._wallet.unrealised_pnl = total_unrealised
        self._refresh_balance_snapshot()

        # PAPER_REALISM: PATCH_1 portfolio-level margin ratio uses total maintenance
        # versus wallet equity plus total unrealised PnL across all open positions.
        wallet_equity = self._wallet.cash_balance + self._wallet.realised_pnl - self._wallet.fees_paid - self._wallet.funding_paid
        portfolio_margin_ratio = total_maintenance_margin / max(wallet_equity + total_unrealised, 1e-9)
        for position, mark_price, spec, maintenance_margin in position_snapshots:
            position.raw["margin_ratio"] = portfolio_margin_ratio
            if portfolio_margin_ratio >= 1.0:
                liquidations.append((position, mark_price, spec, maintenance_margin, portfolio_margin_ratio))

        for position, mark_price, spec, maintenance_margin, margin_ratio in liquidations:
            if position not in self._paper_positions:
                continue
            notional = abs(mark_price * position.vol * spec.contract_size)
            side_mult = -1 if position.side == 1 else 1
            gross_pnl = (mark_price - position.avg_price) * position.vol * spec.contract_size * side_mult
            liq_fee = notional * self._liquidation_fee_rate
            self._wallet.realised_pnl += gross_pnl
            self._wallet.fees_paid += liq_fee
            self._wallet.margin_used = max(0.0, self._wallet.margin_used - float(position.margin or 0.0))
            self._paper_positions.remove(position)
            await insert_liquidation_event({
                "position_id": position.position_id,
                "symbol": position.symbol,
                "side": position.side,
                "qty": position.vol,
                "mark_price": mark_price,
                "notional": notional,
                "maintenance_margin": maintenance_margin,
                "margin_ratio": margin_ratio,
                "liquidation_fee": liq_fee,
                "realised_pnl": gross_pnl - liq_fee,
                "applied_at": time.time(),
                "raw": {"liq_price": position.liq_price},
            })
            self._paper_closed_events.append({
                "type": "liquidation",
                "position_id": position.position_id,
                "symbol": position.symbol,
                "mark_price": mark_price,
                "gross_pnl": gross_pnl,
                "liquidation_fee": liq_fee,
                "net_pnl": gross_pnl - liq_fee,
                "applied_at": time.time(),
            })
        self._wallet.unrealised_pnl = sum(float(p.unrealised_pnl or 0.0) for p in self._paper_positions)
        self._refresh_balance_snapshot()

    def pop_closed_position_events(self) -> List[Dict[str, Any]]:
        events = list(self._paper_closed_events)
        self._paper_closed_events.clear()
        return events

    def get_wallet_ledger_snapshot(self) -> Dict[str, float]:
        # PAPER_REALISM: FIX_10 wallet ledger API surface for paper-mode observability.
        return {
            "cash_balance": float(self._wallet.cash_balance),
            "realised_pnl": float(self._wallet.realised_pnl),
            "fees_paid": float(self._wallet.fees_paid),
            "funding_paid": float(self._wallet.funding_paid),
            "unrealised_pnl": float(self._wallet.unrealised_pnl),
            "margin_used": float(self._wallet.margin_used),
            "equity": float(self._wallet.equity),
            "available": float(self._wallet.available),
            "fee_profile": self._fee_profile_name,
        }

    async def place_order(self, request: PlaceOrderRequest) -> OrderResponse:
        await self._sync_paper_marks()
        await self._simulate_latency("order_submit_ms")
        self._order_counter += 1
        order_id = f"PAPER-{self._order_counter}"
        request.vol = await self._normalize_order_vol(request.symbol, request.vol)
        logger.info(f"[PAPER] Place order: {request.symbol} side={request.side} vol={request.vol}")

        order_state = 1
        order = {
            "orderId": order_id,
            "symbol": request.symbol,
            "state": order_state,
            "price": float(request.price or 0.0),
            "fillPrice": 0.0,
            "dealAvgPrice": 0.0,
            "dealVol": 0.0,
            "origQty": float(request.vol),
            "filledQty": 0.0,
            "remainingQty": float(request.vol),
            "createdAt": time.time(),
            "updatedAt": time.time(),
            "request": request,
            "raw": {},
            "order_type": request.order_type.value,
            "side": int(request.side.value),
            "open_type": int(request.open_type.value),
            "leverage": request.leverage,
        }
        self._paper_orders[order_id] = order
        await self._persist_order(order, request)

        if request.order_type in (OrderType.LIMIT, OrderType.POST_ONLY_MAKER):
            return OrderResponse(order_id=order_id, symbol=request.symbol, success=True, raw={"fillPrice": float(request.price or 0.0), "state": 1})

        ticker = await self.get_ticker(request.symbol)
        side = "buy" if request.side in (OrderSide.OPEN_LONG, OrderSide.CLOSE_SHORT) else "sell"
        book = await self.get_orderbook(request.symbol, order_qty=request.vol, side=side)
        # PAPER_REALISM: PATCH_9
        # price_source: bid_price / ask_price (order book execution levels)
        levels = book.asks if side == "buy" else book.bids
        fills = simulate_market_fill(side, request.vol, levels, symbol=request.symbol)
        immediate_fills = list(fills)
        if not self._is_major_symbol(request.symbol):
            # PAPER_REALISM: FIX_4 altcoin market orders may only fill 60% on the first tick.
            max_first_tick = request.vol * 0.60
            consumed = 0.0
            immediate_fills = []
            for fill in fills:
                if consumed >= max_first_tick:
                    break
                take = min(fill.qty, max_first_tick - consumed)
                if take > 0:
                    immediate_fills.append(FillSlice(fill.price, take))
                    consumed += take
        response = await self._apply_fill_to_book(
            order_id,
            request,
            immediate_fills,
            depth_source=book.source,
            # price_source: last_price (execution fill reference)
            reference_price=float(ticker.last_price or 0.0),
        )
        immediate_qty = sum(fill.qty for fill in immediate_fills)
        order["filledQty"] = immediate_qty
        order["remainingQty"] = max(float(request.vol) - immediate_qty, 0.0)
        order["dealVol"] = immediate_qty
        order["dealAvgPrice"] = float(response.raw.get("dealAvgPrice") or response.raw.get("fillPrice") or ticker.last_price)
        order["fillPrice"] = order["dealAvgPrice"]
        order.setdefault("raw", {}).update(response.raw)
        order["state"] = 2 if order["remainingQty"] > 0 else 3
        order["updatedAt"] = time.time()
        await self._persist_order(order, request)
        response.raw["state"] = order["state"]
        response.raw["dealVol"] = immediate_qty
        response.raw["filledQty"] = immediate_qty
        response.raw["remainingQty"] = order["remainingQty"]
        if order["state"] == 2:
            await self._emit_partial_fill_event(order)
        await self._simulate_latency("fill_ack_ms")
        return response

    async def get_order(self, order_id: str) -> Dict[str, Any]:
        order = self._paper_orders.get(str(order_id))
        if not order:
            return {}
        if int(order.get("state", 0) or 0) not in (1, 2):
            return {k: v for k, v in order.items() if k != "request"}

        request: Optional[PlaceOrderRequest] = order.get("request")
        if request is None and order.get("raw", {}).get("request"):
            raw_req = order["raw"]["request"]
            request = PlaceOrderRequest(
                symbol=raw_req["symbol"],
                side=OrderSide(str(raw_req["side"])),
                open_type=OpenType(str(raw_req.get("openType", raw_req.get("open_type", 1)))),
                order_type=OrderType(str(raw_req.get("type", raw_req.get("order_type", 1)))),
                vol=float(raw_req.get("vol", order.get("origQty", 0.0))),
                leverage=int(raw_req.get("leverage", order.get("leverage", 1))),
                price=float(raw_req.get("price", order.get("price", 0.0) or 0.0)) or None,
            )
            order["request"] = request
        if request is None:
            return {k: v for k, v in order.items() if k != "request"}

        ticker = await self.get_ticker(request.symbol)
        side = "buy" if request.side in (OrderSide.OPEN_LONG, OrderSide.CLOSE_SHORT) else "sell"
        book = await self.get_orderbook(
            request.symbol,
            order_qty=float(order.get("remainingQty") or request.vol or 0.0),
            side=side,
        )
        limit_price = float(order.get("price") or 0.0)
        touch = request.order_type == OrderType.MARKET
        if request.order_type == OrderType.MARKET:
            # PAPER_REALISM: PATCH_9
            # price_source: bid_price / ask_price (order book execution levels)
            levels = book.asks if side == "buy" else book.bids
        elif request.side in (OrderSide.OPEN_LONG, OrderSide.CLOSE_SHORT):
            # PAPER_REALISM: PATCH_9
            # price_source: bid_price / ask_price (limit order fill trigger)
            touch = (ticker.ask > 0 and ticker.ask <= limit_price) or (ticker.last_price > 0 and ticker.last_price <= limit_price)
            levels = [(px, qty) for px, qty in book.asks if px <= limit_price or abs(px - limit_price) < 1e-12]
        else:
            # PAPER_REALISM: PATCH_9
            # price_source: bid_price / ask_price (limit order fill trigger)
            touch = (ticker.bid > 0 and ticker.bid >= limit_price) or (ticker.last_price > 0 and ticker.last_price >= limit_price)
            levels = [(px, qty) for px, qty in book.bids if px >= limit_price or abs(px - limit_price) < 1e-12]

        if touch:
            available_qty = sum(qty for _, qty in levels) or max(order["remainingQty"] * (0.60 if not self._is_major_symbol(request.symbol) else 1.0), 0.0)
            fillable_qty = min(float(order["remainingQty"] or 0.0), available_qty)
            if fillable_qty > 0:
                if not levels and request.order_type != OrderType.MARKET:
                    levels = [(limit_price, fillable_qty)]
                elif not levels:
                    fallback_px = float(ticker.last_price or limit_price or 0.0)
                    levels = [(fallback_px, fillable_qty)]
                fills = simulate_market_fill(side, fillable_qty, levels, symbol=request.symbol)
                response = await self._apply_fill_to_book(
                    str(order_id),
                    request,
                    fills,
                    depth_source=book.source,
                    # price_source: last_price (execution fill reference)
                    reference_price=float(ticker.last_price or limit_price or 0.0),
                )
                prev_filled = float(order.get("filledQty", 0.0) or 0.0)
                new_filled = prev_filled + fillable_qty
                remaining = max(float(order.get("origQty", 0.0)) - new_filled, 0.0)
                weighted_notional = (float(order.get("dealAvgPrice", 0.0) or 0.0) * prev_filled) + (float(response.raw.get("dealAvgPrice") or response.raw.get("fillPrice") or 0.0) * fillable_qty)
                order["filledQty"] = new_filled
                order["remainingQty"] = remaining
                order["dealVol"] = new_filled
                order["dealAvgPrice"] = weighted_notional / max(new_filled, 1e-9)
                order["fillPrice"] = order["dealAvgPrice"]
                order.setdefault("raw", {}).update(response.raw)
                prev_state = int(order.get("state", 1) or 1)
                order["state"] = 2 if remaining > 0 else 3
                order["updatedAt"] = time.time()
                await self._persist_order(order, request)
                if order["state"] == 2 and prev_state != 2:
                    await self._emit_partial_fill_event(order)
        return {k: v for k, v in order.items() if k != "request"}

    async def cancel_order(self, order_id: str) -> bool:
        await self._simulate_latency("cancel_submit_ms")
        order = self._paper_orders.get(str(order_id))
        if not order:
            return True
        if order.get("state") in (3, 4, 5):
            return True
        if (
            self._paper_latency_config.get("enabled")
            and random.random() < float(self._paper_latency_config.get("cancel_race_probability", 0.0))
            and float(order.get("remainingQty", 0.0) or 0.0) > 0
        ):
            request = order.get("request")
            if request is not None:
                ticker = await self.get_ticker(request.symbol)
                fills = [FillSlice(ticker.last_price, float(order.get("remainingQty", 0.0) or 0.0))]
                await self._apply_fill_to_book(
                    str(order_id),
                    request,
                    fills,
                    depth_source="cancel_race_late_fill",
                    # price_source: last_price (execution fill reference)
                    reference_price=float(ticker.last_price or order.get("price") or 0.0),
                )
                order["filledQty"] = float(order.get("origQty", 0.0) or 0.0)
                order["remainingQty"] = 0.0
                order["state"] = 3
                order["dealVol"] = order["filledQty"]
                order["dealAvgPrice"] = float(ticker.last_price or order.get("price") or 0.0)
                order["fillPrice"] = order["dealAvgPrice"]
                order["updatedAt"] = time.time()
                await self._persist_order(order, request)
                return True
        order["state"] = 4
        order["updatedAt"] = time.time()
        await self._persist_order(order, order.get("request"))
        return True

    async def get_active_order_ids(self) -> List[str]:
        return [
            str(order_id)
            for order_id, order in self._paper_orders.items()
            if int(order.get("state", 0) or 0) in (1, 2)
        ]
    async def set_leverage(self, symbol: str, leverage: int, position_type: int = 1) -> bool:
        logger.info(f"[PAPER] Set leverage {symbol}: {leverage}x")
        return True
