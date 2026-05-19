"""
Learning Agent — Persists trade data, computes performance, retrains sklearn model.
"""

import json
import logging
import os
import pickle
import time
from typing import Optional, Dict, Any, List

import numpy as np

from db.database import (
    insert_trade,
    get_metrics,
    get_training_data,
    get_closed_trades,
    save_agent_param,
    load_agent_param,
)
from data.feature_engineering import SignalFeatures
from agents.execution_agent import ExecutionResult
from config import settings

logger = logging.getLogger(__name__)

MODEL_PATH = os.path.join(os.path.dirname(__file__), "..", "models", "model.pkl")


class LearningAgent:
    """
    Stores trades to SQLite, adapts thresholds, and retrains an ML classifier.
    """

    def __init__(self):
        self.status = "idle"
        self.model = None
        self.closed_trade_count_since_retrain = 0
        self.performance_cache: Dict[str, Any] = {}
        self.adaptive_params: Dict[str, Any] = {}
        self._load_model()

    def _load_model(self):
        if os.path.exists(MODEL_PATH):
            try:
                with open(MODEL_PATH, "rb") as f:
                    self.model = pickle.load(f)
                logger.info("Loaded existing ML model")
            except Exception as exc:
                logger.warning(f"Could not load model: {exc}")
                self.model = None

    def _save_model(self):
        os.makedirs(os.path.dirname(MODEL_PATH), exist_ok=True)
        with open(MODEL_PATH, "wb") as f:
            pickle.dump(self.model, f)
        logger.info(f"Model saved to {MODEL_PATH}")

    async def record_trade(
        self,
        result: ExecutionResult,
        features: SignalFeatures,
        confidence: float,
        reason: str,
        pnl: float = 0.0,
        exit_price: float = 0.0,
        duration: float = 0.0,
        extra_indicators: Optional[Dict[str, Any]] = None,
        extra_trade_fields: Optional[Dict[str, Any]] = None,
    ) -> int:
        self.status = "recording"
        outcome = "win" if pnl > 0 else "loss" if pnl < 0 else "unknown"
        indicators = features.to_dict()
        if extra_indicators:
            indicators.update(extra_indicators)

        trade = {
            "timestamp": result.timestamp,
            "symbol": result.symbol,
            "action": result.action,
            "side": result.side,
            "entry_price": result.price,
            "exit_price": exit_price,
            "size": result.size,
            "leverage": result.leverage,
            "pnl": pnl,
            "pnl_pct": (pnl / (result.price * result.size)) if result.price * result.size > 0 else 0,
            "tp_price": result.tp_price,
            "sl_price": result.sl_price,
            "confidence": confidence,
            "reason": reason,
            "indicators": indicators,
            "outcome": outcome,
            "duration_seconds": duration,
            "order_id": result.order_id,
            "entry_order_id": result.exchange_order_id,
            "depth_source": getattr(result, "depth_source", None),
            "fill_quality": getattr(result, "fill_quality", None),
            "expected_entry_price": getattr(result, "expected_entry_price", None),
            "slippage_bps": getattr(result, "slippage_bps", None),
        }
        if extra_trade_fields:
            trade.update(extra_trade_fields)

        trade_id = await insert_trade(trade)
        self.status = "ok"

        return trade_id

    async def on_trade_closed(self) -> None:
        """Trigger retraining based on closed trades, not newly opened entries."""
        self.closed_trade_count_since_retrain += 1
        if self.closed_trade_count_since_retrain >= settings.retrain_every_n_trades:
            if await self.retrain():
                self.closed_trade_count_since_retrain = 0

    async def get_performance(self, symbol: Optional[str] = None) -> Dict[str, Any]:
        metrics = await get_metrics(symbol)
        self.performance_cache = metrics
        return metrics

    async def load_adaptive_params(self) -> Dict[str, Any]:
        saved = await load_agent_param("adaptive_strategy", None)
        if isinstance(saved, dict):
            self.adaptive_params = saved
        return self.adaptive_params

    async def update_adaptive_strategy(self) -> Dict[str, Any]:
        trades = await get_closed_trades()
        params = self._derive_adaptive_params(trades)
        self.adaptive_params = params
        await save_agent_param("adaptive_strategy", params)
        return params

    def _derive_adaptive_params(self, trades: List[Dict[str, Any]]) -> Dict[str, Any]:
        sample_count = len(trades)
        base = {
            "sample_count": sample_count,
            "win_rate": 0.0,
            "expectancy": 0.0,
            "profit_factor": 0.0,
            "risk_multiplier": 1.0,
            "min_confidence_delta": 0.0,
            "signal_threshold_delta": 0.0,
            "volume_threshold_factor": 1.0,
            "quality_volume_floor": settings.min_quality_volume_ratio,
            "tp_multiplier_factor": 1.0,
            "sl_multiplier_factor": 1.0,
            "avoid_actions": [],
            "improve_actions": [],
            "avoid_symbols": [],
            "improve_symbols": [],
            "preferred_actions": [],
            "preferred_symbols": [],
            "action_quality": {},
            "symbol_quality": {},
            "confidence_quality": {},
            "entry_timing": {},
            "adaptive_mode": "normal",
            "updated_at": time.time(),
        }
        if sample_count < settings.min_training_samples:
            return base

        wins = [t for t in trades if t.get("outcome") == "win"]
        losses = [t for t in trades if t.get("outcome") == "loss"]
        win_rate = len(wins) / sample_count
        pnl_values = [float(t.get("pnl") or 0.0) for t in trades]
        expectancy = sum(pnl_values) / sample_count
        gross_profit = sum(float(t.get("pnl") or 0.0) for t in wins)
        gross_loss = abs(sum(float(t.get("pnl") or 0.0) for t in losses))
        profit_factor = gross_profit / gross_loss if gross_loss > 0 else (gross_profit if gross_profit > 0 else 0.0)
        avg_win_pct = self._avg([float(t.get("pnl_pct") or 0.0) for t in wins])
        avg_loss_pct = abs(self._avg([float(t.get("pnl_pct") or 0.0) for t in losses]))
        recent = sorted(trades, key=lambda t: float(t.get("timestamp") or 0.0))[-30:]
        recent_wins = [t for t in recent if t.get("outcome") == "win"]
        recent_pnl = sum(float(t.get("pnl") or 0.0) for t in recent)
        recent_win_rate = len(recent_wins) / len(recent) if recent else win_rate
        analyzed_losses = [
            t for t in losses
            if float(t.get("post_close_analyzed_at") or 0.0) > 0
            and float(t.get("post_close_window_seconds") or 0.0) > 0
        ]
        early_entry_losses = [
            t for t in analyzed_losses
            if int(t.get("post_close_entry_timing_issue") or 0) == 1
        ]
        early_entry_loss_rate = (
            len(early_entry_losses) / len(analyzed_losses)
            if analyzed_losses else 0.0
        )
        openai_raw_analyses = [
            t.get("post_close_ai_analysis") or {}
            for t in trades
            if isinstance(t.get("post_close_ai_analysis"), dict)
            and (t.get("post_close_ai_analysis") or {}).get("primary_issue")
        ]
        openai_analyses = [
            analysis for analysis in openai_raw_analyses
            if str(analysis.get("primary_issue") or "").strip() != "data_insufficient"
        ]
        openai_issue_counts: Dict[str, int] = {}
        openai_confidence_adjustments = []
        for analysis in openai_analyses:
            issue = str(analysis.get("primary_issue") or "")
            openai_issue_counts[issue] = openai_issue_counts.get(issue, 0) + 1
            openai_confidence_adjustments.append(float(analysis.get("confidence_adjustment") or 0.0))
        openai_avg_confidence_adjustment = self._avg(openai_confidence_adjustments)

        # Adaptive profile from complete closed-trade history plus recent drift.
        risk_multiplier = 1.0
        min_conf_delta = 0.0
        threshold_delta = 0.0
        if expectancy < 0 or profit_factor < 0.85 or win_rate < 0.45:
            risk_multiplier = 0.45
            min_conf_delta = 0.10
            threshold_delta = 0.08
        elif win_rate < 0.50:
            risk_multiplier = 0.75
            min_conf_delta = 0.04
            threshold_delta = 0.03
        elif win_rate >= 0.60 and expectancy > 0:
            risk_multiplier = 1.10
            min_conf_delta = -0.02
            threshold_delta = -0.015
        if recent and (recent_pnl < 0 or recent_win_rate < win_rate * 0.85):
            risk_multiplier = min(risk_multiplier, 0.60)
            min_conf_delta = max(min_conf_delta, 0.08)
            threshold_delta = max(threshold_delta, 0.06)

        win_confidence = self._avg([float(t.get("confidence") or 0.0) for t in wins])
        loss_confidence = self._avg([float(t.get("confidence") or 0.0) for t in losses])
        if wins and losses and loss_confidence >= win_confidence:
            min_conf_delta = max(min_conf_delta, 0.04)

        win_volume = self._avg([
            float((t.get("indicators") or {}).get("volume_ratio", 1.0) or 1.0)
            for t in wins
        ])
        loss_volume = self._avg([
            float((t.get("indicators") or {}).get("volume_ratio", 1.0) or 1.0)
            for t in losses
        ])
        volume_factor = 1.0
        quality_volume_floor = settings.min_quality_volume_ratio
        if wins and losses:
            if win_volume > loss_volume * 1.15:
                volume_factor = 1.25
                quality_volume_floor = max(quality_volume_floor, min(1.50, win_volume * 0.70))
            elif loss_volume > win_volume * 1.15:
                volume_factor = 0.90
        if expectancy < 0 or profit_factor < 1.0:
            quality_volume_floor = max(quality_volume_floor, min(1.20, win_volume * 0.75 if win_volume > 0 else 1.0))

        tp_factor = 1.0
        sl_factor = 1.0
        if avg_loss_pct > 0 and avg_win_pct > 0:
            realized_rr = avg_win_pct / avg_loss_pct
            if realized_rr < settings.min_reward_risk:
                tp_factor = 1.10
                sl_factor = 0.95
            elif realized_rr > settings.min_reward_risk * 1.4 and win_rate >= 0.55:
                tp_factor = 0.95
                sl_factor = 1.05
        if len(analyzed_losses) >= 5 and early_entry_loss_rate >= 0.35:
            # Losses that move favorably soon after stop/liq suggest the thesis may
            # be directionally reasonable but the entry/stop is too early/tight.
            sl_factor = max(sl_factor, 1.08)
            min_conf_delta = max(min_conf_delta, 0.06)
            threshold_delta = max(threshold_delta, 0.05)
        if len(openai_analyses) >= 3:
            low_volume_count = openai_issue_counts.get("low_volume", 0)
            entry_timing_count = openai_issue_counts.get("entry_timing", 0)
            trend_mismatch_count = openai_issue_counts.get("trend_mismatch", 0)
            overextended_count = openai_issue_counts.get("overextended", 0)
            risk_size_count = openai_issue_counts.get("risk_size", 0)

            if low_volume_count / len(openai_analyses) >= 0.25:
                volume_factor = max(volume_factor, 1.10)
                quality_volume_floor = max(quality_volume_floor, settings.min_quality_volume_ratio * 1.05)
            if entry_timing_count / len(openai_analyses) >= 0.25:
                sl_factor = max(sl_factor, 1.06)
                threshold_delta = max(threshold_delta, 0.04)
            if (trend_mismatch_count + overextended_count) / len(openai_analyses) >= 0.25:
                min_conf_delta = max(min_conf_delta, 0.05)
                threshold_delta = max(threshold_delta, 0.05)
            if risk_size_count / len(openai_analyses) >= 0.20:
                risk_multiplier = min(risk_multiplier, 0.70)
            if openai_avg_confidence_adjustment < -0.03:
                min_conf_delta = max(min_conf_delta, abs(openai_avg_confidence_adjustment))

        action_stats: Dict[str, Dict[str, float]] = {}
        symbol_stats: Dict[str, Dict[str, float]] = {}
        confidence_stats: Dict[str, Dict[str, float]] = {}
        for trade in trades:
            action = str(trade.get("action") or trade.get("side") or "").lower()
            symbol = str(trade.get("symbol") or "").upper()
            confidence = float(trade.get("confidence") or 0.0)
            confidence_bucket = self._confidence_bucket(confidence)
            won = 1.0 if trade.get("outcome") == "win" else 0.0
            pnl = float(trade.get("pnl") or 0.0)
            if action:
                bucket = action_stats.setdefault(action, {"count": 0.0, "wins": 0.0, "pnl": 0.0})
                bucket["count"] += 1
                bucket["wins"] += won
                bucket["pnl"] += pnl
            if symbol:
                bucket = symbol_stats.setdefault(symbol, {"count": 0.0, "wins": 0.0, "pnl": 0.0})
                bucket["count"] += 1
                bucket["wins"] += won
                bucket["pnl"] += pnl
            bucket = confidence_stats.setdefault(confidence_bucket, {"count": 0.0, "wins": 0.0, "pnl": 0.0})
            bucket["count"] += 1
            bucket["wins"] += won
            bucket["pnl"] += pnl

        min_bucket_samples = min(settings.min_training_samples, 3)
        action_quality = self._quality_map(action_stats)
        symbol_quality = self._quality_map(symbol_stats)
        confidence_quality = self._confidence_quality_map(confidence_stats, global_win_rate=win_rate)
        poor_actions = [
            action
            for action, stat in action_stats.items()
            if stat["count"] >= min_bucket_samples
            and stat["wins"] / stat["count"] < 0.32
            and stat["pnl"] < 0
        ]
        avoid_actions: List[str] = []
        improve_actions = list(poor_actions)
        preferred_actions = [
            action
            for action, stat in action_stats.items()
            if stat["count"] >= min_bucket_samples
            and stat["wins"] / stat["count"] >= 0.55
            and stat["pnl"] > 0
        ]
        adaptive_mode = "normal"
        if {"long", "short"}.issubset(set(poor_actions)):
            long_stat = action_stats.get("long") or {}
            short_stat = action_stats.get("short") or {}
            long_count = max(float(long_stat.get("count", 0.0) or 0.0), 1.0)
            short_count = max(float(short_stat.get("count", 0.0) or 0.0), 1.0)
            long_wr = float(long_stat.get("wins", 0.0) or 0.0) / long_count
            short_wr = float(short_stat.get("wins", 0.0) or 0.0) / short_count
            long_pnl = float(long_stat.get("pnl", 0.0) or 0.0)
            short_pnl = float(short_stat.get("pnl", 0.0) or 0.0)

            # If both sides are weak, improve the materially worse side with
            # stricter sizing/quality instead of hard-blocking a direction.
            if long_wr >= short_wr + 0.08 and long_pnl > short_pnl:
                improve_actions = ["short"]
                adaptive_mode = "short_improvement_recovery"
            elif short_wr >= long_wr + 0.08 and short_pnl > long_pnl:
                improve_actions = ["long"]
                adaptive_mode = "long_improvement_recovery"
            else:
                improve_actions = list(poor_actions)
                adaptive_mode = "selective_capital_protection"
            risk_multiplier = min(risk_multiplier, 0.50)
            min_conf_delta = max(min_conf_delta, 0.10)
            threshold_delta = max(threshold_delta, 0.08)
            volume_factor = max(volume_factor, 1.05)
            if win_volume > 0:
                quality_volume_floor = max(
                    quality_volume_floor,
                    min(0.85, win_volume * 0.85),
                )
        poor_symbols = [
            symbol
            for symbol, stat in symbol_stats.items()
            if stat["count"] >= min_bucket_samples
            and stat["wins"] / stat["count"] < 0.34
            and stat["pnl"] < 0
        ]
        avoid_symbols: List[str] = []
        improve_symbols = list(poor_symbols)
        preferred_symbols = [
            symbol
            for symbol, stat in symbol_stats.items()
            if stat["count"] >= min_bucket_samples
            and stat["wins"] / stat["count"] >= 0.55
            and stat["pnl"] > 0
        ]

        base.update({
            "win_rate": round(win_rate, 4),
            "expectancy": round(expectancy, 8),
            "profit_factor": round(profit_factor, 4),
            "recent_win_rate": round(recent_win_rate, 4),
            "recent_expectancy": round(recent_pnl / len(recent), 8) if recent else 0.0,
            "risk_multiplier": round(max(0.35, min(1.15, risk_multiplier)), 4),
            "min_confidence_delta": round(max(-0.03, min(0.14, min_conf_delta)), 4),
            "signal_threshold_delta": round(max(-0.02, min(0.12, threshold_delta)), 4),
            "volume_threshold_factor": round(max(0.85, min(1.50, volume_factor)), 4),
            "quality_volume_floor": round(max(settings.min_quality_volume_ratio, min(0.95, quality_volume_floor)), 4),
            "tp_multiplier_factor": round(max(0.9, min(1.15, tp_factor)), 4),
            "sl_multiplier_factor": round(max(0.85, min(1.10, sl_factor)), 4),
            "avoid_actions": avoid_actions,
            "improve_actions": improve_actions,
            "avoid_symbols": avoid_symbols,
            "improve_symbols": improve_symbols,
            "preferred_actions": preferred_actions,
            "preferred_symbols": preferred_symbols,
            "action_quality": action_quality,
            "symbol_quality": symbol_quality,
            "confidence_quality": confidence_quality,
            "entry_timing": {
                "analyzed_losses": len(analyzed_losses),
                "early_entry_losses": len(early_entry_losses),
                "early_entry_loss_rate": round(early_entry_loss_rate, 4),
                "mode": (
                    "delay_or_wider_stop"
                    if len(analyzed_losses) >= 5 and early_entry_loss_rate >= 0.35
                    else "normal"
                ),
            },
            "openai_learning": {
                "analyzed_trades": len(openai_analyses),
                "ignored_data_insufficient": len(openai_raw_analyses) - len(openai_analyses),
                "issue_counts": openai_issue_counts,
                "avg_confidence_adjustment": round(openai_avg_confidence_adjustment, 4),
            },
            "adaptive_mode": adaptive_mode,
            "updated_at": time.time(),
        })
        return base

    def _confidence_bucket(self, confidence: float) -> str:
        if confidence < 0.65:
            return "<65"
        if confidence < 0.75:
            return "65-75"
        if confidence < 0.85:
            return "75-85"
        return "85+"

    def _confidence_quality_map(
        self,
        stats: Dict[str, Dict[str, float]],
        global_win_rate: float,
    ) -> Dict[str, Dict[str, float]]:
        quality: Dict[str, Dict[str, float]] = {}
        for key, stat in stats.items():
            count = float(stat.get("count", 0.0) or 0.0)
            if count <= 0:
                continue
            win_rate = float(stat.get("wins", 0.0) or 0.0) / count
            pnl = float(stat.get("pnl", 0.0) or 0.0)
            expectancy = pnl / count

            if key in ("75-85", "85+") and count >= 10 and win_rate < 0.25 and pnl < 0:
                multiplier = 0.65
            elif win_rate >= global_win_rate + 0.08 and pnl >= 0:
                multiplier = 1.05
            elif win_rate >= global_win_rate + 0.05:
                multiplier = 0.95
            elif pnl < 0 and win_rate < global_win_rate:
                multiplier = 0.80
            else:
                multiplier = 1.0

            quality[key] = {
                "count": int(count),
                "win_rate": round(win_rate, 4),
                "expectancy": round(expectancy, 8),
                "pnl": round(pnl, 8),
                "multiplier": round(multiplier, 4),
            }
        return quality

    def _quality_map(self, stats: Dict[str, Dict[str, float]]) -> Dict[str, Dict[str, float]]:
        quality: Dict[str, Dict[str, float]] = {}
        for key, stat in stats.items():
            count = float(stat.get("count", 0.0) or 0.0)
            if count <= 0:
                continue
            win_rate = float(stat.get("wins", 0.0) or 0.0) / count
            pnl = float(stat.get("pnl", 0.0) or 0.0)
            expectancy = pnl / count
            if pnl > 0 and win_rate >= 0.50:
                multiplier = 1.08
            elif pnl < 0 and win_rate < 0.35:
                multiplier = 0.72
            elif pnl < 0:
                multiplier = 0.88
            else:
                multiplier = 1.0
            quality[key] = {
                "count": int(count),
                "win_rate": round(win_rate, 4),
                "expectancy": round(expectancy, 8),
                "pnl": round(pnl, 8),
                "multiplier": round(multiplier, 4),
            }
        return quality

    def _avg(self, values: List[float]) -> float:
        clean = [v for v in values if v is not None]
        return sum(clean) / len(clean) if clean else 0.0

    async def retrain(self) -> bool:
        self.status = "training"
        logger.info("Starting ML model retraining...")
        try:
            from sklearn.ensemble import GradientBoostingClassifier
            from sklearn.preprocessing import StandardScaler
            from sklearn.pipeline import Pipeline
            from sklearn.model_selection import cross_val_score

            training_data = await get_training_data(min_samples=settings.min_training_samples)
            if not training_data:
                logger.warning("Not enough training data for retraining")
                self.status = "ok"
                return False
            if len({item["outcome"] for item in training_data}) < 2:
                logger.warning("Retraining needs at least one win and one loss")
                self.status = "ok"
                return False

            X, y = [], []
            for item in training_data:
                X.append(self._feature_vector_from_indicators(item["indicators"]))
                y.append(1 if item["outcome"] == "win" else 0)

            X_arr = np.array(X)
            y_arr = np.array(y)
            class_counts = np.bincount(y_arr.astype(int), minlength=2)

            pipeline = Pipeline([
                ("scaler", StandardScaler()),
                ("clf", GradientBoostingClassifier(
                    n_estimators=100,
                    learning_rate=0.1,
                    max_depth=4,
                    random_state=42,
                )),
            ])

            n_splits = min(5, int(class_counts.min()), len(X_arr) // 4 + 1)
            if n_splits >= 2:
                scores = cross_val_score(pipeline, X_arr, y_arr, cv=n_splits)
                logger.info(f"CV accuracy: {scores.mean():.3f} ± {scores.std():.3f}")

            pipeline.fit(X_arr, y_arr)
            self.model = pipeline
            self._save_model()

            await save_agent_param("last_retrain", time.time())
            await save_agent_param("model_samples", len(X_arr))

            self.closed_trade_count_since_retrain = 0
            self.status = "ok"
            logger.info(f"Retraining complete on {len(X_arr)} samples")
            return True

        except Exception as exc:
            self.status = "error"
            logger.error(f"Retraining failed: {exc}", exc_info=True)
            return False

    def predict_win_probability(self, features: SignalFeatures) -> float:
        """Use ML model to predict win probability for a trade."""
        if self.model is None:
            return 0.5  # Prior when no model

        try:
            vec = np.array([features.to_ml_vector()])
            proba = self.model.predict_proba(vec)[0]
            return float(proba[1]) if len(proba) > 1 else 0.5
        except Exception as exc:
            logger.warning(f"Model prediction failed: {exc}")
            return 0.5

    @staticmethod
    def _feature_vector_from_indicators(indicators: Dict[str, Any]) -> List[float]:
        """Same feature order as SignalFeatures.to_ml_vector()."""
        return [
            float(indicators.get("rsi", 50)),
            float(indicators.get("rsi_oversold", False)),
            float(indicators.get("rsi_overbought", False)),
            float(indicators.get("ema_fast", 0)) - float(indicators.get("ema_slow", 0)),
            float(indicators.get("ema_cross_bull", False)),
            float(indicators.get("ema_cross_bear", False)),
            float(indicators.get("macd", 0)),
            float(indicators.get("macd_hist", 0)),
            float(indicators.get("macd_bull", False)),
            float(indicators.get("macd_bear", False)),
            float(indicators.get("price_above_vwap", False)),
            float(indicators.get("volume_ratio", 1)),
            float(indicators.get("volume_spike", False)),
            float(indicators.get("atr_pct", 0)),
            float(indicators.get("bb_width", 0)),
            float(indicators.get("price_change_pct", 0)),
            float(indicators.get("momentum", 0)),
        ]

    def get_status(self) -> Dict[str, Any]:
        return {
            "name": "LearningAgent",
            "status": self.status,
            "model_loaded": self.model is not None,
            "trades_since_retrain": self.closed_trade_count_since_retrain,
            "retrain_counter_basis": "closed win/loss trades",
            "retrain_threshold": settings.retrain_every_n_trades,
            "last_symbol_win_rate": self.performance_cache.get("win_rate"),
            "adaptive_win_rate": self.adaptive_params.get("win_rate"),
            "adaptive_strategy": self.adaptive_params,
        }
