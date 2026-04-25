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

    def __init__(self, client: MexcFuturesClient, symbols: Optional[List[str]] = None):
        self.client = client
        self.symbols = symbols or settings.symbol_list
        self.symbol = self.symbols[0]
        self.running = False

        # ── Agents ────────────────────────────────────────────────────────────
        self.signal_agent = SignalAgent()
        self.decision_agent = DecisionAgent()
        self.risk_agent = RiskAgent()
        self.execution_agents = {
            symbol: ExecutionAgent(client, symbol)
            for symbol in self.symbols
        }
        self.execution_agent = self.execution_agents[self.symbol]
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
        self.symbol_states: Dict[str, Dict[str, Any]] = {
            symbol: {
                "positions": [],
                "balance": None,
                "features": None,
                "signal": None,
                "decision": None,
                "status": "idle",
                "last_error": None,
                "last_cycle_time": None,
                "market": None,
            }
            for symbol in self.symbols
        }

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
        logger.info(f"Orchestrator started. Symbols: {', '.join(self.symbols)}, Paper: {settings.paper_trading}")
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

    async def run_cycle(self, symbol: Optional[str] = None) -> Dict[str, Any]:
        cycle_start = time.time()
        self.cycle_count += 1
        self.last_cycle_time = cycle_start

        symbols = [symbol.upper()] if symbol else self.symbols
        logger.info(f"=== Cycle #{self.cycle_count}: {', '.join(symbols)} ===")
        await self._broadcast("cycle_start", {"cycle": self.cycle_count, "symbols": symbols})

        scan_symbols = symbols
        if settings.max_symbols_per_cycle > 0:
            scan_symbols = symbols[:settings.max_symbols_per_cycle]

        results = []
        for active_symbol in scan_symbols:
            if active_symbol not in self.execution_agents:
                self.execution_agents[active_symbol] = ExecutionAgent(self.client, active_symbol)
                self.symbol_states[active_symbol] = {
                    "positions": [],
                    "balance": None,
                    "features": None,
                    "signal": None,
                    "decision": None,
                    "status": "idle",
                    "last_error": None,
                    "last_cycle_time": None,
                    "market": None,
                }
                if active_symbol not in self.symbols:
                    self.symbols.append(active_symbol)
            results.append(await self._run_symbol_cycle(active_symbol))

        executed = [r for r in results if r.get("status") == "executed"]
        forced_trade = None
        if (
            not executed
            and settings.paper_trading
            and settings.paper_force_trades
            and results
            and not any(state.get("positions") for state in self.symbol_states.values())
        ):
            forced_trade = await self._execute_paper_test_trade(results)
            if forced_trade:
                results.append(forced_trade)
                executed.append(forced_trade)

        elapsed = time.time() - cycle_start
        logger.info(
            f"Cycle #{self.cycle_count} scanned {len(scan_symbols)} symbols "
            f"in {elapsed:.2f}s; executed {len(executed)}"
        )
        return {
            "status": "completed",
            "cycle": self.cycle_count,
            "symbols": scan_symbols,
            "results": results,
            "executed": len(executed),
            "forced_trade": forced_trade,
        }

    async def _execute_paper_test_trade(self, results: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        candidates = []
        for result in results:
            symbol = result.get("symbol")
            state = self.symbol_states.get(symbol or "", {})
            signal = state.get("signal")
            features = state.get("features")
            if not symbol or signal is None or features is None:
                continue
            score = max(signal.bullish_score, signal.bearish_score)
            candidates.append((score, symbol, signal, features))

        if not candidates:
            return None

        _, symbol, signal, features = max(candidates, key=lambda item: item[0])
        action = "long" if signal.bullish_score >= signal.bearish_score else "short"
        price = features.last_price
        if price <= 0:
            return None

        if action == "long":
            tp_price = price * (1 + settings.tp_percent / 100)
            sl_price = price * (1 - settings.sl_percent / 100)
        else:
            tp_price = price * (1 - settings.tp_percent / 100)
            sl_price = price * (1 + settings.sl_percent / 100)

        self.symbol = symbol
        self.execution_agent = self.execution_agents[symbol]
        decision = Decision(
            action=action,
            confidence=max(signal.bullish_score, signal.bearish_score),
            reason="PAPER TEST forced trade: no strategy signal passed; validating execution pipeline",
        )
        risk = RiskParameters(
            approved=True,
            reason="PAPER TEST forced trade",
            leverage=settings.default_leverage,
            position_size=settings.paper_test_position_size,
            tp_price=tp_price,
            sl_price=sl_price,
            entry_price=price,
            risk_amount=0.0,
            kelly_fraction=0.0,
        )
        exec_result = await self.execution_agent.execute(decision, risk)
        if not exec_result.success:
            return {
                "symbol": symbol,
                "status": "execution_failed",
                "error": exec_result.error,
                "forced": True,
            }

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
            "forced": True,
            "risk": risk.to_dict(),
        }
        await self._broadcast("decision", {"symbol": symbol, **decision.to_dict(), "forced": True})
        await self._broadcast("risk", {"symbol": symbol, **risk.to_dict(), "forced": True})
        await self._broadcast("trade", trade_event)
        logger.info("%s: PAPER TEST forced %s trade executed", symbol, action)
        return {"symbol": symbol, "status": "executed", "trade": trade_event, "forced": True}

    async def _run_symbol_cycle(self, symbol: str) -> Dict[str, Any]:
        symbol_start = time.time()
        self.symbol = symbol
        self.execution_agent = self.execution_agents[symbol]
        state = self.symbol_states.setdefault(symbol, {})
        state["last_cycle_time"] = symbol_start

        try:
            # ── 1. Fetch balance & positions ──────────────────────────────────
            self.current_balance = await self.client.get_balance()
            self.current_positions = await self.execution_agent.sync_positions()
            state["balance"] = self.current_balance
            state["positions"] = self.current_positions
            await self._broadcast("positions", {
                "symbol": symbol,
                "positions": [self._position_to_dict(p) for p in self.current_positions],
                "balance": self._balance_to_dict(self.current_balance),
            })

            # ── 2. Fetch market data ──────────────────────────────────────────
            candles = await fetch_multi_timeframe(self.client, symbol)
            df_1m = candles.get("1m")
            df_5m = candles.get("5m")

            if df_1m is None or df_5m is None:
                logger.warning("%s: missing candle data, skipping", symbol)
                state["status"] = "skipped"
                return {"symbol": symbol, "status": "skipped", "reason": "missing candles"}

            ticker = await fetch_ticker(self.client, symbol)

            if ticker:
                market = {
                    "symbol": symbol,
                    "price": ticker.last_price,
                    "change_24h": ticker.change_24h,
                    "volume_24h": ticker.volume_24h,
                }
                state["market"] = market
                await self._broadcast("market_data", market)

            # ── 3. Signal Agent ───────────────────────────────────────────────
            features = compute_features(df_1m)
            features_5m = compute_features(df_5m)
            if features is None or features_5m is None:
                logger.warning("%s: could not compute features", symbol)
                state["status"] = "skipped"
                return {"symbol": symbol, "status": "skipped", "reason": "feature error"}

            self.last_features = features
            state["features"] = features
            signal = self.signal_agent.run(features)
            self.last_signal = signal
            state["signal"] = signal

            await self._broadcast("signal", {"symbol": symbol, **signal.to_dict()})

            if signal.signal == "neutral":
                logger.info("%s: neutral signal, skipping decision", symbol)
                state["status"] = "neutral"
                return {"symbol": symbol, "status": "neutral", "signal": signal.to_dict()}

            if not self._passes_higher_timeframe_filter(signal.signal, features_5m):
                reason = "Higher timeframe trend does not confirm signal"
                logger.info("%s: %s", symbol, reason)
                state["status"] = "filtered"
                return {"symbol": symbol, "status": "filtered", "reason": reason, "signal": signal.to_dict()}

            # ── 4. Performance metrics ────────────────────────────────────────
            performance = await get_metrics(symbol)
            self.learning_agent.performance_cache = performance

            # ── 5. ML prediction (augment confidence) ─────────────────────────
            ml_prob = self.learning_agent.predict_win_probability(features)
            logger.info(f"ML win probability: {ml_prob:.3f}")

            # ── 6. AI Decision Agent ──────────────────────────────────────────
            market_state = {
                "symbol": symbol,
                "price": features.last_price,
                "signal": signal.signal,
                "ml_win_probability": ml_prob,
                "open_positions": len(self.current_positions),
                "equity": self.current_balance.equity if self.current_balance else 0,
                "higher_timeframe": features_5m.to_dict(),
            }
            decision = await self.decision_agent.decide(signal, market_state, performance)
            self.last_decision = decision
            state["decision"] = decision

            await self._broadcast("decision", {"symbol": symbol, **decision.to_dict()})

            if decision.action == "hold":
                logger.info("%s: decision HOLD — %s", symbol, decision.reason)
                state["status"] = "hold"
                return {"symbol": symbol, "status": "hold", "reason": decision.reason}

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

            await self._broadcast("risk", {"symbol": symbol, **risk.to_dict()})

            if not risk.approved:
                logger.info("%s: risk VETO: %s", symbol, risk.reason)
                state["status"] = "vetoed"
                return {"symbol": symbol, "status": "vetoed", "reason": risk.reason}

            # ── 8. Execution Agent ────────────────────────────────────────────
            exec_result = await self.execution_agent.execute(decision, risk)

            if not exec_result.success:
                logger.error("%s: execution failed: %s", symbol, exec_result.error)
                state["status"] = "execution_failed"
                return {"symbol": symbol, "status": "execution_failed", "error": exec_result.error}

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

            elapsed = time.time() - symbol_start
            logger.info("%s: cycle complete in %.2fs — %s", symbol, elapsed, decision.action)

            state["status"] = "executed"
            return {"symbol": symbol, "status": "executed", "trade": trade_event}

        except Exception as exc:
            self.last_error = str(exc)
            state["last_error"] = str(exc)
            state["status"] = "error"
            logger.error("%s: cycle #%s error: %s", symbol, self.cycle_count, exc, exc_info=True)
            return {"symbol": symbol, "status": "error", "error": str(exc)}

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
        metrics = await get_metrics()
        recent_trades = await get_trades(limit=20)
        equity_curve = await get_equity_curve(limit=100)
        symbols_state = {
            symbol: {
                "status": state.get("status"),
                "last_error": state.get("last_error"),
                "last_cycle_time": state.get("last_cycle_time"),
                "market": state.get("market"),
                "positions": [self._position_to_dict(p) for p in state.get("positions", [])],
                "balance": self._balance_to_dict(state.get("balance")),
                "signal": state["signal"].to_dict() if state.get("signal") else None,
                "decision": state["decision"].to_dict() if state.get("decision") else None,
            }
            for symbol, state in self.symbol_states.items()
        }

        return {
            "cycle_count": self.cycle_count,
            "last_cycle_time": self.last_cycle_time,
            "last_error": self.last_error,
            "running": self.running,
            "symbol": self.symbol,
            "symbols": self.symbols,
            "symbol_states": symbols_state,
            "paper_trading": settings.paper_trading,
            "metrics": metrics,
            "recent_trades": recent_trades,
            "equity_curve": equity_curve,
            "positions": [
                self._position_to_dict(p)
                for state in self.symbol_states.values()
                for p in state.get("positions", [])
            ],
            "balance": self._balance_to_dict(self.current_balance),
            "agents": {
                "signal": self.signal_agent.get_status(),
                "decision": self.decision_agent.get_status(),
                "risk": self.risk_agent.get_status(),
                "execution": {
                    "name": "ExecutionAgent",
                    "status": "multi",
                    "symbols": {
                        symbol: agent.get_status()
                        for symbol, agent in self.execution_agents.items()
                    },
                },
                "learning": self.learning_agent.get_status(),
            },
        }
