"""
feature_engineering.py — Computes technical indicators used by the Signal Agent.
"""

import logging
import time
from dataclasses import dataclass, field
from typing import Optional

import numpy as np
import pandas as pd
import ta

logger = logging.getLogger(__name__)


@dataclass
class SignalFeatures:
    """Normalized signal object passed to the AI Decision Agent."""
    # RSI
    rsi: float = 50.0
    rsi_oversold: bool = False
    rsi_overbought: bool = False

    # EMA Cross
    ema_fast: float = 0.0
    ema_slow: float = 0.0
    ema_cross_bull: bool = False
    ema_cross_bear: bool = False

    # MACD
    macd: float = 0.0
    macd_signal: float = 0.0
    macd_hist: float = 0.0
    macd_bull: bool = False
    macd_bear: bool = False

    # VWAP
    vwap: float = 0.0
    price_above_vwap: bool = False

    # Volume
    volume_sma: float = 0.0
    volume_spike: bool = False
    volume_ratio: float = 1.0
    volume_ratio_source: str = "last"

    # Volatility
    atr: float = 0.0
    atr_pct: float = 0.0
    bb_width: float = 0.0

    # Price
    last_price: float = 0.0
    price_change_pct: float = 0.0

    # Momentum
    momentum: float = 0.0

    def to_dict(self) -> dict:
        return {
            "rsi": round(self.rsi, 2),
            "rsi_oversold": self.rsi_oversold,
            "rsi_overbought": self.rsi_overbought,
            "ema_fast": round(self.ema_fast, 4),
            "ema_slow": round(self.ema_slow, 4),
            "ema_cross_bull": self.ema_cross_bull,
            "ema_cross_bear": self.ema_cross_bear,
            "macd": round(self.macd, 6),
            "macd_signal": round(self.macd_signal, 6),
            "macd_hist": round(self.macd_hist, 6),
            "macd_bull": self.macd_bull,
            "macd_bear": self.macd_bear,
            "vwap": round(self.vwap, 4),
            "price_above_vwap": self.price_above_vwap,
            "volume_ratio": round(self.volume_ratio, 3),
            "volume_ratio_source": self.volume_ratio_source,
            "volume_spike": self.volume_spike,
            "atr": round(self.atr, 4),
            "atr_pct": round(self.atr_pct, 4),
            "bb_width": round(self.bb_width, 4),
            "last_price": round(self.last_price, 4),
            "price_change_pct": round(self.price_change_pct, 4),
            "momentum": round(self.momentum, 4),
        }

    def to_ml_vector(self) -> list:
        """Flat numeric vector for sklearn model."""
        return [
            self.rsi,
            float(self.rsi_oversold),
            float(self.rsi_overbought),
            self.ema_fast - self.ema_slow,
            float(self.ema_cross_bull),
            float(self.ema_cross_bear),
            self.macd,
            self.macd_hist,
            float(self.macd_bull),
            float(self.macd_bear),
            float(self.price_above_vwap),
            self.volume_ratio,
            float(self.volume_spike),
            self.atr_pct,
            self.bb_width,
            self.price_change_pct,
            self.momentum,
        ]


def compute_features(df: pd.DataFrame) -> Optional[SignalFeatures]:
    """
    Compute all technical indicators on a candle DataFrame.
    Returns SignalFeatures or None if insufficient data.
    """
    if df is None or len(df) < 50:
        logger.warning("Insufficient candle data for feature computation")
        return None

    try:
        df = df.copy()
        close = df["close"]
        high = df["high"]
        low = df["low"]
        volume = df["volume"]

        # ── RSI ────────────────────────────────────────────────────────────
        rsi_ind = ta.momentum.RSIIndicator(close=close, window=14)
        rsi = float(rsi_ind.rsi().iloc[-1])

        # ── EMA Cross ─────────────────────────────────────────────────────
        ema_fast_ser = ta.trend.EMAIndicator(close=close, window=9).ema_indicator()
        ema_slow_ser = ta.trend.EMAIndicator(close=close, window=21).ema_indicator()
        ema_fast = float(ema_fast_ser.iloc[-1])
        ema_slow = float(ema_slow_ser.iloc[-1])
        prev_fast = float(ema_fast_ser.iloc[-2])
        prev_slow = float(ema_slow_ser.iloc[-2])
        ema_cross_bull = prev_fast <= prev_slow and ema_fast > ema_slow
        ema_cross_bear = prev_fast >= prev_slow and ema_fast < ema_slow

        # ── MACD ───────────────────────────────────────────────────────────
        macd_ind = ta.trend.MACD(close=close, window_slow=26, window_fast=12, window_sign=9)
        macd_val = float(macd_ind.macd().iloc[-1])
        macd_sig = float(macd_ind.macd_signal().iloc[-1])
        macd_hist = float(macd_ind.macd_diff().iloc[-1])
        prev_hist = float(macd_ind.macd_diff().iloc[-2])
        macd_bull = prev_hist < 0 and macd_hist > 0
        macd_bear = prev_hist > 0 and macd_hist < 0

        # ── VWAP ───────────────────────────────────────────────────────────
        typical_price = (high + low + close) / 3
        cumulative_tpv = (typical_price * volume).cumsum()
        cumulative_vol = volume.cumsum()
        vwap = float((cumulative_tpv / cumulative_vol).iloc[-1])
        last_price = float(close.iloc[-1])
        price_above_vwap = last_price > vwap

        # ── Volume ─────────────────────────────────────────────────────────
        # Exchange kline endpoints often include the still-forming candle.
        # Its volume can be near zero and would falsely trigger "micro volume"
        # gates, so use the last closed candle when the latest candle is young.
        volume_index, volume_source = _select_volume_reference_index(df)
        volume_window = volume.iloc[: volume_index + 1].tail(20)
        vol_sma = float(volume_window.mean())
        cur_vol = float(volume.iloc[volume_index])
        volume_ratio = cur_vol / vol_sma if vol_sma > 0 else 1.0
        volume_spike = volume_ratio > 2.0

        # ── ATR (volatility) ───────────────────────────────────────────────
        atr_ind = ta.volatility.AverageTrueRange(high=high, low=low, close=close, window=14)
        atr = float(atr_ind.average_true_range().iloc[-1])
        atr_pct = atr / last_price if last_price > 0 else 0.0

        # ── Bollinger Bands width ──────────────────────────────────────────
        bb = ta.volatility.BollingerBands(close=close, window=20, window_dev=2)
        bb_width = float((bb.bollinger_hband() - bb.bollinger_lband()).iloc[-1])
        bb_width_pct = bb_width / last_price if last_price > 0 else 0.0

        # ── Price momentum ────────────────────────────────────────────────
        price_change = float(close.pct_change(5).iloc[-1]) * 100
        momentum = float(close.pct_change(1).rolling(5).mean().iloc[-1]) * 100

        return SignalFeatures(
            rsi=rsi,
            rsi_oversold=rsi < 30,
            rsi_overbought=rsi > 70,
            ema_fast=ema_fast,
            ema_slow=ema_slow,
            ema_cross_bull=ema_cross_bull,
            ema_cross_bear=ema_cross_bear,
            macd=macd_val,
            macd_signal=macd_sig,
            macd_hist=macd_hist,
            macd_bull=macd_bull,
            macd_bear=macd_bear,
            vwap=vwap,
            price_above_vwap=price_above_vwap,
            volume_sma=vol_sma,
            volume_spike=volume_spike,
            volume_ratio=volume_ratio,
            volume_ratio_source=volume_source,
            atr=atr,
            atr_pct=atr_pct,
            bb_width=bb_width_pct,
            last_price=last_price,
            price_change_pct=price_change,
            momentum=momentum,
        )

    except Exception as exc:
        logger.error(f"Feature computation error: {exc}", exc_info=True)
        return None


def _select_volume_reference_index(df: pd.DataFrame) -> tuple[int, str]:
    if len(df) < 22 or "timestamp" not in df.columns:
        return len(df) - 1, "last"

    timestamps = pd.to_numeric(df["timestamp"], errors="coerce").dropna()
    if len(timestamps) < 3:
        return len(df) - 1, "last"

    interval = float(timestamps.diff().dropna().tail(10).median())
    last_ts = float(timestamps.iloc[-1])
    if interval <= 0:
        return len(df) - 1, "last"

    # MEXC timestamps are seconds for this endpoint.
    now = time.time()
    age = now - last_ts
    if 0 <= age < interval * 0.85:
        return len(df) - 2, "last_closed"
    return len(df) - 1, "last"
