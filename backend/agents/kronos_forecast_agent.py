"""
KronosForecastAgent — K-line foundation-model forecast layer.

Kronos forecasts future OHLCV candles. The orchestrator can use those forecasted
paths as the primary trade brain while keeping risk and execution safeguards.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import asdict, dataclass
from typing import Any, Dict, Literal, Optional

import pandas as pd

from config import settings

logger = logging.getLogger(__name__)


Direction = Literal["long", "short", "neutral"]


@dataclass
class KronosForecast:
    symbol: str
    enabled: bool
    available: bool
    direction: Direction
    confidence: float
    predicted_return_pct: float
    last_close: float
    predicted_close: float
    predicted_high: float
    predicted_low: float
    max_upside_pct: float
    max_downside_pct: float
    risk_reward_long: float
    risk_reward_short: float
    predicted_volume_ratio: float
    horizon_minutes: int
    model_id: str
    reason: str
    generated_at: float

    def to_dict(self) -> Dict[str, Any]:
        payload = asdict(self)
        payload["confidence"] = round(float(self.confidence), 4)
        payload["predicted_return_pct"] = round(float(self.predicted_return_pct), 6)
        payload["last_close"] = round(float(self.last_close), 8)
        payload["predicted_close"] = round(float(self.predicted_close), 8)
        payload["predicted_high"] = round(float(self.predicted_high), 8)
        payload["predicted_low"] = round(float(self.predicted_low), 8)
        payload["max_upside_pct"] = round(float(self.max_upside_pct), 6)
        payload["max_downside_pct"] = round(float(self.max_downside_pct), 6)
        payload["risk_reward_long"] = round(float(self.risk_reward_long), 4)
        payload["risk_reward_short"] = round(float(self.risk_reward_short), 4)
        payload["predicted_volume_ratio"] = round(float(self.predicted_volume_ratio), 4)
        return payload


class KronosForecastAgent:
    def __init__(self) -> None:
        self.enabled = bool(settings.kronos_enabled)
        self.model_id = settings.kronos_model_id
        self.tokenizer_id = settings.kronos_tokenizer_id
        self.timeframe = settings.kronos_timeframe
        self.lookback = max(32, int(settings.kronos_lookback))
        self.pred_len = max(1, int(settings.kronos_pred_len))
        self.sample_count = max(1, int(settings.kronos_sample_count))
        self.cache_seconds = max(0, int(settings.kronos_cache_seconds))
        self.min_abs_return_pct = max(0.0, float(settings.kronos_min_abs_return_pct))
        self.min_confidence = max(0.0, min(1.0, float(settings.kronos_min_confidence)))
        self.device = (settings.kronos_device or "").strip() or None
        self._predictor = None
        self._load_error: Optional[str] = None
        self._last_loaded_at: Optional[float] = None
        self._cache: Dict[str, KronosForecast] = {}
        self._load_lock = asyncio.Lock()
        self._warmup_task: Optional[asyncio.Task] = None

    async def forecast(self, symbol: str, candles: Optional[pd.DataFrame]) -> KronosForecast:
        if not self.enabled:
            return self._unavailable(symbol, "Kronos disabled")
        if candles is None or len(candles) < self.lookback:
            count = 0 if candles is None else len(candles)
            return self._unavailable(symbol, f"not enough candles ({count}/{self.lookback})")

        cached = self._cache.get(symbol)
        if cached and self.cache_seconds > 0 and time.time() - cached.generated_at <= self.cache_seconds:
            return cached

        await self.ensure_ready()
        forecast = await asyncio.to_thread(self._forecast_sync, symbol, candles.copy())
        if forecast.available:
            self._cache[symbol] = forecast
        return forecast

    async def forecast_many(self, candle_map: Dict[str, Optional[pd.DataFrame]]) -> Dict[str, KronosForecast]:
        if not self.enabled:
            return {symbol: self._unavailable(symbol, "Kronos disabled") for symbol in candle_map}

        now = time.time()
        results: Dict[str, KronosForecast] = {}
        pending: Dict[str, pd.DataFrame] = {}
        for symbol, candles in candle_map.items():
            if candles is None or len(candles) < self.lookback:
                count = 0 if candles is None else len(candles)
                results[symbol] = self._unavailable(symbol, f"not enough candles ({count}/{self.lookback})")
                continue
            cached = self._cache.get(symbol)
            if cached and self.cache_seconds > 0 and now - cached.generated_at <= self.cache_seconds:
                results[symbol] = cached
                continue
            pending[symbol] = candles.copy()

        if pending:
            await self.ensure_ready()
            forecasts = await asyncio.to_thread(self._forecast_many_sync, pending)
            for symbol, forecast in forecasts.items():
                results[symbol] = forecast
                if forecast.available:
                    self._cache[symbol] = forecast

        return results

    async def ensure_ready(self) -> None:
        if not self.enabled or self._predictor is not None:
            return
        async with self._load_lock:
            if self._predictor is not None:
                return
            if self._warmup_task is None or self._warmup_task.done():
                # PAPER_REALISM: NOTE_8 share a single cold-load task across symbols.
                self._warmup_task = asyncio.create_task(asyncio.to_thread(self._get_predictor))
            await self._warmup_task

    async def warmup(self) -> None:
        # PAPER_REALISM: NOTE_8 allow the orchestrator to warm Kronos before the first signal cycle.
        await self.ensure_ready()

    def is_ready(self) -> bool:
        return self._predictor is not None

    def get_status(self) -> Dict[str, Any]:
        return {
            "name": "KronosForecastAgent",
            "status": "ok" if self.enabled and self._load_error is None else ("disabled" if not self.enabled else "error"),
            "enabled": self.enabled,
            "model": self.model_id,
            "tokenizer": self.tokenizer_id,
            "timeframe": self.timeframe,
            "lookback": self.lookback,
            "pred_len": self.pred_len,
            "sample_count": self.sample_count,
            "device": self.device or "auto",
            "last_loaded_at": self._last_loaded_at,
            "last_error": self._load_error,
            "cached_symbols": len(self._cache),
        }

    def _forecast_sync(self, symbol: str, candles: pd.DataFrame) -> KronosForecast:
        try:
            predictor = self._get_predictor()
            df = self._prepare_frame(candles)
            pred_df, effective_pred_len, interval_minutes = self._predict_frame_with_fallback(
                predictor,
                df,
                symbol=symbol,
            )
            return self._build_forecast(
                symbol,
                df[["open", "high", "low", "close", "volume", "amount"]],
                pred_df,
                interval_minutes,
                effective_pred_len=effective_pred_len,
            )
        except Exception as exc:
            self._load_error = str(exc)
            logger.warning("%s: Kronos forecast unavailable: %s", symbol, exc)
            return self._unavailable(symbol, str(exc))

    def _forecast_many_sync(self, candle_map: Dict[str, pd.DataFrame]) -> Dict[str, KronosForecast]:
        try:
            predictor = self._get_predictor()
            interval_minutes = self._interval_minutes()
            symbols = []
            df_list = []
            x_timestamp_list = []
            y_timestamp_list = []

            for symbol, candles in candle_map.items():
                df = self._prepare_frame(candles)
                x_timestamp = pd.Series(pd.to_datetime(df["datetime"]), name="timestamps")
                last_timestamp = x_timestamp.iloc[-1]
                y_timestamp = pd.Series(
                    pd.date_range(
                        start=last_timestamp + pd.Timedelta(minutes=interval_minutes),
                        periods=self.pred_len,
                        freq=f"{interval_minutes}min",
                    ),
                    name="timestamps",
                )
                symbols.append(symbol)
                df_list.append(df[["open", "high", "low", "close", "volume", "amount"]])
                x_timestamp_list.append(x_timestamp)
                y_timestamp_list.append(y_timestamp)

            pred_list = predictor.predict_batch(
                df_list=df_list,
                x_timestamp_list=x_timestamp_list,
                y_timestamp_list=y_timestamp_list,
                pred_len=self.pred_len,
                T=float(settings.kronos_temperature),
                top_p=float(settings.kronos_top_p),
                sample_count=self.sample_count,
                verbose=False,
            )
            return {
                symbol: self._build_forecast(symbol, df_list[index], pred_df, interval_minutes)
                for index, (symbol, pred_df) in enumerate(zip(symbols, pred_list))
            }
        except Exception as exc:
            self._load_error = str(exc)
            logger.warning("Kronos batch forecast unavailable: %s", exc)
            return {
                symbol: self._forecast_sync(symbol, candles)
                for symbol, candles in candle_map.items()
            }

    def _build_forecast(
        self,
        symbol: str,
        df: pd.DataFrame,
        pred_df: pd.DataFrame,
        interval_minutes: int,
        effective_pred_len: Optional[int] = None,
    ) -> KronosForecast:
        last_close = float(df["close"].iloc[-1])
        predicted_close = float(pred_df["close"].iloc[-1])
        if last_close <= 0:
            return self._unavailable(symbol, "invalid last close")
        predicted_high = float(pred_df["high"].max())
        predicted_low = float(pred_df["low"].min())
        predicted_return = predicted_close / last_close - 1.0
        max_upside = max(0.0, predicted_high / last_close - 1.0)
        max_downside = max(0.0, 1.0 - predicted_low / last_close)
        max_path = max(max_upside, max_downside, abs(predicted_return))
        max_allowed_path = max(0.0, float(settings.kronos_max_forecast_path_pct or 0.0))
        if max_allowed_path > 0 and max_path > max_allowed_path:
            return self._unavailable(
                symbol,
                f"forecast path sanity cap exceeded ({max_path:.2%} > {max_allowed_path:.2%})",
            )
        risk_floor = max(
            self.min_abs_return_pct * 0.5,
            0.0005,
            float(settings.kronos_rr_adverse_floor_pct or 0.0),
        )
        risk_reward_long = max_upside / max(max_downside, risk_floor)
        risk_reward_short = max_downside / max(max_upside, risk_floor)
        recent_volume = float(df["volume"].tail(min(24, len(df))).mean() or 0.0)
        predicted_volume = float(pred_df["volume"].mean() or 0.0)
        predicted_volume_ratio = predicted_volume / recent_volume if recent_volume > 0 else 0.0
        direction: Direction = "neutral"
        if (
            predicted_return >= self.min_abs_return_pct
            and risk_reward_long >= risk_reward_short
        ):
            direction = "long"
        elif (
            predicted_return <= -self.min_abs_return_pct
            and risk_reward_short > risk_reward_long
        ):
            direction = "short"
        elif max_upside >= self.min_abs_return_pct * 1.5 and risk_reward_long >= 1.25:
            direction = "long"
        elif max_downside >= self.min_abs_return_pct * 1.5 and risk_reward_short >= 1.25:
            direction = "short"

        edge_ratio = abs(predicted_return) / max(self.min_abs_return_pct, 0.00000001)
        path_rr = risk_reward_long if direction == "long" else risk_reward_short
        path_edge = max_upside if direction == "long" else max_downside
        path_edge_ratio = path_edge / max(self.min_abs_return_pct, 0.00000001)
        confidence = min(
            0.95,
            max(
                0.50,
                0.50
                + max(edge_ratio, path_edge_ratio) * 0.08
                + min(max(path_rr - 1.0, 0.0), 3.0) * 0.05,
            ),
        )
        if direction == "neutral":
            confidence = min(confidence, 0.54)

        reason = (
            f"Kronos {self.timeframe} forecast {direction}; "
            f"horizon={self.pred_len * interval_minutes}m return={predicted_return:.3%} "
            f"upside={max_upside:.3%} downside={max_downside:.3%} "
            f"rr_long={risk_reward_long:.2f} rr_short={risk_reward_short:.2f}"
        )
        return KronosForecast(
            symbol=symbol,
            enabled=True,
            available=True,
            direction=direction,
            confidence=confidence,
            predicted_return_pct=predicted_return,
            last_close=last_close,
            predicted_close=predicted_close,
            predicted_high=predicted_high,
            predicted_low=predicted_low,
            max_upside_pct=max_upside,
            max_downside_pct=max_downside,
            risk_reward_long=risk_reward_long,
            risk_reward_short=risk_reward_short,
            predicted_volume_ratio=predicted_volume_ratio,
            horizon_minutes=(effective_pred_len or self.pred_len) * interval_minutes,
            model_id=self.model_id,
            reason=reason,
            generated_at=time.time(),
        )

    def _predict_frame_with_fallback(self, predictor, df: pd.DataFrame, *, symbol: str):
        interval_minutes = self._interval_minutes()
        x_timestamp = pd.Series(pd.to_datetime(df["datetime"]), name="timestamps")
        last_timestamp = x_timestamp.iloc[-1]
        attempts: list[int] = []
        for candidate in (self.pred_len, min(self.pred_len, 4), 1):
            if candidate not in attempts and candidate >= 1:
                attempts.append(candidate)

        last_error: Optional[Exception] = None
        for pred_len in attempts:
            try:
                y_timestamp = pd.Series(
                    pd.date_range(
                        start=last_timestamp + pd.Timedelta(minutes=interval_minutes),
                        periods=pred_len,
                        freq=f"{interval_minutes}min",
                    ),
                    name="timestamps",
                )
                pred_df = predictor.predict(
                    df=df[["open", "high", "low", "close", "volume", "amount"]],
                    x_timestamp=x_timestamp,
                    y_timestamp=y_timestamp,
                    pred_len=pred_len,
                    T=float(settings.kronos_temperature),
                    top_p=float(settings.kronos_top_p),
                    sample_count=self.sample_count,
                    verbose=False,
                )
                if pred_len != self.pred_len:
                    # PAPER_REALISM: NOTE_9 degrade gracefully on Kronos shape bugs by retrying with a shorter horizon.
                    logger.warning(
                        "%s: Kronos forecast fallback succeeded with pred_len=%s after primary horizon=%s failed",
                        symbol,
                        pred_len,
                        self.pred_len,
                    )
                return pred_df, pred_len, interval_minutes
            except RuntimeError as exc:
                last_error = exc
                if "must match the size of tensor" not in str(exc):
                    raise
                logger.warning(
                    "%s: Kronos tensor-shape mismatch at pred_len=%s; retrying with shorter horizon",
                    symbol,
                    pred_len,
                )
                continue

        if last_error is not None:
            raise last_error
        raise RuntimeError("Kronos forecast failed without a recoverable fallback path")

    def _get_predictor(self):
        if self._predictor is not None:
            return self._predictor
        try:
            from kronos_model import Kronos, KronosPredictor, KronosTokenizer
        except Exception as exc:
            raise RuntimeError(
                "Kronos dependencies are unavailable. Install backend requirements including torch, "
                "huggingface_hub, einops, safetensors and tqdm."
            ) from exc

        logger.info("Loading Kronos model=%s tokenizer=%s", self.model_id, self.tokenizer_id)
        tokenizer = KronosTokenizer.from_pretrained(self.tokenizer_id)
        model = Kronos.from_pretrained(self.model_id)
        self._predictor = KronosPredictor(
            model,
            tokenizer,
            device=self.device,
            max_context=max(self.lookback, int(settings.kronos_max_context)),
        )
        self._last_loaded_at = time.time()
        self._load_error = None
        return self._predictor

    def _prepare_frame(self, candles: pd.DataFrame) -> pd.DataFrame:
        required = ["open", "high", "low", "close", "volume"]
        missing = [col for col in required if col not in candles.columns]
        if missing:
            raise ValueError(f"missing candle columns: {', '.join(missing)}")
        df = candles.tail(self.lookback).copy()
        for col in required:
            df[col] = pd.to_numeric(df[col], errors="coerce")
        if "datetime" not in df.columns:
            df["datetime"] = pd.to_datetime(df["timestamp"], unit="s")
        else:
            df["datetime"] = pd.to_datetime(df["datetime"])
        df = df.dropna(subset=required + ["datetime"]).reset_index(drop=True)
        if len(df) < self.lookback:
            raise ValueError(f"not enough clean candles ({len(df)}/{self.lookback})")
        df["amount"] = df["volume"] * df[["open", "high", "low", "close"]].mean(axis=1)
        return df

    def _interval_minutes(self) -> int:
        if self.timeframe == "1m":
            return 1
        if self.timeframe == "1h":
            return 60
        return 5

    def _unavailable(self, symbol: str, reason: str) -> KronosForecast:
        return KronosForecast(
            symbol=symbol,
            enabled=self.enabled,
            available=False,
            direction="neutral",
            confidence=0.0,
            predicted_return_pct=0.0,
            last_close=0.0,
            predicted_close=0.0,
            predicted_high=0.0,
            predicted_low=0.0,
            max_upside_pct=0.0,
            max_downside_pct=0.0,
            risk_reward_long=0.0,
            risk_reward_short=0.0,
            predicted_volume_ratio=0.0,
            horizon_minutes=self.pred_len * self._interval_minutes(),
            model_id=self.model_id,
            reason=reason,
            generated_at=time.time(),
        )
