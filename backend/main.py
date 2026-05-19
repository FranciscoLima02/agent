"""
main.py — FastAPI backend for the crypto futures trading system.
"""

import asyncio
import logging
import os
import sys
import time
from logging.handlers import RotatingFileHandler
from contextlib import asynccontextmanager
from typing import Optional, Set, Dict, Any, List

import uvicorn
import aiosqlite
from fastapi import Depends, FastAPI, Header, WebSocket, WebSocketDisconnect, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

# Ensure backend root is on path
sys.path.insert(0, os.path.dirname(__file__))

from config import effective_max_open_positions, get_active_fee_profile, settings
from db.database import DB_PATH, get_partial_fill_counts, get_paper_session, init_db, get_metrics, get_trades, get_equity_curve, get_training_summary, update_paper_session_metadata
from exchange.mexc_futures_client import MexcFuturesClient, PaperTradingClient
from exchange.mexc_ws_feed import MexcWsFeed
from agents.orchestrator import Orchestrator

LOG_FILE = os.environ.get("BOT_LOG_FILE", "backend/backend.log")
existing_formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")

logging.basicConfig(
    level=logging.INFO,
    handlers=[logging.StreamHandler()],
)
for handler in logging.getLogger().handlers:
    handler.setFormatter(existing_formatter)

file_handler = RotatingFileHandler(
    LOG_FILE,
    maxBytes=10 * 1024 * 1024,
    backupCount=3,
    encoding="utf-8",
)
file_handler.setLevel(logging.DEBUG)
file_handler.setFormatter(existing_formatter)
logging.getLogger().addHandler(file_handler)

logger = logging.getLogger(__name__)

# ── Globals ───────────────────────────────────────────────────────────────────
orchestrator: Orchestrator = None
orchestrator_task: Optional[asyncio.Task] = None
ws_clients: Set[WebSocket] = set()


class AgentChatRequest(BaseModel):
    message: str
    symbol: Optional[str] = None


class PaperSessionUpdateRequest(BaseModel):
    note: Optional[str] = None
    label: Optional[str] = None


async def verify_agent_api_token(authorization: Optional[str] = Header(default=None)) -> None:
    token = (settings.agent_api_token or "").strip()
    if not token:
        raise HTTPException(
            status_code=503,
            detail="AGENT_API_TOKEN is not configured; external agent API is disabled",
        )

    expected = f"Bearer {token}"
    if authorization != expected:
        raise HTTPException(status_code=401, detail="Invalid or missing agent API token")


def _format_money(value: Any) -> str:
    try:
        return f"{float(value):.4f}"
    except Exception:
        return "0.0000"


def _latest_trade_summary(trades: List[Dict[str, Any]]) -> str:
    if not trades:
        return "There are no valid recorded trades yet. Old forced test trades are excluded from metrics and feed."
    trade = trades[0]
    return (
        f"Latest valid trade: {trade.get('action', 'unknown')} {trade.get('symbol', '')} "
        f"at {_format_money(trade.get('entry_price'))}, size {_format_money(trade.get('size'))}, "
        f"PnL {_format_money(trade.get('pnl'))} USDT. Reason: {trade.get('reason') or 'n/a'}."
    )


def _compact_trade_for_dashboard(trade: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": trade.get("id"),
        "trade_id": trade.get("trade_id"),
        "symbol": trade.get("symbol"),
        "side": trade.get("side"),
        "action": trade.get("action"),
        "status": trade.get("status"),
        "outcome": trade.get("outcome"),
        "entry_price": trade.get("entry_price"),
        "exit_price": trade.get("exit_price"),
        "size": trade.get("size"),
        "leverage": trade.get("leverage"),
        "pnl": trade.get("pnl"),
        "pnl_pct": trade.get("pnl_pct"),
        "gross_pnl": trade.get("gross_pnl"),
        "fees": trade.get("fees"),
        "net_pnl": trade.get("net_pnl"),
        "tp_price": trade.get("tp_price"),
        "sl_price": trade.get("sl_price"),
        "confidence": trade.get("confidence"),
        "signal_confidence": trade.get("signal_confidence"),
        "rr_at_entry": trade.get("rr_at_entry"),
        "sl_atr_ratio_at_entry": trade.get("sl_atr_ratio_at_entry"),
        "sl_guard_triggered": trade.get("sl_guard_triggered"),
        "exit_reason": trade.get("exit_reason"),
        "hold_minutes": trade.get("hold_minutes"),
        "duration_seconds": trade.get("duration_seconds"),
        "post_close_would_hit_tp": trade.get("post_close_would_hit_tp"),
        "order_id": trade.get("order_id"),
        "entry_order_id": trade.get("entry_order_id"),
        "created_at": trade.get("created_at"),
        "closed_at": trade.get("closed_at"),
        "timestamp": trade.get("timestamp"),
    }


async def _build_live_state_summary() -> Dict[str, Any]:
    """Small state payload for polling and WS init.

    The full orchestrator state is too large for the browser process because it
    includes every symbol state, a full equity curve, and large trade history.
    """
    if orchestrator is None:
        return {
            "running": False,
            "agent_running": False,
            "cycle_count": 0,
            "last_cycle_time": None,
            "last_error": None,
            "halt_trading": False,
            "risk_flags": [],
            "paper_trading": settings.paper_trading,
            "metrics": {},
            "recent_trades": [],
            "positions": [],
            "decisions": [],
        }

    metrics = await orchestrator.get_metrics_with_live_context()
    positions = await orchestrator.client.get_positions()
    recent_trades = await get_trades(limit=20)

    compact_trades = [_compact_trade_for_dashboard(trade) for trade in recent_trades]

    return {
        "running": bool(orchestrator.running),
        "agent_running": bool(orchestrator.running),
        "cycle_count": orchestrator.cycle_count,
        "last_cycle_time": orchestrator.last_cycle_time,
        "last_error": orchestrator.last_error,
        "halt_trading": orchestrator.halt_trading,
        "risk_flags": orchestrator.risk_flags,
        "paper_trading": settings.paper_trading,
        "metrics": metrics,
        "recent_trades": compact_trades,
        "positions": await orchestrator._positions_to_dict(positions),
        "decisions": [],
        "session_id": getattr(orchestrator, "session_id", None),
    }


def _build_state_poll_summary() -> Dict[str, Any]:
    if orchestrator is None:
        return {"running": False, "agent_running": False}
    return {
        "running": bool(orchestrator.running),
        "agent_running": bool(orchestrator.running),
        "cycle_count": orchestrator.cycle_count,
        "last_cycle_time": orchestrator.last_cycle_time,
        "last_error": orchestrator.last_error,
        "halt_trading": orchestrator.halt_trading,
        "risk_flags": orchestrator.risk_flags,
        "session_id": getattr(orchestrator, "session_id", None),
    }


def _explain_symbol_state(symbol: str, state: Dict[str, Any], metrics: Dict[str, Any], trades: List[Dict[str, Any]]) -> str:
    status = state.get("status") or "idle"
    signal = state.get("signal")
    decision = state.get("decision")
    market = state.get("market") or {}
    positions = state.get("positions") or []

    lines = [
        f"For {symbol}, current status is `{status}`.",
        f"Account metrics currently show {metrics.get('trade_count', 0)} valid trades, "
        f"total PnL {_format_money(metrics.get('total_pnl'))} USDT, win rate {float(metrics.get('win_rate', 0) or 0) * 100:.1f}%.",
    ]

    if market:
        lines.append(
            f"Last market snapshot: price {_format_money(market.get('price'))}, "
            f"24h change {_format_money(market.get('change_24h'))}, "
            f"24h volume {_format_money(market.get('volume_24h'))}."
        )

    if signal:
        reasons = signal.get("reasons") or []
        lines.append(
            f"Signal is `{signal.get('signal', 'unknown')}` with bullish "
            f"{float(signal.get('bullish_score', 0) or 0) * 100:.1f}% and bearish "
            f"{float(signal.get('bearish_score', 0) or 0) * 100:.1f}%. "
            f"Expected value estimate is {_format_money(signal.get('expected_value'))}."
        )
        if reasons:
            lines.append("Main signal reasons: " + "; ".join(str(r) for r in reasons[:5]) + ".")
    else:
        lines.append("No completed signal snapshot is available for this symbol yet.")

    if decision:
        lines.append(
            f"Decision agent chose `{decision.get('action', 'hold')}` at "
            f"{float(decision.get('confidence', 0) or 0) * 100:.1f}% confidence. "
            f"Reason: {decision.get('reason') or 'n/a'}."
        )
    else:
        lines.append("Decision agent has not produced a trade decision for this symbol in the current run.")

    if positions:
        pos_bits = []
        for pos in positions[:3]:
            pos_bits.append(
                f"{pos.get('side')} {pos.get('symbol')} size {_format_money(pos.get('vol'))} "
                f"entry {_format_money(pos.get('avg_price'))} PnL {_format_money(pos.get('unrealised_pnl'))}"
            )
        lines.append("Open positions: " + "; ".join(pos_bits) + ".")
    else:
        lines.append("There are no open positions for this symbol.")

    if status in ("neutral", "filtered", "hold", "vetoed"):
        lines.append(
            "So the agent did not trade because the signal/decision/risk gates did not all approve a directional setup."
        )
    elif status == "executed":
        lines.append("The agent traded because signal, decision, risk sizing, and execution all passed.")
    elif status == "error":
        lines.append(f"The symbol cycle hit an error: {state.get('last_error') or 'unknown error'}.")

    lines.append(_latest_trade_summary(trades))
    return "\n".join(lines)


def _answer_agent_chat(message: str, symbol: str, full_state: Dict[str, Any]) -> str:
    lower = message.lower()
    metrics = full_state.get("metrics") or {}
    trades = full_state.get("recent_trades") or []
    symbol_states = full_state.get("symbol_states") or {}
    state = symbol_states.get(symbol) or {}

    if "real" in lower or "live" in lower or "money" in lower:
        return (
            _explain_symbol_state(symbol, state, metrics, trades)
            + "\n\nLive money is currently protected by two switches: PAPER_TRADING must be false "
            "and ALLOW_LIVE_TRADING must be true. This chat can explain decisions but cannot place orders."
        )

    if "fake" in lower or "forced" in lower:
        return (
            "Forced trades are removed from the execution path. Existing old forced-test rows are excluded "
            "from the normal trade feed, metrics, equity curve, and training data. "
            "They can still exist inside SQLite unless you explicitly approve deleting local history."
        )

    return _explain_symbol_state(symbol, state, metrics, trades)


async def _validate_live_trading_readiness() -> None:
    if not settings.allow_live_trading:
        raise RuntimeError(
            "LIVE TRADING BLOCKED: set ALLOW_LIVE_TRADING=true together with PAPER_TRADING=false"
        )

    if not settings.mexc_api_key or not settings.mexc_api_secret:
        raise RuntimeError("LIVE TRADING BLOCKED: MEXC_API_KEY and MEXC_API_SECRET are required")

    summary = await get_training_summary()
    closed = int(summary.get("closed", 0))
    wins = int(summary.get("win", 0))
    win_rate = wins / closed if closed else 0.0

    if closed < settings.live_min_closed_trades:
        raise RuntimeError(
            "LIVE TRADING BLOCKED: forward-test history is too small "
            f"({closed}/{settings.live_min_closed_trades} closed trades)"
        )

    if win_rate < settings.live_min_win_rate:
        raise RuntimeError(
            "LIVE TRADING BLOCKED: win rate below live threshold "
            f"({win_rate:.2%} < {settings.live_min_win_rate:.2%})"
        )


def _readiness_check(
    name: str,
    ok: bool,
    detail: str,
    severity: str = "blocker",
) -> Dict[str, Any]:
    return {
        "name": name,
        "ok": bool(ok),
        "severity": severity,
        "detail": detail,
    }


async def _build_readiness_report() -> Dict[str, Any]:
    metrics = await get_metrics()
    training = await get_training_summary()
    checks: List[Dict[str, Any]] = []
    provider = (settings.llm_provider or "disabled").strip().lower()

    state: Dict[str, Any] = {}
    reconciliation: Dict[str, Any] = {}
    position_count = 0
    symbols_count = 0
    running = False
    halt_trading = False
    risk_flags: List[str] = []

    if orchestrator is not None:
        state = await orchestrator.get_full_state()
        reconciliation = state.get("last_reconciliation") or {}
        position_count = len(state.get("positions") or [])
        symbols_count = len(state.get("symbols") or [])
        running = bool(state.get("running"))
        halt_trading = bool(state.get("halt_trading"))
        risk_flags = list(state.get("risk_flags") or [])

    checks.extend([
        _readiness_check(
            "paper_mode_enabled",
            settings.paper_trading and not settings.allow_live_trading,
            "PAPER_TRADING must stay true and ALLOW_LIVE_TRADING must stay false for production-paper.",
        ),
        _readiness_check(
            "orchestrator_running",
            orchestrator is not None and running,
            "The orchestrator background loop must be running.",
        ),
        _readiness_check(
            "symbols_loaded",
            symbols_count > 0,
            f"{symbols_count} symbols are loaded for scanning.",
        ),
        _readiness_check(
            "decision_engine_enabled",
            provider in {"disabled", "openai", "local", "ollama"} and settings.kronos_enabled,
            (
                f"LLM_PROVIDER is '{provider}'. Kronos is "
                f"{'enabled' if settings.kronos_enabled else 'disabled'}."
            ),
        ),
        _readiness_check(
            "llm_credentials",
            provider != "openai" or bool(settings.openai_api_key.strip()),
            "OpenAI provider requires OPENAI_API_KEY. Disabled/local providers do not use OpenAI credentials.",
        ),
        _readiness_check(
            "post_close_learning",
            settings.post_close_analysis_enabled,
            (
                "Post-close analysis is enabled. "
                f"OpenAI trade-learning is {'enabled' if settings.post_close_openai_learning_enabled else 'disabled'}."
            ),
            "warning",
        ),
        _readiness_check(
            "paper_kill_switch_enforced",
            settings.paper_enforce_kill_switch,
            "Paper mode must enforce the same kill-switch checks used for production.",
        ),
        _readiness_check(
            "kill_switch_clear",
            not halt_trading,
            "Kill switch must be clear. Active flags: " + (", ".join(risk_flags) if risk_flags else "none"),
        ),
        _readiness_check(
            "reconciliation_ok",
            bool(reconciliation.get("ok", False)),
            (
                f"Exchange/paper positions={reconciliation.get('exchange_open', 0)}, "
                f"DB open trades={reconciliation.get('db_open', 0)}, "
                f"flags={reconciliation.get('flags', [])}"
            ),
        ),
        _readiness_check(
            "max_open_positions",
            position_count <= effective_max_open_positions(),
            f"{position_count}/{effective_max_open_positions()} open positions.",
        ),
        _readiness_check(
            "training_dataset",
            int(training.get("closed", 0)) >= settings.min_training_samples,
            (
                f"{training.get('closed', 0)} valid closed training trades; "
                f"minimum is {settings.min_training_samples}."
            ),
        ),
        _readiness_check(
            "metrics_contract",
            int(metrics.get("trade_count", 0)) == int(training.get("closed", 0)),
            (
                f"metrics.trade_count={metrics.get('trade_count', 0)} and "
                f"training.closed={training.get('closed', 0)} must match."
            ),
        ),
    ])

    closed = int(training.get("closed", 0) or 0)
    wins = int(training.get("win", 0) or 0)
    win_rate = wins / closed if closed else 0.0
    checks.append(_readiness_check(
        "live_money_threshold",
        closed >= settings.live_min_closed_trades and win_rate >= settings.live_min_win_rate,
        (
            f"Live money requires {settings.live_min_closed_trades}+ closed trades and "
            f"{settings.live_min_win_rate:.0%}+ win rate. Current: {closed} trades, {win_rate:.1%}."
        ),
        "warning",
    ))

    ready_for_production_paper = all(
        check["ok"] for check in checks if check["severity"] == "blocker"
    )
    ready_for_live_money = (
        ready_for_production_paper
        and not settings.paper_trading
        and settings.allow_live_trading
        and closed >= settings.live_min_closed_trades
        and win_rate >= settings.live_min_win_rate
    )

    return {
        "ready_for_production_paper": ready_for_production_paper,
        "ready_for_live_money": ready_for_live_money,
        "mode": "paper" if settings.paper_trading else "live",
        "checks": checks,
        "metrics": metrics,
        "training": training,
        "reconciliation": reconciliation,
        "risk_flags": risk_flags,
    }


# ── Lifespan ──────────────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    global orchestrator, orchestrator_task

    await init_db()

    # Choose client
    if settings.paper_trading:
        logger.info("PAPER TRADING MODE — no real orders will be placed")
        client = PaperTradingClient(settings.mexc_api_key, settings.mexc_api_secret)
        active_fee_profile = get_active_fee_profile()
        logger.warning(
            "PAPER_REALISM FIX_9 active fee profile '%s': maker=%.4f%% taker=%.4f%% liquidation=%.2f%% funding_interval=%sh",
            settings.active_fee_profile,
            float(active_fee_profile.get("maker", 0.0)) * 100.0,
            float(active_fee_profile.get("taker", 0.0)) * 100.0,
            float(active_fee_profile.get("liquidation", 0.0)) * 100.0,
            int(active_fee_profile.get("funding_interval_hours", 8) or 8),
        )
    else:
        await _validate_live_trading_readiness()
        logger.warning("LIVE TRADING MODE — real orders will be placed!")
        client = MexcFuturesClient(settings.mexc_api_key, settings.mexc_api_secret)

    symbols = settings.symbol_list
    if len(symbols) == 1 and symbols[0] == "ALL":
        try:
            symbols = await client.get_contract_symbols()
            max_count = settings.max_symbols_per_cycle
            shown_count = len(symbols) if max_count <= 0 else min(len(symbols), max_count)
            logger.info(
                "Loaded %s MEXC USDT futures symbols; scanning %s per cycle",
                len(symbols),
                shown_count,
            )
        except Exception as exc:
            fallback_symbols = settings.parse_symbol_csv(settings.universe_always_include_symbols)
            if settings.trading_symbol not in fallback_symbols:
                fallback_symbols.append(settings.trading_symbol)
            logger.warning(
                "Could not load MEXC futures symbols at startup (%s); falling back to configured core universe: %s",
                exc,
                ",".join(fallback_symbols),
            )
            symbols = fallback_symbols
        if not symbols:
            logger.warning("Could not load MEXC futures symbols; falling back to %s", settings.trading_symbol)
            symbols = [settings.trading_symbol]

    ws_feed = MexcWsFeed(symbols=symbols)
    try:
        await ws_feed.start()
        client.attach_ws_feed(ws_feed)
        logger.info("PAPER_REALISM FIX_6 MEXC WS feed started for %s symbols", len(symbols))
    except Exception as exc:
        logger.warning("PAPER_REALISM FIX_6 WS feed unavailable, continuing in REST fallback mode: %s", exc)

    orchestrator = Orchestrator(client, symbols=symbols)
    orchestrator.add_ws_callback(_broadcast_ws)

    # Start trading loop in background
    orchestrator_task = asyncio.create_task(orchestrator.start())

    yield

    # Shutdown
    if orchestrator is not None:
        await orchestrator.shutdown()
    if orchestrator_task:
        orchestrator_task.cancel()
    try:
        if orchestrator_task:
            await orchestrator_task
    except asyncio.CancelledError:
        pass
    try:
        await ws_feed.stop()
    except Exception:
        pass
    await client.close()
    logger.info("Shutdown complete")


app = FastAPI(
    title="Crypto Futures Trading System",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ── WebSocket broadcast ───────────────────────────────────────────────────────

async def _broadcast_ws(message: str):
    dead = set()
    for ws in list(ws_clients):
        try:
            await ws.send_text(message)
        except Exception:
            dead.add(ws)
    ws_clients.difference_update(dead)


@app.websocket("/ws/live")
async def websocket_endpoint(ws: WebSocket):
    await ws.accept()
    ws_clients.add(ws)
    logger.info(f"WebSocket client connected. Total: {len(ws_clients)}")
    try:
        # Send current state on connect
        if orchestrator:
            state = await _build_live_state_summary()
            import json
            try:
                await ws.send_text(json.dumps({"type": "init", "data": state}))
            except RuntimeError:
                return
        while True:
            data = await ws.receive_text()
            # Handle ping
            if data == "ping":
                try:
                    await ws.send_text('{"type":"pong"}')
                except RuntimeError:
                    return
    except WebSocketDisconnect:
        pass
    finally:
        ws_clients.discard(ws)
        logger.info(f"WebSocket client disconnected. Total: {len(ws_clients)}")


# ── REST Endpoints ────────────────────────────────────────────────────────────

@app.get("/")
async def root():
    symbols = orchestrator.symbols if orchestrator else settings.symbol_list
    return {
        "service": "Crypto Futures Trading System",
        "paper_trading": settings.paper_trading,
        "live_trading_enabled": (not settings.paper_trading) and settings.allow_live_trading,
        "symbol": symbols[0] if symbols else settings.trading_symbol,
        "symbols": symbols,
        "max_symbols_per_cycle": settings.max_symbols_per_cycle,
    }


@app.post("/run-cycle")
async def run_cycle(symbol: Optional[str] = Query(default=None)):
    """Manually trigger one trading cycle."""
    if orchestrator is None:
        raise HTTPException(status_code=503, detail="Orchestrator not ready")
    try:
        result = await orchestrator.run_cycle(symbol=symbol)
        return result
    except Exception as exc:
        logger.exception("Manual run-cycle failed")
        orchestrator.last_error = str(exc)
        return {
            "status": "failed",
            "cycle": orchestrator.cycle_count,
            "symbols": [symbol.upper()] if symbol else orchestrator.symbols[:settings.max_symbols_per_cycle],
            "results": [],
            "executed": 0,
            "closed": 0,
            "reason": str(exc),
        }


@app.get("/readiness")
async def readiness():
    """Production-paper and live-money readiness report."""
    return await _build_readiness_report()


@app.post("/agent/start")
async def start_agent():
    """Start the background trading loop."""
    global orchestrator_task
    if orchestrator is None:
        raise HTTPException(status_code=503, detail="Orchestrator not ready")
    if orchestrator.running and orchestrator_task and not orchestrator_task.done():
        return {"running": True, "message": "Agent already running"}
    orchestrator_task = asyncio.create_task(orchestrator.start())
    await _broadcast_ws('{"type":"agent_control","data":{"running":true}}')
    return {"running": True, "message": "Agent started"}


@app.post("/agent/stop")
async def stop_agent():
    """Stop the background trading loop without closing existing positions."""
    if orchestrator is None:
        raise HTTPException(status_code=503, detail="Orchestrator not ready")
    orchestrator.stop()
    await _broadcast_ws('{"type":"agent_control","data":{"running":false}}')
    return {"running": False, "message": "Agent stopped"}


@app.get("/metrics")
async def get_metrics_endpoint(symbol: Optional[str] = Query(default=None)):
    """Get performance metrics."""
    if orchestrator is not None:
        metrics = await orchestrator.get_metrics_with_live_context(symbol)
    else:
        metrics = await get_metrics(symbol)
    metrics.pop("equity_curve", None)
    metrics.pop("curve", None)
    return metrics


@app.get("/positions")
async def get_positions_endpoint():
    """Get current open positions."""
    if orchestrator is None:
        return {"positions": []}
    positions = await orchestrator.client.get_positions()
    return {
        "positions": await orchestrator._positions_to_dict(positions)
    }


@app.get("/balance")
async def get_balance_endpoint():
    """Get account balance."""
    if orchestrator is None:
        raise HTTPException(status_code=503, detail="Orchestrator not ready")
    balance = await orchestrator._get_account_balance()
    return orchestrator._balance_to_dict(balance)


@app.get("/api/paper/wallet")
async def get_paper_wallet_endpoint():
    """Get paper wallet ledger breakdown."""
    if orchestrator is None:
        raise HTTPException(status_code=503, detail="Orchestrator not ready")
    if not settings.paper_trading:
        raise HTTPException(status_code=400, detail="Paper wallet ledger is only available in paper mode")
    client = orchestrator.client
    if not hasattr(client, "get_wallet_ledger_snapshot"):
        raise HTTPException(status_code=501, detail="Paper wallet ledger is not supported by the active client")
    return client.get_wallet_ledger_snapshot()


@app.get("/api/paper/status")
async def get_paper_status_endpoint():
    if orchestrator is None:
        raise HTTPException(status_code=503, detail="Orchestrator not ready")
    if not settings.paper_trading:
        raise HTTPException(status_code=400, detail="Paper status is only available in paper mode")
    session = await orchestrator.get_current_session() if hasattr(orchestrator, "get_current_session") else None
    return {
        # PAPER_REALISM: SESSION_1 expose the persisted paper session identity to the frontend.
        "session_id": getattr(orchestrator, "session_id", None),
        "session_started_at": session.get("started_at") if session else getattr(orchestrator, "session_started_at", None),
        "running": bool(getattr(orchestrator, "running", False)),
    }


@app.get("/api/paper/execution-quality")
async def get_paper_execution_quality_endpoint(
    symbol: Optional[str] = Query(default=None),
    session_id: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    session_only: bool = Query(default=False),
):
    # PAPER_REALISM: EQA_2 expose execution-quality analytics for paper trades.
    if orchestrator is None:
        raise HTTPException(status_code=503, detail="Orchestrator not ready")
    if not settings.paper_trading:
        raise HTTPException(status_code=400, detail="Execution quality endpoint is only available in paper mode")

    clauses = ["1=1"]
    params: List[Any] = []
    if symbol:
        clauses.append("symbol = ?")
        params.append(str(symbol).upper())
    if session_id:
        # PAPER_REALISM: CMP_1 allow direct session comparison fetches for historical sessions.
        clauses.append("session_id = ?")
        params.append(str(session_id))
    current_session = await orchestrator.get_current_session() if hasattr(orchestrator, "get_current_session") else None
    current_session_id = str(getattr(orchestrator, "session_id", "") or "")
    current_session_started_at = float(
        (current_session or {}).get("started_at")
        or getattr(orchestrator, "session_started_at", time.time())
        or time.time()
    )
    if session_only and not session_id:
        # PAPER_REALISM: SESSION_1 prefer persistent session_id and fallback by timestamp for older trades.
        clauses.append("(session_id = ? OR (session_id IS NULL AND timestamp >= ?))")
        params.extend([current_session_id, current_session_started_at])
    where_sql = " AND ".join(clauses)

    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        query = f"""
            SELECT *
            FROM trades
            WHERE {where_sql}
              AND outcome IN ('win', 'loss', 'cancelled')
            ORDER BY timestamp DESC
            LIMIT ?
        """
        params_with_limit = [*params, int(limit)]
        async with db.execute(query, params_with_limit) as cursor:
            rows = [dict(row) for row in await cursor.fetchall()]

    order_ids = [
        str(row.get("entry_order_id") or row.get("order_id") or "")
        for row in rows
        if str(row.get("entry_order_id") or row.get("order_id") or "")
    ]
    partial_counts = await get_partial_fill_counts(order_ids)

    trades: List[Dict[str, Any]] = []
    slippage_values: List[float] = []
    fill_qualities: List[str] = []
    depth_breakdown = {"ws_realtime": 0, "atr_synthetic_depth": 0, "heuristic_fallback": 0}
    partial_trade_count = 0
    partial_fill_totals = 0
    total_fees_paid = 0.0
    total_funding_paid = 0.0
    total_net_pnl = 0.0

    for row in rows:
        order_id = str(row.get("entry_order_id") or row.get("order_id") or "")
        partial_fill_count = int(partial_counts.get(order_id, 0))
        depth_source = row.get("depth_source")
        fill_quality = row.get("fill_quality")
        slippage_bps = row.get("slippage_bps")
        gross_or_realised = row.get("gross_pnl")
        if gross_or_realised in (None, ""):
            gross_or_realised = row.get("exchange_realised_pnl")
        if gross_or_realised in (None, ""):
            gross_or_realised = row.get("pnl")
        realised_pnl = float(gross_or_realised or 0.0)
        fee_paid = float(row.get("fees") or 0.0)
        funding_at_close = float(row.get("funding") or 0.0)
        net_pnl = realised_pnl - fee_paid - funding_at_close

        if slippage_bps not in (None, ""):
            try:
                slippage_values.append(float(slippage_bps))
            except Exception:
                pass
        if fill_quality:
            fill_qualities.append(str(fill_quality))
        if depth_source == "ws_depth":
            depth_breakdown["ws_realtime"] += 1
        elif depth_source == "atr_synthetic_depth":
            depth_breakdown["atr_synthetic_depth"] += 1
        elif depth_source in ("heuristic_fallback", "estimated_depth"):
            depth_breakdown["heuristic_fallback"] += 1

        if partial_fill_count > 0:
            partial_trade_count += 1
            partial_fill_totals += partial_fill_count

        total_fees_paid += fee_paid
        total_funding_paid += funding_at_close
        total_net_pnl += net_pnl

        trades.append({
            "trade_id": str(row.get("id")),
            "symbol": row.get("symbol"),
            "side": row.get("action") or row.get("side"),
            "entry_price": float(row.get("entry_price") or 0.0),
            "expected_entry_price": float(row.get("expected_entry_price") or 0.0) if row.get("expected_entry_price") not in (None, "") else None,
            "slippage_bps": float(slippage_bps) if slippage_bps not in (None, "") else None,
            "fill_quality": fill_quality,
            "depth_source": depth_source,
            "partial_fill_count": partial_fill_count,
            "fee_paid": fee_paid,
            "funding_at_close": funding_at_close,
            "realised_pnl": realised_pnl,
            "net_pnl": net_pnl,
            "opened_at": float(row.get("timestamp") or 0.0),
            "closed_at": float(row.get("closed_at") or 0.0),
        })

    total_trades = len(trades)
    if not fill_qualities:
        avg_fill_quality = "mixed"
    elif all(q == "real" for q in fill_qualities):
        avg_fill_quality = "real"
    elif all(q == "estimated" for q in fill_qualities):
        avg_fill_quality = "estimated"
    else:
        avg_fill_quality = "mixed"

    response_session_id = str(session_id or current_session_id or "") or None
    return {
        "session_id": response_session_id,
        "summary": {
            "total_trades": total_trades,
            "avg_slippage_bps": round(sum(slippage_values) / len(slippage_values), 4) if slippage_values else 0.0,
            "avg_fill_quality": avg_fill_quality,
            "partial_fill_rate": round((partial_trade_count / total_trades) * 100.0, 2) if total_trades else 0.0,
            "depth_source_breakdown": depth_breakdown,
            "avg_partial_fill_count": round(partial_fill_totals / total_trades, 4) if total_trades else 0.0,
            "total_fees_paid": round(total_fees_paid, 6),
            "total_funding_paid": round(total_funding_paid, 6),
            "net_pnl_after_costs": round(total_net_pnl, 6),
        },
        "trades": trades,
    }


@app.get("/api/paper/sessions")
async def get_paper_sessions_endpoint():
    if orchestrator is None:
        raise HTTPException(status_code=503, detail="Orchestrator not ready")
    if not settings.paper_trading:
        raise HTTPException(status_code=400, detail="Paper sessions are only available in paper mode")

    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        query = """
            SELECT
              s.session_id,
              s.started_at,
              s.ended_at,
              s.note,
              s.label,
              s.updated_at,
              s.initial_equity,
              s.final_equity,
              COUNT(t.id) AS trade_count,
              COALESCE(SUM(COALESCE(t.gross_pnl, t.exchange_realised_pnl, t.pnl, 0)), 0) AS gross_pnl,
              COALESCE(SUM(
                COALESCE(t.gross_pnl, t.exchange_realised_pnl, t.pnl, 0)
                - COALESCE(t.fees, 0)
                - COALESCE(t.funding, 0)
              ), 0) AS net_pnl
            FROM paper_sessions s
            LEFT JOIN trades t ON t.session_id = s.session_id
            GROUP BY s.session_id
            ORDER BY s.started_at DESC
            LIMIT 20
        """
        async with db.execute(query) as cursor:
            rows = [dict(row) for row in await cursor.fetchall()]

    current_session_id = str(getattr(orchestrator, "session_id", "") or "") if orchestrator else ""
    current_session_running = bool(getattr(orchestrator, "running", False)) if orchestrator else False
    sessions: List[Dict[str, Any]] = []
    for row in rows:
        started_at = float(row.get("started_at") or 0.0)
        ended_raw = row.get("ended_at")
        ended_at = float(ended_raw) if ended_raw not in (None, "") else None
        is_current_operational = bool(current_session_running and row.get("session_id") == current_session_id)
        duration_minutes = int(max(0.0, ended_at - started_at) / 60.0) if ended_at else None
        sessions.append({
            # PAPER_REALISM: CMP_1 return comparable session summary metrics for the frontend comparator.
            "session_id": row.get("session_id"),
            "started_at": started_at,
            "ended_at": None if is_current_operational else ended_at,
            "note": row.get("note"),
            "label": row.get("label"),
            "updated_at": float(row.get("updated_at") or 0.0) if row.get("updated_at") not in (None, "") else None,
            "initial_equity": float(row.get("initial_equity") or 0.0) if row.get("initial_equity") not in (None, "") else None,
            "final_equity": float(row.get("final_equity") or 0.0) if row.get("final_equity") not in (None, "") else None,
            "trade_count": int(row.get("trade_count") or 0),
            "gross_pnl": round(float(row.get("gross_pnl") or 0.0), 6),
            "net_pnl": round(float(row.get("net_pnl") or 0.0), 6),
            "duration_minutes": duration_minutes,
            "status": "active" if is_current_operational or ended_at is None else "closed",
        })

    return {"sessions": sessions}


@app.get("/api/paper/sessions/{session_id}")
async def get_paper_session_endpoint(session_id: str):
    if orchestrator is None:
        raise HTTPException(status_code=503, detail="Orchestrator not ready")
    if not settings.paper_trading:
        raise HTTPException(status_code=400, detail="Paper sessions are only available in paper mode")

    # PAPER_REALISM: NOTE_1 expose a single persisted session document for proxy parity.
    session = await get_paper_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Paper session not found")
    return session


@app.patch("/api/paper/sessions/{session_id}")
async def patch_paper_session_endpoint(session_id: str, payload: PaperSessionUpdateRequest):
    if orchestrator is None:
        raise HTTPException(status_code=503, detail="Orchestrator not ready")
    if not settings.paper_trading:
        raise HTTPException(status_code=400, detail="Paper sessions are only available in paper mode")

    note_present = payload.note is not None
    label_present = payload.label is not None
    if not note_present and not label_present:
        raise HTTPException(status_code=400, detail="At least one of note or label must be provided")

    note_value = None
    if note_present:
        note_value = payload.note.strip() if payload.note is not None else ""
        if len(note_value) > 500:
            raise HTTPException(status_code=400, detail="note must be 500 characters or fewer")

    label_value = None
    if label_present:
        stripped_label = payload.label.strip() if payload.label is not None else ""
        if len(stripped_label) > 40:
            raise HTTPException(status_code=400, detail="label must be 40 characters or fewer")
        label_value = stripped_label or None

    # PAPER_REALISM: NOTE_1 support session note/label updates with strict, additive validation only.
    updated = await update_paper_session_metadata(
        session_id,
        note=note_value if note_present else None,
        label=label_value if label_present else None,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Paper session not found")

    return {
        "session_id": updated.get("session_id"),
        "note": updated.get("note"),
        "label": updated.get("label"),
        "updated_at": float(updated.get("updated_at") or 0.0) if updated.get("updated_at") not in (None, "") else None,
    }


@app.get("/trades")
async def get_trades_endpoint(
    limit: int = 50,
    symbol: Optional[str] = Query(default=None),
    compact: bool = Query(default=False),
):
    """Get recent trade history."""
    trades = await get_trades(limit=limit, symbol=symbol)
    if compact:
        trades = [_compact_trade_for_dashboard(trade) for trade in trades]
    return {"trades": trades, "count": len(trades)}


@app.get("/agent-status")
async def get_agent_status():
    """Get status of all agents."""
    if orchestrator is None:
        return {"agents": {}}
    return {
        "agents": {
            "signal": orchestrator.signal_agent.get_status(),
            "decision": orchestrator.decision_agent.get_status(),
            "trade_manager": orchestrator.trade_manager_agent.get_status(),
            "risk": orchestrator.risk_agent.get_status(),
            "execution": {
                "name": "ExecutionAgent",
                "status": "multi",
                "symbols": {
                    symbol: agent.get_status()
                    for symbol, agent in orchestrator.execution_agents.items()
                },
            },
            "learning": orchestrator.learning_agent.get_status(),
            "kronos": orchestrator.kronos_forecast_agent.get_status(),
        },
        "orchestrator": {
            "running": orchestrator.running,
            "halt_trading": orchestrator.halt_trading,
            "risk_flags": orchestrator.risk_flags,
            "last_risk_check_time": orchestrator.last_risk_check_time,
            "last_reconciliation": orchestrator.last_reconciliation,
            "cycle_count": orchestrator.cycle_count,
            "last_cycle_time": orchestrator.last_cycle_time,
            "last_error": orchestrator.last_error,
            "last_cycle_diagnostics": orchestrator.last_cycle_diagnostics,
            "symbols": orchestrator.symbols,
            "symbol_states": {
                symbol: {
                    "status": state.get("status"),
                    "last_error": state.get("last_error"),
                    "last_cycle_time": state.get("last_cycle_time"),
                    "market": state.get("market"),
                    "signal": state["signal"].to_dict() if state.get("signal") else None,
                    "decision": state["decision"].to_dict() if state.get("decision") else None,
                    "setup_quality": (
                        state["setup_quality"].to_dict()
                        if state.get("setup_quality") else None
                    ),
                    "risk": state["risk"].to_dict() if state.get("risk") else None,
                    "strategy_decision": (
                        state["strategy_decision"].to_dict()
                        if state.get("strategy_decision") else None
                    ),
                    "kronos_forecast": (
                        state["kronos_forecast"].to_dict()
                        if state.get("kronos_forecast") else None
                    ),
                }
                for symbol, state in orchestrator.symbol_states.items()
            },
        },
    }


@app.post("/train")
async def trigger_retrain():
    """Force retrain the ML model."""
    if orchestrator is None:
        raise HTTPException(status_code=503, detail="Orchestrator not ready")
    success = await orchestrator.learning_agent.retrain()
    summary = await get_training_summary()
    if success:
        message = "Retraining complete"
    elif summary["closed"] < settings.min_training_samples:
        message = (
            f"Not enough closed trades: {summary['closed']}/{settings.min_training_samples}. "
            "Only closed win/loss trades become training samples; open and cancelled trades are excluded."
        )
    elif summary["win"] == 0 or summary["loss"] == 0:
        message = (
            f"Need both wins and losses to train. "
            f"Current closed samples: {summary['win']} wins, {summary['loss']} losses."
        )
    else:
        message = "Retraining failed; check backend logs"
    return {"success": success, "message": message, "training": summary}


@app.get("/state")
async def get_full_state():
    """Get current lightweight system state for the live dashboard."""
    return _build_state_poll_summary()


@app.post("/chat")
async def agent_chat(request: AgentChatRequest):
    """Ask the local agent state why it traded, held, or vetoed."""
    if orchestrator is None:
        raise HTTPException(status_code=503, detail="Orchestrator not ready")

    message = request.message.strip()
    if not message:
        raise HTTPException(status_code=400, detail="Message is required")

    full_state = await orchestrator.get_full_state()
    symbols = full_state.get("symbols") or []
    symbol = (request.symbol or full_state.get("symbol") or (symbols[0] if symbols else settings.trading_symbol)).upper()
    if symbol not in (full_state.get("symbol_states") or {}) and symbols:
        symbol = symbols[0]

    return {
        "symbol": symbol,
        "answer": _answer_agent_chat(message, symbol, full_state),
    }


@app.get("/equity-curve")
async def get_equity_curve_endpoint(limit: int = 0, symbol: Optional[str] = Query(default=None)):
    curve = await get_equity_curve(limit=limit, symbol=symbol)
    return {"curve": curve}


# ── Agent Builder API ────────────────────────────────────────────────────────

agent_auth = Depends(verify_agent_api_token)


@app.get("/agent-builder/openapi.json")
async def get_agent_builder_openapi():
    """OpenAPI schema to import as Agent Builder HTTP tools."""
    return {
        "openapi": "3.1.0",
        "info": {
            "title": "FuturesBot Agent Builder Tools",
            "version": "1.0.0",
            "description": "Secure tool surface for the MEXC futures trading agent backend.",
        },
        "servers": [
            {"url": "https://YOUR_PUBLIC_BACKEND_URL"},
            {"url": "http://localhost:8000"},
        ],
        "components": {
            "securitySchemes": {
                "agentBearerAuth": {
                    "type": "http",
                    "scheme": "bearer",
                    "description": "Use AGENT_API_TOKEN from backend/.env as the bearer token.",
                }
            },
            "schemas": {
                "AgentChatRequest": {
                    "type": "object",
                    "required": ["message"],
                    "properties": {
                        "message": {"type": "string"},
                        "symbol": {"type": "string", "nullable": True},
                    },
                }
            },
        },
        "security": [{"agentBearerAuth": []}],
        "paths": {
            "/agent-builder/status": {
                "get": {
                    "operationId": "getAgentStatus",
                    "summary": "Get current agent/orchestrator status.",
                    "responses": {"200": {"description": "Agent status"}},
                }
            },
            "/agent-builder/metrics": {
                "get": {
                    "operationId": "getMetrics",
                    "summary": "Get performance metrics and equity curve.",
                    "parameters": [
                        {"name": "symbol", "in": "query", "required": False, "schema": {"type": "string"}}
                    ],
                    "responses": {"200": {"description": "Metrics"}},
                }
            },
            "/agent-builder/positions": {
                "get": {
                    "operationId": "getPositions",
                    "summary": "Get open positions.",
                    "responses": {"200": {"description": "Positions"}},
                }
            },
            "/agent-builder/trades": {
                "get": {
                    "operationId": "getTrades",
                    "summary": "Get recent trades.",
                    "parameters": [
                        {"name": "limit", "in": "query", "required": False, "schema": {"type": "integer", "default": 50}},
                        {"name": "symbol", "in": "query", "required": False, "schema": {"type": "string"}},
                    ],
                    "responses": {"200": {"description": "Trades"}},
                }
            },
            "/agent-builder/equity-curve": {
                "get": {
                    "operationId": "getEquityCurve",
                    "summary": "Get equity curve.",
                    "parameters": [
                        {"name": "limit", "in": "query", "required": False, "schema": {"type": "integer", "default": 200}},
                        {"name": "symbol", "in": "query", "required": False, "schema": {"type": "string"}},
                    ],
                    "responses": {"200": {"description": "Equity curve"}},
                }
            },
            "/agent-builder/readiness": {
                "get": {
                    "operationId": "getReadiness",
                    "summary": "Get production-paper and live-money readiness checks.",
                    "responses": {"200": {"description": "Readiness report"}},
                }
            },
            "/agent-builder/run-cycle": {
                "post": {
                    "operationId": "runCycle",
                    "summary": "Run one trading cycle. In paper mode this cannot place real orders.",
                    "parameters": [
                        {"name": "symbol", "in": "query", "required": False, "schema": {"type": "string"}}
                    ],
                    "responses": {"200": {"description": "Cycle result"}},
                }
            },
            "/agent-builder/train": {
                "post": {
                    "operationId": "trainModel",
                    "summary": "Retrain/update the ML model from closed trade history.",
                    "responses": {"200": {"description": "Training result"}},
                }
            },
            "/agent-builder/chat": {
                "post": {
                    "operationId": "chatWithTradingAgent",
                    "summary": "Ask the local trading agent to explain decisions, risk, positions, and status.",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {"$ref": "#/components/schemas/AgentChatRequest"}
                            }
                        },
                    },
                    "responses": {"200": {"description": "Agent answer"}},
                }
            },
        },
    }


@app.get("/agent-builder/status", dependencies=[agent_auth])
async def agent_builder_status():
    return await get_agent_status()


@app.get("/agent-builder/metrics", dependencies=[agent_auth])
async def agent_builder_metrics(symbol: Optional[str] = Query(default=None)):
    return await get_metrics_endpoint(symbol=symbol)


@app.get("/agent-builder/positions", dependencies=[agent_auth])
async def agent_builder_positions():
    return await get_positions_endpoint()


@app.get("/agent-builder/trades", dependencies=[agent_auth])
async def agent_builder_trades(limit: int = 50, symbol: Optional[str] = Query(default=None)):
    return await get_trades_endpoint(limit=limit, symbol=symbol)


@app.get("/agent-builder/equity-curve", dependencies=[agent_auth])
async def agent_builder_equity_curve(limit: int = 200, symbol: Optional[str] = Query(default=None)):
    return await get_equity_curve_endpoint(limit=limit, symbol=symbol)


@app.get("/agent-builder/readiness", dependencies=[agent_auth])
async def agent_builder_readiness():
    return await readiness()


@app.post("/agent-builder/run-cycle", dependencies=[agent_auth])
async def agent_builder_run_cycle(symbol: Optional[str] = Query(default=None)):
    return await run_cycle(symbol=symbol)


@app.post("/agent-builder/train", dependencies=[agent_auth])
async def agent_builder_train():
    return await trigger_retrain()


@app.post("/agent-builder/chat", dependencies=[agent_auth])
async def agent_builder_chat(request: AgentChatRequest):
    return await agent_chat(request)


if __name__ == "__main__":
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=8000,
        reload=False,
        log_level="info",
    )
