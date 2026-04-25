"""
main.py — FastAPI backend for the crypto futures trading system.
"""

import asyncio
import logging
import os
import sys
from contextlib import asynccontextmanager
from typing import Set

import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, BackgroundTasks, HTTPException
from fastapi.middleware.cors import CORSMiddleware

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
        logger.warning("LIVE TRADING MODE — real orders will be placed!")
        client = MexcFuturesClient(settings.mexc_api_key, settings.mexc_api_secret)

    orchestrator = Orchestrator(client)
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
    return {
        "service": "Crypto Futures Trading System",
        "paper_trading": settings.paper_trading,
        "symbol": settings.trading_symbol,
    }


@app.post("/run-cycle")
async def run_cycle():
    """Manually trigger one trading cycle."""
    if orchestrator is None:
        raise HTTPException(status_code=503, detail="Orchestrator not ready")
    result = await orchestrator.run_cycle()
    return result


@app.get("/metrics")
async def get_metrics_endpoint():
    """Get performance metrics."""
    metrics = await get_metrics(settings.trading_symbol)
    equity_curve = await get_equity_curve(limit=100)
    return {**metrics, "equity_curve": equity_curve}


@app.get("/positions")
async def get_positions_endpoint():
    """Get current open positions."""
    if orchestrator is None:
        return {"positions": []}
    positions = await orchestrator.execution_agent.sync_positions()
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
async def get_trades_endpoint(limit: int = 50):
    """Get recent trade history."""
    trades = await get_trades(limit=limit, symbol=settings.trading_symbol)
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


@app.get("/equity-curve")
async def get_equity_curve_endpoint(limit: int = 200):
    curve = await get_equity_curve(limit=limit)
    return {"curve": curve}


if __name__ == "__main__":
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=8000,
        reload=False,
        log_level="info",
    )
