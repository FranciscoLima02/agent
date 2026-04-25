"""
db/database.py — SQLite persistence layer for trades, metrics, and model state.
"""

import json
import logging
import os
import time
from typing import List, Optional, Dict, Any

import aiosqlite

logger = logging.getLogger(__name__)

DB_PATH = os.path.join(os.path.dirname(__file__), "..", "db", "trades.db")
EXCLUDED_TRADE_REASON_PATTERNS = ("%PAPER TEST forced trade%",)


def _trade_filter_clause(symbol: Optional[str] = None) -> tuple[str, List[Any]]:
    clauses = ["COALESCE(reason, '') NOT LIKE ?" for _ in EXCLUDED_TRADE_REASON_PATTERNS]
    params: List[Any] = list(EXCLUDED_TRADE_REASON_PATTERNS)
    if symbol:
        clauses.append("symbol = ?")
        params.append(symbol)
    return " WHERE " + " AND ".join(clauses), params


async def init_db() -> None:
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp REAL NOT NULL,
                symbol TEXT NOT NULL,
                action TEXT NOT NULL,
                side TEXT,
                entry_price REAL,
                exit_price REAL,
                size REAL,
                leverage INTEGER,
                pnl REAL,
                pnl_pct REAL,
                tp_price REAL,
                sl_price REAL,
                confidence REAL,
                reason TEXT,
                indicators TEXT,
                outcome TEXT,
                duration_seconds REAL,
                order_id TEXT
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS metrics_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp REAL NOT NULL,
                equity REAL,
                total_pnl REAL,
                win_rate REAL,
                trade_count INTEGER,
                max_drawdown REAL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS agent_params (
                key TEXT PRIMARY KEY,
                value TEXT,
                updated_at REAL
            )
        """)
        await db.commit()
    logger.info(f"Database initialized at {DB_PATH}")


async def insert_trade(trade: Dict[str, Any]) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("""
            INSERT INTO trades (
                timestamp, symbol, action, side, entry_price, exit_price,
                size, leverage, pnl, pnl_pct, tp_price, sl_price,
                confidence, reason, indicators, outcome, duration_seconds, order_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            trade.get("timestamp", time.time()),
            trade.get("symbol", ""),
            trade.get("action", ""),
            trade.get("side"),
            trade.get("entry_price", 0),
            trade.get("exit_price", 0),
            trade.get("size", 0),
            trade.get("leverage", 1),
            trade.get("pnl", 0),
            trade.get("pnl_pct", 0),
            trade.get("tp_price", 0),
            trade.get("sl_price", 0),
            trade.get("confidence", 0),
            trade.get("reason", ""),
            json.dumps(trade.get("indicators", {})),
            trade.get("outcome", "unknown"),
            trade.get("duration_seconds", 0),
            trade.get("order_id"),
        ))
        await db.commit()
        return cursor.lastrowid


async def get_trades(limit: int = 100, symbol: Optional[str] = None) -> List[Dict[str, Any]]:
    query = "SELECT * FROM trades"
    where, params = _trade_filter_clause(symbol)
    query += where
    query += " ORDER BY timestamp DESC LIMIT ?"
    params.append(limit)

    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(query, params) as cursor:
            rows = await cursor.fetchall()
            result = []
            for row in rows:
                d = dict(row)
                try:
                    d["indicators"] = json.loads(d.get("indicators") or "{}")
                except Exception:
                    d["indicators"] = {}
                result.append(d)
            return result


async def get_metrics(symbol: Optional[str] = None) -> Dict[str, Any]:
    query = "SELECT pnl, outcome FROM trades"
    where, params = _trade_filter_clause(symbol)
    query += where

    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(query, params) as cursor:
            rows = await cursor.fetchall()

    if not rows:
        return {
            "total_pnl": 0.0,
            "win_rate": 0.0,
            "trade_count": 0,
            "wins": 0,
            "losses": 0,
            "max_drawdown": 0.0,
            "recent_count": 0,
        }

    pnls = [row[0] or 0.0 for row in rows]
    outcomes = [row[1] for row in rows]

    wins = sum(1 for o in outcomes if o == "win")
    losses = sum(1 for o in outcomes if o == "loss")
    total = len(rows)

    # Max drawdown
    equity = 0.0
    peak = 0.0
    max_dd = 0.0
    for p in pnls:
        equity += p
        if equity > peak:
            peak = equity
        dd = peak - equity
        if dd > max_dd:
            max_dd = dd

    return {
        "total_pnl": round(sum(pnls), 4),
        "win_rate": round(wins / total, 4) if total > 0 else 0.0,
        "trade_count": total,
        "wins": wins,
        "losses": losses,
        "max_drawdown": round(max_dd, 4),
        "recent_count": min(total, 10),
    }


async def get_equity_curve(limit: int = 200, symbol: Optional[str] = None) -> List[Dict[str, Any]]:
    query = "SELECT timestamp, pnl FROM trades"
    where, params = _trade_filter_clause(symbol)
    query += where
    query += " ORDER BY timestamp ASC LIMIT ?"
    params.append(limit)

    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(query, params) as cursor:
            rows = await cursor.fetchall()

    curve = []
    cumulative = 0.0
    for ts, pnl in rows:
        cumulative += pnl or 0.0
        curve.append({"timestamp": ts, "equity": round(cumulative, 4)})
    return curve


async def get_training_data(min_samples: int = 10) -> Optional[List[Dict[str, Any]]]:
    excluded_clause = " AND ".join(
        "COALESCE(reason, '') NOT LIKE ?" for _ in EXCLUDED_TRADE_REASON_PATTERNS
    )
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            f"""
            SELECT indicators, outcome FROM trades
            WHERE outcome IN ('win', 'loss') AND {excluded_clause}
            ORDER BY timestamp ASC
            """,
            list(EXCLUDED_TRADE_REASON_PATTERNS),
        ) as cursor:
            rows = await cursor.fetchall()

    if len(rows) < min_samples:
        return None

    result = []
    for indicators_json, outcome in rows:
        try:
            indicators = json.loads(indicators_json or "{}")
            result.append({"indicators": indicators, "outcome": outcome})
        except Exception:
            continue
    return result


async def save_agent_param(key: str, value: Any) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT OR REPLACE INTO agent_params (key, value, updated_at)
            VALUES (?, ?, ?)
        """, (key, json.dumps(value), time.time()))
        await db.commit()


async def load_agent_param(key: str, default: Any = None) -> Any:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT value FROM agent_params WHERE key = ?", (key,)
        ) as cursor:
            row = await cursor.fetchone()
    if row:
        try:
            return json.loads(row[0])
        except Exception:
            return default
    return default
