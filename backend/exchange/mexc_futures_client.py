"""
MEXC Futures Client
Inspired by py-clob-client's clean client abstraction pattern.
Provides typed request/response models and deterministic HMAC signing.
"""

import hashlib
import hmac
import time
import asyncio
import logging
from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any
from enum import Enum

import aiohttp

logger = logging.getLogger(__name__)

MEXC_FUTURES_BASE_URL = "https://contract.mexc.com"


# ─── Enums ────────────────────────────────────────────────────────────────────

class OrderSide(str, Enum):
    BUY = "1"
    SELL = "2"


class OrderType(str, Enum):
    MARKET = "5"
    LIMIT = "1"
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
    side: OrderSide          # 1=open long/close short, 2=close long/open short
    open_type: OpenType      # 1=isolated, 2=cross
    order_type: OrderType    # 5=market
    vol: float               # quantity in contracts
    leverage: int = 5
    price: Optional[float] = None
    stop_loss_price: Optional[float] = None
    take_profit_price: Optional[float] = None
    position_id: Optional[str] = None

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
    bid: float
    ask: float
    volume_24h: float
    change_24h: float
    raw: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Ticker":
        return cls(
            symbol=d.get("symbol", ""),
            last_price=float(d.get("lastPrice", 0)),
            bid=float(d.get("bid1", 0)),
            ask=float(d.get("ask1", 0)),
            volume_24h=float(d.get("volume24", 0)),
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
        self._max_retries = 3
        self._retry_delay = 0.5

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=10)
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

        param_str = ""
        if params:
            param_str = "&".join(f"{k}={v}" for k, v in sorted(params.items()))

        headers = self._build_auth_headers(param_str) if signed else {"Content-Type": "application/json"}

        for attempt in range(self._max_retries):
            try:
                if method == "GET":
                    async with session.get(url, params=params, headers=headers) as resp:
                        data = await resp.json()
                elif method == "POST":
                    async with session.post(url, json=json_body, headers=headers) as resp:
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
        data = await self._request("GET", f"/api/v1/contract/ticker", params={"symbol": symbol}, signed=False)
        ticker_data = data.get("data", data)
        if isinstance(ticker_data, list):
            ticker_data = ticker_data[0] if ticker_data else {}
        return Ticker.from_dict(ticker_data)

    async def get_contract_symbols(self, quote_coin: str = "USDT") -> List[str]:
        data = await self._request("GET", "/api/v1/contract/detail", signed=False)
        contracts = data.get("data", [])
        if not isinstance(contracts, list):
            return []

        symbols = []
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
                symbols.append(str(symbol).upper())
        return symbols

    async def get_candles(self, symbol: str, interval: str = "Min1", limit: int = 200) -> List[Candle]:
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

    async def close_position(self, position: Position) -> OrderResponse:
        """Close a position by placing an opposite market order."""
        close_side = OrderSide.SELL if position.side == 1 else OrderSide.BUY
        req = PlaceOrderRequest(
            symbol=position.symbol,
            side=close_side,
            open_type=OpenType.ISOLATED,
            order_type=OrderType.MARKET,
            vol=position.vol,
            leverage=position.leverage,
            position_id=position.position_id,
        )
        return await self.place_order(req)

    async def get_order(self, order_id: str) -> Dict[str, Any]:
        data = await self._request("GET", f"/api/v1/private/order/get/{order_id}")
        return data.get("data", {})


# ─── Paper Trading Client ─────────────────────────────────────────────────────

class PaperTradingClient(MexcFuturesClient):
    """
    Simulated client for paper trading.
    All order operations are simulated; market data is real.
    """

    def __init__(self, api_key: str, api_secret: str):
        super().__init__(api_key, api_secret)
        self._paper_balance = Balance(
            currency="USDT",
            equity=10000.0,
            available=10000.0,
            unrealised_pnl=0.0,
        )
        self._paper_positions: List[Position] = []
        self._order_counter = 1000

    async def get_balance(self, currency: str = "USDT") -> Balance:
        return self._paper_balance

    async def get_positions(self, symbol: Optional[str] = None) -> List[Position]:
        if symbol:
            return [p for p in self._paper_positions if p.symbol == symbol]
        return list(self._paper_positions)

    async def place_order(self, request: PlaceOrderRequest) -> OrderResponse:
        self._order_counter += 1
        order_id = f"PAPER-{self._order_counter}"
        logger.info(f"[PAPER] Place order: {request.symbol} side={request.side} vol={request.vol}")

        # Simulate position open
        if request.order_type == OrderType.MARKET:
            try:
                ticker = await self.get_ticker(request.symbol)
                price = ticker.last_price
            except Exception:
                price = request.price or 0.0

            if request.side == OrderSide.BUY:
                closed = False
                for p in list(self._paper_positions):
                    if p.symbol == request.symbol and p.side == 2:
                        pnl = (p.avg_price - price) * p.vol
                        self._paper_balance.equity += pnl
                        self._paper_balance.available += p.margin + pnl
                        self._paper_positions.remove(p)
                        closed = True
                        break
                if closed:
                    return OrderResponse(order_id=order_id, symbol=request.symbol, success=True)

                margin = price * request.vol / request.leverage
                pos = Position(
                    position_id=order_id,
                    symbol=request.symbol,
                    side=1,
                    vol=request.vol,
                    avg_price=price,
                    unrealised_pnl=0.0,
                    leverage=request.leverage,
                    liq_price=price * (1 - 1 / request.leverage),
                    margin=margin,
                )
                self._paper_positions.append(pos)
                self._paper_balance.available = max(0.0, self._paper_balance.available - margin)
            else:
                # Close existing or open short
                closed = False
                for p in list(self._paper_positions):
                    if p.symbol == request.symbol and p.side == 1:
                        pnl = (price - p.avg_price) * p.vol
                        self._paper_balance.equity += pnl
                        self._paper_balance.available += pnl + p.margin
                        self._paper_positions.remove(p)
                        closed = True
                        break
                if not closed:
                    margin = price * request.vol / request.leverage
                    pos = Position(
                        position_id=order_id,
                        symbol=request.symbol,
                        side=2,
                        vol=request.vol,
                        avg_price=price,
                        unrealised_pnl=0.0,
                        leverage=request.leverage,
                        liq_price=price * (1 + 1 / request.leverage),
                        margin=margin,
                    )
                    self._paper_positions.append(pos)
                    self._paper_balance.available = max(0.0, self._paper_balance.available - margin)

        return OrderResponse(order_id=order_id, symbol=request.symbol, success=True)

    async def cancel_order(self, order_id: str) -> bool:
        logger.info(f"[PAPER] Cancel order: {order_id}")
        return True

    async def set_leverage(self, symbol: str, leverage: int, position_type: int = 1) -> bool:
        logger.info(f"[PAPER] Set leverage {symbol}: {leverage}x")
        return True
