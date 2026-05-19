"""
mexc_ws_feed.py — shared MEXC Futures public market-data WebSocket cache.
"""

import asyncio
import json
import logging
import time
from typing import Any, Dict, List, Optional

import aiohttp

from exchange.mexc_futures_client import Candle, OrderBook, Ticker

logger = logging.getLogger(__name__)

MEXC_FUTURES_WS_URL = "wss://contract.mexc.com/edge"
WS_WATCHDOG_STALE_SECONDS = 15.0


class MexcWsFeed:
    # PAPER_REALISM: FIX_6 exchange WebSocket market-data cache shared by paper/live clients.
    def __init__(self, symbols: List[str], url: str = MEXC_FUTURES_WS_URL):
        self.symbols = [str(symbol or "").upper() for symbol in symbols if str(symbol or "").strip()]
        self.url = url
        self._session: Optional[aiohttp.ClientSession] = None
        self._task: Optional[asyncio.Task] = None
        self._running = False
        self._ws: Optional[aiohttp.ClientWebSocketResponse] = None
        self._last_global_message_at: float = 0.0
        self._last_message_at_by_symbol: Dict[str, float] = {}
        self._tickers: Dict[str, Ticker] = {}
        self._orderbooks: Dict[str, OrderBook] = {}
        self._funding_rates: Dict[str, float] = {}
        self._klines: Dict[str, Dict[str, Candle]] = {}
        self._reconnect_attempt = 0

    async def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._running = True
        self._task = asyncio.create_task(self._run(), name="mexc-ws-feed")

    async def stop(self) -> None:
        self._running = False
        if self._ws is not None and not self._ws.closed:
            await self._ws.close()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        if self._session is not None and not self._session.closed:
            await self._session.close()

    def get_ticker(self, symbol: str) -> Optional[Ticker]:
        return self._tickers.get(str(symbol or "").upper())

    def get_mark_price(self, symbol: str) -> float:
        ticker = self.get_ticker(symbol)
        return float(getattr(ticker, "mark_price", 0.0) or 0.0)

    def get_orderbook(self, symbol: str) -> Optional[OrderBook]:
        return self._orderbooks.get(str(symbol or "").upper())

    def get_last_kline(self, symbol: str, tf: str) -> Optional[Candle]:
        return self._klines.get(str(symbol or "").upper(), {}).get(tf)

    def get_funding_rate(self, symbol: str) -> Optional[float]:
        return self._funding_rates.get(str(symbol or "").upper())

    def is_stale(self, symbol: str, max_age_ms: int = 15000) -> bool:
        symbol_key = str(symbol or "").upper()
        last_ts = float(self._last_message_at_by_symbol.get(symbol_key, self._last_global_message_at) or 0.0)
        if last_ts <= 0:
            return True
        return (time.time() - last_ts) * 1000.0 > max_age_ms

    def health_check(self) -> Dict[str, Any]:
        return {
            "connected": bool(self._ws is not None and not self._ws.closed),
            "last_message_at": self._last_global_message_at,
            "symbols": dict(self._last_message_at_by_symbol),
            "reconnect_attempt": self._reconnect_attempt,
        }

    async def _run(self) -> None:
        backoff = 1.0
        while self._running:
            try:
                await self._connect_and_loop()
                backoff = 1.0
                self._reconnect_attempt = 0
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._reconnect_attempt += 1
                logger.warning(
                    "PAPER_REALISM FIX_6 MEXC WS feed disconnected (%s). Reconnecting in %.1fs",
                    exc,
                    backoff,
                )
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2.0, 30.0)

    async def _connect_and_loop(self) -> None:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        async with self._session.ws_connect(self.url, heartbeat=15) as ws:
            self._ws = ws
            await self._subscribe_all(ws)
            watchdog_task = asyncio.create_task(self._watchdog(ws), name="mexc-ws-watchdog")
            try:
                async for message in ws:
                    if message.type == aiohttp.WSMsgType.TEXT:
                        self._last_global_message_at = time.time()
                        await self._handle_message(message.data)
                    elif message.type == aiohttp.WSMsgType.ERROR:
                        raise RuntimeError(f"WebSocket error: {ws.exception()}")
                    elif message.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSE):
                        raise RuntimeError("WebSocket closed")
            finally:
                watchdog_task.cancel()
                try:
                    await watchdog_task
                except asyncio.CancelledError:
                    pass

    async def _watchdog(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        last_ping_at = 0.0
        while self._running and not ws.closed:
            await asyncio.sleep(1.0)
            now = time.time()
            if now - last_ping_at >= 15.0:
                try:
                    await ws.send_json({"method": "ping"})
                    last_ping_at = now
                except Exception:
                    return
            if self._last_global_message_at and (time.time() - self._last_global_message_at) > WS_WATCHDOG_STALE_SECONDS:
                logger.warning(
                    "PAPER_REALISM FIX_6 no WS data for %.0fs — forcing reconnect",
                    WS_WATCHDOG_STALE_SECONDS,
                )
                await ws.close()
                return

    async def _subscribe_all(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        for symbol in self.symbols:
            await ws.send_json({"method": "sub.ticker", "param": {"symbol": symbol}})
            await ws.send_json({"method": "sub.depth.full", "param": {"symbol": symbol, "limit": 5}})
            await ws.send_json({"method": "sub.kline", "param": {"symbol": symbol, "interval": "Min1"}})
            await ws.send_json({"method": "sub.funding.rate", "param": {"symbol": symbol}})
            await ws.send_json({"method": "sub.fair.price", "param": {"symbol": symbol}})
            await ws.send_json({"method": "sub.index.price", "param": {"symbol": symbol}})

    async def _handle_message(self, raw_message: str) -> None:
        try:
            payload = json.loads(raw_message)
        except Exception:
            return

        channel = str(
            payload.get("channel")
            or payload.get("topic")
            or payload.get("c")
            or payload.get("method")
            or ""
        )
        data = payload.get("data", payload.get("d", payload))
        symbol = str(
            payload.get("symbol")
            or (data.get("symbol") if isinstance(data, dict) else "")
            or (payload.get("param", {}) or {}).get("symbol")
            or ""
        ).upper()

        if isinstance(data, list) and data:
            if not symbol and isinstance(data[0], dict):
                symbol = str(data[0].get("symbol") or "").upper()
            if len(data) == 1 and isinstance(data[0], dict):
                data = data[0]

        if symbol:
            self._last_message_at_by_symbol[symbol] = time.time()

        if channel == "pong":
            return
        if "ticker" in channel and isinstance(data, dict):
            self._ingest_ticker(symbol, data)
        elif "fair.price" in channel and isinstance(data, dict):
            self._ingest_mark_price(symbol, data)
        elif "index.price" in channel and isinstance(data, dict):
            self._ingest_index_price(symbol, data)
        elif "mark.price" in channel and isinstance(data, dict):
            self._ingest_mark_price(symbol, data)
        elif "depth" in channel and isinstance(data, dict):
            self._ingest_depth(symbol, data)
        elif "kline" in channel and isinstance(data, dict):
            self._ingest_kline(symbol, channel, data)
        elif "funding" in channel and isinstance(data, dict):
            self._ingest_funding(symbol, data)

    def _ingest_ticker(self, symbol: str, data: Dict[str, Any]) -> None:
        if not symbol:
            symbol = str(data.get("symbol") or "").upper()
        existing = self._tickers.get(symbol)
        raw = dict(existing.raw) if existing else {}
        raw.update(data)
        self._tickers[symbol] = Ticker.from_dict({
            "symbol": symbol,
            "lastPrice": data.get("lastPrice", raw.get("lastPrice", 0)),
            "fairPrice": raw.get("fairPrice", data.get("fairPrice", data.get("markPrice", data.get("lastPrice", 0)))),
            "indexPrice": raw.get("indexPrice", data.get("indexPrice", data.get("lastPrice", 0))),
            "bid1": data.get("bid1", raw.get("bid1", 0)),
            "ask1": data.get("ask1", raw.get("ask1", 0)),
            "volume24": data.get("volume24", raw.get("volume24", 0)),
            "holdVol": data.get("holdVol", raw.get("holdVol", 0)),
            "riseFallRate": data.get("riseFallRate", raw.get("riseFallRate", 0)),
        })
        self._tickers[symbol].raw.update(raw)

    def _ingest_mark_price(self, symbol: str, data: Dict[str, Any]) -> None:
        if not symbol:
            symbol = str(data.get("symbol") or "").upper()
        existing = self._tickers.get(symbol)
        base = existing.raw if existing else {}
        self._tickers[symbol] = Ticker.from_dict({
            "symbol": symbol,
            "lastPrice": getattr(existing, "last_price", 0.0) if existing else base.get("lastPrice", 0),
            "fairPrice": data.get("fairPrice", data.get("markPrice", base.get("fairPrice", 0))),
            "indexPrice": data.get("indexPrice", base.get("indexPrice", 0)),
            "bid1": getattr(existing, "bid", 0.0) if existing else base.get("bid1", 0),
            "ask1": getattr(existing, "ask", 0.0) if existing else base.get("ask1", 0),
            "volume24": getattr(existing, "volume_24h", 0.0) if existing else base.get("volume24", 0),
            "holdVol": getattr(existing, "hold_vol", 0.0) if existing else base.get("holdVol", 0),
            "riseFallRate": getattr(existing, "change_24h", 0.0) if existing else base.get("riseFallRate", 0),
        })

    def _ingest_index_price(self, symbol: str, data: Dict[str, Any]) -> None:
        if not symbol:
            symbol = str(data.get("symbol") or "").upper()
        existing = self._tickers.get(symbol)
        base = existing.raw if existing else {}
        self._tickers[symbol] = Ticker.from_dict({
            "symbol": symbol,
            "lastPrice": getattr(existing, "last_price", 0.0) if existing else base.get("lastPrice", 0),
            "fairPrice": getattr(existing, "mark_price", 0.0) if existing else base.get("fairPrice", 0),
            "indexPrice": data.get("price", base.get("indexPrice", 0)),
            "bid1": getattr(existing, "bid", 0.0) if existing else base.get("bid1", 0),
            "ask1": getattr(existing, "ask", 0.0) if existing else base.get("ask1", 0),
            "volume24": getattr(existing, "volume_24h", 0.0) if existing else base.get("volume24", 0),
            "holdVol": getattr(existing, "hold_vol", 0.0) if existing else base.get("holdVol", 0),
            "riseFallRate": getattr(existing, "change_24h", 0.0) if existing else base.get("riseFallRate", 0),
        })

    def _ingest_depth(self, symbol: str, data: Dict[str, Any]) -> None:
        if not symbol:
            symbol = str(data.get("symbol") or "").upper()
        bids = data.get("bids") or data.get("b") or []
        asks = data.get("asks") or data.get("a") or []
        def _normalize_levels(levels: List[Any]) -> List[tuple[float, float]]:
            normalized: List[tuple[float, float]] = []
            for level in levels[:5]:
                if not isinstance(level, (list, tuple)) or len(level) < 2:
                    continue
                normalized.append((float(level[0]), float(level[1])))
            return normalized
        self._orderbooks[symbol] = OrderBook(
            symbol=symbol,
            bids=_normalize_levels(bids),
            asks=_normalize_levels(asks),
            source="ws_depth",
            timestamp=time.time(),
        )

    def _ingest_kline(self, symbol: str, channel: str, data: Dict[str, Any]) -> None:
        if not symbol:
            symbol = str(data.get("symbol") or "").upper()
        tf = str(data.get("interval") or (channel.split(".")[-1] if "." in channel else "Min1"))
        candle = Candle(
            timestamp=int(data.get("t", data.get("time", data.get("timestamp", 0))) or 0),
            open=float(data.get("o", data.get("open", 0)) or 0),
            high=float(data.get("h", data.get("high", 0)) or 0),
            low=float(data.get("l", data.get("low", 0)) or 0),
            close=float(data.get("c", data.get("close", 0)) or 0),
            volume=float(data.get("q", data.get("vol", data.get("volume", 0))) or 0),
        )
        self._klines.setdefault(symbol, {})[tf] = candle

    def _ingest_funding(self, symbol: str, data: Dict[str, Any]) -> None:
        if not symbol:
            symbol = str(data.get("symbol") or "").upper()
        try:
            self._funding_rates[symbol] = float(data.get("fundingRate", data.get("rate", 0)) or 0.0)
        except Exception:
            return
