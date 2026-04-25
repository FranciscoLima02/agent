"""
main.py — FastAPI backend for the crypto futures trading system.
"""

import asyncio
import logging
import os
import sys
from contextlib import asynccontextmanager
from typing import Optional, Set, Dict, Any, List

import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, BackgroundTasks, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

# Ensure backend root is on path
sys.path.insert(0, os.path.dirname(__file__))

from config import settings
from db.database import init_db, get_metrics, get_trades, get_equity_curve
from exchange.mexc_futures_client import MexcFuturesClient, PaperTradingClient
from agents.orchestrator import Orchestrator

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler()],
)
logger = logging.getLogger(__name__)

# ── Globals ───────────────────────────────────────────────────────────────────
orchestrator: Orchestrator = None
ws_clients: Set[WebSocket] = set()


class AgentChatRequest(BaseModel):
    message: str
    symbol: Optional[str] = None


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


# ── Lifespan ──────────────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    global orchestrator

    await init_db()

    # Choose client
    if settings.paper_trading:
        logger.info("PAPER TRADING MODE — no real orders will be placed")
        client = PaperTradingClient(settings.mexc_api_key, settings.mexc_api_secret)
    else:
        if not settings.allow_live_trading:
            raise RuntimeError(
                "LIVE TRADING BLOCKED: set ALLOW_LIVE_TRADING=true together with PAPER_TRADING=false"
            )
        logger.warning("LIVE TRADING MODE — real orders will be placed!")
        client = MexcFuturesClient(settings.mexc_api_key, settings.mexc_api_secret)

    symbols = settings.symbol_list
    if len(symbols) == 1 and symbols[0] == "ALL":
        symbols = await client.get_contract_symbols()
        max_count = settings.max_symbols_per_cycle
        shown_count = len(symbols) if max_count <= 0 else min(len(symbols), max_count)
        logger.info(
            "Loaded %s MEXC USDT futures symbols; scanning %s per cycle",
            len(symbols),
            shown_count,
        )
        if not symbols:
            logger.warning("Could not load MEXC futures symbols; falling back to %s", settings.trading_symbol)
            symbols = [settings.trading_symbol]

    orchestrator = Orchestrator(client, symbols=symbols)
    orchestrator.add_ws_callback(_broadcast_ws)

    # Start trading loop in background
    loop_task = asyncio.create_task(orchestrator.start())

    yield

    # Shutdown
    orchestrator.stop()
    loop_task.cancel()
    try:
        await loop_task
    except asyncio.CancelledError:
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
            state = await orchestrator.get_full_state()
            import json
            await ws.send_text(json.dumps({"type": "init", "data": state}))
        while True:
            data = await ws.receive_text()
            # Handle ping
            if data == "ping":
                await ws.send_text('{"type":"pong"}')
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
    result = await orchestrator.run_cycle(symbol=symbol)
    return result


@app.get("/metrics")
async def get_metrics_endpoint(symbol: Optional[str] = Query(default=None)):
    """Get performance metrics."""
    metrics = await get_metrics(symbol)
    equity_curve = await get_equity_curve(limit=100, symbol=symbol)
    return {**metrics, "equity_curve": equity_curve}


@app.get("/positions")
async def get_positions_endpoint():
    """Get current open positions."""
    if orchestrator is None:
        return {"positions": []}
    positions = []
    for agent in orchestrator.execution_agents.values():
        positions.extend(await agent.sync_positions())
    return {
        "positions": [orchestrator._position_to_dict(p) for p in positions]
    }


@app.get("/balance")
async def get_balance_endpoint():
    """Get account balance."""
    if orchestrator is None:
        raise HTTPException(status_code=503, detail="Orchestrator not ready")
    balance = await orchestrator.client.get_balance()
    return orchestrator._balance_to_dict(balance)


@app.get("/trades")
async def get_trades_endpoint(limit: int = 50, symbol: Optional[str] = Query(default=None)):
    """Get recent trade history."""
    trades = await get_trades(limit=limit, symbol=symbol)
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
            "risk": orchestrator.risk_agent.get_status(),
            "execution": orchestrator.execution_agent.get_status(),
            "learning": orchestrator.learning_agent.get_status(),
        },
        "orchestrator": {
            "running": orchestrator.running,
            "cycle_count": orchestrator.cycle_count,
            "last_cycle_time": orchestrator.last_cycle_time,
            "last_error": orchestrator.last_error,
            "symbols": orchestrator.symbols,
            "symbol_states": {
                symbol: {
                    "status": state.get("status"),
                    "last_error": state.get("last_error"),
                    "last_cycle_time": state.get("last_cycle_time"),
                    "market": state.get("market"),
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
    return {"success": success, "message": "Retraining complete" if success else "Not enough data"}


@app.get("/state")
async def get_full_state():
    """Get complete system state."""
    if orchestrator is None:
        return {}
    return await orchestrator.get_full_state()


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
async def get_equity_curve_endpoint(limit: int = 200, symbol: Optional[str] = Query(default=None)):
    curve = await get_equity_curve(limit=limit, symbol=symbol)
    return {"curve": curve}


if __name__ == "__main__":
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=8000,
        reload=False,
        log_level="info",
    )
