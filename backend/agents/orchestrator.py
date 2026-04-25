"""
Orchestrator — Central trading loop. Coordinates all agents and broadcasts events.
"""

import asyncio
import json
import logging
import time
from typing import Optional, List, Callable, Dict, Any

from exchange.mexc_futures_client import MexcFuturesClient, Balance, Position
from data.market_data import fetch_multi_timeframe, fetch_ticker
from data.feature_engineering import compute_features, SignalFeatures
from agents.signal_agent import SignalAgent, SignalOutput
from agents.decision_agent import DecisionAgent, Decision
from agents.risk_agent import RiskAgent, RiskParameters
from agents.execution_agent import ExecutionAgent, ExecutionResult
from agents.learning_agent import LearningAgent
from db.database import get_metrics, get_trades, get_equity_curve
from config import settings

logger = logging.getLogger(__name__)


class Orchestrator:
    """
    Coordinates all agents in the trading loop.
    Schedules cycles and broadcasts state via WebSocket.
    """

    def __init__(self, client: MexcFuturesClient):
        self.client = client
        self.symbol = settings.trading_symbol
        self.running = False

        # ── Agents ────────────────────────────────────────────────────────────
        self.signal_agent = SignalAgent()
        self.decision_agent = DecisionAgent()
        self.risk_agent = RiskAgent()
        self.execution_agent = ExecutionAgent(client, self.symbol)
        self.learning_agent = LearningAgent()

        # ── State ─────────────────────────────────────────────────────────────
        self.last_cycle_time: Optional[float] = None
        self.cycle_count = 0
        self.last_error: Optional[str] = None
        self.current_positions: List[Position] = []
        self.current_balance: Optional[Balance] = None
        self.last_features: Optional[SignalFeatures] = None
        self.last_signal: Optional[SignalOutput] = None
        self.last_decision: Optional[Decision] = None

        # ── WebSocket broadcast queue ─────────────────────────────────────────
        self._ws_callbacks: List[Callable] = []

    def add_ws_callback(self, callback: Callable):
        self._ws_callbacks.append(callback)

    def remove_ws_callback(self, callback: Callable):
        self._ws_callbacks.discard(callback) if hasattr(self._ws_callbacks, 'discard') else None
        try:
            self._ws_callbacks.remove(callback)
        except ValueError:
            pass

    async def _broadcast(self, event_type: str, data: Dict[str, Any]):
        message = json.dumps({"type": event_type, "data": data, "ts": time.time()})
        dead = []
        for cb in self._ws_callbacks:
            try:
                await cb(message)
            except Exception:
                dead.append(cb)
        for cb in dead:
            try:
                self._ws_callbacks.remove(cb)
            except ValueError:
                pass

    # ── Main Loop ─────────────────────────────────────────────────────────────

    async def start(self):
        self.running = True
        logger.info(f"Orchestrator started. Symbol: {self.symbol}, Paper: {settings.paper_trading}")
        while self.running:
            try:
                await self.run_cycle()
            except Exception as exc:
                self.last_error = str(exc)
                logger.error(f"Cycle error: {exc}", exc_info=True)
                await self._broadcast("error", {"message": str(exc)})
            await asyncio.sleep(settings.cycle_interval_seconds)

    def stop(self):
        self.running = False

    # ── Single Cycle ──────────────────────────────────────────────────────────

    async def run_cycle(self) -> Dict[str, Any]:
        cycle_start = time.time()
        self.cycle_count += 1
        self.last_cycle_time = cycle_start

        logger.info(f"=== Cycle #{self.cycle_count} ===")
        await self._broadcast("cycle_start", {"cycle": self.cycle_count})

        try:
            # ── 1. Fetch balance & positions ──────────────────────────────────
            self.current_balance = await self.client.get_balance()
            self.current_positions = await self.execution_agent.sync_positions()
            await self._broadcast("positions", {
                "positions": [self._position_to_dict(p) for p in self.current_positions],
                "balance": self._balance_to_dict(self.current_balance),
            })

            # ── 2. Fetch market data ──────────────────────────────────────────
            candles = await fetch_multi_timeframe(self.client, self.symbol)
            df_1m = candles.get("1m")
            df_5m = candles.get("5m")

            if df_1m is None or df_5m is None:
                logger.warning("Missing candle data, skipping cycle")
                return {"status": "skipped", "reason": "missing candles"}

            ticker = await fetch_ticker(self.client, self.symbol)

            if ticker:
                await self._broadcast("market_data", {
                    "symbol": self.symbol,
                    "price": ticker.last_price,
                    "change_24h": ticker.change_24h,
                    "volume_24h": ticker.volume_24h,
                })

            # ── 3. Signal Agent ───────────────────────────────────────────────
            features = compute_features(df_1m)
            features_5m = compute_features(df_5m)
            if features is None or features_5m is None:
                logger.warning("Could not compute features")
                return {"status": "skipped", "reason": "feature error"}

            self.last_features = features
            signal = self.signal_agent.run(features)
            self.last_signal = signal

            await self._broadcast("signal", signal.to_dict())

            if signal.signal == "neutral":
                logger.info("Neutral signal, skipping decision")
                return {"status": "neutral", "signal": signal.to_dict()}

            if not self._passes_higher_timeframe_filter(signal.signal, features_5m):
                reason = "Higher timeframe trend does not confirm signal"
                logger.info(reason)
                return {"status": "filtered", "reason": reason, "signal": signal.to_dict()}

            # ── 4. Performance metrics ────────────────────────────────────────
            performance = await get_metrics(self.symbol)
            self.learning_agent.performance_cache = performance

            # ── 5. ML prediction (augment confidence) ─────────────────────────
            ml_prob = self.learning_agent.predict_win_probability(features)
            logger.info(f"ML win probability: {ml_prob:.3f}")

            # ── 6. AI Decision Agent ──────────────────────────────────────────
            market_state = {
                "symbol": self.symbol,
                "price": features.last_price,
                "signal": signal.signal,
                "ml_win_probability": ml_prob,
                "open_positions": len(self.current_positions),
                "equity": self.current_balance.equity if self.current_balance else 0,
                "higher_timeframe": features_5m.to_dict(),
            }
            decision = await self.decision_agent.decide(signal, market_state, performance)
            self.last_decision = decision

            await self._broadcast("decision", decision.to_dict())

            if decision.action == "hold":
                logger.info(f"Decision: HOLD — {decision.reason}")
                return {"status": "hold", "reason": decision.reason}

            # ── 7. Risk Agent ─────────────────────────────────────────────────
            win_rate = performance.get("win_rate", 0.5)
            if performance.get("trade_count", 0) < 20 or win_rate <= 0:
                win_rate = 0.5
            risk = self.risk_agent.evaluate(
                decision,
                self.current_balance,
                features,
                self.current_positions,
                win_rate=win_rate,
            )

            await self._broadcast("risk", risk.to_dict())

            if not risk.approved:
                logger.info(f"Risk VETO: {risk.reason}")
                return {"status": "vetoed", "reason": risk.reason}

            # ── 8. Execution Agent ────────────────────────────────────────────
            exec_result = await self.execution_agent.execute(decision, risk)

            if not exec_result.success:
                logger.error(f"Execution failed: {exec_result.error}")
                return {"status": "execution_failed", "error": exec_result.error}

            # ── 9. Record trade (partial — will update on close) ──────────────
            trade_id = await self.learning_agent.record_trade(
                result=exec_result,
                features=features,
                confidence=decision.confidence,
                reason=decision.reason,
            )

            trade_event = {
                **exec_result.to_dict(),
                "trade_id": trade_id,
                "signal": signal.signal,
                "ml_prob": ml_prob,
                "risk": risk.to_dict(),
            }
            await self._broadcast("trade", trade_event)

            elapsed = time.time() - cycle_start
            logger.info(f"Cycle #{self.cycle_count} complete in {elapsed:.2f}s — {decision.action}")

            return {"status": "executed", "trade": trade_event}

        except Exception as exc:
            self.last_error = str(exc)
            logger.error(f"Cycle #{self.cycle_count} error: {exc}", exc_info=True)
            return {"status": "error", "error": str(exc)}

    # ── State helpers ─────────────────────────────────────────────────────────

    def _passes_higher_timeframe_filter(self, action: str, features: SignalFeatures) -> bool:
        if action == "long":
            return features.ema_fast >= features.ema_slow and features.macd_hist >= 0
        if action == "short":
            return features.ema_fast <= features.ema_slow and features.macd_hist <= 0
        return False

    def _position_to_dict(self, p: Position) -> Dict[str, Any]:
        return {
            "position_id": p.position_id,
            "symbol": p.symbol,
            "side": "long" if p.side == 1 else "short",
            "vol": p.vol,
            "avg_price": p.avg_price,
            "unrealised_pnl": p.unrealised_pnl,
            "leverage": p.leverage,
            "liq_price": p.liq_price,
            "margin": p.margin,
        }

    def _balance_to_dict(self, b: Balance) -> Dict[str, Any]:
        if b is None:
            return {}
        return {
            "currency": b.currency,
            "equity": b.equity,
            "available": b.available,
            "unrealised_pnl": b.unrealised_pnl,
        }

    async def get_full_state(self) -> Dict[str, Any]:
        metrics = await get_metrics(self.symbol)
        recent_trades = await get_trades(limit=20, symbol=self.symbol)
        equity_curve = await get_equity_curve(limit=100)

        return {
            "cycle_count": self.cycle_count,
            "last_cycle_time": self.last_cycle_time,
            "last_error": self.last_error,
            "running": self.running,
            "symbol": self.symbol,
            "paper_trading": settings.paper_trading,
            "metrics": metrics,
            "recent_trades": recent_trades,
            "equity_curve": equity_curve,
            "positions": [self._position_to_dict(p) for p in self.current_positions],
            "balance": self._balance_to_dict(self.current_balance),
            "agents": {
                "signal": self.signal_agent.get_status(),
                "decision": self.decision_agent.get_status(),
                "risk": self.risk_agent.get_status(),
                "execution": self.execution_agent.get_status(),
                "learning": self.learning_agent.get_status(),
            },
        }
