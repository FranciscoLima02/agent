"""
CCXT vs MexcClient audit script.
Compares contract specs, ticker, OHLCV and symbol validity.
Usage: python3 scripts/ccxt_mexc_audit.py
"""
import asyncio
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Iterable, List

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import ccxt.async_support as ccxt_async


BASE_SYMBOLS_TO_CHECK = [
    "BTC_USDT",
    "ETH_USDT",
    "SOL_USDT",
    "XRP_USDT",
    "DRIFT_USDT",
    "PENGU_USDT",
    "SIREN_USDT",
    "HYPE_USDT",
    "ICP_USDT",
    "1000BONK_USDT",
    "POWER_USDT",
    "VIRTUAL_USDT",
]


def _dedupe(symbols: Iterable[str]) -> List[str]:
    seen = set()
    out = []
    for symbol in symbols:
        normalized = str(symbol or "").strip().upper()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        out.append(normalized)
    return out


def _db_symbols() -> List[str]:
    db_path = Path(__file__).resolve().parents[1] / "backend" / "db" / "trades.db"
    if not db_path.exists():
        return []
    query = """
    SELECT DISTINCT symbol FROM trades WHERE status='open'
    UNION
    SELECT symbol FROM (
      SELECT symbol, COUNT(*) n FROM trades
      WHERE status='closed' AND id > 792
      GROUP BY symbol ORDER BY n DESC LIMIT 20
    )
    """
    try:
        with sqlite3.connect(db_path) as conn:
            return [row[0] for row in conn.execute(query).fetchall()]
    except Exception:
        return []


def _to_ccxt_symbol(symbol: str) -> str:
    ccxt_symbol = symbol.replace("_", "/").replace("/USDT", "/USDT:USDT")
    if "1000" in ccxt_symbol:
        ccxt_symbol = ccxt_symbol.replace("1000BONK", "BONK")
    return ccxt_symbol


async def run_audit():
    exchange = ccxt_async.mexc({
        "options": {"defaultType": "swap"},
        "enableRateLimit": True,
    })

    symbols_to_check = _dedupe(BASE_SYMBOLS_TO_CHECK + _db_symbols())

    try:
        print("=== Loading CCXT MEXC markets ===")
        markets = await exchange.load_markets()
        print(f"Total markets loaded: {len(markets)}")
        print(f"Symbols checked: {len(symbols_to_check)}")

        results = []
        for sym in symbols_to_check:
            ccxt_sym = _to_ccxt_symbol(sym)
            result = {"symbol": sym, "ccxt_symbol": ccxt_sym}

            if ccxt_sym not in markets:
                result["status"] = "NOT_FOUND"
                results.append(result)
                print(f"  {sym}: NOT_FOUND | ccxt_symbol={ccxt_sym}")
                continue

            market = markets[ccxt_sym]
            result["active"] = market.get("active")
            result["contract_size"] = market.get("contractSize")
            result["precision_amount"] = market.get("precision", {}).get("amount")
            result["precision_price"] = market.get("precision", {}).get("price")
            result["min_amount"] = market.get("limits", {}).get("amount", {}).get("min")
            result["max_leverage"] = market.get("limits", {}).get("leverage", {}).get("max")

            try:
                ticker = await exchange.fetch_ticker(ccxt_sym)
                result["last_price"] = ticker.get("last")
                result["bid"] = ticker.get("bid")
                result["ask"] = ticker.get("ask")
                result["volume_24h"] = ticker.get("quoteVolume")
                result["status"] = "OK"
            except Exception as e:
                result["ticker_error"] = str(e)
                result["status"] = "TICKER_ERROR"

            try:
                ohlcv = await exchange.fetch_ohlcv(ccxt_sym, "1h", limit=3)
                result["ohlcv_candles"] = len(ohlcv)
                result["latest_close"] = ohlcv[-1][4] if ohlcv else None
            except Exception as e:
                result["ohlcv_error"] = str(e)

            results.append(result)
            print(
                f"  {sym}: {result.get('status')} | "
                f"price={result.get('last_price')} | "
                f"contract_size={result.get('contract_size')} | "
                f"max_lev={result.get('max_leverage')}"
            )

        print("\n=== AUDIT SUMMARY ===")
        not_found = [r for r in results if r.get("status") == "NOT_FOUND"]
        errors = [r for r in results if r.get("status") == "TICKER_ERROR"]
        ok = [r for r in results if r.get("status") == "OK"]
        print(f"OK: {len(ok)}  |  NOT_FOUND: {len(not_found)}  |  ERRORS: {len(errors)}")

        if not_found:
            print("\nNot found in CCXT:")
            for r in not_found:
                print(f"  {r['symbol']} -> {r['ccxt_symbol']}")

        print("\nContract sizes (important for notional calc):")
        for r in ok:
            print(f"  {r['symbol']}: contract_size={r.get('contract_size')} max_leverage={r.get('max_leverage')}")

        with open("/tmp/ccxt_audit_results.json", "w") as f:
            json.dump(results, f, indent=2)
        print("\nFull results saved to /tmp/ccxt_audit_results.json")

    finally:
        await exchange.close()


if __name__ == "__main__":
    asyncio.run(run_audit())
