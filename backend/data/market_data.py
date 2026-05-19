"""
market_data.py — Fetches candles and tickers from MEXC Futures.
"""

import asyncio
import logging
from typing import List, Optional

import pandas as pd

from exchange.mexc_futures_client import MexcFuturesClient, Candle, Ticker

logger = logging.getLogger(__name__)


def _record_market_data_error(client: MexcFuturesClient, symbol: str, exc: Exception) -> None:
    errors = getattr(client, "_last_market_data_errors", None)
    if not isinstance(errors, dict):
        errors = {}
        setattr(client, "_last_market_data_errors", errors)
    errors[str(symbol).upper()] = str(exc)


def _clear_market_data_error(client: MexcFuturesClient, symbol: str) -> None:
    errors = getattr(client, "_last_market_data_errors", None)
    if isinstance(errors, dict):
        errors.pop(str(symbol).upper(), None)


async def fetch_ticker(client: MexcFuturesClient, symbol: str) -> Optional[Ticker]:
    try:
        ticker = await client.get_ticker(symbol)
        _clear_market_data_error(client, symbol)
        return ticker
    except Exception as exc:
        _record_market_data_error(client, symbol, exc)
        logger.error("fetch_ticker error for %s: %s", symbol, exc)
        return None


async def fetch_candles(
    client: MexcFuturesClient,
    symbol: str,
    interval: str = "Min1",
    limit: int = 200,
) -> Optional[pd.DataFrame]:
    """
    Returns a DataFrame with columns:
        timestamp, open, high, low, close, volume
    Sorted ascending by timestamp.
    """
    try:
        candles: List[Candle] = await client.get_candles(symbol, interval=interval, limit=limit)
        if not candles:
            return None
        _clear_market_data_error(client, symbol)
        df = pd.DataFrame([
            {
                "timestamp": c.timestamp,
                "open": c.open,
                "high": c.high,
                "low": c.low,
                "close": c.close,
                "volume": c.volume,
            }
            for c in candles
        ])
        df = df.sort_values("timestamp").reset_index(drop=True)
        df["datetime"] = pd.to_datetime(df["timestamp"], unit="s")
        return df
    except Exception as exc:
        _record_market_data_error(client, symbol, exc)
        logger.error("fetch_candles error for %s %s: %s", symbol, interval, exc)
        return None


async def fetch_multi_timeframe(
    client: MexcFuturesClient,
    symbol: str,
) -> dict:
    """
    Fetch 1m, 5m, and 1h candles concurrently.
    Returns {"1m": DataFrame, "5m": DataFrame, "1h": DataFrame}
    """
    df_1m, df_5m, df_1h = await asyncio.gather(
        fetch_candles(client, symbol, interval="Min1", limit=200),
        fetch_candles(client, symbol, interval="Min5", limit=100),
        fetch_candles(client, symbol, interval="Min60", limit=100),
    )
    return {"1m": df_1m, "5m": df_5m, "1h": df_1h}
