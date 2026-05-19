"""
db/database.py — SQLite persistence layer for trades, metrics, and model state.
"""

import json
import logging
import os
import shutil
import time
from contextlib import asynccontextmanager
from typing import List, Optional, Dict, Any

import aiosqlite

logger = logging.getLogger(__name__)

DB_PATH = os.path.join(os.path.dirname(__file__), "..", "db", "trades.db")
BACKUP_DIR = os.path.join(os.path.dirname(__file__), "..", "backups")
EXCLUDED_TRADE_REASON_PATTERNS = ("%PAPER TEST forced trade%",)
EXCLUDED_TRADE_ORDER_PATTERNS = ()
CLOSED_EXIT_PRICE_TOLERANCE = 0.25
SQLITE_BUSY_TIMEOUT_MS = 30_000

TRADE_EXTRA_COLUMNS = {
    "status": "TEXT DEFAULT 'open'",
    "closed_at": "REAL DEFAULT 0",
    "entry_order_id": "TEXT",
    "exit_order_id": "TEXT",
    "entry_fee": "REAL DEFAULT 0",
    "exit_fee": "REAL DEFAULT 0",
    "fees": "REAL DEFAULT 0",
    "funding": "REAL DEFAULT 0",
    "exchange_realised_pnl": "REAL DEFAULT 0",
    "gross_pnl": "REAL DEFAULT 0",
    "fee_currency": "TEXT",
    "close_source": "TEXT",
    "exchange_raw": "TEXT",
    "post_close_analyzed_at": "REAL DEFAULT 0",
    "post_close_window_seconds": "REAL DEFAULT 0",
    "post_close_max_favorable_pct": "REAL DEFAULT 0",
    "post_close_max_adverse_pct": "REAL DEFAULT 0",
    "post_close_would_hit_tp": "INTEGER DEFAULT 0",
    "post_close_entry_timing_issue": "INTEGER DEFAULT 0",
    "post_close_ai_analysis": "TEXT",
    "timeframe": "TEXT",
    "stop_loss_price": "REAL DEFAULT 0",
    "take_profit_price": "REAL DEFAULT 0",
    "stop_loss_pct": "REAL DEFAULT 0",
    "take_profit_pct": "REAL DEFAULT 0",
    "estimated_fee_at_entry": "REAL DEFAULT 0",
    "estimated_fee_at_exit": "REAL DEFAULT 0",
    "spread_at_entry": "REAL DEFAULT 0",
    "signal_confidence": "REAL DEFAULT 0",
    "rr_at_entry": "REAL DEFAULT 0",
    "mfe_pct": "REAL DEFAULT 0",
    "mae_pct": "REAL DEFAULT 0",
    "max_price_during_trade": "REAL DEFAULT 0",
    "min_price_during_trade": "REAL DEFAULT 0",
    "exit_reason": "TEXT",
    "hold_minutes": "REAL DEFAULT 0",
    "sl_atr_ratio_at_entry": "REAL DEFAULT 0",
    "sl_guard_triggered": "INTEGER DEFAULT 0",
    "sl_pct_original": "REAL DEFAULT 0",
    "fee_profile": "TEXT",
    # PAPER_REALISM: EQA_2 execution quality analytics fields.
    "expected_entry_price": "REAL",
    "slippage_bps": "REAL",
    # PAPER_REALISM: PATCH_6 fill provenance for paper/live execution quality analysis.
    "depth_source": "TEXT",
    "fill_quality": "TEXT",
    # PAPER_REALISM: SESSION_1 persist the paper trading session per trade.
    "session_id": "TEXT",
}

EXIT_REASON_LABELS = {
    "take_profit": "Take profit",
    "stop_loss": "Stop loss",
    "max_loss_stop": "Max loss stop",
    "trailing_profit_protect": "Trailing protect",
    "break_even_protect": "Break-even protect",
    "time_stop_no_progress": "Time stop",
    "ai_manager_close": "AI manager close",
    "kronos_manager_close": "Kronos manager close",
    "kronos_forecast_sanity_exit": "Kronos forecast sanity exit",
    "paper_reconciliation": "Paper reconciliation",
    "manual": "Manual close",
}


def _closed_trade_quality_clause(include_open_rows: bool = False) -> str:
    """Filter impossible historical closes caused by duplicate paper order ids."""
    lower = 1.0 - CLOSED_EXIT_PRICE_TOLERANCE
    upper = 1.0 + CLOSED_EXIT_PRICE_TOLERANCE
    quality = f"""
        NOT (
            COALESCE(entry_price, 0) > 0
            AND COALESCE(exit_price, 0) > 0
            AND COALESCE(tp_price, 0) > 0
            AND COALESCE(sl_price, 0) > 0
            AND (
                exit_price < (min(entry_price, tp_price, sl_price) * {lower})
                OR exit_price > (max(entry_price, tp_price, sl_price) * {upper})
            )
        )
    """
    if include_open_rows:
        return f"(outcome NOT IN ('win', 'loss') OR {quality})"
    return quality


def _trade_filter_clause(symbol: Optional[str] = None) -> tuple[str, List[Any]]:
    clauses = ["COALESCE(reason, '') NOT LIKE ?" for _ in EXCLUDED_TRADE_REASON_PATTERNS]
    params: List[Any] = list(EXCLUDED_TRADE_REASON_PATTERNS)
    clauses.extend("COALESCE(order_id, '') NOT LIKE ?" for _ in EXCLUDED_TRADE_ORDER_PATTERNS)
    params.extend(EXCLUDED_TRADE_ORDER_PATTERNS)
    if symbol:
        clauses.append("symbol = ?")
        params.append(symbol)
    return " WHERE " + " AND ".join(clauses), params


def _extract_exit_reason(reason: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    text = (reason or "").lower()
    if "cancelled by paper reconciliation" in text:
        code = "paper_reconciliation"
        return code, EXIT_REASON_LABELS[code]

    marker = "closed by "
    marker_index = text.rfind(marker)
    if marker_index < 0:
        return None, None

    raw = text[marker_index + len(marker):].split(" at ", 1)[0].strip()
    raw = raw.split("|", 1)[0].strip()
    code = raw.replace(" ", "_")
    label = EXIT_REASON_LABELS.get(code, code.replace("_", " ").title() if code else None)
    return code or None, label


@asynccontextmanager
async def open_db():
    # PAPER_REALISM: NOTE_8 keep SQLite in WAL mode and wait for short write contention instead of failing fast.
    db = await aiosqlite.connect(DB_PATH, timeout=SQLITE_BUSY_TIMEOUT_MS / 1000)
    try:
        await db.execute(f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS}")
        await db.execute("PRAGMA journal_mode=WAL")
        yield db
    finally:
        await db.close()


def _hydrate_trade_row(row: aiosqlite.Row) -> Dict[str, Any]:
    d = dict(row)
    d["trade_id"] = d.get("id")
    try:
        d["indicators"] = json.loads(d.get("indicators") or "{}")
    except Exception:
        d["indicators"] = {}
    try:
        d["exchange_raw"] = json.loads(d.get("exchange_raw") or "{}")
    except Exception:
        d["exchange_raw"] = {}
    try:
        d["post_close_ai_analysis"] = json.loads(d.get("post_close_ai_analysis") or "{}")
    except Exception:
        d["post_close_ai_analysis"] = {}
    extracted_reason, exit_label = _extract_exit_reason(d.get("reason"))
    stored_reason = d.get("exit_reason")
    d["exit_reason"] = stored_reason or extracted_reason
    d["exit_label"] = exit_label or EXIT_REASON_LABELS.get(
        d["exit_reason"],
        str(d["exit_reason"]).replace("_", " ").title() if d.get("exit_reason") else None,
    )
    return d


async def init_db() -> None:
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    async with open_db() as db:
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
        await db.commit()
        migration_backup = await _backup_before_trade_column_migration(db)
        await _ensure_trade_columns(db)
        archived_forced_unknown = await _archive_forced_unknown_trades(db)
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
        await db.execute("""
            CREATE TABLE IF NOT EXISTS funding_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                position_id TEXT,
                symbol TEXT,
                funding_rate REAL,
                notional REAL,
                payment REAL,
                applied_at REAL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS liquidation_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                position_id TEXT,
                symbol TEXT,
                side INTEGER,
                qty REAL,
                mark_price REAL,
                notional REAL,
                maintenance_margin REAL,
                margin_ratio REAL,
                liquidation_fee REAL,
                realised_pnl REAL,
                applied_at REAL,
                raw TEXT
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS paper_orders (
                order_id TEXT PRIMARY KEY,
                symbol TEXT NOT NULL,
                state INTEGER NOT NULL,
                order_type TEXT NOT NULL,
                side INTEGER NOT NULL,
                price REAL,
                stop_price REAL,
                orig_qty REAL NOT NULL,
                filled_qty REAL NOT NULL DEFAULT 0,
                avg_fill_price REAL,
                open_type INTEGER,
                leverage INTEGER,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                raw TEXT
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS partial_fill_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id TEXT NOT NULL,
                symbol TEXT,
                filled_qty REAL NOT NULL DEFAULT 0,
                remaining_qty REAL NOT NULL DEFAULT 0,
                avg_fill_price REAL,
                event_at REAL NOT NULL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS paper_sessions (
                session_id TEXT PRIMARY KEY,
                started_at REAL NOT NULL,
                ended_at REAL,
                note TEXT,
                initial_equity REAL,
                final_equity REAL
            )
        """)
        # PAPER_REALISM: NOTE_1 additive metadata for human-labelled paper sessions.
        async with db.execute("PRAGMA table_info(paper_sessions)") as cursor:
            paper_session_columns = {row[1] for row in await cursor.fetchall()}
        if "label" not in paper_session_columns:
            await db.execute("ALTER TABLE paper_sessions ADD COLUMN label TEXT")
        if "updated_at" not in paper_session_columns:
            await db.execute("ALTER TABLE paper_sessions ADD COLUMN updated_at REAL")
        await db.commit()
    if migration_backup:
        logger.info("Trade DB migration backup created at %s", migration_backup)
    if archived_forced_unknown:
        logger.info("Archived %s stale forced-test unknown trades", archived_forced_unknown)
    logger.info(f"Database initialized at {DB_PATH}")


async def _backup_before_trade_column_migration(db: aiosqlite.Connection) -> Optional[str]:
    async with db.execute("PRAGMA table_info(trades)") as cursor:
        rows = await cursor.fetchall()
    existing = {row[1] for row in rows}
    missing = [column for column in TRADE_EXTRA_COLUMNS if column not in existing]
    if not missing or not os.path.exists(DB_PATH):
        return None

    os.makedirs(BACKUP_DIR, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup_path = os.path.join(BACKUP_DIR, f"trades-before-instrumentation-migration-{stamp}.db")
    shutil.copy2(DB_PATH, backup_path)
    logger.info("Trade DB missing instrumentation columns %s; backup created", ", ".join(missing))
    return backup_path


async def _ensure_trade_columns(db: aiosqlite.Connection) -> None:
    async with db.execute("PRAGMA table_info(trades)") as cursor:
        rows = await cursor.fetchall()
    existing = {row[1] for row in rows}
    for column, definition in TRADE_EXTRA_COLUMNS.items():
        if column not in existing:
            await db.execute(f"ALTER TABLE trades ADD COLUMN {column} {definition}")
    await db.execute(
        """
        UPDATE trades
        SET status = 'closed'
        WHERE outcome IN ('win', 'loss', 'cancelled')
          AND COALESCE(status, '') != 'closed'
        """
    )
    await db.execute(
        """
        UPDATE trades
        SET status = 'open'
        WHERE outcome NOT IN ('win', 'loss', 'cancelled')
          AND (status IS NULL OR TRIM(status) = '')
        """
    )
    await db.execute(
        """
        UPDATE trades
        SET closed_at = COALESCE(timestamp, 0) + COALESCE(duration_seconds, 0)
        WHERE outcome IN ('win', 'loss', 'cancelled')
          AND COALESCE(closed_at, 0) <= 0
        """
    )


async def _archive_forced_unknown_trades(db: aiosqlite.Connection) -> int:
    cursor = await db.execute(
        """
        UPDATE trades
        SET outcome = 'cancelled',
            status = 'closed',
            closed_at = CASE
                WHEN COALESCE(closed_at, 0) > 0 THEN closed_at
                ELSE COALESCE(timestamp, 0) + COALESCE(duration_seconds, 0)
            END,
            duration_seconds = CASE
                WHEN COALESCE(duration_seconds, 0) > 0 THEN duration_seconds
                ELSE 0
            END,
            reason = COALESCE(reason, '') || ?
        WHERE outcome = 'unknown'
          AND COALESCE(reason, '') LIKE ?
        """,
        (
            " | Archived stale forced test row; not a real open position",
            EXCLUDED_TRADE_REASON_PATTERNS[0],
        ),
    )
    return cursor.rowcount


async def insert_trade(trade: Dict[str, Any]) -> int:
    async with open_db() as db:
        cursor = await db.execute("""
            INSERT INTO trades (
                timestamp, symbol, action, side, entry_price, exit_price,
                size, leverage, pnl, pnl_pct, tp_price, sl_price,
                confidence, reason, indicators, outcome, duration_seconds, order_id,
                status, closed_at,
                entry_order_id, exit_order_id, entry_fee, exit_fee, fees, funding,
                exchange_realised_pnl, gross_pnl, fee_currency, close_source, exchange_raw,
                timeframe, stop_loss_price, take_profit_price, stop_loss_pct, take_profit_pct,
                estimated_fee_at_entry, estimated_fee_at_exit, spread_at_entry,
                signal_confidence, rr_at_entry, mfe_pct, mae_pct,
                max_price_during_trade, min_price_during_trade, exit_reason, hold_minutes,
                sl_atr_ratio_at_entry, sl_guard_triggered, sl_pct_original, fee_profile,
                expected_entry_price, slippage_bps,
                depth_source, fill_quality, session_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
            trade.get("status", "closed" if trade.get("outcome") in ("win", "loss", "cancelled") else "open"),
            trade.get("closed_at", 0),
            trade.get("entry_order_id"),
            trade.get("exit_order_id"),
            trade.get("entry_fee", 0),
            trade.get("exit_fee", 0),
            trade.get("fees", 0),
            trade.get("funding", 0),
            trade.get("exchange_realised_pnl", 0),
            trade.get("gross_pnl", 0),
            trade.get("fee_currency"),
            trade.get("close_source"),
            json.dumps(trade.get("exchange_raw", {})),
            trade.get("timeframe"),
            trade.get("stop_loss_price", trade.get("sl_price", 0)),
            trade.get("take_profit_price", trade.get("tp_price", 0)),
            trade.get("stop_loss_pct", 0),
            trade.get("take_profit_pct", 0),
            trade.get("estimated_fee_at_entry", 0),
            trade.get("estimated_fee_at_exit", 0),
            trade.get("spread_at_entry", 0),
            trade.get("signal_confidence", trade.get("confidence", 0)),
            trade.get("rr_at_entry", 0),
            trade.get("mfe_pct", 0),
            trade.get("mae_pct", 0),
            trade.get("max_price_during_trade", trade.get("entry_price", 0)),
            trade.get("min_price_during_trade", trade.get("entry_price", 0)),
            trade.get("exit_reason"),
            trade.get("hold_minutes", 0),
            trade.get("sl_atr_ratio_at_entry", 0),
            1 if trade.get("sl_guard_triggered") else 0,
            trade.get("sl_pct_original", 0),
            trade.get("fee_profile"),
            trade.get("expected_entry_price"),
            trade.get("slippage_bps"),
            trade.get("depth_source"),
            trade.get("fill_quality"),
            trade.get("session_id"),
        ))
        await db.commit()
        return cursor.lastrowid


async def create_paper_session(
    session_id: str,
    started_at: float,
    initial_equity: Optional[float],
    note: Optional[str] = None,
) -> None:
    async with open_db() as db:
        await db.execute(
            """
            INSERT OR REPLACE INTO paper_sessions (
                session_id, started_at, ended_at, note, label, initial_equity, final_equity, updated_at
            ) VALUES (?, ?, NULL, ?, NULL, ?, NULL, ?)
            """,
            (session_id, float(started_at), note, initial_equity, float(started_at)),
        )
        await db.commit()


async def close_paper_session(
    session_id: str,
    ended_at: float,
    final_equity: Optional[float],
) -> None:
    async with open_db() as db:
        await db.execute(
            """
            UPDATE paper_sessions
            SET ended_at = ?,
                final_equity = COALESCE(?, final_equity),
                updated_at = ?
            WHERE session_id = ?
            """,
            (float(ended_at), final_equity, float(ended_at), session_id),
        )
        await db.commit()


async def reopen_paper_session(session_id: str) -> None:
    async with open_db() as db:
        await db.execute(
            """
            UPDATE paper_sessions
            SET ended_at = NULL,
                updated_at = ?
            WHERE session_id = ?
            """,
            (time.time(), session_id),
        )
        await db.commit()


async def repair_open_paper_sessions(
    ended_at: float,
    final_equity: Optional[float] = None,
) -> int:
    async with open_db() as db:
        cursor = await db.execute(
            """
            UPDATE paper_sessions
            SET ended_at = ?,
                final_equity = COALESCE(final_equity, ?),
                updated_at = ?
            WHERE ended_at IS NULL
            """,
            (float(ended_at), final_equity, float(ended_at)),
        )
        await db.commit()
        return cursor.rowcount


async def get_paper_session(session_id: str) -> Optional[Dict[str, Any]]:
    async with open_db() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM paper_sessions WHERE session_id = ? LIMIT 1",
            (session_id,),
        ) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None


async def update_paper_session_metadata(
    session_id: str,
    *,
    note: Any = None,
    label: Any = None,
) -> Optional[Dict[str, Any]]:
    fields: List[str] = []
    params: List[Any] = []
    updated_at = time.time()

    # PAPER_REALISM: NOTE_1 persist editable note/label annotations for paper sessions.
    if note is not None:
        fields.append("note = ?")
        params.append(note)
    if label is not None:
        fields.append("label = ?")
        params.append(label)

    if not fields:
        return await get_paper_session(session_id)

    fields.append("updated_at = ?")
    params.append(updated_at)
    params.append(session_id)

    async with open_db() as db:
        await db.execute(
            f"UPDATE paper_sessions SET {', '.join(fields)} WHERE session_id = ?",
            params,
        )
        await db.commit()

    return await get_paper_session(session_id)


async def get_open_trade_by_order_id(order_id: str) -> Optional[Dict[str, Any]]:
    if not order_id:
        return None

    where, params = _trade_filter_clause()
    query = "SELECT * FROM trades"
    query += where
    query += " AND order_id = ? AND outcome = 'unknown' ORDER BY timestamp DESC LIMIT 1"
    params.append(order_id)

    async with open_db() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(query, params) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None


async def get_open_trades(symbol: Optional[str] = None) -> List[Dict[str, Any]]:
    query = "SELECT * FROM trades"
    where, params = _trade_filter_clause(symbol)
    query += where
    query += " AND outcome = 'unknown' ORDER BY timestamp ASC"

    async with open_db() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(query, params) as cursor:
            rows = await cursor.fetchall()
            return [_hydrate_trade_row(row) for row in rows]


async def update_trade_close(
    order_id: str,
    exit_price: float,
    pnl: float,
    pnl_pct: float,
    outcome: str,
    duration_seconds: float,
    reason_suffix: str,
    exit_order_id: Optional[str] = None,
    entry_fee: float = 0.0,
    exit_fee: float = 0.0,
    fees: float = 0.0,
    funding: float = 0.0,
    exchange_realised_pnl: float = 0.0,
    gross_pnl: float = 0.0,
    fee_currency: Optional[str] = None,
    close_source: Optional[str] = None,
    exchange_raw: Optional[Dict[str, Any]] = None,
    exit_reason: Optional[str] = None,
    hold_minutes: float = 0.0,
    max_price_during_trade: float = 0.0,
    min_price_during_trade: float = 0.0,
    mfe_pct: float = 0.0,
    mae_pct: float = 0.0,
) -> bool:
    if not order_id:
        return False

    async with open_db() as db:
        cursor = await db.execute(
            """
            UPDATE trades
            SET exit_price = ?,
                pnl = ?,
                pnl_pct = ?,
                outcome = ?,
                status = 'closed',
                closed_at = COALESCE(timestamp, 0) + ?,
                duration_seconds = ?,
                reason = COALESCE(reason, '') || ?,
                exit_order_id = ?,
                entry_fee = ?,
                exit_fee = ?,
                fees = ?,
                funding = ?,
                exchange_realised_pnl = ?,
                gross_pnl = ?,
                fee_currency = ?,
                close_source = ?,
                exchange_raw = ?,
                exit_reason = ?,
                hold_minutes = ?,
                max_price_during_trade = CASE
                    WHEN ? > 0 THEN ?
                    ELSE max_price_during_trade
                END,
                min_price_during_trade = CASE
                    WHEN ? > 0 THEN ?
                    ELSE min_price_during_trade
                END,
                mfe_pct = ?,
                mae_pct = ?
            WHERE order_id = ? AND outcome = 'unknown'
              AND id = (
                  SELECT id FROM trades
                  WHERE order_id = ? AND outcome = 'unknown'
                  ORDER BY timestamp DESC
                  LIMIT 1
              )
            """,
            (
                exit_price,
                pnl,
                pnl_pct,
                outcome,
                duration_seconds,
                duration_seconds,
                reason_suffix,
                exit_order_id,
                entry_fee,
                exit_fee,
                fees,
                funding,
                exchange_realised_pnl,
                gross_pnl,
                fee_currency,
                close_source,
                json.dumps(exchange_raw or {}),
                exit_reason,
                hold_minutes,
                max_price_during_trade,
                max_price_during_trade,
                min_price_during_trade,
                min_price_during_trade,
                mfe_pct,
                mae_pct,
                order_id,
                order_id,
            ),
        )
        await db.commit()
        return cursor.rowcount > 0


async def update_trade_close_by_id(
    trade_id: int,
    exit_price: float,
    pnl: float,
    pnl_pct: float,
    outcome: str,
    duration_seconds: float,
    reason_suffix: str,
    exit_order_id: Optional[str] = None,
    entry_fee: float = 0.0,
    exit_fee: float = 0.0,
    fees: float = 0.0,
    funding: float = 0.0,
    exchange_realised_pnl: float = 0.0,
    gross_pnl: float = 0.0,
    fee_currency: Optional[str] = None,
    close_source: Optional[str] = None,
    exchange_raw: Optional[Dict[str, Any]] = None,
    exit_reason: Optional[str] = None,
    hold_minutes: float = 0.0,
    max_price_during_trade: float = 0.0,
    min_price_during_trade: float = 0.0,
    mfe_pct: float = 0.0,
    mae_pct: float = 0.0,
) -> bool:
    if not trade_id:
        return False

    async with open_db() as db:
        cursor = await db.execute(
            """
            UPDATE trades
            SET exit_price = ?,
                pnl = ?,
                pnl_pct = ?,
                outcome = ?,
                status = 'closed',
                closed_at = COALESCE(timestamp, 0) + ?,
                duration_seconds = ?,
                reason = COALESCE(reason, '') || ?,
                exit_order_id = ?,
                entry_fee = ?,
                exit_fee = ?,
                fees = ?,
                funding = ?,
                exchange_realised_pnl = ?,
                gross_pnl = ?,
                fee_currency = ?,
                close_source = ?,
                exchange_raw = ?,
                exit_reason = ?,
                hold_minutes = ?,
                max_price_during_trade = CASE
                    WHEN ? > 0 THEN ?
                    ELSE max_price_during_trade
                END,
                min_price_during_trade = CASE
                    WHEN ? > 0 THEN ?
                    ELSE min_price_during_trade
                END,
                mfe_pct = ?,
                mae_pct = ?
            WHERE id = ? AND outcome = 'unknown'
            """,
            (
                exit_price,
                pnl,
                pnl_pct,
                outcome,
                duration_seconds,
                duration_seconds,
                reason_suffix,
                exit_order_id,
                entry_fee,
                exit_fee,
                fees,
                funding,
                exchange_realised_pnl,
                gross_pnl,
                fee_currency,
                close_source,
                json.dumps(exchange_raw or {}),
                exit_reason,
                hold_minutes,
                max_price_during_trade,
                max_price_during_trade,
                min_price_during_trade,
                min_price_during_trade,
                mfe_pct,
                mae_pct,
                trade_id,
            ),
        )
        await db.commit()
        return cursor.rowcount > 0


async def update_trade_market_extremes_by_id(
    trade_id: int,
    mark_price: float,
) -> bool:
    if not trade_id or mark_price <= 0:
        return False

    async with open_db() as db:
        cursor = await db.execute(
            """
            UPDATE trades
            SET max_price_during_trade = CASE
                    WHEN COALESCE(max_price_during_trade, 0) <= 0 THEN ?
                    ELSE max(max_price_during_trade, ?)
                END,
                min_price_during_trade = CASE
                    WHEN COALESCE(min_price_during_trade, 0) <= 0 THEN ?
                    ELSE min(min_price_during_trade, ?)
                END
            WHERE id = ? AND outcome = 'unknown'
            """,
            (mark_price, mark_price, mark_price, mark_price, trade_id),
        )
        await db.commit()
        return cursor.rowcount > 0


async def get_trades_pending_post_close_analysis(
    limit: int = 20,
    min_age_seconds: float = 900.0,
    include_missing_ai_analysis: bool = False,
) -> List[Dict[str, Any]]:
    now = time.time()
    excluded_clauses = [
        "COALESCE(reason, '') NOT LIKE ?" for _ in EXCLUDED_TRADE_REASON_PATTERNS
    ]
    excluded_clauses.extend(
        "COALESCE(order_id, '') NOT LIKE ?" for _ in EXCLUDED_TRADE_ORDER_PATTERNS
    )
    excluded_params = list(EXCLUDED_TRADE_REASON_PATTERNS) + list(EXCLUDED_TRADE_ORDER_PATTERNS)
    excluded_filter = f" AND {' AND '.join(excluded_clauses)}" if excluded_clauses else ""
    missing_ai_clause = """
          OR (
            COALESCE(post_close_analyzed_at, 0) > 0
            AND (
              post_close_ai_analysis IS NULL
              OR TRIM(COALESCE(post_close_ai_analysis, '')) = ''
              OR TRIM(COALESCE(post_close_ai_analysis, '')) = '{}'
            )
          )
    """ if include_missing_ai_analysis else ""
    query = f"""
        SELECT * FROM trades
        WHERE outcome IN ('win', 'loss')
          {excluded_filter}
          AND {_closed_trade_quality_clause()}
          AND (
            COALESCE(post_close_analyzed_at, 0) = 0
            {missing_ai_clause}
          )
          AND COALESCE(timestamp, 0) + COALESCE(duration_seconds, 0) <= ?
        ORDER BY timestamp ASC
        LIMIT ?
    """
    async with open_db() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            query,
            (*excluded_params, now - min_age_seconds, limit),
        ) as cursor:
            rows = await cursor.fetchall()
            result = []
            for row in rows:
                d = dict(row)
                d["trade_id"] = d.get("id")
                try:
                    d["indicators"] = json.loads(d.get("indicators") or "{}")
                except Exception:
                    d["indicators"] = {}
                try:
                    d["exchange_raw"] = json.loads(d.get("exchange_raw") or "{}")
                except Exception:
                    d["exchange_raw"] = {}
                try:
                    d["post_close_ai_analysis"] = json.loads(d.get("post_close_ai_analysis") or "{}")
                except Exception:
                    d["post_close_ai_analysis"] = {}
                result.append(d)
            return result


async def update_trade_post_close_analysis(
    trade_id: int,
    window_seconds: float,
    max_favorable_pct: float,
    max_adverse_pct: float,
    would_hit_tp: bool,
    entry_timing_issue: bool,
    note: str = "",
    ai_analysis: Optional[Dict[str, Any]] = None,
) -> bool:
    async with open_db() as db:
        cursor = await db.execute(
            """
            UPDATE trades
            SET post_close_analyzed_at = ?,
                post_close_window_seconds = ?,
                post_close_max_favorable_pct = ?,
                post_close_max_adverse_pct = ?,
                post_close_would_hit_tp = ?,
                post_close_entry_timing_issue = ?,
                post_close_ai_analysis = ?,
                reason = COALESCE(reason, '') || ?
            WHERE id = ?
            """,
            (
                time.time(),
                window_seconds,
                max_favorable_pct,
                max_adverse_pct,
                1 if would_hit_tp else 0,
                1 if entry_timing_issue else 0,
                json.dumps(ai_analysis or {}),
                note,
                trade_id,
            ),
        )
        await db.commit()
        return cursor.rowcount > 0


async def get_trades(limit: int = 100, symbol: Optional[str] = None) -> List[Dict[str, Any]]:
    query = "SELECT * FROM trades"
    where, params = _trade_filter_clause(symbol)
    query += where
    query += f" AND {_closed_trade_quality_clause(include_open_rows=True)}"
    query += " ORDER BY timestamp DESC LIMIT ?"
    params.append(limit)

    async with open_db() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(query, params) as cursor:
            rows = await cursor.fetchall()
            return [_hydrate_trade_row(row) for row in rows]


async def get_closed_trades(limit: Optional[int] = None, symbol: Optional[str] = None) -> List[Dict[str, Any]]:
    query = "SELECT * FROM trades"
    where, params = _trade_filter_clause(symbol)
    query += where
    query += " AND outcome IN ('win', 'loss')"
    query += f" AND {_closed_trade_quality_clause()}"
    query += " ORDER BY timestamp ASC"
    if limit is not None:
        query += " LIMIT ?"
        params.append(limit)

    async with open_db() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(query, params) as cursor:
            rows = await cursor.fetchall()
            return [_hydrate_trade_row(row) for row in rows]


async def count_closed_trades_after_id(min_trade_id: int, symbol: Optional[str] = None) -> int:
    query = "SELECT COUNT(*) FROM trades"
    where, params = _trade_filter_clause(symbol)
    query += where
    query += " AND id > ? AND status = 'closed' AND outcome IN ('win', 'loss')"
    query += f" AND {_closed_trade_quality_clause()}"
    params.append(int(min_trade_id or 0))

    async with open_db() as db:
        async with db.execute(query, params) as cursor:
            row = await cursor.fetchone()
            return int(row[0] or 0)


async def get_metrics(symbol: Optional[str] = None) -> Dict[str, Any]:
    query = "SELECT COALESCE(NULLIF(closed_at, 0), timestamp) AS event_time, pnl, outcome, gross_pnl, fees FROM trades"
    where, params = _trade_filter_clause(symbol)
    query += where
    query += f" AND {_closed_trade_quality_clause(include_open_rows=True)}"
    query += " ORDER BY event_time ASC"
    raw_where = " WHERE symbol = ?" if symbol else ""
    raw_params: List[Any] = [symbol] if symbol else []

    async with open_db() as db:
        async with db.execute(query, params) as cursor:
            rows = await cursor.fetchall()
        async with db.execute(
            f"""
            SELECT
                COUNT(*) AS raw_trade_count,
                SUM(CASE WHEN outcome IN ('win', 'loss') THEN 1 ELSE 0 END) AS raw_closed_trade_count,
                SUM(CASE WHEN outcome = 'unknown' THEN 1 ELSE 0 END) AS raw_open_trade_count,
                SUM(
                    CASE
                        WHEN outcome = 'unknown'
                        AND COALESCE(reason, '') NOT LIKE ?
                        THEN 1 ELSE 0
                    END
                ) AS raw_valid_open_trade_count,
                SUM(
                    CASE
                        WHEN outcome = 'unknown'
                        AND COALESCE(reason, '') LIKE ?
                        THEN 1 ELSE 0
                    END
                ) AS raw_forced_open_trade_count,
                SUM(CASE WHEN COALESCE(reason, '') LIKE ? THEN 1 ELSE 0 END) AS forced_trade_count,
                SUM(
                    CASE
                        WHEN outcome IN ('win', 'loss')
                        AND COALESCE(reason, '') NOT LIKE ?
                        AND NOT ({_closed_trade_quality_clause()})
                        THEN 1 ELSE 0
                    END
                ) AS quality_excluded_closed_count
            FROM trades
            {raw_where}
            """,
            [
                EXCLUDED_TRADE_REASON_PATTERNS[0],
                EXCLUDED_TRADE_REASON_PATTERNS[0],
                EXCLUDED_TRADE_REASON_PATTERNS[0],
                EXCLUDED_TRADE_REASON_PATTERNS[0],
                *raw_params,
            ],
        ) as cursor:
            raw_row = await cursor.fetchone()

    raw_trade_count = int((raw_row[0] if raw_row else 0) or 0)
    raw_closed_trade_count = int((raw_row[1] if raw_row else 0) or 0)
    raw_open_trade_count = int((raw_row[2] if raw_row else 0) or 0)
    raw_valid_open_trade_count = int((raw_row[3] if raw_row else 0) or 0)
    raw_forced_open_trade_count = int((raw_row[4] if raw_row else 0) or 0)
    forced_trade_count = int((raw_row[5] if raw_row else 0) or 0)
    quality_excluded_closed_count = int((raw_row[6] if raw_row else 0) or 0)

    if not rows:
        return {
            "total_pnl": 0.0,
            "net_pnl": 0.0,
            "gross_pnl": 0.0,
            "fees": 0.0,
            "profit_factor": 0.0,
            "win_rate": 0.0,
            "trade_count": 0,
            "open_trade_count": 0,
            "wins": 0,
            "losses": 0,
            "avg_win_pnl": 0.0,
            "avg_loss_pnl": 0.0,
            "max_drawdown": 0.0,
            "recent_count": 0,
            "raw_trade_count": raw_trade_count,
            "raw_closed_trade_count": raw_closed_trade_count,
            "raw_open_trade_count": raw_open_trade_count,
            "raw_valid_open_trade_count": raw_valid_open_trade_count,
            "raw_forced_open_trade_count": raw_forced_open_trade_count,
            "training_trade_count": 0,
            "excluded_trade_count": raw_trade_count,
            "forced_trade_count": forced_trade_count,
            "quality_excluded_closed_count": quality_excluded_closed_count,
        }

    closed_rows = [row for row in rows if row[2] in ("win", "loss")]
    pnls = [row[1] or 0.0 for row in closed_rows]
    gross_pnls = [row[3] or 0.0 for row in closed_rows]
    fees = [row[4] or 0.0 for row in closed_rows]
    outcomes = [row[2] for row in closed_rows]
    win_pnls = [p for p, outcome in zip(pnls, outcomes) if outcome == "win"]
    loss_pnls = [p for p, outcome in zip(pnls, outcomes) if outcome == "loss"]
    gross_profit = sum(p for p in pnls if p > 0)
    gross_loss = abs(sum(p for p in pnls if p < 0))

    wins = sum(1 for o in outcomes if o == "win")
    losses = sum(1 for o in outcomes if o == "loss")
    total = len(closed_rows)
    open_trade_count = sum(1 for row in rows if row[2] == "unknown")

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
        "net_pnl": round(sum(pnls), 4),
        "gross_pnl": round(sum(gross_pnls), 4),
        "fees": round(sum(fees), 4),
        "profit_factor": round(gross_profit / gross_loss, 4) if gross_loss > 0 else 0.0,
        "win_rate": round(wins / total, 4) if total > 0 else 0.0,
        "trade_count": total,
        "open_trade_count": open_trade_count,
        "wins": wins,
        "losses": losses,
        "avg_win_pnl": round(sum(win_pnls) / len(win_pnls), 4) if win_pnls else 0.0,
        "avg_loss_pnl": round(sum(loss_pnls) / len(loss_pnls), 4) if loss_pnls else 0.0,
        "max_drawdown": round(max_dd, 4),
        "recent_count": min(total, 10),
        "raw_trade_count": raw_trade_count,
        "raw_closed_trade_count": raw_closed_trade_count,
        "raw_open_trade_count": raw_open_trade_count,
        "raw_valid_open_trade_count": raw_valid_open_trade_count,
        "raw_forced_open_trade_count": raw_forced_open_trade_count,
        "training_trade_count": total,
        "excluded_trade_count": max(0, raw_trade_count - len(rows)),
        "forced_trade_count": forced_trade_count,
        "quality_excluded_closed_count": quality_excluded_closed_count,
    }


async def get_equity_curve(limit: int = 200, symbol: Optional[str] = None) -> List[Dict[str, Any]]:
    query = "SELECT COALESCE(NULLIF(closed_at, 0), timestamp) AS event_time, pnl FROM trades"
    where, params = _trade_filter_clause(symbol)
    query += where
    query += " AND outcome IN ('win', 'loss')"
    query += f" AND {_closed_trade_quality_clause()}"
    query += " ORDER BY event_time ASC"

    async with open_db() as db:
        async with db.execute(query, params) as cursor:
            rows = await cursor.fetchall()

    curve = []
    cumulative = 0.0
    for ts, pnl in rows:
        cumulative += pnl or 0.0
        curve.append({"timestamp": ts, "equity": round(cumulative, 4)})
    return curve[-limit:] if limit > 0 else curve


async def get_training_data(min_samples: int = 10) -> Optional[List[Dict[str, Any]]]:
    excluded_clauses = [
        "COALESCE(reason, '') NOT LIKE ?" for _ in EXCLUDED_TRADE_REASON_PATTERNS
    ]
    excluded_clauses.extend(
        "COALESCE(order_id, '') NOT LIKE ?" for _ in EXCLUDED_TRADE_ORDER_PATTERNS
    )
    excluded_clause = " AND ".join(excluded_clauses)
    excluded_params = list(EXCLUDED_TRADE_REASON_PATTERNS) + list(EXCLUDED_TRADE_ORDER_PATTERNS)
    async with open_db() as db:
        async with db.execute(
            f"""
            SELECT indicators, outcome FROM trades
            WHERE outcome IN ('win', 'loss')
              AND {excluded_clause}
              AND {_closed_trade_quality_clause()}
            ORDER BY timestamp ASC
            """,
            excluded_params,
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


async def get_training_summary() -> Dict[str, int]:
    excluded_clauses = [
        "COALESCE(reason, '') NOT LIKE ?" for _ in EXCLUDED_TRADE_REASON_PATTERNS
    ]
    excluded_clauses.extend(
        "COALESCE(order_id, '') NOT LIKE ?" for _ in EXCLUDED_TRADE_ORDER_PATTERNS
    )
    excluded_clause = " AND ".join(excluded_clauses)
    excluded_params = list(EXCLUDED_TRADE_REASON_PATTERNS) + list(EXCLUDED_TRADE_ORDER_PATTERNS)
    async with open_db() as db:
        async with db.execute(
            f"""
            SELECT outcome, COUNT(*)
            FROM trades
            WHERE {excluded_clause}
              AND {_closed_trade_quality_clause(include_open_rows=True)}
            GROUP BY outcome
            """,
            excluded_params,
        ) as cursor:
            rows = await cursor.fetchall()

    summary = {"win": 0, "loss": 0, "unknown": 0}
    for outcome, count in rows:
        if outcome in summary:
            summary[outcome] = int(count)
    summary["closed"] = summary["win"] + summary["loss"]
    return summary


async def save_agent_param(key: str, value: Any) -> None:
    async with open_db() as db:
        await db.execute("""
            INSERT OR REPLACE INTO agent_params (key, value, updated_at)
            VALUES (?, ?, ?)
        """, (key, json.dumps(value), time.time()))
        await db.commit()


async def load_agent_param(key: str, default: Any = None) -> Any:
    async with open_db() as db:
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


# PAPER_REALISM: FIX_2 / FIX_7 / FIX_10 persistence helpers
async def insert_funding_event(
    position_id: str,
    symbol: str,
    funding_rate: float,
    notional: float,
    payment: float,
    applied_at: float,
) -> int:
    async with open_db() as db:
        cursor = await db.execute(
            """
            INSERT INTO funding_events (
                position_id, symbol, funding_rate, notional, payment, applied_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (position_id, symbol, funding_rate, notional, payment, applied_at),
        )
        await db.commit()
        return cursor.lastrowid


async def list_funding_events(position_id: Optional[str] = None) -> List[Dict[str, Any]]:
    query = "SELECT * FROM funding_events"
    params: List[Any] = []
    if position_id:
        query += " WHERE position_id = ?"
        params.append(position_id)
    query += " ORDER BY applied_at ASC"
    async with open_db() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(query, params) as cursor:
            rows = await cursor.fetchall()
            return [dict(row) for row in rows]


async def insert_liquidation_event(event: Dict[str, Any]) -> int:
    async with open_db() as db:
        cursor = await db.execute(
            """
            INSERT INTO liquidation_events (
                position_id, symbol, side, qty, mark_price, notional,
                maintenance_margin, margin_ratio, liquidation_fee,
                realised_pnl, applied_at, raw
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event.get("position_id"),
                event.get("symbol"),
                event.get("side"),
                event.get("qty", 0.0),
                event.get("mark_price", 0.0),
                event.get("notional", 0.0),
                event.get("maintenance_margin", 0.0),
                event.get("margin_ratio", 0.0),
                event.get("liquidation_fee", 0.0),
                event.get("realised_pnl", 0.0),
                event.get("applied_at", time.time()),
                json.dumps(event.get("raw", {})),
            ),
        )
        await db.commit()
        return cursor.lastrowid


async def insert_partial_fill_event(event: Dict[str, Any]) -> int:
    # PAPER_REALISM: EQA_2 persist partial-fill lifecycle events for execution analytics.
    async with open_db() as db:
        cursor = await db.execute(
            """
            INSERT INTO partial_fill_events (
                order_id, symbol, filled_qty, remaining_qty, avg_fill_price, event_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                event.get("order_id"),
                event.get("symbol"),
                float(event.get("filled_qty", 0.0) or 0.0),
                float(event.get("remaining_qty", 0.0) or 0.0),
                float(event.get("avg_fill_price", 0.0) or 0.0),
                float(event.get("timestamp", time.time()) or time.time()),
            ),
        )
        await db.commit()
        return cursor.lastrowid


async def get_partial_fill_counts(order_ids: List[str]) -> Dict[str, int]:
    if not order_ids:
        return {}
    placeholders = ",".join("?" for _ in order_ids)
    query = f"""
        SELECT order_id, COUNT(*) AS cnt
        FROM partial_fill_events
        WHERE order_id IN ({placeholders})
        GROUP BY order_id
    """
    async with open_db() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(query, order_ids) as cursor:
            rows = await cursor.fetchall()
            return {str(row["order_id"]): int(row["cnt"] or 0) for row in rows}


async def upsert_paper_order(order: Dict[str, Any]) -> None:
    order_id = str(order.get("orderId") or order.get("order_id") or "")
    if not order_id:
        return
    now = float(order.get("updatedAt") or time.time())
    async with open_db() as db:
        await db.execute(
            """
            INSERT INTO paper_orders (
                order_id, symbol, state, order_type, side, price, stop_price,
                orig_qty, filled_qty, avg_fill_price, open_type, leverage,
                created_at, updated_at, raw
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(order_id) DO UPDATE SET
                symbol=excluded.symbol,
                state=excluded.state,
                order_type=excluded.order_type,
                side=excluded.side,
                price=excluded.price,
                stop_price=excluded.stop_price,
                orig_qty=excluded.orig_qty,
                filled_qty=excluded.filled_qty,
                avg_fill_price=excluded.avg_fill_price,
                open_type=excluded.open_type,
                leverage=excluded.leverage,
                updated_at=excluded.updated_at,
                raw=excluded.raw
            """,
            (
                order_id,
                order.get("symbol", ""),
                int(order.get("state", 1) or 1),
                str(order.get("order_type") or ""),
                int(order.get("side", 0) or 0),
                order.get("price"),
                order.get("stop_price"),
                float(order.get("orig_qty", 0.0) or 0.0),
                float(order.get("filled_qty", 0.0) or 0.0),
                float(order.get("avg_fill_price", 0.0) or 0.0),
                order.get("open_type"),
                order.get("leverage"),
                float(order.get("createdAt") or order.get("created_at") or now),
                now,
                json.dumps(order.get("raw", {})),
            ),
        )
        await db.commit()


async def load_paper_orders(states: Optional[List[int]] = None) -> List[Dict[str, Any]]:
    async with open_db() as db:
        db.row_factory = aiosqlite.Row
        query = "SELECT * FROM paper_orders"
        params: List[Any] = []
        if states:
            placeholders = ",".join("?" for _ in states)
            query += f" WHERE state IN ({placeholders})"
            params.extend(int(state) for state in states)
        query += " ORDER BY created_at ASC"
        async with db.execute(query, params) as cursor:
            rows = await cursor.fetchall()
            result = []
            for row in rows:
                d = dict(row)
                try:
                    d["raw"] = json.loads(d.get("raw") or "{}")
                except Exception:
                    d["raw"] = {}
                result.append(d)
            return result


async def load_active_paper_orders() -> List[Dict[str, Any]]:
    return await load_paper_orders(states=[1, 2])
