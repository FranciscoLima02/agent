"""
Orchestrator — Central trading loop. Coordinates all agents and broadcasts events.
"""

import asyncio
import json
import logging
import time
from collections import Counter
from pathlib import Path
from typing import Optional, List, Callable, Dict, Any

from openai import AsyncOpenAI

from exchange.mexc_futures_client import MexcFuturesClient, Balance, Position
from data.market_data import fetch_candles, fetch_multi_timeframe, fetch_ticker
from data.feature_engineering import compute_features, SignalFeatures
from agents.signal_agent import SignalAgent, SignalOutput
from agents.decision_agent import DecisionAgent, Decision
from agents.decision_agent import OPENAI_KEY_PLACEHOLDERS, completion_token_param, response_format_param, sampling_params
from agents.risk_agent import RiskAgent
from agents.execution_agent import ExecutionAgent, ExecutionResult
from agents.trade_manager_agent import TradeManagerAgent, TradeManagerDecision
from agents.learning_agent import LearningAgent
from agents.setup_quality_engine import SetupQualityEngine, SetupQualityResult
from agents.kronos_forecast_agent import KronosForecastAgent
from agents.universe_selector import UniverseSelector
from db.database import get_metrics, get_trades, get_equity_curve, get_closed_trades
from db.database import (
    close_paper_session,
    create_paper_session,
    count_closed_trades_after_id,
    get_paper_session,
    get_open_trade_by_order_id,
    get_open_trades,
    get_trades_pending_post_close_analysis,
    load_paper_orders,
    load_agent_param,
    reopen_paper_session,
    repair_open_paper_sessions,
    save_agent_param,
    update_trade_close,
    update_trade_close_by_id,
    update_trade_market_extremes_by_id,
    update_trade_post_close_analysis,
)
from config import effective_max_open_positions, fee_profile_value, settings
from alerts import AlertManager
from strategy_selector import MarketData, StrategySelector

logger = logging.getLogger(__name__)


POST_CLOSE_LEARNING_PROMPT = """You are a post-trade learning analyst for a MEXC USDT perpetual futures agent.
Analyze one closed trade and return ONLY valid JSON:
{
  "summary": "<one sentence>",
  "primary_issue": "entry_timing | exit_timing | low_volume | overextended | trend_mismatch | funding_carry | risk_size | valid_loss | valid_win | data_insufficient",
  "improvement_rule": "<specific rule the trading agent should learn>",
  "confidence_adjustment": <float between -0.15 and 0.10>,
  "volume_lesson": "<short lesson>",
  "timing_lesson": "<short lesson>",
  "risk_lesson": "<short lesson>"
}

Rules:
- Use only supplied trade, indicators, PnL, fees, funding and post-close movement.
- Do not invent market data.
- Prefer objective, reusable rules over narrative.
- If data is insufficient, choose primary_issue="data_insufficient".
- A losing trade can still be a valid loss if the setup was correct and post-close movement did not favor it.
- A winning trade can still reveal bad sizing or early exit.
"""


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
        self.trade_manager_agent = TradeManagerAgent()
        self.risk_agent = RiskAgent()
        self.execution_agents = {
            symbol: ExecutionAgent(client, symbol)
            for symbol in self.symbols
        }
        self.execution_agent = self.execution_agents[self.symbol]
        self.learning_agent = LearningAgent()
        self.alerts = AlertManager()
        self.strategy_selector = StrategySelector(dry_run=False)
        self.setup_quality_engine = SetupQualityEngine()
        self.kronos_forecast_agent = KronosForecastAgent()
        self.universe_selector = UniverseSelector(
            enabled=settings.universe_selector_enabled,
            exclude_non_crypto_markets=settings.universe_exclude_non_crypto_markets,
            blacklist_symbols=settings.parse_symbol_csv(settings.universe_blacklist_symbols),
            always_include_symbols=settings.parse_symbol_csv(settings.universe_always_include_symbols),
        )
        self.post_close_learning_client = self._build_post_close_learning_client()
        self.current_strategy: Dict[str, str] = {}

        # ── State ─────────────────────────────────────────────────────────────
        self.last_cycle_time: Optional[float] = None
        self.cycle_count = 0
        self.last_error: Optional[str] = None
        self.session_started_at: float = time.time()
        # PAPER_REALISM: SESSION_1 stable persisted session identifier for paper analytics.
        self.session_id: Optional[str] = None
        self.halt_trading = False
        self.risk_flags: List[str] = []
        self.last_risk_check_time: Optional[float] = None
        self.last_reconciliation: Dict[str, Any] = {
            "ok": True,
            "checked_at": None,
            "mode": "paper" if settings.paper_trading else "live",
            "exchange_open": 0,
            "db_open": 0,
            "external_ids": [],
            "stale_ids": [],
            "flags": [],
        }
        self.current_positions: List[Position] = []
        self.current_balance: Optional[Balance] = None
        self.last_features: Optional[SignalFeatures] = None
        self.last_signal: Optional[SignalOutput] = None
        self.last_decision: Optional[Decision] = None
        self._cycle_lock = asyncio.Lock()
        self._position_manage_lock = asyncio.Lock()
        if hasattr(self.client, "_on_partial_fill"):
            # PAPER_REALISM: PATCH_4 register explicit paper partial-fill callback.
            self.client._on_partial_fill = self._handle_partial_fill_event
        self._position_manage_task: Optional[asyncio.Task] = None
        self._post_close_task: Optional[asyncio.Task] = None
        self._last_post_close_updates = 0
        self._symbol_scan_offset = 0
        self._position_peak_progress: Dict[str, float] = {}
        self._paper_discovery_used_in_cycle = 0
        self._cycles_since_entry = 0
        self._paper_entry_starvation_active = False
        self._cycle_candle_cache: Dict[str, Dict[str, Any]] = {}
        self._last_good_candle_cache: Dict[str, Dict[str, Any]] = {}
        self._cycle_kronos_forecasts: Dict[str, Any] = {}
        self._symbol_market_data_errors: Dict[str, int] = {}
        self._symbol_market_data_cooldown_until: Dict[str, float] = {}
        self._symbol_post_loss_cooldown_until: Dict[str, float] = {}  # [KRONOS PATCH E]
        self._symbol_510_quarantine_until: Dict[str, float] = self._load_symbol_510_quarantine()
        self._last_universe_diagnostics: Dict[str, Any] = {}
        self.last_cycle_diagnostics: Dict[str, Any] = {
            "cycle": 0,
            "symbols_scanned": 0,
            "executed": 0,
            "blocked": 0,
            "status_counts": {},
            "top_blockers": [],
            "examples": [],
            "elapsed_seconds": 0.0,
        }
        self.symbol_states: Dict[str, Dict[str, Any]] = {
            symbol: {
                "positions": [],
                "balance": None,
                "features": None,
                "signal": None,
                "decision": None,
                "setup_quality": None,
                "risk": None,
                "strategy_decision": None,
                "kronos_forecast": None,
                "status": "idle",
                "last_error": None,
                "last_cycle_time": None,
                "market": None,
            }
            for symbol in self.symbols
        }

        # ── WebSocket broadcast queue ─────────────────────────────────────────
        self._ws_callbacks: List[Callable] = []

    @staticmethod
    def _coerce_dict(value: Any) -> Dict[str, Any]:
        if isinstance(value, dict):
            return value
        if isinstance(value, str):
            try:
                parsed = json.loads(value or "{}")
            except (TypeError, json.JSONDecodeError):
                return {}
            return parsed if isinstance(parsed, dict) else {}
        return {}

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
        self.session_started_at = time.time()
        await self._restore_cycle_count()
        restored_context = await self._restore_paper_positions()
        await self._start_paper_session(restored_context)
        await self._refresh_adaptive_strategy()
        if settings.kronos_brain_enabled:
            try:
                # PAPER_REALISM: NOTE_8 warm Kronos once so the first symbols do not all die on cold-load timeout.
                await asyncio.wait_for(self.kronos_forecast_agent.warmup(), timeout=45.0)
            except asyncio.TimeoutError:
                logger.warning("Kronos warmup timed out; continuing with lazy load")
            except Exception as exc:
                logger.warning("Kronos warmup failed; continuing with lazy load: %s", exc)
        if self._position_manage_task is None or self._position_manage_task.done():
            self._position_manage_task = asyncio.create_task(self._fast_position_manage_loop())
        logger.info(f"Orchestrator started. Symbols: {', '.join(self.symbols)}, Paper: {settings.paper_trading}")
        while self.running:
            try:
                await self.run_cycle()
                await self.alerts.heartbeat({
                    "cycle": self.cycle_count,
                    "running": self.running,
                    "halt_trading": self.halt_trading,
                    "risk_flags": self.risk_flags,
                })
            except Exception as exc:
                self.last_error = str(exc)
                logger.error(f"Cycle error: {exc}", exc_info=True)
                await self.alerts.send("cycle_error", {"message": str(exc)}, severity="error")
                await self._broadcast("error", {"message": str(exc)})
            await asyncio.sleep(settings.cycle_interval_seconds)

    def stop(self):
        self.running = False
        if self._position_manage_task and not self._position_manage_task.done():
            self._position_manage_task.cancel()

    async def shutdown(self) -> None:
        # PAPER_REALISM: SESSION_1 finalize the active paper session on clean shutdown.
        self.stop()
        await self._finish_paper_session()

    async def _fast_position_manage_loop(self) -> None:
        interval = max(1.0, float(getattr(settings, "position_manage_interval_seconds", 5.0) or 5.0))
        while self.running:
            try:
                closed_positions = await self._manage_open_positions_locked()
                if closed_positions:
                    await self._refresh_adaptive_strategy()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Fast position management loop failed: %s", exc, exc_info=True)
            await asyncio.sleep(interval)

    async def _manage_open_positions_locked(self) -> List[Dict[str, Any]]:
        async with self._position_manage_lock:
            return await self._manage_open_positions()

    async def _restore_paper_positions(self) -> Dict[str, Any]:
        restored_context: Dict[str, Any] = {
            "restored_positions": 0,
            "restored_orders": 0,
            "session_ids": [],
            "started_at": None,
        }
        if not settings.paper_trading or not hasattr(self.client, "restore_open_positions"):
            return restored_context
        try:
            open_trades = await get_open_trades()
            restored_context["session_ids"] = sorted(
                {
                    str(trade.get("session_id") or "").strip()
                    for trade in open_trades
                    if str(trade.get("session_id") or "").strip()
                }
            )
            if open_trades:
                restored_context["started_at"] = min(
                    float(trade.get("timestamp") or time.time()) for trade in open_trades
                )
            metrics = await get_metrics()
            restored = await self.client.restore_open_positions(
                open_trades,
                realised_pnl=float(metrics.get("total_pnl", 0.0) or 0.0),
                initial_equity=float(settings.paper_initial_equity or 0.0),
            )
            restored_context["restored_positions"] = int(restored or 0)
            restored_orders = 0
            if hasattr(self.client, "restore_pending_orders"):
                restored_orders = await self.client.restore_pending_orders()
            restored_context["restored_orders"] = int(restored_orders or 0)
            if restored:
                logger.info("Restored %s paper open positions from DB", restored)
            if restored_orders:
                logger.info("Restored %s paper pending orders from DB", restored_orders)
        except Exception as exc:
            logger.warning("Paper position restore failed: %s", exc)
        return restored_context

    async def _start_paper_session(self, restored_context: Optional[Dict[str, Any]] = None) -> None:
        if not settings.paper_trading:
            return
        restored_context = restored_context or {}
        final_equity = None
        if hasattr(self.client, "get_wallet_ledger_snapshot"):
            try:
                snapshot = self.client.get_wallet_ledger_snapshot()
                final_equity = float(snapshot.get("equity") or 0.0)
            except Exception:
                final_equity = None
        restored_positions = int(restored_context.get("restored_positions") or 0)
        restored_orders = int(restored_context.get("restored_orders") or 0)
        restored_session_ids = [sid for sid in restored_context.get("session_ids") or [] if sid]
        if restored_positions > 0 or restored_orders > 0:
            chosen_session_id: Optional[str] = None
            chosen_session: Optional[Dict[str, Any]] = None
            for session_id in restored_session_ids:
                session = await get_paper_session(session_id)
                if session is None:
                    continue
                if chosen_session is None or float(session.get("started_at") or 0.0) > float(chosen_session.get("started_at") or 0.0):
                    chosen_session = session
                    chosen_session_id = session_id
            if chosen_session_id and chosen_session:
                # PAPER_REALISM: SESSION_1 close any stray "open" paper sessions from prior buggy restarts,
                # then reopen the true operational session we are resuming.
                await repair_open_paper_sessions(time.time(), final_equity)
                self.session_id = chosen_session_id
                self.session_started_at = float(
                    chosen_session.get("started_at")
                    or restored_context.get("started_at")
                    or time.time()
                )
                await reopen_paper_session(chosen_session_id)
                logger.info(
                    "PAPER_REALISM SESSION_1 resumed paper session %s with %s restored positions and %s restored pending orders",
                    self.session_id,
                    restored_positions,
                    restored_orders,
                )
                return
        # PAPER_REALISM: SESSION_1 repair any previously unclosed session before opening a new one.
        await repair_open_paper_sessions(time.time(), final_equity)
        self.session_id = f"session_{int(time.time())}"
        self.session_started_at = time.time()
        await create_paper_session(
            self.session_id,
            self.session_started_at,
            final_equity,
            note="paper_engine_session",
        )
        logger.info("PAPER_REALISM SESSION_1 started paper session %s", self.session_id)

    async def _finish_paper_session(self) -> None:
        if not settings.paper_trading or not self.session_id:
            return
        final_equity = None
        if hasattr(self.client, "get_wallet_ledger_snapshot"):
            try:
                snapshot = self.client.get_wallet_ledger_snapshot()
                final_equity = float(snapshot.get("equity") or 0.0)
            except Exception:
                final_equity = None
        await close_paper_session(self.session_id, time.time(), final_equity)
        logger.info("PAPER_REALISM SESSION_1 closed paper session %s", self.session_id)

    async def get_current_session(self) -> Optional[Dict[str, Any]]:
        # PAPER_REALISM: SESSION_1 expose persisted session metadata for API filters and status.
        if not self.session_id:
            return None
        session = await get_paper_session(self.session_id)
        if (
            session
            and settings.paper_trading
            and self.running
            and session.get("ended_at") not in (None, "")
        ):
            # PAPER_REALISM: SESSION_1 keep the resumed operational session visibly active
            # even if an older overlapping process closed the row after we resumed it.
            await reopen_paper_session(self.session_id)
            session = await get_paper_session(self.session_id)
        return session

    def current_session_trade_fields(self) -> Dict[str, Any]:
        # PAPER_REALISM: SESSION_1 stamp new trades with the active persistent session id.
        return {"session_id": self.session_id} if self.session_id else {}

    async def _handle_partial_fill_event(self, event: Dict[str, Any]) -> None:
        # PAPER_REALISM: PATCH_4 track explicit partial-fill events without triggering new entries.
        logger.info("[PAPER_REALISM] Partial fill: %s", event)
        symbol = str(event.get("symbol") or "")
        if symbol:
            state = self.symbol_states.get(symbol, {})
            state["last_partial_fill"] = event
            state["status"] = "partially_filled"
            self.symbol_states[symbol] = state

    # ── Single Cycle ──────────────────────────────────────────────────────────

    async def run_cycle(self, symbol: Optional[str] = None) -> Dict[str, Any]:
        if self._cycle_lock.locked():
            return {
                "status": "busy",
                "cycle": self.cycle_count,
                "symbols": [symbol.upper()] if symbol else self.symbols[:settings.max_symbols_per_cycle],
                "results": [],
                "executed": 0,
                "closed": 0,
                "reason": "cycle already running",
            }
        async with self._cycle_lock:
            return await self._run_cycle_unlocked(symbol=symbol)

    async def _run_cycle_unlocked(self, symbol: Optional[str] = None) -> Dict[str, Any]:
        cycle_start = time.time()
        self.cycle_count += 1
        self.last_cycle_time = cycle_start
        await save_agent_param("cycle_count", self.cycle_count)
        await save_agent_param("last_cycle_time", self.last_cycle_time)

        symbols = [symbol.upper()] if symbol else self.symbols
        logger.info(f"=== Cycle #{self.cycle_count}: {', '.join(symbols)} ===")
        await self._broadcast("cycle_start", {"cycle": self.cycle_count, "symbols": symbols})
        self._paper_discovery_used_in_cycle = 0
        self._cycle_candle_cache = {}
        self._cycle_kronos_forecasts = {}
        await self._refresh_paper_entry_starvation_state()
        closed_positions = await self._manage_open_positions_locked()
        if closed_positions:
            await self._refresh_adaptive_strategy()

        await self._check_kill_switch()
        if self.halt_trading:
            reason = "; ".join(self.risk_flags[-3:]) or "kill switch active"
            logger.error("Trading halted: %s", reason)
            await self._broadcast("risk_halt", {
                "halt_trading": True,
                "risk_flags": self.risk_flags,
            })
            await self.alerts.send("risk_halt", {"risk_flags": self.risk_flags}, severity="critical")
            return {
                "status": "halted",
                "cycle": self.cycle_count,
                "symbols": symbols,
                "results": [],
                "executed": 0,
                "closed": len(closed_positions),
                "reason": reason,
            }

        scan_symbols = self._select_symbols_for_cycle(symbols)
        self._cycle_candle_cache = {}
        self._cycle_kronos_forecasts = {}
        if settings.kronos_brain_enabled:
            prefetch_limit = max(0, int(settings.kronos_prefetch_symbols_per_cycle or 0))
            if prefetch_limit > 0:
                await self._prefetch_kronos_forecasts(scan_symbols[:prefetch_limit])

        results = []
        mid_cycle_closed = 0
        manage_every = max(1, int(settings.position_manage_every_n_symbols or 1))
        for index, active_symbol in enumerate(scan_symbols):
            if index > 0 and index % manage_every == 0:
                managed_closed = await self._manage_open_positions_locked()
                if managed_closed:
                    mid_cycle_closed += len(managed_closed)
                    closed_positions.extend(managed_closed)
                    await self._refresh_adaptive_strategy()

            if active_symbol not in self.execution_agents:
                self.execution_agents[active_symbol] = ExecutionAgent(self.client, active_symbol)
                self.symbol_states[active_symbol] = {
                    "positions": [],
                    "balance": None,
                    "features": None,
                    "signal": None,
                    "decision": None,
                    "risk": None,
                    "strategy_decision": None,
                    "kronos_forecast": None,
                    "status": "idle",
                    "last_error": None,
                    "last_cycle_time": None,
                    "market": None,
                }
                if active_symbol not in self.symbols:
                    self.symbols.append(active_symbol)
            results.append(await self._run_symbol_cycle(active_symbol))

        managed_closed = await self._manage_open_positions_locked()
        if managed_closed:
            mid_cycle_closed += len(managed_closed)
            closed_positions.extend(managed_closed)
            await self._refresh_adaptive_strategy()

        executed = [r for r in results if r.get("status") == "executed"]
        if executed:
            self._cycles_since_entry = 0
            self._paper_entry_starvation_active = False
        else:
            self._cycles_since_entry += 1
        post_close_status = self._schedule_post_close_analysis()
        elapsed = time.time() - cycle_start
        self.last_cycle_diagnostics = self._build_cycle_diagnostics(
            results=results,
            elapsed_seconds=elapsed,
        )
        await self._broadcast("cycle_diagnostics", self.last_cycle_diagnostics)
        logger.info(
            f"Cycle #{self.cycle_count} scanned {len(scan_symbols)} symbols "
            f"in {elapsed:.2f}s; executed {len(executed)}; post-close learning {post_close_status}"
        )
        return {
            "status": "completed",
            "cycle": self.cycle_count,
            "symbols": scan_symbols,
            "results": results,
            "executed": len(executed),
            "closed": len(closed_positions),
            "post_close_updates": self._last_post_close_updates,
            "post_close_status": post_close_status,
            "diagnostics": self.last_cycle_diagnostics,
        }

    async def _restore_cycle_count(self) -> None:
        try:
            saved_count = await load_agent_param("cycle_count", 0)
            saved_last_cycle = await load_agent_param("last_cycle_time", None)
            self.cycle_count = max(int(saved_count or 0), self.cycle_count)
            self.last_cycle_time = float(saved_last_cycle) if saved_last_cycle else self.last_cycle_time
            if self.cycle_count:
                logger.info("Restored persistent cycle count: %s", self.cycle_count)
        except Exception as exc:
            logger.warning("Cycle count restore failed: %s", exc)

    def _build_cycle_diagnostics(
        self,
        *,
        results: List[Dict[str, Any]],
        elapsed_seconds: float,
    ) -> Dict[str, Any]:
        status_counts = Counter(str(result.get("status") or "unknown") for result in results)
        blocker_counts: Counter[str] = Counter()
        examples: List[Dict[str, Any]] = []

        for result in results:
            status = str(result.get("status") or "unknown")
            if status == "executed":
                continue

            reason = str(result.get("reason") or result.get("error") or status)
            category = self._blocker_category(status, reason)
            blocker_counts[category] += 1
            if len(examples) < 8:
                examples.append({
                    "symbol": result.get("symbol"),
                    "status": status,
                    "category": category,
                    "reason": reason[:220],
                })

        return {
            "cycle": self.cycle_count,
            "symbols_scanned": len(results),
            "executed": status_counts.get("executed", 0),
            "blocked": len(results) - status_counts.get("executed", 0),
            "status_counts": dict(status_counts),
            "top_blockers": [
                {"reason": reason, "count": count}
                for reason, count in blocker_counts.most_common(6)
            ],
            "examples": examples,
            "elapsed_seconds": round(elapsed_seconds, 3),
            "universe": self._last_universe_diagnostics,
        }

    @staticmethod
    def _blocker_category(status: str, reason: str) -> str:
        text = f"{status} {reason}".lower()
        if "missing candle" in text or "feature error" in text or "ticker unavailable" in text or "cooldown" in text:
            return "market data unavailable"
        if "neutral" in text or "no directional signal" in text:
            return "neutral/no edge"
        if "strategy filter" in text or "strategy_filtered" in text or "cash" in text:
            return "strategy regime filter"
        if "higher timeframe" in text or "htf" in text:
            return "higher timeframe conflict"
        if "volume" in text:
            return "volume/liquidity gate"
        if "confidence" in text or "below minimum" in text:
            return "confidence gate"
        if "vwap" in text:
            return "vwap alignment gate"
        if "rsi" in text or "overbought" in text or "oversold" in text:
            return "overextension gate"
        if "weak-edge" in text or "weak edge" in text:
            return "weak edge"
        if "risk" in text or "kelly" in text or "exposure" in text or "position" in text:
            return "risk/exposure gate"
        if "execution" in text or "order" in text:
            return "execution error"
        if "error" in text:
            return "technical error"
        return status.replace("_", " ")

    def _select_symbols_for_cycle(self, symbols: List[str]) -> List[str]:
        if not symbols:
            return []

        limit = settings.max_symbols_per_cycle
        adaptive = self.learning_agent.adaptive_params or {}
        improve_symbols = set(adaptive.get("improve_symbols") or [])
        preferred_symbols = [
            symbol for symbol in adaptive.get("preferred_symbols") or []
            if symbol in symbols
        ]

        selection = self.universe_selector.select(
            symbols,
            limit=limit,
            offset=self._symbol_scan_offset,
            preferred_symbols=preferred_symbols,
            improve_symbols=improve_symbols,
            is_cooldown=self._is_symbol_market_data_cooldown,
        )
        self._symbol_scan_offset = selection.next_offset
        self._last_universe_diagnostics = selection.diagnostics
        return selection.symbols

    def _symbol_510_quarantine_state_path(self) -> Path:
        raw_path = Path(settings.symbol_510_quarantine_state_file or "db/symbol_510_quarantine.json")
        if raw_path.is_absolute():
            return raw_path
        return Path(__file__).resolve().parents[1] / raw_path

    def _load_symbol_510_quarantine(self) -> Dict[str, float]:
        path = self._symbol_510_quarantine_state_path()
        try:
            data = json.loads(path.read_text())
        except FileNotFoundError:
            return {}
        except Exception as exc:
            logger.warning("Could not load 510 quarantine state from %s: %s", path, exc)
            return {}

        now = time.time()
        result: Dict[str, float] = {}
        if isinstance(data, dict):
            for symbol, until in data.items():
                try:
                    until_float = float(until or 0.0)
                except (TypeError, ValueError):
                    continue
                if until_float > now:
                    result[str(symbol).upper()] = until_float
        return result

    def _save_symbol_510_quarantine(self) -> None:
        path = self._symbol_510_quarantine_state_path()
        now = time.time()
        active = {
            symbol: until
            for symbol, until in self._symbol_510_quarantine_until.items()
            if float(until or 0.0) > now
        }
        self._symbol_510_quarantine_until = active
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(active, indent=2, sort_keys=True))
        except Exception as exc:
            logger.warning("Could not save 510 quarantine state to %s: %s", path, exc)

    def _is_symbol_market_data_cooldown(self, symbol: str) -> bool:
        normalized = str(symbol or "").upper()
        quarantine_until = float(self._symbol_510_quarantine_until.get(normalized, 0.0) or 0.0)
        if quarantine_until > time.time():
            return True
        if quarantine_until > 0:
            self._symbol_510_quarantine_until.pop(normalized, None)
            self._save_symbol_510_quarantine()

        until = float(self._symbol_market_data_cooldown_until.get(normalized, 0.0) or 0.0)
        if until <= 0:
            return False
        if until > time.time():
            return True
        self._symbol_market_data_cooldown_until.pop(normalized, None)
        self._symbol_market_data_errors.pop(normalized, None)
        return False

    def _is_symbol_post_loss_cooldown(self, symbol: str) -> bool:
        # [KRONOS PATCH E]
        normalized = str(symbol or "").upper()
        until = float(self._symbol_post_loss_cooldown_until.get(normalized, 0.0) or 0.0)
        now = time.time()
        if until > now:
            return True
        if until > 0:
            self._symbol_post_loss_cooldown_until.pop(normalized, None)
        return False

    def _arm_symbol_post_loss_cooldown(self, symbol: str) -> None:
        # [KRONOS PATCH E]
        cooldown = max(0, int(settings.kronos_post_loss_symbol_cooldown_seconds or 0))
        if cooldown <= 0:
            return
        self._symbol_post_loss_cooldown_until[str(symbol or "").upper()] = (
            time.time() + cooldown
        )

    @staticmethod
    def _should_arm_symbol_post_loss_cooldown(
        *,
        close_reason: Optional[str],
        pnl: float,
        manager_reason: Optional[str] = None,
    ) -> bool:
        # [KRONOS PATCH E]
        normalized_reason = str(close_reason or "").lower()
        if normalized_reason in {"stop_loss", "max_loss_stop"}:
            return pnl <= 0
        if normalized_reason == "kronos_manager_close":
            return pnl <= 0 and "bleeding_hard=yes" in str(manager_reason or "")
        return False

    def _record_symbol_market_data_error(self, symbol: str, reason: str) -> str:
        normalized = str(symbol or "").upper()
        client_errors = getattr(self.client, "_last_market_data_errors", {}) or {}
        detail = str(client_errors.get(normalized) or "")
        if detail and detail not in reason:
            reason = f"{reason}: {detail}"

        if "MEXC API error 510" in reason or "error 510" in reason:
            quarantine = max(0, int(settings.symbol_510_quarantine_seconds or 0))
            if quarantine > 0:
                self._symbol_510_quarantine_until[normalized] = time.time() + quarantine
                self._save_symbol_510_quarantine()
                logger.warning(
                    "%s: MEXC 510 market data error; quarantined for %ss",
                    normalized,
                    quarantine,
                )
                return f"{reason}; 510 quarantine {quarantine}s"

        count = int(self._symbol_market_data_errors.get(normalized, 0) or 0) + 1
        self._symbol_market_data_errors[normalized] = count
        threshold = max(1, int(settings.symbol_market_data_error_threshold or 1))
        if count >= threshold:
            cooldown = max(0, int(settings.symbol_market_data_cooldown_seconds or 0))
            if cooldown > 0:
                self._symbol_market_data_cooldown_until[normalized] = time.time() + cooldown
                logger.warning(
                    "%s: market data unavailable (%s); cooldown %ss after %s errors",
                    normalized,
                    reason,
                    cooldown,
                    count,
                )
                return f"{reason}; cooldown {cooldown}s after {count} market data errors"
        return reason

    def _clear_symbol_market_data_error(self, symbol: str) -> None:
        normalized = str(symbol or "").upper()
        self._symbol_market_data_errors.pop(normalized, None)
        self._symbol_market_data_cooldown_until.pop(normalized, None)

    async def _run_symbol_cycle(self, symbol: str) -> Dict[str, Any]:
        symbol_start = time.time()
        self.symbol = symbol
        self.execution_agent = self.execution_agents[symbol]
        state = self.symbol_states.setdefault(symbol, {})
        state["last_cycle_time"] = symbol_start
        state["last_error"] = None
        state["decision"] = None
        state["setup_quality"] = None
        state["risk"] = None

        try:
            if self.halt_trading:
                state["status"] = "halted"
                return {"symbol": symbol, "status": "halted", "reason": "kill switch active"}

            # ── 1. Fetch balance & positions ──────────────────────────────────
            self.current_balance = await self._get_account_balance()
            symbol_positions = await self.execution_agent.sync_positions()
            self.current_positions = await self.client.get_positions()
            state["balance"] = self.current_balance
            state["positions"] = symbol_positions
            await self._broadcast("positions", {
                "symbol": symbol,
                "positions": await self._positions_to_dict(symbol_positions),
                "balance": self._balance_to_dict(self.current_balance),
            })

            # ── 2. Fetch market data ──────────────────────────────────────────
            candles = self._cycle_candle_cache.get(symbol)
            if candles is None:
                try:
                    candles = await asyncio.wait_for(
                        fetch_multi_timeframe(self.client, symbol),
                        timeout=8.0,
                    )
                except asyncio.TimeoutError:
                    candles = self._last_good_candle_cache.get(symbol)
                    if candles is None:
                        logger.warning("%s: market data timeout while fetching candles; skipping", symbol)
                        state["status"] = "skipped"
                        reason = self._record_symbol_market_data_error(symbol, "candle fetch timeout")
                        return {"symbol": symbol, "status": "skipped", "reason": reason}
                    logger.warning("%s: candle fetch timeout; using last good cached candles", symbol)
                self._cycle_candle_cache[symbol] = candles
                if candles:
                    self._last_good_candle_cache[symbol] = candles
            df_1m = candles.get("1m")
            df_5m = candles.get("5m")
            df_1h = candles.get("1h")

            if df_1m is None or df_5m is None:
                logger.warning("%s: missing candle data, skipping", symbol)
                state["status"] = "skipped"
                reason = self._record_symbol_market_data_error(symbol, "missing candles")
                return {"symbol": symbol, "status": "skipped", "reason": reason}

            try:
                ticker = await asyncio.wait_for(fetch_ticker(self.client, symbol), timeout=5.0)
            except asyncio.TimeoutError:
                logger.warning("%s: market data timeout while fetching ticker; skipping", symbol)
                state["status"] = "skipped"
                reason = self._record_symbol_market_data_error(symbol, "ticker fetch timeout")
                return {"symbol": symbol, "status": "skipped", "reason": reason}
            if ticker is None or float(getattr(ticker, "last_price", 0.0) or 0.0) <= 0.0:
                state["status"] = "skipped"
                reason = self._record_symbol_market_data_error(symbol, "ticker unavailable")
                return {"symbol": symbol, "status": "skipped", "reason": reason}

            self._clear_symbol_market_data_error(symbol)

            if ticker:
                market = {
                    "symbol": symbol,
                    "price": ticker.last_price,
                    "change_24h": ticker.change_24h,
                    "volume_24h": ticker.volume_24h,
                    "open_interest": float(getattr(ticker, "hold_vol", 0.0) or 0.0),
                }
                state["market"] = market
                await self._broadcast("market_data", market)

            features = compute_features(df_1m)
            features_5m = compute_features(df_5m)
            if features is None or features_5m is None:
                logger.warning("%s: could not compute features", symbol)
                state["status"] = "skipped"
                return {"symbol": symbol, "status": "skipped", "reason": "feature error"}

            self.last_features = features
            state["features"] = features
            try:
                kronos_forecast = await asyncio.wait_for(
                    self._forecast_with_kronos(
                        symbol=symbol,
                        candles={
                            "1m": df_1m,
                            "5m": df_5m,
                            "1h": df_1h,
                        },
                    ),
                    timeout=45.0 if not self.kronos_forecast_agent.is_ready() else 20.0,
                )
            except asyncio.TimeoutError:
                logger.warning("%s: Kronos forecast timeout; skipping", symbol)
                state["status"] = "skipped"
                return {"symbol": symbol, "status": "skipped", "reason": "Kronos forecast timeout"}
            state["kronos_forecast"] = kronos_forecast
            await self._broadcast("kronos_forecast", kronos_forecast.to_dict())

            if settings.kronos_brain_enabled:
                return await self._run_kronos_brain_symbol_cycle(
                    symbol=symbol,
                    symbol_start=symbol_start,
                    state=state,
                    features=features,
                    features_5m=features_5m,
                    kronos_forecast=kronos_forecast,
                    ticker=ticker,
                )

            strategy_decision = await self._select_strategy(
                symbol=symbol,
                candles_1h=df_1h,
                ticker=ticker,
                balance=self.current_balance,
            )
            state["strategy_decision"] = strategy_decision
            await self._broadcast("strategy_decision", strategy_decision.to_dict())
            previous_strategy = self.current_strategy.get(symbol)
            if previous_strategy and previous_strategy != strategy_decision.strategy:
                logger.info(
                    "%s | strategy dry-run change: %s -> %s | %s",
                    symbol,
                    previous_strategy,
                    strategy_decision.strategy,
                    strategy_decision.reason,
                )
            self.current_strategy[symbol] = strategy_decision.strategy

            # ── 3. Signal Agent ───────────────────────────────────────────────
            signal = self.signal_agent.run(features)
            self.last_signal = signal
            state["signal"] = signal

            await self._broadcast("signal", {"symbol": symbol, **signal.to_dict()})

            if signal.signal == "neutral":
                strategy_signal = self._strategy_candidate_signal(
                    strategy_decision=strategy_decision,
                    signal=signal,
                    features=features,
                    features_5m=features_5m,
                )
                if strategy_signal is None:
                    logger.info("%s: neutral signal, skipping decision", symbol)
                    state["status"] = "neutral"
                    return {"symbol": symbol, "status": "neutral", "signal": signal.to_dict()}

                signal = strategy_signal
                self.last_signal = signal
                state["signal"] = signal
                await self._broadcast("signal", {"symbol": symbol, **signal.to_dict()})
                logger.info("%s: strategy candidate promoted neutral signal to %s", symbol, signal.signal)
            else:
                strategy_signal = self._strategy_override_signal(
                    strategy_decision=strategy_decision,
                    signal=signal,
                    features=features,
                    features_5m=features_5m,
                )
                if strategy_signal is not None:
                    signal = strategy_signal
                    self.last_signal = signal
                    state["signal"] = signal
                    await self._broadcast("signal", {"symbol": symbol, **signal.to_dict()})
                    logger.info("%s: strategy override changed weak signal to %s", symbol, signal.signal)

            allowed, strategy_reason = self._strategy_allows_signal(strategy_decision, signal.signal)
            if not allowed:
                logger.info("%s: strategy filter blocked signal: %s", symbol, strategy_reason)
                state["status"] = "strategy_filtered"
                return {
                    "symbol": symbol,
                    "status": "strategy_filtered",
                    "reason": strategy_reason,
                    "signal": signal.to_dict(),
                    "strategy_decision": strategy_decision.to_dict(),
                }

            strategy_candidate = self._is_strategy_candidate_signal(signal)
            if not strategy_candidate and not self._passes_higher_timeframe_filter(signal.signal, features_5m):
                reason = f"Higher timeframe filter ({settings.higher_timeframe_filter_mode}) blocked signal"
                logger.info("%s: %s", symbol, reason)
                state["status"] = "filtered"
                return {"symbol": symbol, "status": "filtered", "reason": reason, "signal": signal.to_dict()}

            # ── 4. Performance metrics ────────────────────────────────────────
            performance = await get_metrics(symbol)
            global_performance = await get_metrics()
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
                "global_performance": global_performance,
                "strategy_decision": strategy_decision.to_dict(),
                "kronos_forecast": kronos_forecast.to_dict(),
                "adaptive_strategy": self.learning_agent.adaptive_params,
            }
            decision = await self.decision_agent.decide(signal, market_state, performance)
            self.last_decision = decision
            state["decision"] = decision

            await self._broadcast("decision", {"symbol": symbol, **decision.to_dict()})

            if decision.action == "hold":
                discovery_decision = self._paper_discovery_decision(
                    symbol=symbol,
                    hold_decision=decision,
                    signal=signal,
                    strategy_decision=strategy_decision,
                    features=features,
                    features_5m=features_5m,
                )
                if discovery_decision is None:
                    logger.info("%s: decision HOLD — %s", symbol, decision.reason)
                    state["status"] = "hold"
                    return {"symbol": symbol, "status": "hold", "reason": decision.reason}

                decision = discovery_decision
                self.last_decision = decision
                state["decision"] = decision
                await self._broadcast("decision", {"symbol": symbol, **decision.to_dict()})
                logger.info("%s: paper discovery entry accepted — %s", symbol, decision.reason)

            allowed, strategy_reason = self._strategy_allows_signal(strategy_decision, decision.action)
            if not allowed:
                logger.info("%s: strategy filter blocked decision: %s", symbol, strategy_reason)
                state["status"] = "strategy_filtered"
                return {
                    "symbol": symbol,
                    "status": "strategy_filtered",
                    "reason": strategy_reason,
                    "decision": decision.to_dict(),
                    "strategy_decision": strategy_decision.to_dict(),
                }

            setup_quality = await self.setup_quality_engine.evaluate(
                symbol=symbol,
                decision=decision,
                features=features,
                strategy_decision=strategy_decision,
            )
            state["setup_quality"] = setup_quality
            await self._broadcast("setup_quality", {"symbol": symbol, **setup_quality.to_dict()})

            if not setup_quality.approved:
                action_fallback_negative = (
                    setup_quality.matched_scope == "action_fallback"
                    and setup_quality.expectancy < 0
                    and setup_quality.sample_count >= settings.setup_quality_action_fallback_hard_veto_min_samples
                )
                if action_fallback_negative:
                    logger.info("%s: setup quality veto: %s", symbol, setup_quality.reason)
                    state["status"] = "setup_filtered"
                    return {
                        "symbol": symbol,
                        "status": "setup_filtered",
                        "reason": setup_quality.reason,
                        "decision": decision.to_dict(),
                        "setup_quality": setup_quality.to_dict(),
                        "strategy_decision": strategy_decision.to_dict(),
                    }

                calibration = decision.calibration or {}
                is_discovery_trade = bool(calibration.get("paper_discovery_trade"))
                is_ml_confirmed_discovery = bool(calibration.get("ml_confirmed_discovery"))
                is_kronos_confirmed_discovery = bool(calibration.get("kronos_confirmed_discovery"))
                kronos_strong_probe = (
                    is_kronos_confirmed_discovery
                    and float(calibration.get("kronos_confidence", 0.0) or 0.0) >= 0.90
                    and float(calibration.get("kronos_edge_multiple", 0.0) or 0.0) >= 4.0
                )
                discovery_min_setup_quality = (
                    settings.paper_kronos_probe_setup_bypass_quality
                    if is_kronos_confirmed_discovery
                    else 0.35
                )
                discovery_can_continue = (
                    settings.paper_trading
                    and is_discovery_trade
                    and (is_ml_confirmed_discovery or is_kronos_confirmed_discovery)
                    and (setup_quality.quality_score >= discovery_min_setup_quality or kronos_strong_probe)
                )
                if not discovery_can_continue:
                    logger.info("%s: setup quality veto: %s", symbol, setup_quality.reason)
                    state["status"] = "setup_filtered"
                    return {
                        "symbol": symbol,
                        "status": "setup_filtered",
                        "reason": setup_quality.reason,
                        "decision": decision.to_dict(),
                        "setup_quality": setup_quality.to_dict(),
                        "strategy_decision": strategy_decision.to_dict(),
                    }

                calibration = dict(calibration)
                calibration["setup_quality_discovery_bypass"] = True
                discovery_risk_multiplier = (
                    settings.paper_kronos_probe_risk_multiplier
                    if is_kronos_confirmed_discovery
                    else settings.paper_discovery_risk_multiplier
                )
                calibration["setup_risk_multiplier"] = min(
                    float(calibration.get("setup_risk_multiplier", 1.0) or 1.0),
                    discovery_risk_multiplier,
                    max(0.05, float(setup_quality.risk_multiplier or 0.0)),
                )
                decision = Decision(
                    action=decision.action,
                    confidence=max(settings.min_confidence, min(0.66, float(decision.confidence or 0.0) - 0.04)),
                    reason=f"{decision.reason} | SetupQuality discovery bypass: {setup_quality.reason}",
                    raw_response=decision.raw_response,
                    setup_confidence=decision.setup_confidence,
                    openai_confidence=decision.openai_confidence,
                    calibration=calibration,
                )
                logger.info("%s: setup quality converted to paper discovery size reduction: %s", symbol, setup_quality.reason)

            decision = self._apply_setup_quality_to_decision(decision, setup_quality)
            self.last_decision = decision
            state["decision"] = decision
            await self._broadcast("decision", {"symbol": symbol, **decision.to_dict()})

            if self._is_symbol_post_loss_cooldown(symbol):
                # [KRONOS PATCH E]
                logger.info(
                    "%s: [KRONOS PATCH E] post-loss cooldown active, skipping entry",
                    symbol,
                )
                state["status"] = "hold"
                return {
                    "symbol": symbol,
                    "status": "hold",
                    "reason": f"post_loss_cooldown: {symbol}",
                }

            existing_open_trades = await get_open_trades(symbol)
            if existing_open_trades:
                reason = f"Active trade already exists for {symbol} ({len(existing_open_trades)} open)"
                logger.info("%s: %s", symbol, reason)
                state["status"] = "already_open"
                return {
                    "symbol": symbol,
                    "status": "already_open",
                    "reason": reason,
                    "decision": decision.to_dict(),
                }

            # ── 7. Risk Agent ─────────────────────────────────────────────────
            win_rate = performance.get("win_rate", 0.5)
            if performance.get("trade_count", 0) < 20 or win_rate <= 0:
                win_rate = 0.5
            contract_spec = await self.client.get_contract_spec(symbol)
            risk = self.risk_agent.evaluate(
                decision,
                self.current_balance,
                features,
                self.current_positions,
                win_rate=win_rate,
                contract_size=contract_spec.contract_size,
                symbol=symbol,
            )
            state["risk"] = risk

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

            opened_position = await self._find_opened_position_for_order(
                symbol,
                decision.action,
                exec_result.exchange_order_id or exec_result.order_id,
            )
            if opened_position:
                exec_result.order_id = opened_position.position_id
                exec_result.price = opened_position.avg_price or exec_result.price

            # ── 9. Record trade (partial — will update on close) ──────────────
            trade_id = await self.learning_agent.record_trade(
                result=exec_result,
                features=features,
                confidence=decision.confidence,
                reason=decision.reason,
                extra_indicators={
                    "contract_size": contract_spec.contract_size,
                    "kronos_forecast": kronos_forecast.to_dict(),
                    "decision_calibration": decision.calibration or {},
                },
                extra_trade_fields=self._entry_instrumentation_fields(
                    decision=decision,
                    risk=risk,
                    execution_result=exec_result,
                    ticker=ticker,
                ) | self.current_session_trade_fields(),
            )

            trade_event = {
                **exec_result.to_dict(),
                "trade_id": trade_id,
                "signal": signal.signal,
                "ml_prob": ml_prob,
                "kronos_forecast": kronos_forecast.to_dict(),
                "risk": risk.to_dict(),
                "setup_quality": setup_quality.to_dict(),
            }
            await self._broadcast("trade", trade_event)

            latest_balance = await self._get_account_balance()
            latest_positions = await self.client.get_positions()
            state["balance"] = latest_balance
            state["positions"] = [p for p in latest_positions if p.symbol == symbol]
            self.current_balance = latest_balance
            self.current_positions = latest_positions
            await self._broadcast("positions", {
                "symbol": symbol,
                "positions": await self._positions_to_dict(state["positions"]),
                "balance": self._balance_to_dict(latest_balance),
                "all_positions": await self._positions_to_dict(latest_positions),
            })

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

    async def _run_kronos_brain_symbol_cycle(
        self,
        *,
        symbol: str,
        symbol_start: float,
        state: Dict[str, Any],
        features: SignalFeatures,
        features_5m: SignalFeatures,
        kronos_forecast: Any,
        ticker: Any = None,
    ) -> Dict[str, Any]:
        performance = await get_metrics(symbol)
        global_performance = await get_metrics()
        self.learning_agent.performance_cache = performance

        signal, decision, strategy_decision = self._kronos_brain_decision(
            symbol=symbol,
            features=features,
            features_5m=features_5m,
            kronos_forecast=kronos_forecast,
            performance=performance,
            global_performance=global_performance,
        )
        state["signal"] = signal
        state["decision"] = decision
        state["strategy_decision"] = strategy_decision
        self.last_signal = signal
        self.last_decision = decision

        await self._broadcast("strategy_decision", strategy_decision.to_dict())
        await self._broadcast("signal", {"symbol": symbol, **signal.to_dict()})
        await self._broadcast("decision", {"symbol": symbol, **decision.to_dict()})

        existing_open_trades = await get_open_trades(symbol)
        if existing_open_trades:
            reason = f"Active trade already exists for {symbol} ({len(existing_open_trades)} open)"
            logger.info("%s: %s", symbol, reason)
            state["status"] = "already_open"
            return {
                "symbol": symbol,
                "status": "already_open",
                "reason": reason,
                "decision": decision.to_dict(),
                "strategy_decision": strategy_decision.to_dict(),
            }

        if decision.action == "hold":
            logger.info("%s: KronosBrain HOLD — %s", symbol, decision.reason)
            state["status"] = "hold"
            return {"symbol": symbol, "status": "hold", "reason": decision.reason}

        price_above_vwap = bool(features.price_above_vwap)
        if settings.kronos_vwap_filter_enabled:
            if decision.action == "long" and price_above_vwap:
                reason = "VWAP filter: long signal but price already above VWAP — against mean reversion"
                logger.info("%s: KronosBrain HOLD — %s", symbol, reason)
                state["status"] = "hold"
                return {
                    "symbol": symbol,
                    "status": "hold",
                    "reason": reason,
                    "decision": decision.to_dict(),
                    "strategy_decision": strategy_decision.to_dict(),
                }
            if decision.action == "short" and not price_above_vwap:
                reason = "VWAP filter: short signal but price already below VWAP — against mean reversion"
                logger.info("%s: KronosBrain HOLD — %s", symbol, reason)
                state["status"] = "hold"
                return {
                    "symbol": symbol,
                    "status": "hold",
                    "reason": reason,
                    "decision": decision.to_dict(),
                    "strategy_decision": strategy_decision.to_dict(),
                }

        volume_ratio = float(features.volume_ratio or 0.0)
        if volume_ratio > settings.kronos_volume_spike_max_ratio:
            reason = f"Volume filter: volume ratio {volume_ratio:.2f} too high — likely spike entry"
            logger.info("%s: KronosBrain HOLD — %s", symbol, reason)
            state["status"] = "hold"
            return {
                "symbol": symbol,
                "status": "hold",
                "reason": reason,
                "decision": decision.to_dict(),
                "strategy_decision": strategy_decision.to_dict(),
            }

        max_entry_atr = float(getattr(settings, "max_entry_atr_pct", 0.015))
        if max_entry_atr > 0 and features.atr_pct > max_entry_atr:
            reason = f"ATR filter: atr_pct {features.atr_pct:.4f} > max {max_entry_atr:.4f} — too volatile"
            logger.info("%s: KronosBrain HOLD — %s", symbol, reason)
            state["status"] = "hold"
            return {
                "symbol": symbol,
                "status": "hold",
                "reason": reason,
                "decision": decision.to_dict(),
                "strategy_decision": strategy_decision.to_dict(),
            }

        setup_quality = await self.setup_quality_engine.evaluate(
            symbol=symbol,
            decision=decision,
            features=features,
            strategy_decision=strategy_decision,
        )
        state["setup_quality"] = setup_quality
        await self._broadcast("setup_quality", {"symbol": symbol, **setup_quality.to_dict()})

        if not setup_quality.approved:
            clean_trade_count = await count_closed_trades_after_id(
                settings.setup_quality_clean_cutoff_trade_id
            )
            setup_quality_frozen = (
                settings.setup_quality_freeze_until_clean_trades > 0
                and clean_trade_count < settings.setup_quality_freeze_until_clean_trades
            )
            action_fallback_negative = (
                setup_quality.matched_scope == "action_fallback"
                and setup_quality.expectancy < 0
                and setup_quality.sample_count >= settings.setup_quality_action_fallback_hard_veto_min_samples
            )
            specific_negative = (
                setup_quality.matched_scope != "action_fallback"
                and setup_quality.expectancy < 0
                and setup_quality.sample_count >= 20
            )
            if not setup_quality_frozen and (action_fallback_negative or specific_negative):
                logger.info("%s: KronosBrain setup quality veto: %s", symbol, setup_quality.reason)
                state["status"] = "setup_filtered"
                return {
                    "symbol": symbol,
                    "status": "setup_filtered",
                    "reason": setup_quality.reason,
                    "decision": decision.to_dict(),
                    "setup_quality": setup_quality.to_dict(),
                    "strategy_decision": strategy_decision.to_dict(),
                }

            calibration = dict(decision.calibration or {})
            calibration["setup_quality_non_blocking"] = True
            calibration["setup_quality_freeze_active"] = setup_quality_frozen
            calibration["setup_quality_clean_trade_count"] = clean_trade_count
            calibration["setup_risk_multiplier"] = min(
                float(calibration.get("setup_risk_multiplier", 1.0) or 1.0),
                0.35,
            )
            freeze_note = (
                f"Setup quality freeze active ({clean_trade_count}/"
                f"{settings.setup_quality_freeze_until_clean_trades} clean trades); "
                if setup_quality_frozen else ""
            )
            decision = Decision(
                action=decision.action,
                confidence=max(settings.kronos_brain_min_confidence, float(decision.confidence or 0.0) - 0.04),
                reason=(
                    f"{decision.reason} | {freeze_note}"
                    f"Historical setup weak; size reduced instead of blocked: {setup_quality.reason}"
                ),
                raw_response=decision.raw_response,
                setup_confidence=decision.setup_confidence,
                openai_confidence=decision.openai_confidence,
                calibration=calibration,
            )

        decision = self._apply_setup_quality_to_decision(decision, setup_quality)
        self.last_decision = decision
        state["decision"] = decision
        await self._broadcast("decision", {"symbol": symbol, **decision.to_dict()})

        if self._is_symbol_post_loss_cooldown(symbol):
            # [KRONOS PATCH E]
            logger.info(
                "%s: [KRONOS PATCH E] post-loss cooldown active, skipping entry",
                symbol,
            )
            state["status"] = "hold"
            return {
                "symbol": symbol,
                "status": "hold",
                "reason": f"post_loss_cooldown: {symbol}",
            }

        # Stability guard: KronosBrain direct decisions must pass the same late-short
        # and toxic-hour filters as the paper discovery/objective paths.
        kronos_short_block, kronos_short_reason = self._late_short_guard(
            action=decision.action,
            features=features,
            features_5m=features_5m,
            setup_quality=float(setup_quality.quality_score or 0.0),
        )
        if kronos_short_block:
            logger.info("%s: KronosBrain HOLD — %s", symbol, kronos_short_reason)
            state["status"] = "hold"
            return {
                "symbol": symbol,
                "status": "hold",
                "reason": kronos_short_reason,
                "decision": decision.to_dict(),
                "setup_quality": setup_quality.to_dict(),
                "strategy_decision": strategy_decision.to_dict(),
            }

        win_rate = performance.get("win_rate", 0.5)
        if performance.get("trade_count", 0) < 20 or win_rate <= 0:
            win_rate = 0.5
        contract_spec = await self.client.get_contract_spec(symbol)
        risk = self.risk_agent.evaluate(
            decision,
            self.current_balance,
            features,
            self.current_positions,
            win_rate=win_rate,
            contract_size=contract_spec.contract_size,
            symbol=symbol,
        )
        state["risk"] = risk
        await self._broadcast("risk", {"symbol": symbol, **risk.to_dict()})

        if not risk.approved:
            logger.info("%s: KronosBrain risk VETO: %s", symbol, risk.reason)
            state["status"] = "vetoed"
            return {"symbol": symbol, "status": "vetoed", "reason": risk.reason}

        exec_result = await self.execution_agent.execute(decision, risk)
        if not exec_result.success:
            logger.error("%s: execution failed: %s", symbol, exec_result.error)
            state["status"] = "execution_failed"
            return {"symbol": symbol, "status": "execution_failed", "error": exec_result.error}

        opened_position = await self._find_opened_position_for_order(
            symbol,
            decision.action,
            exec_result.exchange_order_id or exec_result.order_id,
        )
        if opened_position:
            exec_result.order_id = opened_position.position_id
            exec_result.price = opened_position.avg_price or exec_result.price

        trade_id = await self.learning_agent.record_trade(
            result=exec_result,
            features=features,
            confidence=decision.confidence,
            reason=decision.reason,
            extra_indicators={
                "contract_size": contract_spec.contract_size,
                "kronos_forecast": kronos_forecast.to_dict(),
                "decision_calibration": decision.calibration or {},
            },
            extra_trade_fields=self._entry_instrumentation_fields(
                decision=decision,
                risk=risk,
                execution_result=exec_result,
                ticker=ticker,
            ) | self.current_session_trade_fields(),
        )

        trade_event = {
            **exec_result.to_dict(),
            "trade_id": trade_id,
            "signal": signal.signal,
            "ml_prob": None,
            "kronos_forecast": kronos_forecast.to_dict(),
            "risk": risk.to_dict(),
            "setup_quality": setup_quality.to_dict(),
        }
        await self._broadcast("trade", trade_event)

        latest_balance = await self._get_account_balance()
        latest_positions = await self.client.get_positions()
        state["balance"] = latest_balance
        state["positions"] = [p for p in latest_positions if p.symbol == symbol]
        self.current_balance = latest_balance
        self.current_positions = latest_positions
        await self._broadcast("positions", {
            "symbol": symbol,
            "positions": await self._positions_to_dict(state["positions"]),
            "balance": self._balance_to_dict(latest_balance),
            "all_positions": await self._positions_to_dict(latest_positions),
        })

        elapsed = time.time() - symbol_start
        logger.info("%s: KronosBrain cycle complete in %.2fs — %s", symbol, elapsed, decision.action)
        state["status"] = "executed"
        return {"symbol": symbol, "status": "executed", "trade": trade_event}

    def _entry_instrumentation_fields(
        self,
        *,
        decision: Decision,
        risk: Any,
        execution_result: Any = None,
        ticker: Any = None,
    ) -> Dict[str, Any]:
        entry_price = float(getattr(execution_result, "price", 0.0) or 0.0) or float(getattr(risk, "entry_price", 0.0) or 0.0)
        tp_price = float(getattr(execution_result, "tp_price", 0.0) or 0.0) or float(getattr(risk, "tp_price", 0.0) or 0.0)
        sl_price = float(getattr(execution_result, "sl_price", 0.0) or 0.0) or float(getattr(risk, "sl_price", 0.0) or 0.0)
        notional = float(getattr(risk, "notional", 0.0) or 0.0)
        planned_profit = float(getattr(risk, "planned_profit", 0.0) or 0.0)
        risk_amount = float(getattr(risk, "risk_amount", 0.0) or 0.0)
        calibration = self._coerce_dict(decision.calibration or {})
        forecast_payload = self._coerce_dict(calibration.get("kronos_forecast") or {})

        bid = float(getattr(ticker, "bid", 0.0) or 0.0) if ticker else 0.0
        ask = float(getattr(ticker, "ask", 0.0) or 0.0) if ticker else 0.0
        mid = (bid + ask) / 2.0 if bid > 0 and ask > 0 else 0.0
        spread_at_entry = ((ask - bid) / mid) if mid > 0 and ask >= bid else 0.0

        rr_at_entry = float(calibration.get("kronos_path_rr") or 0.0)
        if rr_at_entry <= 0 and risk_amount > 0:
            rr_at_entry = planned_profit / risk_amount

        estimated_fee = notional * fee_profile_value("maker", float(settings.maker_fee or settings.maker_taker_fee or 0.0))
        return {
            "timeframe": forecast_payload.get("timeframe") or settings.kronos_timeframe,
            "stop_loss_price": sl_price,
            "take_profit_price": tp_price,
            "stop_loss_pct": abs(entry_price - sl_price) / entry_price if entry_price > 0 and sl_price > 0 else 0.0,
            "take_profit_pct": abs(tp_price - entry_price) / entry_price if entry_price > 0 and tp_price > 0 else 0.0,
            "estimated_fee_at_entry": estimated_fee,
            "estimated_fee_at_exit": estimated_fee,
            "fee_profile": settings.active_fee_profile,
            "spread_at_entry": spread_at_entry,
            "signal_confidence": float(decision.confidence or 0.0),
            "rr_at_entry": rr_at_entry,
            "sl_atr_ratio_at_entry": float(getattr(risk, "sl_atr_ratio_at_entry", 0.0) or 0.0),
            "sl_guard_triggered": bool(getattr(risk, "sl_guard_triggered", False)),
            "sl_pct_original": float(getattr(risk, "sl_pct_original", 0.0) or 0.0),
            "mfe_pct": 0.0,
            "mae_pct": 0.0,
            "max_price_during_trade": entry_price,
            "min_price_during_trade": entry_price,
            "hold_minutes": 0.0,
        }

    def _kronos_brain_decision(
        self,
        *,
        symbol: str,
        features: SignalFeatures,
        features_5m: SignalFeatures,
        kronos_forecast: Any,
        performance: Dict[str, Any],
        global_performance: Dict[str, Any],
    ):
        model_confidence = float(getattr(kronos_forecast, "confidence", 0.0) or 0.0)
        forecast_payload = kronos_forecast.to_dict()
        available = bool(getattr(kronos_forecast, "available", False))
        direction = str(getattr(kronos_forecast, "direction", "neutral") or "neutral").lower()
        max_upside = float(getattr(kronos_forecast, "max_upside_pct", 0.0) or 0.0)
        max_downside = float(getattr(kronos_forecast, "max_downside_pct", 0.0) or 0.0)
        predicted_return = float(getattr(kronos_forecast, "predicted_return_pct", 0.0) or 0.0)
        rr_long = float(getattr(kronos_forecast, "risk_reward_long", 0.0) or 0.0)
        rr_short = float(getattr(kronos_forecast, "risk_reward_short", 0.0) or 0.0)
        predicted_volume_ratio = float(getattr(kronos_forecast, "predicted_volume_ratio", 0.0) or 0.0)

        action = "hold"
        favorable = 0.0
        adverse = 0.0
        rr = 0.0
        if available and direction == "long":
            action = "long"
            favorable = max_upside
            adverse = max_downside
            rr = rr_long
        elif available and direction == "short":
            action = "short"
            favorable = max_downside
            adverse = max_upside
            rr = rr_short

        reasons = [
            f"Kronos forecast direction={direction}",
            f"pred_return={predicted_return:.3%}",
            f"forecast_upside={max_upside:.3%}",
            f"forecast_downside={max_downside:.3%}",
            f"rr={rr:.2f}",
        ]

        min_edge = settings.kronos_brain_min_edge_pct
        if not available:
            action = "hold"
            reasons.append(f"unavailable: {getattr(kronos_forecast, 'reason', 'unknown')}")
        elif action == "hold":
            reasons.append("Kronos returned neutral path")
        elif favorable < min_edge and abs(predicted_return) < min_edge:
            action = "hold"
            reasons.append("forecast edge below minimum")
        elif rr < settings.kronos_brain_min_rr:
            action = "hold"
            reasons.append(f"forecast RR {rr:.2f} below minimum")
        elif (
            settings.paper_trading
            and settings.kronos_profitability_guard_enabled
            and (
                rr < settings.kronos_profitability_rr_min
                or rr > settings.kronos_profitability_rr_max
            )
        ):
            action = "hold"
            reasons.append(
                "profitability guard: RR outside historically positive paper range "
                f"{settings.kronos_profitability_rr_min:.2f}-"
                f"{settings.kronos_profitability_rr_max:.2f}"
            )
        elif features.volume_ratio < settings.kronos_brain_min_volume_ratio and predicted_volume_ratio < 0.75:
            action = "hold"
            reasons.append("current and predicted volume too weak")

        if action == "hold":
            bull = 0.5 if direction != "long" else min(0.62, 0.50 + model_confidence * 0.08)
            bear = 0.5 if direction != "short" else min(0.62, 0.50 + model_confidence * 0.08)
            signal = SignalOutput(
                features=features,
                bullish_score=bull,
                bearish_score=bear,
                signal="neutral",
                strength=0.0,
                reasons=reasons,
                expected_value=0.0,
                raw_bullish_score=bull,
                raw_bearish_score=bear,
                min_directional_score=0.0,
                min_signal_strength=settings.kronos_brain_min_edge_pct,
                min_expected_value=settings.ev_trade_threshold,
                score_basis="KronosBrain forecast path",
            )
            decision = Decision(
                action="hold",
                confidence=model_confidence,
                reason="KronosBrain hold: " + "; ".join(reasons),
                raw_response="kronos_brain",
                setup_confidence=model_confidence,
                openai_confidence=None,
                calibration={
                    "kronos_brain": True,
                    "kronos_forecast": forecast_payload,
                    "kronos_confidence": model_confidence,
                    "global_performance": global_performance,
                    "performance": performance,
                },
            )
            return signal, decision, self._kronos_strategy_view(action, model_confidence, reasons, forecast_payload)

        cost_pct = (
            fee_profile_value("maker", settings.maker_taker_fee)
            + fee_profile_value("taker", settings.maker_taker_fee)
            + settings.slippage_pct * 2
        ) * 100.0
        forecast_tp_pct = favorable * 100.0 * settings.kronos_brain_take_profit_capture
        tp_cost_multiple = settings.kronos_brain_min_tp_cost_multiple
        if settings.paper_trading and settings.kronos_profitability_guard_enabled:
            tp_cost_multiple = max(
                tp_cost_multiple,
                settings.kronos_profitability_min_tp_cost_multiple,
            )
        min_fee_quality_tp_pct = cost_pct * tp_cost_multiple
        discovery_fee_tp_pct = cost_pct * settings.kronos_brain_discovery_min_tp_cost_multiple
        fee_aware_discovery = False
        if forecast_tp_pct < min_fee_quality_tp_pct:
            if (
                settings.paper_trading
                and forecast_tp_pct >= discovery_fee_tp_pct
                and rr >= settings.kronos_brain_min_rr * 1.5
                and predicted_volume_ratio >= 0.75
            ):
                fee_aware_discovery = True
                reasons.append(
                    "forecast edge is below full fee-quality target; allowing reduced paper discovery"
                )
            else:
                action = "hold"
                reasons.append(
                    f"net edge too small after costs: forecast_tp={forecast_tp_pct:.2f}% "
                    f"requires {min_fee_quality_tp_pct:.2f}%"
                )

        if action == "hold":
            bull = 0.5 if direction != "long" else min(0.62, 0.50 + model_confidence * 0.08)
            bear = 0.5 if direction != "short" else min(0.62, 0.50 + model_confidence * 0.08)
            signal = SignalOutput(
                features=features,
                bullish_score=bull,
                bearish_score=bear,
                signal="neutral",
                strength=0.0,
                reasons=reasons,
                expected_value=0.0,
                raw_bullish_score=bull,
                raw_bearish_score=bear,
                min_directional_score=0.0,
                min_signal_strength=settings.kronos_brain_min_edge_pct,
                min_expected_value=settings.ev_trade_threshold,
                score_basis="KronosBrain forecast path",
            )
            decision = Decision(
                action="hold",
                confidence=model_confidence,
                reason="KronosBrain hold: " + "; ".join(reasons),
                raw_response="kronos_brain",
                setup_confidence=model_confidence,
                openai_confidence=None,
                calibration={
                    "kronos_brain": True,
                    "kronos_forecast": forecast_payload,
                    "kronos_confidence": model_confidence,
                    "global_performance": global_performance,
                    "performance": performance,
                    "fee_filter": {
                        "cost_pct": cost_pct,
                        "forecast_tp_pct": forecast_tp_pct,
                        "min_fee_quality_tp_pct": min_fee_quality_tp_pct,
                    },
                },
            )
            return signal, decision, self._kronos_strategy_view(action, model_confidence, reasons, forecast_payload)

        tp_pct = forecast_tp_pct
        tp_pct = min(settings.max_tp_percent, max(settings.min_tp_percent, tp_pct))
        if fee_aware_discovery:
            tp_pct = max(tp_pct, discovery_fee_tp_pct)
        else:
            tp_pct = max(tp_pct, min_fee_quality_tp_pct)
        tp_pct = min(settings.max_tp_percent, tp_pct)
        sl_pct = max(adverse * 100.0 * settings.kronos_brain_stop_loss_buffer, settings.min_sl_percent)
        sl_pct = min(settings.max_sl_percent, max(settings.min_sl_percent, sl_pct))
        if tp_pct / max(sl_pct, 0.000001) < settings.min_reward_risk:
            sl_pct = max(settings.min_sl_percent, min(settings.max_sl_percent, tp_pct / settings.min_reward_risk))

        ev_cost = cost_pct / 100.0
        math_quality = min(
            0.95,
            max(
                0.50,
                0.50
                + min(max((forecast_tp_pct / max(min_fee_quality_tp_pct, 0.000001)) - 1.0, 0.0), 2.0) * 0.10
                + min(max(rr - settings.kronos_brain_min_rr, 0.0), 3.0) * 0.05
                + min(max(predicted_volume_ratio - 0.75, 0.0), 2.0) * 0.03,
            ),
        )
        estimated_win_rate = min(0.68, max(0.50, math_quality * 0.50 + min(rr, 3.0) * 0.04))
        expected_value = (estimated_win_rate * (tp_pct / 100.0)) - ((1.0 - estimated_win_rate) * (sl_pct / 100.0)) - ev_cost

        bull = math_quality if action == "long" else 1.0 - math_quality
        bear = math_quality if action == "short" else 1.0 - math_quality
        signal = SignalOutput(
            features=features,
            bullish_score=bull,
            bearish_score=bear,
            signal=action,
            strength=abs(bull - bear),
            reasons=reasons,
            expected_value=expected_value,
            raw_bullish_score=bull,
            raw_bearish_score=bear,
            min_directional_score=0.0,
            min_signal_strength=settings.kronos_brain_min_edge_pct,
            min_expected_value=settings.ev_trade_threshold,
            score_basis="KronosBrain forecast path",
        )
        decision = Decision(
            action=action,
            confidence=math_quality,
            reason=(
                "KronosBrain direct decision: "
                f"{action} because forecast path has edge={favorable:.3%}, "
                f"adverse={adverse:.3%}, rr={rr:.2f}, tp={tp_pct:.2f}%, sl={sl_pct:.2f}%"
            ),
            raw_response="kronos_brain",
            setup_confidence=math_quality,
            openai_confidence=None,
            calibration={
                "kronos_brain": True,
                "kronos_forecast": forecast_payload,
                "strategy_name": "kronos_forecast",
                "strategy_candidate": True,
                "strategy_confidence": int(math_quality * 100),
                "strategy_setup_quality": math_quality,
                "setup_risk_multiplier": (
                    settings.kronos_brain_discovery_risk_multiplier
                    if fee_aware_discovery
                    else settings.kronos_brain_risk_multiplier
                ),
                "tp_percent_override": tp_pct,
                "sl_percent_override": sl_pct,
                "estimated_win_rate_override": estimated_win_rate,
                "fee_aware_discovery": fee_aware_discovery,
                "fee_filter": {
                    "cost_pct": cost_pct,
                    "forecast_tp_pct": forecast_tp_pct,
                    "min_fee_quality_tp_pct": min_fee_quality_tp_pct,
                    "discovery_fee_tp_pct": discovery_fee_tp_pct,
                },
                "kronos_confidence": model_confidence,
                "kronos_math_quality": math_quality,
                "kronos_predicted_return_pct": predicted_return,
                "kronos_path_edge_pct": favorable,
                "kronos_path_adverse_pct": adverse,
                "kronos_path_rr": rr,
                "performance": performance,
                "global_performance": global_performance,
            },
        )
        return signal, decision, self._kronos_strategy_view(action, math_quality, reasons, forecast_payload)

    @staticmethod
    def _kronos_strategy_view(action: str, confidence: float, reasons: List[str], forecast_payload: Dict[str, Any]):
        class KronosStrategyView:
            def __init__(self):
                self.strategy = "kronos_forecast"
                self.confidence = int(max(0.0, min(1.0, confidence)) * 100)
                self.reason = "Kronos forecast path only: " + "; ".join(reasons)
                self.regime = {
                    "adx_14": 0.0,
                    "atr_14": 0.0,
                    "atr_pct": 0.0,
                    "bb_width": 0.0,
                    "ema20_vs_50": 0.0,
                    "volume_surge": float(forecast_payload.get("predicted_volume_ratio") or 0.0),
                }
                self.params = {
                    "setup_quality": confidence,
                    "action": action,
                    "forecast": forecast_payload,
                }

            def to_dict(self):
                return {
                    "symbol": forecast_payload.get("symbol"),
                    "strategy": self.strategy,
                    "confidence": self.confidence,
                    "reason": self.reason,
                    "params": self.params,
                    "regime": self.regime,
                    "scores": {"kronos_forecast": self.confidence},
                }

        return KronosStrategyView()

    def _apply_setup_quality_to_decision(
        self,
        decision: Decision,
        setup_quality: SetupQualityResult,
    ) -> Decision:
        calibration = dict(decision.calibration or {})
        setup_payload = setup_quality.to_dict()
        existing_setup_multiplier = float(calibration.get("setup_risk_multiplier", 1.0) or 1.0)
        next_setup_multiplier = setup_quality.risk_multiplier
        if calibration.get("kronos_brain"):
            # Kronos is the decision brain in this mode. Historical setup quality
            # can reduce exposure, but it must not replace the forecast decision.
            next_setup_multiplier = min(
                existing_setup_multiplier,
                max(float(setup_quality.risk_multiplier or 0.0), 0.25),
            )
        if calibration.get("paper_discovery_trade"):
            next_setup_multiplier = min(
                existing_setup_multiplier,
                setup_quality.risk_multiplier,
                settings.paper_discovery_risk_multiplier,
            )
        calibration.update({
            "setup_quality": setup_payload,
            "setup_quality_score": setup_quality.quality_score,
            "setup_quality_scope": setup_quality.matched_scope,
            "setup_sample_count": setup_quality.sample_count,
            "setup_expectancy": setup_quality.expectancy,
            "setup_risk_multiplier": next_setup_multiplier,
        })
        if setup_quality.sample_count > 0:
            calibration["historical_win_rate"] = setup_quality.historical_win_rate

        adjusted_confidence = max(
            0.0,
            min(0.95, float(decision.confidence or 0.0) + setup_quality.confidence_adjustment),
        )
        if calibration.get("paper_discovery_trade"):
            adjusted_confidence = max(settings.min_confidence, min(0.66, adjusted_confidence))
        if calibration.get("kronos_brain"):
            adjusted_confidence = max(settings.kronos_brain_min_confidence, adjusted_confidence)
        reason = decision.reason
        if setup_quality.risk_multiplier < 0.75:
            reason += f" | SetupQuality reduced size: {setup_quality.reason}"
        elif setup_quality.risk_multiplier > 1.0:
            reason += f" | SetupQuality favored setup: {setup_quality.reason}"
        else:
            reason += f" | SetupQuality checked: {setup_quality.reason}"

        decision.confidence = adjusted_confidence
        decision.calibration = calibration
        decision.reason = reason
        return decision

    def _late_short_guard(
        self,
        *,
        action: str,
        features: SignalFeatures,
        features_5m: SignalFeatures,
        setup_quality: float,
    ) -> tuple[bool, str]:
        if not settings.late_short_guard_enabled or action != "short":
            return False, ""

        price_drop_pct = abs(float(features.price_change_pct or 0.0))
        rsi = float(features.rsi or 50.0)
        volume_ratio = float(features.volume_ratio or 0.0)
        local_momentum = float(features.momentum or 0.0)
        htf_momentum = float(features_5m.momentum or 0.0)

        stretched_local_move = price_drop_pct >= settings.late_short_guard_min_drop_pct
        exhausted_short = rsi <= settings.late_short_guard_max_rsi
        weak_participation = volume_ratio < settings.late_short_guard_min_volume_ratio
        no_htf_acceleration = htf_momentum >= local_momentum
        weak_setup = setup_quality < settings.late_short_guard_min_setup_quality

        if stretched_local_move and exhausted_short and (weak_participation or no_htf_acceleration or weak_setup):
            return (
                True,
                "Late-short guard blocked stretched short "
                f"(drop={price_drop_pct:.3f}%, rsi={rsi:.1f}, volume={volume_ratio:.2f}, "
                f"setup_quality={setup_quality:.2f})",
            )

        # Stability audit: the worst historical windows were concentrated around 02:00-05:59 local time.
        # During those hours, require noticeably cleaner short setups instead of banning the regime outright.
        if settings.toxic_hour_short_guard_enabled:
            toxic_hours = {
                int(token.strip())
                for token in str(settings.toxic_hour_short_hours or "").split(",")
                if token.strip().isdigit()
            }
            local_hour = time.localtime().tm_hour
            if local_hour in toxic_hours:
                if (
                    setup_quality < settings.toxic_hour_short_min_setup_quality
                    or volume_ratio < settings.toxic_hour_short_min_volume_ratio
                    or htf_momentum >= local_momentum
                ):
                    return (
                        True,
                        "Toxic-hour short guard blocked weak overnight short "
                        f"(hour={local_hour:02d}, volume={volume_ratio:.2f}, "
                        f"setup_quality={setup_quality:.2f})",
                    )
        return False, ""

    def _paper_discovery_decision(
        self,
        *,
        symbol: str,
        hold_decision: Decision,
        signal: SignalOutput,
        strategy_decision: Any,
        features: SignalFeatures,
        features_5m: SignalFeatures,
    ) -> Optional[Decision]:
        """Allow one very small paper entry when deterministic evidence is acceptable.

        This is intentionally paper-only. Its purpose is to keep collecting clean
        forward-test data while the learned history is still poor, without
        returning to forced trades or large sizing.
        """
        if not settings.paper_trading or not settings.paper_discovery_enabled:
            return None
        if self._paper_discovery_used_in_cycle >= settings.paper_discovery_max_per_cycle:
            return None

        hold_reason = str(hold_decision.reason or "").lower()
        hold_calibration = hold_decision.calibration or {}
        ml_prob = float(hold_calibration.get("ml_win_probability", 0.0) or 0.0)
        kronos_forecast = hold_calibration.get("kronos_forecast") or {}
        kronos_available = bool(kronos_forecast.get("available"))
        kronos_direction = str(kronos_forecast.get("direction") or "neutral").lower()
        kronos_confidence = float(kronos_forecast.get("confidence", 0.0) or 0.0)
        kronos_return = float(kronos_forecast.get("predicted_return_pct", 0.0) or 0.0)
        kronos_edge_multiple = abs(kronos_return) / max(settings.kronos_min_abs_return_pct, 1e-8)
        hard_blockers = (
            "openai temporarily disabled",
            "quota",
            "insufficient_quota",
            "very weak ml",
            "ml win probability is very weak",
            "very low ml",
        )
        soft_blockers = (
            "volume quality too low",
            "micro volume too low",
            "atr too elevated",
            "atr too compressed",
        )
        if any(blocker in hold_reason for blocker in hard_blockers):
            return None

        action = signal.signal
        if action not in ("long", "short"):
            return None

        strategy = str(getattr(strategy_decision, "strategy", "cash") or "cash").lower()
        if strategy not in ("momentum", "funding_arb"):
            return None

        confidence = int(getattr(strategy_decision, "confidence", 0) or 0)
        params = getattr(strategy_decision, "params", {}) or {}
        regime = getattr(strategy_decision, "regime", {}) or {}
        setup_quality = float(params.get("setup_quality", 0.0) or 0.0)
        volume_surge = float(regime.get("volume_surge", 0.0) or 0.0)
        ema_bias = float(regime.get("ema20_vs_50", 0.0) or 0.0)
        min_selector_confidence = (
            55
            if ml_prob >= 0.80
            else max(settings.paper_discovery_min_strategy_confidence, 75)
        )

        ml_confirmed_candidate = (
            ml_prob >= 0.60
            and confidence >= min_selector_confidence
            and setup_quality >= (
                0.58
                if ml_prob >= 0.80 and features.volume_ratio >= 0.35
                else 0.64
            )
            and (
                features.volume_ratio >= 0.35
                or volume_surge >= 1.50
                or (ml_prob >= 0.70 and features.volume_ratio >= 0.20)
            )
            and abs(features.price_change_pct) >= min(settings.paper_discovery_min_price_change_pct, 0.04)
            and abs(features.price_change_pct) <= max(settings.paper_discovery_max_price_change_pct, 0.55)
            and settings.min_quality_atr_pct <= features.atr_pct <= settings.max_quality_atr_pct
        )
        starvation_candidate = (
            self._paper_entry_starvation_active
            and confidence >= max(settings.paper_discovery_min_strategy_confidence, 75)
            and setup_quality >= settings.paper_discovery_starvation_min_setup_quality
            and features.volume_ratio >= settings.paper_discovery_starvation_min_volume_ratio
            and ml_prob >= settings.min_ml_win_probability
            and hold_decision.confidence >= 0.42
            and abs(features.price_change_pct) >= 0.03
            and abs(features.price_change_pct) <= max(settings.paper_discovery_max_price_change_pct, 0.55)
            and settings.min_quality_atr_pct <= features.atr_pct <= settings.max_quality_atr_pct
        )
        kronos_confirmed_candidate = (
            settings.paper_kronos_probe_enabled
            and kronos_available
            and kronos_direction == action
            and kronos_confidence >= settings.paper_kronos_probe_min_confidence
            and kronos_edge_multiple >= settings.paper_kronos_probe_min_edge_multiple
            and confidence >= 55
            and setup_quality >= settings.paper_kronos_probe_min_setup_quality
            and features.volume_ratio >= settings.paper_kronos_probe_min_volume_ratio
            and abs(features.price_change_pct) <= max(settings.paper_discovery_max_price_change_pct, 0.55)
            and settings.min_quality_atr_pct <= features.atr_pct <= settings.max_quality_atr_pct
        )
        probe_candidate = ml_confirmed_candidate or starvation_candidate or kronos_confirmed_candidate
        if any(blocker in hold_reason for blocker in soft_blockers) and not probe_candidate:
            return None

        if confidence < settings.paper_discovery_min_strategy_confidence and not kronos_confirmed_candidate:
            return None
        if hold_decision.confidence < settings.paper_discovery_min_hold_confidence and not probe_candidate:
            return None
        if setup_quality < settings.paper_discovery_min_setup_quality and not probe_candidate:
            return None
        if features.volume_ratio < settings.paper_discovery_min_volume_ratio and not probe_candidate:
            return None
        if abs(features.price_change_pct) < settings.paper_discovery_min_price_change_pct and not probe_candidate:
            return None
        if abs(features.price_change_pct) > settings.paper_discovery_max_price_change_pct and not probe_candidate:
            return None
        if not (settings.min_quality_atr_pct <= features.atr_pct <= settings.max_quality_atr_pct):
            return None

        historical_blockers = (
            "negative expectancy",
            "poor historical",
            "poor expectancy",
            "adaptive performance",
            "recent win rate",
            "global model performance is poor",
        )
        elite_current_setup = (
            confidence >= 90
            and setup_quality >= 0.88
            and features.volume_ratio >= 1.50
            and hold_decision.confidence >= 0.50
            and abs(features.price_change_pct) <= 0.35
        )
        if any(blocker in hold_reason for blocker in historical_blockers) and not (
            elite_current_setup or probe_candidate
        ):
            return None

        local_aligned = (
            (action == "long" and features.price_above_vwap and features.momentum > 0 and features.price_change_pct > 0)
            or (
                action == "short"
                and (not features.price_above_vwap)
                and features.momentum < 0
                and features.price_change_pct < 0
            )
        )
        if not local_aligned:
            return None

        htf_strong_opposite = (
            (
                action == "long"
                and not features_5m.price_above_vwap
                and features_5m.macd_hist < 0
                and features_5m.momentum < 0
            )
            or (
                action == "short"
                and features_5m.price_above_vwap
                and features_5m.macd_hist > 0
                and features_5m.momentum > 0
            )
        )
        if htf_strong_opposite:
            return None

        if action == "long" and features.rsi >= 74:
            return None
        if action == "short" and features.rsi <= 26:
            return None

        late_short_block, late_short_reason = self._late_short_guard(
            action=action,
            features=features,
            features_5m=features_5m,
            setup_quality=setup_quality,
        )
        if late_short_block:
            logger.info("%s: %s", symbol, late_short_reason)
            return None

        if strategy == "momentum":
            if abs(ema_bias) < 0.0012 and volume_surge < 0.45:
                return None
            if action == "long" and ema_bias < -0.001:
                return None
            if action == "short" and ema_bias > 0.001:
                return None

        if strategy == "funding_arb":
            funding_side = params.get("side")
            if funding_side != action:
                return None
            if confidence < 85:
                return None

        adaptive = self.learning_agent.adaptive_params or {}
        action_quality = adaptive.get("action_quality") or {}
        symbol_quality = adaptive.get("symbol_quality") or {}
        improve_actions = set(adaptive.get("improve_actions") or [])
        improve_symbols = set(adaptive.get("improve_symbols") or [])
        symbol = str(symbol or "").upper()

        action_stat = action_quality.get(action) or {}
        action_count = int(action_stat.get("count", 0) or 0)
        action_win_rate = float(action_stat.get("win_rate", 1.0) or 0.0)
        action_pnl = float(action_stat.get("pnl", 0.0) or 0.0)
        if (
            action_count >= settings.paper_discovery_action_min_samples
            and action_win_rate < settings.paper_discovery_block_action_win_rate
            and action_pnl < 0
            and not kronos_confirmed_candidate
        ):
            return None
        if action in improve_actions and (setup_quality < 0.60 or features.volume_ratio < 0.75) and not (
            probe_candidate
        ):
            return None

        symbol_stat = symbol_quality.get(symbol) or {}
        symbol_count = int(symbol_stat.get("count", 0) or 0)
        symbol_win_rate = float(symbol_stat.get("win_rate", 1.0) or 0.0)
        symbol_pnl = float(symbol_stat.get("pnl", 0.0) or 0.0)
        if (
            symbol_count >= settings.paper_discovery_symbol_min_samples
            and symbol_win_rate < settings.paper_discovery_block_symbol_win_rate
            and symbol_pnl < 0
            and not kronos_confirmed_candidate
        ):
            return None
        if symbol in improve_symbols and (setup_quality < 0.65 or features.volume_ratio < 0.75) and not (
            probe_candidate
        ):
            return None

        confidence_cap = 0.72 if (ml_confirmed_candidate or kronos_confirmed_candidate) else (0.67 if starvation_candidate else 0.68)
        base_confidence = max(
            settings.min_confidence,
            min(
                confidence_cap,
                (confidence / 100.0) * 0.64
                + setup_quality * 0.14
                + min(features.volume_ratio, 1.0) * 0.06
                + min(ml_prob, 1.0) * 0.08
                + min(kronos_confidence, 1.0) * 0.08,
            ),
        )
        setup_risk_multiplier = (
            settings.paper_kronos_probe_risk_multiplier
            if kronos_confirmed_candidate
            else settings.paper_discovery_risk_multiplier
        )
        calibration = {
            **hold_calibration,
            "paper_discovery_trade": True,
            "ml_confirmed_discovery": ml_confirmed_candidate,
            "starvation_discovery": starvation_candidate,
            "kronos_confirmed_discovery": kronos_confirmed_candidate,
            "strategy_candidate": True,
            "strategy_name": strategy,
            "strategy_confidence": confidence,
            "strategy_setup_quality": round(setup_quality, 3),
            "strategy_volume_surge": round(volume_surge, 3),
            "ml_win_probability": round(ml_prob, 3),
            "kronos_confidence": round(kronos_confidence, 3),
            "kronos_predicted_return_pct": round(kronos_return, 6),
            "kronos_edge_multiple": round(kronos_edge_multiple, 2),
            "hold_confidence": round(float(hold_decision.confidence or 0.0), 3),
            "setup_risk_multiplier": setup_risk_multiplier,
            "discovery_reason": (
                "paper-only ML-confirmed discovery after AI hold"
                if ml_confirmed_candidate
                else "paper-only Kronos-confirmed discovery after AI hold"
                if kronos_confirmed_candidate
                else "paper-only anti-starvation discovery after AI hold"
                if starvation_candidate
                else "paper-only controlled exploration after AI hold"
            ),
        }
        self._paper_discovery_used_in_cycle += 1
        return Decision(
            action=action,
            confidence=base_confidence,
            reason=(
                "PaperDiscovery: controlled small-size entry after AI hold; "
                f"strategy={strategy}, selector_conf={confidence}%, "
                f"setup_quality={setup_quality:.0%}, volume={features.volume_ratio:.2f}x, "
                f"ml={ml_prob:.0%}, ml_confirmed={ml_confirmed_candidate}, "
                f"kronos_confirmed={kronos_confirmed_candidate}, "
                f"kronos_conf={kronos_confidence:.0%}, kronos_edge={kronos_edge_multiple:.1f}x, "
                f"anti_starvation={starvation_candidate}. "
                f"Original hold: {hold_decision.reason}"
            ),
            raw_response=hold_decision.raw_response,
            setup_confidence=base_confidence,
            openai_confidence=hold_decision.openai_confidence,
            calibration=calibration,
        )

    def _objective_strategy_entry_decision(
        self,
        *,
        symbol: str,
        hold_decision: Decision,
        signal: SignalOutput,
        strategy_decision: Any,
        features: SignalFeatures,
        features_5m: SignalFeatures,
    ) -> Optional[Decision]:
        """Paper-only objective entry for elite selector setups after LLM hold.

        This keeps the agent active without returning to arbitrary forced trades:
        the entry must be aligned with the selected regime and is always sized
        through the paper discovery risk multiplier.
        """
        if not settings.paper_trading or not settings.paper_discovery_enabled:
            return None
        if self._paper_discovery_used_in_cycle >= settings.paper_discovery_max_per_cycle:
            return None

        action = signal.signal
        if action not in ("long", "short"):
            return None

        strategy = str(getattr(strategy_decision, "strategy", "cash") or "cash").lower()
        confidence = int(getattr(strategy_decision, "confidence", 0) or 0)
        params = getattr(strategy_decision, "params", {}) or {}
        regime = getattr(strategy_decision, "regime", {}) or {}
        setup_quality = float(params.get("setup_quality", 0.0) or 0.0)
        volume_surge = float(regime.get("volume_surge", 0.0) or 0.0)
        ema_bias = float(regime.get("ema20_vs_50", 0.0) or 0.0)

        if not (settings.min_quality_atr_pct <= features.atr_pct <= settings.max_quality_atr_pct):
            return None
        if abs(features.price_change_pct) > settings.paper_discovery_max_price_change_pct:
            return None

        local_aligned = (
            action == "long"
            and features.price_above_vwap
            and features.momentum > 0
            and features.price_change_pct > 0
        ) or (
            action == "short"
            and not features.price_above_vwap
            and features.momentum < 0
            and features.price_change_pct < 0
        )
        htf_opposite = (
            action == "long"
            and not features_5m.price_above_vwap
            and features_5m.macd_hist < 0
            and features_5m.momentum < 0
        ) or (
            action == "short"
            and features_5m.price_above_vwap
            and features_5m.macd_hist > 0
            and features_5m.momentum > 0
        )
        if not local_aligned or htf_opposite:
            return None

        late_short_block, late_short_reason = self._late_short_guard(
            action=action,
            features=features,
            features_5m=features_5m,
            setup_quality=setup_quality,
        )
        if late_short_block:
            logger.info("%s: %s", symbol, late_short_reason)
            return None

        if strategy == "momentum":
            if confidence < 90 or setup_quality < 0.84:
                return None
            if volume_surge < 1.20 or features.volume_ratio < 0.35:
                return None
            if action == "long" and ema_bias < 0.001:
                return None
            if action == "short" and ema_bias > -0.001:
                return None
            if action == "long" and features.rsi >= 74:
                return None
            if action == "short" and features.rsi <= 26:
                return None
        elif strategy == "funding_arb":
            if confidence < 95 or setup_quality < 0.55:
                return None
            if params.get("side") != action:
                return None
            if features.volume_ratio < 0.20:
                return None
        else:
            return None

        base_confidence = max(
            settings.min_confidence,
            min(
                0.69,
                (confidence / 100.0) * 0.58
                + setup_quality * 0.24
                + min(max(features.volume_ratio, 0.0), 1.5) * 0.06,
            ),
        )
        calibration = {
            **(hold_decision.calibration or {}),
            "paper_discovery_trade": True,
            "objective_strategy_entry": True,
            "strategy_candidate": True,
            "strategy_name": strategy,
            "strategy_confidence": confidence,
            "strategy_setup_quality": round(setup_quality, 3),
            "strategy_volume_surge": round(volume_surge, 3),
            "setup_risk_multiplier": min(settings.paper_discovery_risk_multiplier, 0.08),
            "discovery_reason": "paper-only objective selector entry after LLM hold",
        }
        self._paper_discovery_used_in_cycle += 1
        return Decision(
            action=action,
            confidence=base_confidence,
            reason=(
                "ObjectivePaperEntry: selector elite setup after AI hold; "
                f"strategy={strategy}, selector_conf={confidence}%, "
                f"setup_quality={setup_quality:.0%}, volume={features.volume_ratio:.2f}x, "
                f"volume_surge={volume_surge:.2f}x. Original hold: {hold_decision.reason}"
            ),
            raw_response=hold_decision.raw_response,
            setup_confidence=base_confidence,
            openai_confidence=hold_decision.openai_confidence,
            calibration=calibration,
        )

    # ── State helpers ─────────────────────────────────────────────────────────

    async def _refresh_adaptive_strategy(self) -> Dict[str, Any]:
        params = await self.learning_agent.update_adaptive_strategy()
        self.signal_agent.set_adaptive_params(params)
        self.risk_agent.set_adaptive_params(params)
        await self._broadcast("strategy_update", params)
        logger.info(
            "Adaptive strategy updated: samples=%s win_rate=%.2f risk=%.2f",
            params.get("sample_count", 0),
            float(params.get("win_rate", 0.0)),
            float(params.get("risk_multiplier", 1.0)),
        )
        return params

    async def _refresh_paper_entry_starvation_state(self) -> None:
        if not settings.paper_trading or not settings.paper_discovery_enabled:
            self._paper_entry_starvation_active = False
            return

        idle_minutes = 0.0
        try:
            recent = await get_trades(limit=1)
            if recent:
                last_timestamp = float(recent[0].get("timestamp", 0.0) or 0.0)
                if last_timestamp > 0:
                    idle_minutes = max(0.0, (time.time() - last_timestamp) / 60.0)
            else:
                idle_minutes = float(settings.paper_discovery_max_idle_minutes)
        except Exception as exc:
            logger.warning("Could not read last trade for starvation guard: %s", exc)

        self._paper_entry_starvation_active = (
            self._cycles_since_entry >= settings.paper_discovery_starvation_min_cycles
            or idle_minutes >= settings.paper_discovery_max_idle_minutes
        )
        if self._paper_entry_starvation_active:
            logger.info(
                "Paper anti-starvation active: cycles_without_entry=%s idle_minutes=%.1f",
                self._cycles_since_entry,
                idle_minutes,
            )

    async def _manage_open_positions(self) -> List[Dict[str, Any]]:
        positions = await self.client.get_positions()
        closed: List[Dict[str, Any]] = []
        if settings.paper_trading and hasattr(self.client, "pop_closed_position_events"):
            closed.extend(await self._handle_paper_closed_position_events(self.client.pop_closed_position_events()))
        if settings.paper_trading:
            await self._cancel_orphaned_paper_trades(positions)
        try:
            latest_balance = await self._get_account_balance()
            max_loss_amount = max(0.0, latest_balance.equity * settings.max_loss_per_trade_pct)
        except Exception:
            latest_balance = None
            max_loss_amount = 0.0

        for position in positions:
            trade = await get_open_trade_by_order_id(position.position_id)
            if not trade:
                continue

            tp_price = float(trade.get("tp_price") or 0)
            sl_price = float(trade.get("sl_price") or 0)
            if tp_price <= 0 or sl_price <= 0:
                continue

            try:
                ticker = await fetch_ticker(self.client, position.symbol)
                if ticker:
                    # PAPER_REALISM: FIX_1 / PATCH_9
                    # price_source: mark_price (margin/liquidation/unrealised_pnl)
                    mark_price = float(getattr(ticker, "mark_price", 0.0) or getattr(ticker, "last_price", 0.0))
                else:
                    self._record_symbol_market_data_error(position.symbol, "position ticker unavailable")
                    mark_price = position.avg_price
            except Exception:
                mark_price = position.avg_price

            try:
                await update_trade_market_extremes_by_id(int(trade["id"]), float(mark_price or 0.0))
            except Exception as exc:
                logger.debug("Trade market extremes update skipped for %s: %s", trade.get("id"), exc)

            contract_spec = await self.client.get_contract_spec(position.symbol)
            contract_size = contract_spec.contract_size
            entry_price = float(trade.get("entry_price") or position.avg_price)
            size = float(trade.get("size") or position.vol)
            position_leverage = int(float(trade.get("leverage") or position.leverage or settings.default_leverage))
            side = "long" if position.side == 1 else "short"
            side_mult = 1 if side == "long" else -1
            unrealised_pnl = float(position.unrealised_pnl or 0.0)
            if unrealised_pnl == 0.0:
                unrealised_pnl = (mark_price - entry_price) * size * contract_size * side_mult
            notional = max(entry_price * size * contract_size, 0.00000001)
            planned_profit = abs(tp_price - entry_price) * size * contract_size if tp_price > 0 else 0.0
            planned_loss = abs(entry_price - sl_price) * size * contract_size if sl_price > 0 else 0.0
            progress_to_tp = unrealised_pnl / planned_profit if planned_profit > 0 else 0.0
            progress_key = str(position.position_id)
            previous_peak = self._position_peak_progress.get(progress_key, 0.0)
            peak_progress = max(previous_peak, progress_to_tp)
            self._position_peak_progress[progress_key] = peak_progress
            trade_age_seconds = time.time() - float(trade.get("timestamp") or time.time())
            stored_max = float(trade.get("max_price_during_trade") or entry_price or mark_price or 0.0)
            stored_min = float(trade.get("min_price_during_trade") or entry_price or mark_price or 0.0)
            live_max = max(stored_max, float(mark_price or 0.0))
            live_min = min(stored_min, float(mark_price or 0.0))
            if side == "long":
                live_mfe_pct = max(0.0, (live_max - entry_price) / entry_price) if entry_price > 0 else 0.0
                live_mae_pct = max(0.0, (entry_price - live_min) / entry_price) if entry_price > 0 else 0.0
            else:
                live_mfe_pct = max(0.0, (entry_price - live_min) / entry_price) if entry_price > 0 else 0.0
                live_mae_pct = max(0.0, (live_max - entry_price) / entry_price) if entry_price > 0 else 0.0
            # [KRONOS PATCH F]

            close_reason = None
            reason_text = str(trade.get("reason") or "")
            kronos_brain_trade = "kronosbrain direct decision" in reason_text.lower()
            if close_reason is None and kronos_brain_trade:
                indicators_payload = self._coerce_dict(trade.get("indicators") or {})
                calibration = self._coerce_dict(indicators_payload.get("decision_calibration") or {})
                original_edge = abs(float(calibration.get("kronos_path_edge_pct", 0.0) or 0.0))
                original_return = abs(float(calibration.get("kronos_predicted_return_pct", 0.0) or 0.0))
                max_allowed_path = max(0.0, float(settings.kronos_max_forecast_path_pct or 0.0))
                if max_allowed_path > 0 and max(original_edge, original_return) > max_allowed_path:
                    close_reason = "kronos_forecast_sanity_exit"
            max_single_loss_usdt = float(getattr(settings, "max_single_trade_loss_usdt", 5.0))
            if trade_age_seconds >= 60:
                if max_loss_amount > 0 and unrealised_pnl <= -max_loss_amount:
                    close_reason = "max_loss_stop"
                elif max_single_loss_usdt > 0 and unrealised_pnl <= -max_single_loss_usdt:
                    close_reason = "max_loss_stop"
            if close_reason is None and side == "long":
                # PAPER_REALISM: PATCH_9
                # price_source: mark_price (TP/SL trigger comparison)
                if mark_price >= tp_price:
                    close_reason = "take_profit"
                elif mark_price <= sl_price:
                    close_reason = "stop_loss"
            elif close_reason is None:
                # PAPER_REALISM: PATCH_9
                # price_source: mark_price (TP/SL trigger comparison)
                if mark_price <= tp_price:
                    close_reason = "take_profit"
                elif mark_price >= sl_price:
                    close_reason = "stop_loss"

            if close_reason is None:
                cost_buffer = notional * (
                    fee_profile_value("maker", settings.maker_taker_fee)
                    + fee_profile_value("taker", settings.maker_taker_fee)
                    + settings.slippage_pct * 2
                )
                estimated_net_pnl = unrealised_pnl - cost_buffer
                if (
                    peak_progress >= settings.trailing_profit_trigger_pct
                    and progress_to_tp <= peak_progress * (1.0 - settings.trailing_giveback_pct)
                    and estimated_net_pnl >= settings.trailing_protect_min_net_profit_usdt
                ):
                    close_reason = "trailing_profit_protect"
                elif (
                    peak_progress >= settings.break_even_trigger_pct
                    and unrealised_pnl >= cost_buffer * settings.break_even_min_cost_multiple
                    and estimated_net_pnl >= settings.break_even_min_net_profit_usdt
                    and unrealised_pnl <= cost_buffer * 1.75
                ):
                    close_reason = "break_even_protect"
                elif (
                    settings.position_time_stop_minutes > 0
                    and trade_age_seconds >= settings.position_time_stop_minutes * 60
                    and progress_to_tp < settings.position_time_stop_min_progress_pct
                    and estimated_net_pnl <= max(
                        cost_buffer * 0.25,
                        planned_loss * 0.08 if planned_loss > 0 else cost_buffer * 0.25,
                    )
                ):
                    close_reason = "time_stop_no_progress"

            manager_decision = None
            if close_reason is None and settings.ai_trade_manager_enabled:
                discovery_trade = "paperdiscovery" in reason_text.lower()
                wait_for_discovery_validation = (
                    settings.paper_trading
                    and discovery_trade
                    and trade_age_seconds < settings.ai_trade_manager_discovery_min_age_seconds
                    and not (
                        planned_loss > 0
                        and unrealised_pnl < 0
                        and abs(unrealised_pnl) / planned_loss >= 0.80
                    )
                )
                if not wait_for_discovery_validation:
                    if settings.kronos_brain_enabled and kronos_brain_trade:
                        manager_decision = await self._manage_position_with_kronos(
                            position=position,
                            side=side,
                            trade_age_seconds=trade_age_seconds,
                            unrealised_pnl=unrealised_pnl,
                            planned_loss=planned_loss,
                            mark_price=mark_price,  # KRONOS: MARKPRICE_FIX
                            mfe_pct=live_mfe_pct,  # [KRONOS PATCH F]
                            mae_pct=live_mae_pct,  # [KRONOS PATCH F]
                        )
                    else:
                        manager_decision = await self._manage_position_with_ai(
                            position=position,
                            trade=trade,
                            mark_price=mark_price,
                            max_loss_amount=max_loss_amount,
                            contract_size=contract_size,
                        )
                    if (
                        manager_decision
                        and manager_decision.action == "close"
                        and manager_decision.confidence >= settings.ai_trade_manager_min_confidence
                    ):
                        close_reason = "kronos_manager_close" if kronos_brain_trade else "ai_manager_close"

            min_hold_seconds = float(getattr(settings, "min_hold_seconds", 300.0) or 0.0)
            emergency_close_reasons = {
                "stop_loss",
                "take_profit",
                "max_loss_stop",
                "kronos_forecast_sanity_exit",
            }
            if (
                close_reason is not None
                and min_hold_seconds > 0
                and trade_age_seconds < min_hold_seconds
                and close_reason not in emergency_close_reasons
            ):
                logger.info(
                    "%s: minimum hold guard kept position open at age %.0fs via %s (min %.0fs)",
                    position.symbol,
                    trade_age_seconds,
                    close_reason,
                    min_hold_seconds,
                )
                close_reason = None

            if close_reason is None:
                continue

            paper_exit_price = None
            if settings.paper_trading:
                if close_reason == "stop_loss":
                    paper_exit_price = sl_price
                elif close_reason == "take_profit":
                    paper_exit_price = tp_price
                elif mark_price > 0:
                    # KRONOS/PAPER EXIT FIX:
                    # Any non-TP/SL paper close should realize against the current mark,
                    # including kronos_manager_close and time_stop_no_progress.
                    paper_exit_price = mark_price
                else:
                    # mark_price stale or invalid: gross=0, only fees are lost.
                    paper_exit_price = entry_price

            close_response = await self.client.close_position(position)
            if not close_response or not close_response.success:
                logger.error(
                    "%s: close order failed for position %s via %s: %s",
                    position.symbol,
                    position.position_id,
                    close_reason,
                    getattr(close_response, "raw", None) or getattr(close_response, "order_id", None),
                )
                continue

            accounting = await self._settle_closed_position(
                position=position,
                trade=trade,
                close_response=close_response,
                fallback_exit_price=mark_price,
                paper_exit_price=paper_exit_price,
                entry_price=entry_price,
                size=size,
                contract_size=contract_size,
                side_mult=side_mult,
            )
            exit_price = accounting["exit_price"]
            gross_pnl = accounting["gross_pnl"]
            fees = accounting["fees"]
            funding = accounting["funding"]
            pnl = accounting["pnl"]
            pnl_pct = pnl / notional
            outcome = "win" if pnl > 0 else "loss"
            duration = trade_age_seconds
            stored_max_price = float(trade.get("max_price_during_trade") or entry_price or mark_price or 0.0)
            stored_min_price = float(trade.get("min_price_during_trade") or entry_price or mark_price or 0.0)
            max_price_during_trade = max(stored_max_price, float(mark_price or 0.0), float(exit_price or 0.0))
            min_price_during_trade = min(stored_min_price, float(mark_price or 0.0), float(exit_price or 0.0))
            if side == "long":
                mfe_pct = max(0.0, (max_price_during_trade - entry_price) / entry_price) if entry_price > 0 else 0.0
                mae_pct = max(0.0, (entry_price - min_price_during_trade) / entry_price) if entry_price > 0 else 0.0
            else:
                mfe_pct = max(0.0, (entry_price - min_price_during_trade) / entry_price) if entry_price > 0 else 0.0
                mae_pct = max(0.0, (max_price_during_trade - entry_price) / entry_price) if entry_price > 0 else 0.0

            updated = await update_trade_close_by_id(
                trade_id=int(trade["id"]),
                exit_price=exit_price,
                pnl=pnl,
                pnl_pct=pnl_pct,
                outcome=outcome,
                duration_seconds=duration,
                reason_suffix=(
                    f" | Closed by {close_reason} at {exit_price:.8g}"
                    f" | Settlement={accounting['close_source']}"
                    f" fees={fees:.8g} funding={funding:.8g}"
                    + (
                        f" | Manager={manager_decision.confidence:.2f}: {manager_decision.reason}"
                        if manager_decision else ""
                    )
                ),
                exit_order_id=close_response.order_id,
                entry_fee=accounting["entry_fee"],
                exit_fee=accounting["exit_fee"],
                fees=fees,
                funding=funding,
                exchange_realised_pnl=accounting["exchange_realised_pnl"],
                gross_pnl=gross_pnl,
                fee_currency=accounting["fee_currency"],
                close_source=accounting["close_source"],
                exchange_raw=accounting["exchange_raw"],
                exit_reason=close_reason,
                hold_minutes=duration / 60.0,
                max_price_during_trade=max_price_during_trade,
                min_price_during_trade=min_price_during_trade,
                mfe_pct=mfe_pct,
                mae_pct=mae_pct,
            )
            execution_agent = self.execution_agents.get(position.symbol)
            if execution_agent:
                execution_agent.mark_order_closed(position.position_id)
            if updated:
                if self._should_arm_symbol_post_loss_cooldown(
                    close_reason=close_reason,
                    pnl=pnl,
                    manager_reason=(manager_decision.reason if manager_decision else None),
                ):
                    # [KRONOS PATCH E]
                    self._arm_symbol_post_loss_cooldown(position.symbol)
                self._position_peak_progress.pop(str(position.position_id), None)
                await self.learning_agent.on_trade_closed()
                self.risk_agent.record_trade_outcome(pnl > 0)
                if settings.paper_trading and hasattr(self.client, "get_wallet_ledger_snapshot"):
                    session = self.client.get_wallet_ledger_snapshot()
                    logger.info(
                        "PAPER_REALISM FIX_10 trade close summary %s %s: session_realised_pnl=%.4f session_fees=%.4f session_funding=%.4f session_net=%.4f",
                        position.symbol,
                        close_reason,
                        float(session.get("realised_pnl", 0.0) or 0.0),
                        float(session.get("fees_paid", 0.0) or 0.0),
                        float(session.get("funding_paid", 0.0) or 0.0),
                        float(session.get("equity", 0.0) or 0.0) - float(session.get("cash_balance", 0.0) or 0.0),
                    )
                event = {
                    "id": trade.get("id"),
                    "trade_id": trade.get("id"),
                    "symbol": position.symbol,
                    "order_id": position.position_id,
                    "entry_order_id": trade.get("entry_order_id") or trade.get("order_id") or position.position_id,
                    "exit_order_id": close_response.order_id,
                    "side": side,
                    "status": "closed",
                    "entry_price": entry_price,
                    "exit_price": exit_price,
                    "size": size,
                    "leverage": position_leverage,
                    "pnl": pnl,
                    "pnl_pct": pnl_pct,
                    "gross_pnl": gross_pnl,
                    "fees": fees,
                    "funding": funding,
                    "outcome": outcome,
                    "exit_reason": close_reason,
                    "reason": close_reason,
                    "duration_seconds": duration,
                    "hold_minutes": duration / 60.0,
                    "tp_price": tp_price,
                    "sl_price": sl_price,
                    "rr_at_entry": trade.get("rr_at_entry"),
                    "sl_atr_ratio_at_entry": trade.get("sl_atr_ratio_at_entry"),
                    "sl_guard_triggered": trade.get("sl_guard_triggered"),
                    "timeframe": trade.get("timeframe"),
                    "closed_at": time.time(),
                    "timestamp": time.time(),
                }
                closed.append(event)
                await self._broadcast("trade_closed", event)
                await self.alerts.send("trade_closed", event, severity="info")
                logger.info(
                    "%s: closed %s via %s pnl=%.4f",
                    position.symbol,
                    side,
                    close_reason,
                    pnl,
                )

        if closed:
            latest_balance = latest_balance or await self._get_account_balance()
            latest_positions = await self.client.get_positions()
            await self._broadcast("positions", {
                "symbol": "ALL",
                "positions": [],
                "balance": self._balance_to_dict(latest_balance),
                "all_positions": await self._positions_to_dict(latest_positions),
            })

        return closed

    async def _analyze_pending_post_close_trades(self) -> int:
        if not settings.post_close_analysis_enabled:
            return 0

        window = float(settings.post_close_analysis_window_seconds)
        trades = await get_trades_pending_post_close_analysis(
            limit=settings.post_close_analysis_limit_per_cycle,
            min_age_seconds=window,
            include_missing_ai_analysis=(
                settings.post_close_openai_learning_enabled
                and self.post_close_learning_client is not None
            ),
        )
        updated = 0
        for trade in trades:
            try:
                analysis = self._stored_post_close_analysis(trade)
                if not analysis:
                    analysis = await self._post_close_analysis_for_trade(trade, window)
                if not analysis:
                    continue
                if analysis.get("available", True):
                    note = (
                        " | PostClose "
                        f"{int(window)}s favorable={analysis['max_favorable_pct']:.4%} "
                        f"adverse={analysis['max_adverse_pct']:.4%} "
                        f"would_hit_tp={analysis['would_hit_tp']} "
                        f"early_entry={analysis['entry_timing_issue']}"
                    )
                else:
                    note = f" | PostClose unavailable={analysis.get('reason', 'no_candle_coverage')}"
                ai_analysis = await self._post_close_openai_learning(trade, analysis)
                if ai_analysis:
                    note += (
                        " | OpenAI Learn "
                        f"issue={ai_analysis.get('primary_issue', 'unknown')} "
                        f"rule={str(ai_analysis.get('improvement_rule', ''))[:180]}"
                    )
                ok = await update_trade_post_close_analysis(
                    trade_id=int(trade["id"]),
                    window_seconds=window if analysis.get("available", True) else 0.0,
                    max_favorable_pct=analysis["max_favorable_pct"],
                    max_adverse_pct=analysis["max_adverse_pct"],
                    would_hit_tp=analysis["would_hit_tp"],
                    entry_timing_issue=analysis["entry_timing_issue"],
                    note=note,
                    ai_analysis=ai_analysis,
                )
                if ok:
                    updated += 1
                    if analysis["entry_timing_issue"]:
                        logger.info(
                            "%s: post-close timing issue detected for trade %s; favorable %.4f%% after close",
                            trade.get("symbol"),
                            trade.get("id"),
                            analysis["max_favorable_pct"] * 100,
                        )
            except Exception as exc:
                logger.warning("Post-close analysis failed for trade %s: %s", trade.get("id"), exc)
        if updated:
            await self._refresh_adaptive_strategy()
        return updated

    def _schedule_post_close_analysis(self) -> str:
        if not settings.post_close_analysis_enabled:
            return "disabled"
        if self._post_close_task and not self._post_close_task.done():
            return "running"
        self._post_close_task = asyncio.create_task(self._run_post_close_analysis_background())
        return "scheduled"

    async def _run_post_close_analysis_background(self) -> None:
        try:
            updated = await self._analyze_pending_post_close_trades()
            self._last_post_close_updates = updated
            if updated:
                logger.info("Post-close learning background updated %s trades", updated)
        except Exception as exc:
            self.last_error = str(exc)
            logger.warning("Post-close learning background failed: %s", exc)

    @staticmethod
    def _stored_post_close_analysis(trade: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if float(trade.get("post_close_analyzed_at") or 0.0) <= 0:
            return None
        try:
            window_seconds = float(trade.get("post_close_window_seconds") or 0.0)
            return {
                "available": window_seconds > 0,
                "reason": "stored_post_close_analysis",
                "max_favorable_pct": float(trade.get("post_close_max_favorable_pct") or 0.0),
                "max_adverse_pct": float(trade.get("post_close_max_adverse_pct") or 0.0),
                "would_hit_tp": bool(int(trade.get("post_close_would_hit_tp") or 0)),
                "entry_timing_issue": bool(int(trade.get("post_close_entry_timing_issue") or 0)),
            }
        except Exception:
            return None

    @staticmethod
    def _kronos_bleeding_hard_close(
        *,
        trade_age_seconds: float,
        loss_progress: Optional[float],
    ) -> bool:
        loss_progress = float(loss_progress or 0.0)
        return (
            trade_age_seconds >= settings.kronos_manager_min_age_seconds
            and (
                loss_progress >= max(
                    settings.KRONOS_REVERSAL_FORCE_CLOSE_LOSS_PROGRESS * 2.0,
                    settings.kronos_manager_min_loss_progress + 0.20,
                )
                or (
                    trade_age_seconds >= settings.kronos_manager_min_age_seconds * 2
                    and loss_progress >= max(
                        settings.KRONOS_REVERSAL_FORCE_CLOSE_LOSS_PROGRESS * 1.5,
                        settings.kronos_manager_min_loss_progress,
                    )
                )
            )
        )

    @staticmethod
    def _kronos_manager_patch_evaluation(
        *,
        new_direction: str,
        edge: float,
        rr: float,
        loss_progress: Optional[float],
        manager_ready: bool,
        trade_age_seconds: float,
        unrealised_pnl: float,
        full_cost_buffer_usdt: float,
        close_deferred_by_cost_buffer: bool,
        mfe_pct: float = 0.0,  # [KRONOS PATCH F]
        mae_pct: float = 0.0,  # [KRONOS PATCH F]
    ) -> Dict[str, Any]:
        close_reason = None
        close_detail = None
        bleeding_hard_close = Orchestrator._kronos_bleeding_hard_close(
            trade_age_seconds=trade_age_seconds,
            loss_progress=loss_progress,
        )

        if bleeding_hard_close:
            close_reason = "kronos_manager_close"
            close_detail = (
                f"bleeding_hard: loss_progress={float(loss_progress or 0.0):.0%} "
                f"age={trade_age_seconds:.0f}s"
            )
        elif close_deferred_by_cost_buffer and new_direction == "neutral":
            # [KRONOS PATCH C] cost_buffer_neutral_override
            close_reason = "kronos_manager_close"
            close_detail = (
                f"neutral_cost_buffer_override: pnl={unrealised_pnl:.6f} "
                f"cost_buffer={full_cost_buffer_usdt:.6f} "
                f"loss_progress={float(loss_progress or 0.0):.0%}"
            )
        elif (
            # [KRONOS PATCH F] no_traction_close
            manager_ready
            and trade_age_seconds >= settings.kronos_min_traction_observation_seconds
            and float(mfe_pct or 0.0) < settings.kronos_min_traction_mfe_pct
            and float(mae_pct or 0.0) > settings.kronos_max_early_mae_pct
            and loss_progress is not None
            and float(loss_progress or 0.0) >= 0.05
            and not bleeding_hard_close
        ):
            close_reason = "kronos_manager_close"
            close_detail = (
                f"no_traction_close: mfe={float(mfe_pct or 0.0):.4%} "
                f"mae={float(mae_pct or 0.0):.4%} "
                f"loss_progress={float(loss_progress or 0.0):.0%} "
                f"age={trade_age_seconds:.0f}s"
            )
        elif (
            # [KRONOS PATCH A] neutral_no_edge_close
            new_direction == "neutral"
            and edge == 0.0
            and rr == 0.0
            and loss_progress is not None
            and float(loss_progress or 0.0) >= 0.10
            and manager_ready
        ):
            close_reason = "kronos_manager_close"
            close_detail = (
                f"neutral_no_edge_loss: loss_progress={float(loss_progress or 0.0):.0%} "
                f"age={trade_age_seconds:.0f}s"
            )

        return {
            "bleeding_hard_close": bleeding_hard_close,
            "close_reason": close_reason,
            "close_detail": close_detail,
        }

    def _build_post_close_learning_client(self) -> Optional[AsyncOpenAI]:
        if not settings.post_close_openai_learning_enabled:
            return None
        key = (settings.openai_api_key or "").strip()
        if not key or key in OPENAI_KEY_PLACEHOLDERS:
            return None
        return AsyncOpenAI(api_key=key, max_retries=0)

    async def _post_close_openai_learning(
        self,
        trade: Dict[str, Any],
        analysis: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        if self.post_close_learning_client is None:
            return None

        model = (settings.post_close_openai_model or settings.openai_model).strip()
        payload = {
            "trade": {
                "id": trade.get("id"),
                "symbol": trade.get("symbol"),
                "action": trade.get("action"),
                "entry_price": trade.get("entry_price"),
                "exit_price": trade.get("exit_price"),
                "tp_price": trade.get("tp_price"),
                "sl_price": trade.get("sl_price"),
                "size": trade.get("size"),
                "leverage": trade.get("leverage"),
                "confidence": trade.get("confidence"),
                "outcome": trade.get("outcome"),
                "pnl": trade.get("pnl"),
                "pnl_pct": trade.get("pnl_pct"),
                "fees": trade.get("fees"),
                "funding": trade.get("funding"),
                "duration_seconds": trade.get("duration_seconds"),
                "reason": trade.get("reason"),
                "indicators": trade.get("indicators") or {},
            },
            "post_close_market_analysis": analysis,
            "learning_context": self.learning_agent.adaptive_params or {},
        }

        try:
            response = await self.post_close_learning_client.chat.completions.create(
                model=model,
                **completion_token_param(700),
                **sampling_params(0.1),
                **response_format_param(),
                messages=[
                    {"role": "system", "content": POST_CLOSE_LEARNING_PROMPT},
                    {"role": "user", "content": json.dumps(payload, indent=2)},
                ],
            )
        except Exception as exc:
            logger.warning("Post-close OpenAI learning failed for trade %s: %s", trade.get("id"), exc)
            return {
                "provider": "openai",
                "model": model,
                "error": str(exc)[:240],
            }

        raw = (response.choices[0].message.content or "").strip()
        if raw.startswith("```"):
            raw = raw.split("```")[1]
            if raw.startswith("json"):
                raw = raw[4:]
            raw = raw.strip()
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            logger.warning(
                "Post-close OpenAI learning returned invalid JSON for trade %s: %s",
                trade.get("id"),
                exc,
            )
            return {
                "provider": "openai",
                "model": model,
                "error": f"invalid_json: {exc}",
                "raw": raw[:500],
            }

        allowed_issues = {
            "entry_timing",
            "exit_timing",
            "low_volume",
            "overextended",
            "trend_mismatch",
            "funding_carry",
            "risk_size",
            "valid_loss",
            "valid_win",
            "data_insufficient",
        }
        issue = str(parsed.get("primary_issue") or "data_insufficient").strip()
        if issue not in allowed_issues:
            issue = "data_insufficient"
        confidence_adjustment = max(
            -0.15,
            min(0.10, float(parsed.get("confidence_adjustment", 0.0) or 0.0)),
        )
        result = {
            "provider": "openai",
            "model": model,
            "primary_issue": issue,
            "confidence_adjustment": confidence_adjustment,
            "summary": str(parsed.get("summary") or "")[:300],
            "improvement_rule": str(parsed.get("improvement_rule") or "")[:500],
            "volume_lesson": str(parsed.get("volume_lesson") or "")[:240],
            "timing_lesson": str(parsed.get("timing_lesson") or "")[:240],
            "risk_lesson": str(parsed.get("risk_lesson") or "")[:240],
        }
        logger.info(
            "%s: OpenAI post-close learning trade %s issue=%s rule=%s",
            trade.get("symbol"),
            trade.get("id"),
            issue,
            result["improvement_rule"][:120],
        )
        return result

    async def _post_close_analysis_for_trade(
        self,
        trade: Dict[str, Any],
        window_seconds: float,
    ) -> Optional[Dict[str, Any]]:
        symbol = str(trade.get("symbol") or "")
        action = str(trade.get("action") or "").lower()
        if action not in ("long", "short"):
            return None

        entry_price = float(trade.get("entry_price") or 0.0)
        exit_price = float(trade.get("exit_price") or 0.0)
        tp_price = float(trade.get("tp_price") or 0.0)
        close_time = float(trade.get("timestamp") or 0.0) + float(trade.get("duration_seconds") or 0.0)
        if not symbol or entry_price <= 0 or exit_price <= 0 or close_time <= 0:
            return None

        df = await fetch_candles(self.client, symbol, interval="Min1", limit=200)
        if df is None or df.empty:
            return {
                "available": False,
                "reason": "no_candles",
                "max_favorable_pct": 0.0,
                "max_adverse_pct": 0.0,
                "would_hit_tp": False,
                "entry_timing_issue": False,
            }

        oldest_ts = float(df["timestamp"].min())
        newest_ts = float(df["timestamp"].max())
        if close_time + window_seconds < oldest_ts or close_time > newest_ts:
            return {
                "available": False,
                "reason": "outside_recent_candle_window",
                "max_favorable_pct": 0.0,
                "max_adverse_pct": 0.0,
                "would_hit_tp": False,
                "entry_timing_issue": False,
            }

        future = df[
            (df["timestamp"] >= close_time)
            & (df["timestamp"] <= close_time + window_seconds)
        ]
        if future.empty:
            return {
                "available": False,
                "reason": "no_future_candles_in_window",
                "max_favorable_pct": 0.0,
                "max_adverse_pct": 0.0,
                "would_hit_tp": False,
                "entry_timing_issue": False,
            }

        if action == "long":
            best_after_close = float(future["high"].max())
            worst_after_close = float(future["low"].min())
            max_favorable_pct = (best_after_close - exit_price) / exit_price
            max_adverse_pct = (exit_price - worst_after_close) / exit_price
            would_hit_tp = tp_price > 0 and best_after_close >= tp_price
        else:
            best_after_close = float(future["low"].min())
            worst_after_close = float(future["high"].max())
            max_favorable_pct = (exit_price - best_after_close) / exit_price
            max_adverse_pct = (worst_after_close - exit_price) / exit_price
            would_hit_tp = tp_price > 0 and best_after_close <= tp_price

        max_favorable_pct = max(0.0, max_favorable_pct)
        max_adverse_pct = max(0.0, max_adverse_pct)
        close_reason = str(trade.get("reason") or "").lower()
        loss = str(trade.get("outcome") or "") == "loss"
        protective_close = any(term in close_reason for term in ("stop_loss", "max_loss_stop", "liquid"))
        entry_timing_issue = bool(
            loss
            and protective_close
            and (
                would_hit_tp
                or max_favorable_pct >= settings.early_entry_favorable_threshold_pct
            )
        )

        return {
            "available": True,
            "max_favorable_pct": max_favorable_pct,
            "max_adverse_pct": max_adverse_pct,
            "would_hit_tp": bool(would_hit_tp),
            "entry_timing_issue": entry_timing_issue,
        }

    async def _manage_position_with_ai(
        self,
        *,
        position: Position,
        trade: Dict[str, Any],
        mark_price: float,
        max_loss_amount: float,
        contract_size: float,
    ):
        try:
            candles = await fetch_multi_timeframe(self.client, position.symbol)
            df_1m = candles.get("1m")
            df_5m = candles.get("5m")
            features = compute_features(df_1m) if df_1m is not None else None
            higher_timeframe = compute_features(df_5m) if df_5m is not None else None
            if features is None:
                return None
            performance = await get_metrics(position.symbol)
            recent_trades = await get_closed_trades(limit=20, symbol=position.symbol)
            decision = await self.trade_manager_agent.manage(
                position=position,
                trade=trade,
                features=features,
                higher_timeframe=higher_timeframe,
                performance=performance,
                recent_trades=recent_trades,
                mark_price=mark_price,
                max_loss_amount=max_loss_amount,
                contract_size=contract_size,
            )
            await self._broadcast("trade_manager", {
                "symbol": position.symbol,
                "position_id": position.position_id,
                **decision.to_dict(),
            })
            logger.info(
                "%s: AI trade manager %s %.2f — %s",
                position.symbol,
                decision.action,
                decision.confidence,
                decision.reason,
            )
            return decision
        except Exception as exc:
            logger.warning("%s: AI trade manager skipped: %s", position.symbol, exc)
            return None

    async def _manage_position_with_kronos(
        self,
        *,
        position: Position,
        side: str,
        trade_age_seconds: float,
        unrealised_pnl: float,
        planned_loss: float,
        mark_price: float,  # KRONOS: MARKPRICE_FIX — was missing
        mfe_pct: float = 0.0,  # [KRONOS PATCH F]
        mae_pct: float = 0.0,  # [KRONOS PATCH F]
    ) -> Optional[TradeManagerDecision]:
        try:
            mark_price = float(mark_price or 0.0)  # price_source: mark_price (KRONOS: MARKPRICE_FIX)
            candles = await fetch_multi_timeframe(self.client, position.symbol)
            forecast = await self._forecast_with_kronos(position.symbol, candles)
            forecast_payload = forecast.to_dict()
            if not forecast.available:
                decision = TradeManagerDecision(
                    "hold",
                    0.0,
                    f"Kronos manager hold: forecast unavailable ({forecast.reason})",
                    raw_response="kronos_manager",
                )
            else:
                direction = str(forecast.direction or "neutral").lower()
                confidence = float(forecast.confidence or 0.0)
                opposite = (
                    (side == "long" and direction == "short")
                    or (side == "short" and direction == "long")
                )
                try:
                    contract_spec = await self.client.get_contract_spec(position.symbol)
                    contract_size = float(getattr(contract_spec, "contract_size", 1.0) or 1.0)
                except Exception:
                    contract_size = 1.0
                position_notional = max(
                    0.0,
                    float(position.avg_price or 0.0) * float(position.vol or 0.0) * contract_size,
                )
                entry_fee_rate = float(fee_profile_value("maker", settings.maker_taker_fee))
                exit_fee_rate = float(fee_profile_value("taker", settings.maker_taker_fee))
                full_cost_buffer_usdt = position_notional * max(
                    0.0,
                    entry_fee_rate + exit_fee_rate + float(settings.slippage_pct or 0.0) * 2.0,
                )
                if direction == "long":
                    edge = float(forecast.max_upside_pct or 0.0)
                    rr = float(forecast.risk_reward_long or 0.0)
                elif direction == "short":
                    edge = float(forecast.max_downside_pct or 0.0)
                    rr = float(forecast.risk_reward_short or 0.0)
                else:
                    edge = 0.0
                    rr = 0.0
                cost_edge = (
                    fee_profile_value("maker", settings.maker_taker_fee)
                    + fee_profile_value("taker", settings.maker_taker_fee)
                    + (settings.slippage_pct * 2)
                )
                min_reversal_edge = max(
                    settings.kronos_brain_min_edge_pct,
                    cost_edge * settings.kronos_manager_min_edge_cost_multiple,
                )
                loss_progress = (
                    abs(unrealised_pnl) / planned_loss
                    if planned_loss > 0 and unrealised_pnl < 0
                    else 0.0
                )
                close_covers_costs = unrealised_pnl >= full_cost_buffer_usdt
                emergency_loss_close = loss_progress >= settings.kronos_manager_min_loss_progress
                manager_ready = (
                    trade_age_seconds >= settings.kronos_manager_min_age_seconds
                    or emergency_loss_close
                )
                # KRONOS: PATCH_2 force close mature reversals that are already bleeding,
                # even if they do not yet fully cover cost_buffer.
                strong_reversal_force = (
                    opposite
                    and trade_age_seconds >= settings.kronos_manager_min_age_seconds
                    and loss_progress >= settings.KRONOS_REVERSAL_FORCE_CLOSE_LOSS_PROGRESS
                )
                strong_reversal_close = (
                    opposite
                    and manager_ready
                    and edge >= (min_reversal_edge * 1.50)
                    and rr >= max(settings.kronos_brain_min_rr * 1.50, settings.kronos_brain_min_rr + 1.0)
                    and (
                        loss_progress >= settings.KRONOS_REVERSAL_FORCE_CLOSE_LOSS_PROGRESS
                        or (
                            # [KRONOS PATCH D] exigir loss_progress minimo mesmo no ramo de idade
                            loss_progress >= 0.05
                            and trade_age_seconds >= settings.kronos_manager_min_age_seconds
                        )
                    )
                )
                # KRONOS: MANAGER_STABILITY_FIX
                # If a position is already bleeding materially and the remaining
                # Kronos edge/RR is only marginal, stop waiting for the perfect exit.
                bleeding_stall_close = (
                    manager_ready
                    and loss_progress >= settings.kronos_manager_min_loss_progress
                    and (
                        edge < (min_reversal_edge * 1.25)
                        or rr < max(settings.kronos_brain_min_rr, 2.0)
                    )
                )
                close_deferred_by_cost_buffer = (
                    opposite
                    and manager_ready
                    and edge >= min_reversal_edge
                    and rr >= settings.kronos_brain_min_rr
                    and not (
                        strong_reversal_force
                        or close_covers_costs
                        or emergency_loss_close
                        or strong_reversal_close
                    )
                )
                patch_eval = self._kronos_manager_patch_evaluation(
                    new_direction=direction,
                    edge=edge,
                    rr=rr,
                    loss_progress=loss_progress,
                    manager_ready=manager_ready,
                    trade_age_seconds=trade_age_seconds,
                    unrealised_pnl=unrealised_pnl,
                    full_cost_buffer_usdt=full_cost_buffer_usdt,
                    close_deferred_by_cost_buffer=close_deferred_by_cost_buffer,
                    mfe_pct=mfe_pct,  # [KRONOS PATCH F]
                    mae_pct=mae_pct,  # [KRONOS PATCH F]
                )
                bleeding_hard_close = bool(patch_eval["bleeding_hard_close"])
                manager_score = min(
                    0.95,
                    max(
                        0.50,
                        0.55
                        + min(max(edge / max(min_reversal_edge, 0.000001) - 1.0, 0.0), 2.0) * 0.12
                        + min(max(rr - settings.kronos_brain_min_rr, 0.0), 3.0) * 0.05
                        + min(loss_progress, 1.0) * 0.08,
                    ),
                )
                should_close_on_reversal = (
                    opposite
                    and manager_ready
                    and edge >= min_reversal_edge
                    and rr >= settings.kronos_brain_min_rr
                    and (
                        strong_reversal_force
                        or close_covers_costs
                        or emergency_loss_close
                        or strong_reversal_close
                    )
                )
                if should_close_on_reversal or bleeding_stall_close or bleeding_hard_close:
                    reason_prefix = ""
                    if strong_reversal_force:
                        reason_prefix = (
                            f"[KRONOS] strong_reversal=yes force_close "
                            f"loss_progress={loss_progress:.0%} ignoring cost_buffer; "
                        )
                    elif bleeding_hard_close:
                        reason_prefix = (
                            f"[KRONOS] bleeding_hard=yes force_close "
                            f"loss_progress={loss_progress:.0%} age={trade_age_seconds:.0f}s; "
                        )
                    elif bleeding_stall_close:
                        reason_prefix = (
                            f"[KRONOS] bleeding_stall=yes force_close "
                            f"loss_progress={loss_progress:.0%} weak_edge={edge:.3%} weak_rr={rr:.2f}; "
                        )
                    decision = TradeManagerDecision(
                        "close",
                        manager_score,
                        (
                            reason_prefix
                            + f"Kronos forecast invalidated open {side}: "
                            f"new_direction={direction}, edge={edge:.3%}, rr={rr:.2f}, "
                            f"age={trade_age_seconds:.0f}s, loss_progress={loss_progress:.0%}, "
                            f"cost_buffer={full_cost_buffer_usdt:.4f}, "
                            f"covers_costs={'yes' if close_covers_costs else 'no'}, "
                            f"strong_reversal={'yes' if strong_reversal_close else 'no'}"
                        ),
                        raw_response="kronos_manager",
                    )
                else:
                    close_reason = patch_eval["close_reason"]
                    close_detail = patch_eval["close_detail"]
                    if close_reason is not None:
                        decision = TradeManagerDecision(
                            "close",
                            manager_score,
                            close_detail,
                            raw_response="kronos_manager",
                        )
                    elif close_deferred_by_cost_buffer:
                        hold_reason = (
                            f"Kronos reversal detected but close deferred: pnl {unrealised_pnl:.4f} "
                            f"below cost buffer {full_cost_buffer_usdt:.4f}, "
                            f"loss_progress={loss_progress:.0%}"
                        )
                        decision = TradeManagerDecision(
                            "hold",
                            manager_score,
                            hold_reason,
                            raw_response="kronos_manager",
                        )
                    else:
                        hold_reason = (
                            f"Kronos still allows open {side}: "
                            f"new_direction={direction}, edge={edge:.3%}, rr={rr:.2f}, "
                            f"min_reversal_edge={min_reversal_edge:.3%}, "
                            f"age={trade_age_seconds:.0f}s, loss_progress={loss_progress:.0%}"
                        )
                        decision = TradeManagerDecision(
                            "hold",
                            manager_score,
                            hold_reason,
                            raw_response="kronos_manager",
                        )
            await self._broadcast("trade_manager", {
                "symbol": position.symbol,
                "position_id": position.position_id,
                "kronos_forecast": forecast_payload,
                **decision.to_dict(),
            })
            logger.info(
                "%s: Kronos trade manager %s %.2f — %s",
                position.symbol,
                decision.action,
                decision.confidence,
                decision.reason,
            )
            return decision
        except Exception as exc:
            logger.warning("%s: Kronos trade manager skipped: %s", position.symbol, exc)
            return None

    async def _handle_paper_closed_position_events(self, events: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        # PAPER_REALISM: FIX_3 consume liquidation/forced-close events emitted by paper engine.
        closed: List[Dict[str, Any]] = []
        for event in events or []:
            position_id = str(event.get("position_id") or "")
            if not position_id:
                continue
            trade = await get_open_trade_by_order_id(position_id)
            if not trade:
                continue
            entry_price = float(trade.get("entry_price") or 0.0)
            size = float(trade.get("size") or 0.0)
            contract_size = float((self._coerce_dict(trade.get("indicators") or {}).get("contract_size") or 1.0) or 1.0)
            exit_price = float(event.get("mark_price") or entry_price)
            gross_pnl = float(event.get("gross_pnl") or 0.0)
            liq_fee = float(event.get("liquidation_fee") or 0.0)
            pnl = float(event.get("net_pnl") or (gross_pnl - liq_fee))
            notional = max(entry_price * size * contract_size, 1e-9)
            pnl_pct = pnl / notional
            duration = max(0.0, time.time() - float(trade.get("timestamp") or time.time()))
            updated = await update_trade_close_by_id(
                trade_id=int(trade["id"]),
                exit_price=exit_price,
                pnl=pnl,
                pnl_pct=pnl_pct,
                outcome="loss" if pnl < 0 else "win",
                duration_seconds=duration,
                reason_suffix=f" | Closed by liquidation at {exit_price:.8g}",
                exit_order_id=position_id,
                entry_fee=float(trade.get("entry_fee") or 0.0),
                exit_fee=liq_fee,
                fees=float(trade.get("fees") or 0.0) + liq_fee,
                funding=float(trade.get("funding") or 0.0),
                exchange_realised_pnl=pnl,
                gross_pnl=gross_pnl,
                fee_currency="USDT",
                close_source="paper_liquidation",
                exchange_raw={"paper_liquidation": event},
                exit_reason="liquidation",
                hold_minutes=duration / 60.0,
            )
            if updated:
                if settings.paper_trading and hasattr(self.client, "get_wallet_ledger_snapshot"):
                    session = self.client.get_wallet_ledger_snapshot()
                    logger.info(
                        "PAPER_REALISM FIX_10 liquidation summary %s: session_realised_pnl=%.4f session_fees=%.4f session_funding=%.4f session_net=%.4f",
                        trade.get("symbol"),
                        float(session.get("realised_pnl", 0.0) or 0.0),
                        float(session.get("fees_paid", 0.0) or 0.0),
                        float(session.get("funding_paid", 0.0) or 0.0),
                        float(session.get("equity", 0.0) or 0.0) - float(session.get("cash_balance", 0.0) or 0.0),
                    )
                closed.append({"trade_id": int(trade["id"]), "symbol": trade.get("symbol"), "reason": "liquidation", "pnl": pnl})
        return closed

    async def _cancel_orphaned_paper_trades(self, positions: List[Position]) -> None:
        active_ids = {str(position.position_id) for position in positions if position.position_id}
        try:
            pending_order_ids = await self.client.get_active_order_ids()
        except Exception:
            pending_order_ids = []
        active_ids.update(str(order_id) for order_id in pending_order_ids if order_id)
        filled_orders: Dict[str, Dict[str, Any]] = {}
        try:
            filled_orders = {
                str(order.get("order_id") or ""): order
                for order in await load_paper_orders(states=[3])
                if str(order.get("order_id") or "")
            }
        except Exception:
            filled_orders = {}
        open_trades = await get_open_trades()
        for trade in open_trades:
            order_id = str(trade.get("order_id") or "")
            if not order_id.startswith("PAPER-") or order_id in active_ids:
                continue

            entry_price = float(trade.get("entry_price") or 0.0)
            filled_order = filled_orders.get(order_id)
            if filled_order:
                avg_fill_price = float(filled_order.get("avg_fill_price") or entry_price)
                updated = await update_trade_close(
                    order_id=order_id,
                    exit_price=avg_fill_price,
                    pnl=0.0,
                    pnl_pct=0.0,
                    outcome="cancelled",
                    duration_seconds=time.time() - float(trade.get("timestamp") or time.time()),
                    reason_suffix=" | Repaired from persisted FILLED paper order with no reconstructed position",
                    close_source="paper_order_repair",
                )
                if updated:
                    logger.warning(
                        "%s: repaired filled paper order %s with no reconstructed position",
                        trade.get("symbol"),
                        order_id,
                    )
                continue
            updated = await update_trade_close(
                order_id=order_id,
                exit_price=entry_price,
                pnl=0.0,
                pnl_pct=0.0,
                outcome="cancelled",
                duration_seconds=time.time() - float(trade.get("timestamp") or time.time()),
                reason_suffix=" | Cancelled by paper reconciliation: no matching in-memory paper position or pending order",
                close_source="paper_reconciliation",
            )
            if updated:
                logger.warning(
                    "%s: cancelled orphaned paper trade %s during paper reconciliation",
                    trade.get("symbol"),
                    order_id,
                )

    async def _check_kill_switch(self) -> None:
        self.last_risk_check_time = time.time()

        if settings.paper_trading and not settings.paper_enforce_kill_switch:
            self.risk_flags = []
            self.halt_trading = False
            self.last_reconciliation = {
                **self.last_reconciliation,
                "ok": True,
                "checked_at": self.last_risk_check_time,
                "mode": "paper",
                "flags": ["paper kill switch disabled"],
            }
            return

        flags: List[str] = []
        try:
            balance = await self.client.get_balance()
            equity = max(float(balance.equity or 0), 0.00000001)

            if float(balance.unrealised_pnl or 0) < -equity * settings.max_unrealised_loss_pct:
                flags.append(
                    f"unrealised loss {balance.unrealised_pnl:.2f} exceeds "
                    f"{settings.max_unrealised_loss_pct:.1%} of equity"
                )

            cutoff = time.time() - 86400
            closed_trades = await get_closed_trades()
            daily_pnl = sum(
                float(t.get("pnl") or 0)
                for t in closed_trades
                if float(t.get("timestamp") or 0) >= cutoff
            )
            if daily_pnl < -equity * settings.max_daily_loss_pct:
                flags.append(
                    f"daily realised loss {daily_pnl:.2f} exceeds "
                    f"{settings.max_daily_loss_pct:.1%} of equity"
                )

            positions = await self.client.get_positions()
            reconciliation_required = (
                settings.reconciliation_required_for_live
                or settings.paper_trading
            )
            max_open_positions = effective_max_open_positions()
            if reconciliation_required and len(positions) > max_open_positions:
                flags.append(
                    f"exchange has {len(positions)} open positions, above max {max_open_positions}"
                )

            external_ids: set[str] = set()
            stale_ids: set[str] = set()
            open_trades = await get_open_trades()
            if reconciliation_required:
                open_trades = await get_open_trades()
                exchange_position_ids = {str(p.position_id) for p in positions if p.position_id}
                try:
                    pending_order_ids = await self.client.get_active_order_ids()
                except Exception:
                    pending_order_ids = []
                pending_exchange_ids = {str(order_id) for order_id in pending_order_ids if order_id}
                db_trade_ids = {str(t.get("order_id")) for t in open_trades if t.get("order_id")}
                # PAPER_REALISM: NOTE_6 pending paper orders are not open positions and must be reconciled
                # against persisted paper_orders state, not against open trades only.
                persisted_pending_ids = {
                    str(order.get("order_id") or "")
                    for order in await load_paper_orders(states=[1, 2])
                    if str(order.get("order_id") or "")
                }
                external_position_ids = exchange_position_ids - db_trade_ids
                orphan_pending_ids = pending_exchange_ids - persisted_pending_ids
                external_ids = external_position_ids | orphan_pending_ids
                stale_ids = db_trade_ids - exchange_position_ids
                if external_position_ids:
                    flags.append(
                        "exchange/DB divergence: unmanaged positions "
                        + ", ".join(sorted(external_position_ids)[:5])
                    )
                if orphan_pending_ids:
                    flags.append(
                        "exchange/DB divergence: unmanaged pending orders "
                        + ", ".join(sorted(orphan_pending_ids)[:5])
                    )
                if stale_ids:
                    flags.append(
                        "exchange/DB divergence: DB positions missing on exchange "
                        + ", ".join(sorted(stale_ids)[:5])
                    )

            self.last_reconciliation = {
                "ok": not bool(external_ids or stale_ids),
                "checked_at": self.last_risk_check_time,
                "mode": "paper" if settings.paper_trading else "live",
                "exchange_open": len(positions),
                "db_open": len(open_trades),
                "external_ids": sorted(external_ids)[:10],
                "stale_ids": sorted(stale_ids)[:10],
                "flags": list(flags),
            }
        except Exception as exc:
            flags.append(f"risk check failed: {exc}")
            self.last_reconciliation = {
                **self.last_reconciliation,
                "ok": False,
                "checked_at": self.last_risk_check_time,
                "flags": list(flags),
            }

        if flags:
            self.halt_trading = True
            self.risk_flags = [*self.risk_flags, *flags][-20:]
        else:
            self.halt_trading = False
            self.risk_flags = []

    def _strategy_allows_signal(self, strategy_decision: Any, action: str) -> tuple[bool, str]:
        strategy = getattr(strategy_decision, "strategy", "cash")
        confidence = int(getattr(strategy_decision, "confidence", 0) or 0)
        params = getattr(strategy_decision, "params", {}) or {}
        setup_quality = float(params.get("setup_quality", 0.0) or 0.0)

        if action not in ("long", "short"):
            return True, "non-directional action"

        if strategy == "cash":
            return False, f"StrategySelector chose CASH: {strategy_decision.reason}"

        if strategy == "grid":
            return False, "StrategySelector chose GRID/ranging regime; directional entries are paused"

        if strategy == "funding_arb":
            funding_side = params.get("side")
            if funding_side != action:
                return False, (
                    f"Funding regime only allows {funding_side}; decision was {action}"
                )
            if confidence < 80:
                return False, f"Funding regime confidence {confidence} < 80"
            if setup_quality < 0.55:
                return False, f"Funding setup quality {setup_quality:.2f} < 0.55"
            return True, "funding regime aligned"

        if strategy == "momentum":
            if confidence < 55:
                return False, f"Momentum regime confidence {confidence} < 55"
            if setup_quality < 0.42:
                return False, f"Momentum setup quality {setup_quality:.2f} < 0.42"
            return True, "momentum regime aligned"

        return False, f"Unknown strategy regime: {strategy}"

    def _strategy_candidate_signal(
        self,
        *,
        strategy_decision: Any,
        signal: SignalOutput,
        features: SignalFeatures,
        features_5m: SignalFeatures,
    ) -> Optional[SignalOutput]:
        if not settings.strategy_candidate_enabled:
            return None

        strategy = getattr(strategy_decision, "strategy", "cash")
        confidence = int(getattr(strategy_decision, "confidence", 0) or 0)
        params = getattr(strategy_decision, "params", {}) or {}
        regime = getattr(strategy_decision, "regime", {}) or {}
        setup_quality = float(params.get("setup_quality", 0.0) or 0.0)
        reasons = list(signal.reasons or [])

        if confidence < settings.strategy_candidate_min_confidence:
            return None
        if strategy == "cash" or strategy == "grid":
            return None

        action: Optional[str] = None
        if strategy == "funding_arb":
            funding_quality_floor = 0.70
            if settings.paper_trading and settings.paper_discovery_enabled:
                funding_quality_floor = max(0.55, settings.paper_discovery_min_setup_quality)
            if self._paper_entry_starvation_active:
                funding_quality_floor = min(funding_quality_floor, 0.55)
            if setup_quality < funding_quality_floor:
                return None
            action = params.get("side")
            if action not in ("long", "short"):
                return None
            reasons.append(
                f"Strategy candidate: funding arb {action} "
                f"(selector confidence {confidence}%, setup quality {setup_quality:.0%})"
            )

        elif strategy == "momentum":
            momentum_quality_floor = 0.58
            if settings.paper_trading and settings.paper_discovery_enabled:
                momentum_quality_floor = settings.paper_discovery_min_setup_quality
            if self._paper_entry_starvation_active:
                momentum_quality_floor = min(
                    momentum_quality_floor,
                    settings.paper_discovery_starvation_min_setup_quality,
                )
            if setup_quality < momentum_quality_floor:
                return None
            ema_bias = float(regime.get("ema20_vs_50", 0.0) or 0.0)
            htf_down = (not features_5m.price_above_vwap) and features_5m.macd_hist <= 0
            htf_up = features_5m.price_above_vwap and features_5m.macd_hist >= 0
            lower_down = (not features.price_above_vwap) and (features.macd_hist < 0 or features.momentum < 0)
            lower_up = features.price_above_vwap and (features.macd_hist > 0 or features.momentum > 0)

            if ema_bias <= -0.0015 and (lower_down or htf_down):
                action = "short"
            elif ema_bias >= 0.0015 and (lower_up or htf_up):
                action = "long"
            else:
                return None

            reasons.append(
                f"Strategy candidate: momentum {action} "
                f"(selector confidence {confidence}%, setup quality {setup_quality:.0%}, EMA20/50={ema_bias:.3%})"
            )
        else:
            return None

        if action not in ("long", "short"):
            return None

        bullish_score = max(signal.bullish_score, 0.58 if action == "long" else 0.34)
        bearish_score = max(signal.bearish_score, 0.58 if action == "short" else 0.34)
        if action == "long":
            bullish_score = max(bullish_score, confidence / 100)
            bearish_score = min(bearish_score, 0.42)
        else:
            bearish_score = max(bearish_score, confidence / 100)
            bullish_score = min(bullish_score, 0.42)

        strength = abs(bullish_score - bearish_score)
        expected_value = max(signal.expected_value, settings.ev_trade_threshold * 1.25)
        return SignalOutput(
            features=features,
            bullish_score=bullish_score,
            bearish_score=bearish_score,
            signal=action,
            strength=strength,
            reasons=reasons,
            expected_value=expected_value,
            raw_bullish_score=bullish_score,
            raw_bearish_score=bearish_score,
            min_directional_score=settings.min_directional_score,
            min_signal_strength=settings.min_signal_strength,
            min_expected_value=settings.ev_trade_threshold,
            score_basis="strategy selector promoted neutral signal; scores are selector-derived",
        )

    def _strategy_override_signal(
        self,
        *,
        strategy_decision: Any,
        signal: SignalOutput,
        features: SignalFeatures,
        features_5m: SignalFeatures,
    ) -> Optional[SignalOutput]:
        """Let a high-quality funding setup override a weak opposite technical signal."""
        if not settings.strategy_candidate_enabled:
            return None

        strategy = getattr(strategy_decision, "strategy", "cash")
        if strategy != "funding_arb" or signal.signal not in ("long", "short"):
            return None

        confidence = int(getattr(strategy_decision, "confidence", 0) or 0)
        params = getattr(strategy_decision, "params", {}) or {}
        setup_quality = float(params.get("setup_quality", 0.0) or 0.0)
        funding_side = params.get("side")
        if funding_side not in ("long", "short") or funding_side == signal.signal:
            return None

        raw_bullish = float(signal.raw_bullish_score or 0.0)
        raw_bearish = float(signal.raw_bearish_score or 0.0)
        raw_edge = abs(raw_bullish - raw_bearish)
        raw_dominant = max(raw_bullish, raw_bearish)
        normalized_edge = abs(float(signal.bullish_score or 0.0) - float(signal.bearish_score or 0.0))
        reason_text = " | ".join(str(reason).lower() for reason in (signal.reasons or []))
        has_strong_opposite_trigger = (
            "macd histogram turned" in reason_text
            or "rsi over" in reason_text
            or "rsi under" in reason_text
            or abs(features.momentum) >= 0.08
        )
        weak_opposing_signal = (
            signal.strength <= max(settings.min_signal_strength * 1.8, 0.32)
            or raw_edge <= 0.22
            or normalized_edge <= 0.24
            or (raw_dominant <= 0.45 and not has_strong_opposite_trigger)
        )
        if not weak_opposing_signal:
            return None

        if confidence < 85 or setup_quality < 0.75:
            return None
        if features.volume_ratio < settings.min_volume_ratio:
            return None

        htf_bearish = (
            not features_5m.price_above_vwap
            and features_5m.macd_hist < 0
            and features_5m.momentum < 0
        )
        htf_bullish = (
            features_5m.price_above_vwap
            and features_5m.macd_hist > 0
            and features_5m.momentum > 0
        )
        if funding_side == "long" and htf_bearish:
            return None
        if funding_side == "short" and htf_bullish:
            return None

        reasons = list(signal.reasons or [])
        reasons.append(
            f"Funding override: {funding_side} replaced weak {signal.signal} signal "
            f"(selector confidence {confidence}%, setup quality {setup_quality:.0%}, "
            f"signal strength {signal.strength:.2f})"
        )

        bullish_score = max(signal.bullish_score, confidence / 100) if funding_side == "long" else min(signal.bullish_score, 0.42)
        bearish_score = max(signal.bearish_score, confidence / 100) if funding_side == "short" else min(signal.bearish_score, 0.42)
        strength = abs(bullish_score - bearish_score)

        return SignalOutput(
            features=features,
            bullish_score=bullish_score,
            bearish_score=bearish_score,
            signal=funding_side,
            strength=strength,
            reasons=reasons,
            expected_value=max(signal.expected_value, settings.ev_trade_threshold * 1.4),
            raw_bullish_score=bullish_score,
            raw_bearish_score=bearish_score,
            min_directional_score=settings.min_directional_score,
            min_signal_strength=settings.min_signal_strength,
            min_expected_value=settings.ev_trade_threshold,
            score_basis="funding regime overrode weak opposing signal; scores are selector-derived",
        )

    @staticmethod
    def _is_strategy_candidate_signal(signal: SignalOutput) -> bool:
        return any("strategy candidate" in str(reason).lower() for reason in (signal.reasons or []))

    async def _settle_closed_position(
        self,
        position: Position,
        trade: Dict[str, Any],
        close_response: Any,
        fallback_exit_price: float,
        paper_exit_price: Optional[float],
        entry_price: float,
        size: float,
        contract_size: float,
        side_mult: int,
    ) -> Dict[str, Any]:
        close_raw = close_response.raw if close_response else {}
        paper_exit_price = self._as_float(paper_exit_price)
        if settings.paper_trading and paper_exit_price > 0:
            exit_price = paper_exit_price
        else:
            exit_price = self._as_float(close_raw.get("dealAvgPrice") or close_raw.get("fillPrice"))
        fallback_exit_price = self._as_float(fallback_exit_price)
        if exit_price <= 0 and fallback_exit_price > 0:
            exit_price = fallback_exit_price
        if exit_price <= 0:
            logger.error(
                "%s: invalid close exit price %.8g; falling back to entry price %.8g to avoid corrupt PnL",
                position.symbol,
                exit_price,
                entry_price,
            )
            exit_price = entry_price
        gross_pnl = (exit_price - entry_price) * size * contract_size * side_mult
        entry_fee_rate = float(getattr(settings, "maker_fee", settings.maker_taker_fee))
        exit_fee_rate = float(getattr(settings, "taker_fee", settings.maker_taker_fee))
        estimated_entry_fee = entry_price * size * contract_size * entry_fee_rate
        estimated_exit_fee = exit_price * size * contract_size * exit_fee_rate
        estimated_fees = estimated_entry_fee + estimated_exit_fee

        accounting = {
            "exit_price": exit_price,
            "gross_pnl": gross_pnl,
            "entry_fee": estimated_entry_fee,
            "exit_fee": estimated_exit_fee,
            "fees": estimated_fees,
            "funding": 0.0,
            "exchange_realised_pnl": 0.0,
            "pnl": gross_pnl - estimated_fees,
            "fee_currency": None,
            "close_source": "estimated",
            "exchange_raw": {"close_response": close_raw},
        }

        if settings.paper_trading:
            return accounting

        entry_order_id = trade.get("entry_order_id")
        close_order_id = close_response.order_id if close_response else None
        try:
            entry_order = await self.client.get_order(str(entry_order_id)) if entry_order_id else {}
        except Exception as exc:
            entry_order = {"error": str(exc)}
        try:
            close_order = await self.client.get_order(str(close_order_id)) if close_order_id else {}
        except Exception as exc:
            close_order = {"error": str(exc)}
        try:
            funding_records = await self.client.get_funding_records(
                symbol=position.symbol,
                position_id=position.position_id,
            )
        except Exception as exc:
            funding_records = [{"error": str(exc)}]
        try:
            history_positions = await self.client.get_history_positions(
                symbol=position.symbol,
                position_id=position.position_id,
            )
        except Exception as exc:
            history_positions = [{"error": str(exc)}]

        real_entry = self._as_float(entry_order.get("dealAvgPrice") or entry_price)
        real_exit = self._as_float(close_order.get("dealAvgPrice") or close_raw.get("dealAvgPrice") or exit_price)
        real_size = self._as_float(close_order.get("dealVol") or close_raw.get("dealVol") or size)
        entry_fee = self._order_fee(entry_order)
        exit_fee = self._order_fee(close_order)
        fees = entry_fee + exit_fee
        funding = sum(self._as_float(record.get("funding")) for record in funding_records if isinstance(record, dict))
        close_profit = self._as_float(close_order.get("profit"))
        history_realised = self._first_number(history_positions, "realised")

        if close_profit != 0.0:
            exchange_realised = close_profit
            close_source = "exchange_order_profit"
        elif history_realised != 0.0:
            exchange_realised = history_realised
            close_source = "exchange_position_history"
        else:
            exchange_realised = (real_exit - real_entry) * real_size * contract_size * side_mult
            close_source = "exchange_fees_with_local_gross"

        pnl = exchange_realised + funding - fees
        fee_currency = close_order.get("feeCurrency") or entry_order.get("feeCurrency")

        return {
            "exit_price": real_exit,
            "gross_pnl": (real_exit - real_entry) * real_size * contract_size * side_mult,
            "entry_fee": entry_fee,
            "exit_fee": exit_fee,
            "fees": fees,
            "funding": funding,
            "exchange_realised_pnl": exchange_realised,
            "pnl": pnl,
            "fee_currency": fee_currency,
            "close_source": close_source,
            "exchange_raw": {
                "entry_order": entry_order,
                "close_order": close_order,
                "entry_deal_avg_price": real_entry,
                "exit_deal_avg_price": real_exit,
                "exit_deal_vol": real_size,
                "funding_records": funding_records,
                "history_positions": history_positions,
                "close_response": close_raw,
            },
        }

    def _order_fee(self, order: Dict[str, Any]) -> float:
        if not isinstance(order, dict):
            return 0.0
        return abs(self._as_float(order.get("takerFee"))) + abs(self._as_float(order.get("makerFee")))

    def _first_number(self, rows: List[Dict[str, Any]], key: str) -> float:
        for row in rows:
            if isinstance(row, dict) and key in row:
                return self._as_float(row.get(key))
        return 0.0

    def _as_float(self, value: Any) -> float:
        try:
            return float(value or 0)
        except Exception:
            return 0.0

    async def _find_opened_position(self, symbol: str, action: str) -> Optional[Position]:
        return await self._find_opened_position_for_order(symbol, action, None)

    async def _find_opened_position_for_order(
        self,
        symbol: str,
        action: str,
        expected_order_id: Optional[str],
    ) -> Optional[Position]:
        expected_side = 1 if action == "long" else 2 if action == "short" else None
        if expected_side is None:
            return None

        try:
            positions = await self.client.get_positions(symbol)
        except Exception as exc:
            logger.warning("%s: could not reconcile opened position id: %s", symbol, exc)
            return None

        candidates = [
            p for p in positions
            if p.symbol == symbol and p.side == expected_side and p.vol > 0
        ]
        if not candidates:
            logger.warning("%s: order succeeded but no matching open position was found", symbol)
            return None
        if expected_order_id:
            for candidate in candidates:
                if str(candidate.position_id or "") == str(expected_order_id):
                    return candidate
        return max(candidates, key=lambda p: p.vol)

    def _passes_higher_timeframe_filter(self, action: str, features: SignalFeatures) -> bool:
        mode = (settings.higher_timeframe_filter_mode or "strict").strip().lower()
        if mode == "off":
            return True

        if mode == "soft":
            if action == "long":
                return not (features.ema_fast < features.ema_slow and features.macd_hist < 0)
            if action == "short":
                return not (features.ema_fast > features.ema_slow and features.macd_hist > 0)
            return False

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
            "maintenance_margin": float((p.raw or {}).get("maintenance_margin", 0.0) or 0.0),
            "margin_ratio": float((p.raw or {}).get("margin_ratio", 0.0) or 0.0),
        }

    async def _position_to_dict_with_targets(self, p: Position) -> Dict[str, Any]:
        data = self._position_to_dict(p)
        trade = await get_open_trade_by_order_id(p.position_id)
        if not trade:
            return data

        tp_price = float(trade.get("tp_price") or 0)
        sl_price = float(trade.get("sl_price") or 0)
        entry_price = float(trade.get("entry_price") or p.avg_price)
        current_price = p.avg_price
        mark_price = p.avg_price
        try:
            ticker = await fetch_ticker(self.client, p.symbol)
            if ticker:
                if float(getattr(ticker, "last_price", 0.0) or 0.0) > 0:
                    # PAPER_REALISM: PATCH_9
                    # price_source: last_price (execution/current traded price display)
                    current_price = float(ticker.last_price)
                if float(getattr(ticker, "mark_price", 0.0) or 0.0) > 0:
                    # PAPER_REALISM: PATCH_9
                    # price_source: mark_price (margin/liquidation/unrealised_pnl)
                    mark_price = float(ticker.mark_price)
        except Exception:
            pass

        is_long = p.side == 1
        if is_long:
            # PAPER_REALISM: PATCH_9
            # price_source: mark_price (distance/PnL calculation)
            tp_distance_pct = ((tp_price - mark_price) / mark_price) if mark_price else 0
            sl_distance_pct = ((mark_price - sl_price) / mark_price) if mark_price else 0
            pnl_pct = ((mark_price - entry_price) / entry_price) if entry_price else 0
        else:
            # PAPER_REALISM: PATCH_9
            # price_source: mark_price (distance/PnL calculation)
            tp_distance_pct = ((mark_price - tp_price) / mark_price) if mark_price else 0
            sl_distance_pct = ((sl_price - mark_price) / mark_price) if mark_price else 0
            pnl_pct = ((entry_price - mark_price) / entry_price) if entry_price else 0

        tp_distance_pct = max(tp_distance_pct, 0.0)
        sl_distance_pct = max(sl_distance_pct, 0.0)
        initial_tp_distance = abs(tp_price - entry_price) / entry_price if entry_price and tp_price else 0
        initial_sl_distance = abs(entry_price - sl_price) / entry_price if entry_price and sl_price else 0
        target_progress = 0.0
        if initial_tp_distance > 0:
            target_progress = max(0.0, min(1.0, pnl_pct / initial_tp_distance))

        data.update({
            "mark_price": mark_price,
            "current_price": current_price,
            "margin_price": mark_price,
            "entry_price": entry_price,
            "tp_price": tp_price,
            "sl_price": sl_price,
            "pnl_pct": pnl_pct,
            "tp_distance_pct": tp_distance_pct,
            "sl_distance_pct": sl_distance_pct,
            "target_progress": target_progress,
            "risk_reward": (initial_tp_distance / initial_sl_distance) if initial_sl_distance > 0 else 0,
            "opened_at": trade.get("timestamp"),
            "confidence": trade.get("confidence"),
            "reason": trade.get("reason"),
        })
        return data

    async def _positions_to_dict(self, positions: List[Position]) -> List[Dict[str, Any]]:
        return [await self._position_to_dict_with_targets(p) for p in positions]

    async def _get_account_balance(self) -> Balance:
        balance = await self.client.get_balance()
        if not settings.paper_trading:
            return balance

        metrics = await get_metrics()
        positions = await self.client.get_positions()
        total_margin = sum(float(position.margin or 0.0) for position in positions)
        unrealised_pnl = float(balance.unrealised_pnl or 0.0)
        realised_pnl = float(metrics.get("total_pnl", 0.0) or 0.0)
        equity = settings.paper_initial_equity + realised_pnl + unrealised_pnl
        available = max(0.0, equity - total_margin)
        return Balance(
            currency=balance.currency,
            equity=round(equity, 4),
            available=round(available, 4),
            unrealised_pnl=round(unrealised_pnl, 4),
        )

    def _balance_to_dict(self, b: Balance) -> Dict[str, Any]:
        if b is None:
            return {}
        return {
            "currency": b.currency,
            "equity": b.equity,
            "available": b.available,
            "unrealised_pnl": b.unrealised_pnl,
        }

    async def get_metrics_with_live_context(self, symbol: Optional[str] = None) -> Dict[str, Any]:
        metrics = await get_metrics(symbol)
        if symbol is not None:
            return metrics

        balance = await self._get_account_balance()
        positions = await self.client.get_positions()
        metrics["unrealised_pnl"] = round(balance.unrealised_pnl, 4)
        metrics["live_total_pnl"] = round(metrics.get("total_pnl", 0.0) + balance.unrealised_pnl, 4)
        metrics["equity"] = round(balance.equity, 4)
        metrics["available"] = round(balance.available, 4)
        metrics["open_positions_count"] = len(positions)
        return metrics

    async def get_full_state(self) -> Dict[str, Any]:
        metrics = await self.get_metrics_with_live_context()
        recent_trades = await get_trades(limit=200)
        equity_curve = await get_equity_curve(limit=0)
        active_positions = await self.client.get_positions()
        active_balance = await self._get_account_balance()
        symbols_state = {
            symbol: {
                "status": state.get("status"),
                "last_error": state.get("last_error"),
                "last_cycle_time": state.get("last_cycle_time"),
                "market": state.get("market"),
                "positions": await self._positions_to_dict(state.get("positions", [])),
                "balance": self._balance_to_dict(state.get("balance")),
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
            for symbol, state in self.symbol_states.items()
        }

        return {
            "cycle_count": self.cycle_count,
            "last_cycle_time": self.last_cycle_time,
            "last_error": self.last_error,
            "last_cycle_diagnostics": self.last_cycle_diagnostics,
            "symbols_510_quarantine": {
                symbol: until
                for symbol, until in self._symbol_510_quarantine_until.items()
                if float(until or 0.0) > time.time()
            },
            "running": self.running,
            "halt_trading": self.halt_trading,
            "risk_flags": self.risk_flags,
            "last_risk_check_time": self.last_risk_check_time,
            "last_reconciliation": self.last_reconciliation,
            "symbol": self.symbol,
            "symbols": self.symbols,
            "symbol_states": symbols_state,
            "paper_trading": settings.paper_trading,
            "metrics": metrics,
            "recent_trades": recent_trades,
            "equity_curve": equity_curve,
            "positions": [
                await self._position_to_dict_with_targets(p)
                for p in active_positions
            ],
            "balance": self._balance_to_dict(active_balance),
            "agents": {
                "signal": self.signal_agent.get_status(),
                "decision": self.decision_agent.get_status(),
                "trade_manager": self.trade_manager_agent.get_status(),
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
                "kronos": self.kronos_forecast_agent.get_status(),
            },
        }

    async def _forecast_with_kronos(self, symbol: str, candles: Dict[str, Any]):
        cached = self._cycle_kronos_forecasts.get(symbol)
        if cached is not None:
            return cached
        timeframe = (settings.kronos_timeframe or "5m").strip().lower()
        selected = candles.get(timeframe)
        if selected is None:
            selected = candles.get("5m")
        if selected is None:
            selected = candles.get("1m")
        forecast = await self.kronos_forecast_agent.forecast(symbol, selected)
        self._cycle_kronos_forecasts[symbol] = forecast
        return forecast

    async def _prefetch_kronos_forecasts(self, symbols: List[str]) -> None:
        if not symbols:
            return
        timeframe = (settings.kronos_timeframe or "5m").strip().lower()
        semaphore = asyncio.Semaphore(2)

        async def fetch_symbol(symbol: str) -> None:
            async with semaphore:
                try:
                    candles = await asyncio.wait_for(
                        fetch_multi_timeframe(self.client, symbol),
                        timeout=8.0,
                    )
                    self._cycle_candle_cache[symbol] = candles
                    if candles:
                        self._last_good_candle_cache[symbol] = candles
                except asyncio.TimeoutError:
                    cached = self._last_good_candle_cache.get(symbol)
                    if cached is not None:
                        logger.warning("%s: Kronos prefetch candle fetch timed out; using last good cache", symbol)
                        self._cycle_candle_cache[symbol] = cached
                    else:
                        logger.warning("%s: Kronos prefetch candle fetch timed out", symbol)
                except Exception as exc:
                    logger.warning("%s: Kronos prefetch candle fetch failed: %s", symbol, exc)

        await asyncio.gather(*(fetch_symbol(symbol) for symbol in symbols))

        candle_map: Dict[str, Any] = {}
        for symbol in symbols:
            candles = self._cycle_candle_cache.get(symbol) or {}
            selected = candles.get(timeframe)
            if selected is None:
                selected = candles.get("5m")
            if selected is None:
                selected = candles.get("1m")
            candle_map[symbol] = selected

        self._cycle_kronos_forecasts = await self.kronos_forecast_agent.forecast_many(candle_map)

    async def _select_strategy(
        self,
        symbol: str,
        candles_1h: Any,
        ticker: Any,
        balance: Optional[Balance],
    ):
        current_price = float(ticker.last_price if ticker else 0.0)
        funding_rate = 0.0
        try:
            funding_rate = await self.client.get_funding_rate(symbol)
        except Exception as exc:
            logger.debug("%s: funding rate unavailable for strategy selector: %s", symbol, exc)

        daily_pnl_pct = 0.0
        try:
            equity = max(float(balance.equity if balance else 0.0), 0.00000001)
            cutoff = time.time() - 86400
            closed_trades = await get_closed_trades(symbol=symbol)
            daily_pnl = sum(
                float(t.get("pnl") or 0)
                for t in closed_trades
                if float(t.get("timestamp") or 0) >= cutoff
            )
            daily_pnl_pct = daily_pnl / equity
        except Exception:
            daily_pnl_pct = 0.0

        market_data = MarketData(
            symbol=symbol,
            candles_1h=candles_1h,
            current_price=current_price,
            funding_rate=funding_rate,
            open_interest=float(getattr(ticker, "hold_vol", 0.0) or 0.0),
            volume_24h=float(ticker.volume_24h if ticker else 0.0),
            orderbook_bids=[],
            orderbook_asks=[],
            daily_pnl_pct=daily_pnl_pct,
        )
        return self.strategy_selector.select(market_data)
