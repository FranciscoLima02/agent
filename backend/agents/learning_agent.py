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
        self.trade_count_since_retrain = 0
        self.performance_cache: Dict[str, Any] = {}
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
    ) -> int:
        self.status = "recording"
        outcome = "win" if pnl > 0 else "loss" if pnl < 0 else "unknown"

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
            "indicators": features.to_dict(),
            "outcome": outcome,
            "duration_seconds": duration,
            "order_id": result.order_id,
        }

        trade_id = await insert_trade(trade)
        self.trade_count_since_retrain += 1
        self.status = "ok"

        # Auto-retrain
        if self.trade_count_since_retrain >= settings.retrain_every_n_trades:
            await self.retrain()
            self.trade_count_since_retrain = 0

        return trade_id

    async def get_performance(self, symbol: Optional[str] = None) -> Dict[str, Any]:
        metrics = await get_metrics(symbol)
        self.performance_cache = metrics
        return metrics

    async def retrain(self) -> bool:
        self.status = "training"
        logger.info("Starting ML model retraining...")
        try:
            from sklearn.ensemble import GradientBoostingClassifier
            from sklearn.preprocessing import StandardScaler
            from sklearn.pipeline import Pipeline
            from sklearn.model_selection import cross_val_score

            training_data = await get_training_data(min_samples=20)
            if not training_data:
                logger.warning("Not enough training data for retraining")
                self.status = "ok"
                return False

            X, y = [], []
            for item in training_data:
                indicators = item["indicators"]
                # Build feature vector from stored indicators
                vec = [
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
                X.append(vec)
                y.append(1 if item["outcome"] == "win" else 0)

            X_arr = np.array(X)
            y_arr = np.array(y)

            pipeline = Pipeline([
                ("scaler", StandardScaler()),
                ("clf", GradientBoostingClassifier(
                    n_estimators=100,
                    learning_rate=0.1,
                    max_depth=4,
                    random_state=42,
                )),
            ])

            if len(X_arr) >= 10:
                scores = cross_val_score(pipeline, X_arr, y_arr, cv=min(5, len(X_arr) // 4 + 1))
                logger.info(f"CV accuracy: {scores.mean():.3f} ± {scores.std():.3f}")

            pipeline.fit(X_arr, y_arr)
            self.model = pipeline
            self._save_model()

            await save_agent_param("last_retrain", time.time())
            await save_agent_param("model_samples", len(X_arr))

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

    def get_status(self) -> Dict[str, Any]:
        return {
            "name": "LearningAgent",
            "status": self.status,
            "model_loaded": self.model is not None,
            "trades_since_retrain": self.trade_count_since_retrain,
            "retrain_threshold": settings.retrain_every_n_trades,
            "cached_win_rate": self.performance_cache.get("win_rate"),
        }
