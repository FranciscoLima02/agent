"""
Signal Agent — Generates trading signals from technical indicators.
"""

import logging
from dataclasses import dataclass
from typing import Optional, Dict, Any

from data.feature_engineering import SignalFeatures
from config import settings

logger = logging.getLogger(__name__)


@dataclass
class SignalOutput:
    features: SignalFeatures
    bullish_score: float   # 0.0–1.0
    bearish_score: float   # 0.0–1.0
    signal: str            # "long" | "short" | "neutral"
    strength: float        # overall signal strength
    reasons: list
    expected_value: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "signal": self.signal,
            "bullish_score": round(self.bullish_score, 3),
            "bearish_score": round(self.bearish_score, 3),
            "strength": round(self.strength, 3),
            "expected_value": round(self.expected_value, 4),
            "reasons": self.reasons,
            "features": self.features.to_dict(),
        }


class SignalAgent:
    """
    Generates directional signals from pre-computed features.
    Uses a scoring system combining RSI, EMA, MACD, VWAP, and volume.
    """

    STATUS = "idle"

    def __init__(self):
        self.status = "idle"
        self.last_signal: Optional[SignalOutput] = None

    def run(self, features: SignalFeatures) -> SignalOutput:
        self.status = "running"
        try:
            output = self._compute_signal(features)
            self.last_signal = output
            self.status = "ok"
            return output
        except Exception as exc:
            self.status = "error"
            logger.error(f"SignalAgent error: {exc}", exc_info=True)
            raise

    def _compute_signal(self, f: SignalFeatures) -> SignalOutput:
        bull_score = 0.0
        bear_score = 0.0
        reasons = []

        # ── RSI ──────────────────────────────────────────────────────────────
        if f.rsi_oversold:
            bull_score += 0.20
            reasons.append(f"RSI oversold ({f.rsi:.1f})")
        elif f.rsi < 45:
            bull_score += 0.10
        elif f.rsi_overbought:
            bear_score += 0.20
            reasons.append(f"RSI overbought ({f.rsi:.1f})")
        elif f.rsi > 55:
            bear_score += 0.10

        # ── EMA Cross ─────────────────────────────────────────────────────────
        if f.ema_cross_bull:
            bull_score += 0.25
            reasons.append("EMA bullish crossover")
        elif f.ema_fast > f.ema_slow:
            bull_score += 0.10

        if f.ema_cross_bear:
            bear_score += 0.25
            reasons.append("EMA bearish crossover")
        elif f.ema_fast < f.ema_slow:
            bear_score += 0.10

        # ── MACD ──────────────────────────────────────────────────────────────
        if f.macd_bull:
            bull_score += 0.20
            reasons.append("MACD histogram turned positive")
        elif f.macd_hist > 0:
            bull_score += 0.08

        if f.macd_bear:
            bear_score += 0.20
            reasons.append("MACD histogram turned negative")
        elif f.macd_hist < 0:
            bear_score += 0.08

        # ── VWAP ─────────────────────────────────────────────────────────────
        if f.price_above_vwap:
            bull_score += 0.15
            reasons.append("Price above VWAP")
        else:
            bear_score += 0.15
            reasons.append("Price below VWAP")

        # ── Volume ────────────────────────────────────────────────────────────
        if f.volume_spike:
            reasons.append(f"Volume spike ({f.volume_ratio:.1f}x avg)")
            # Volume spike amplifies the directional bias
            if bull_score > bear_score:
                bull_score += 0.10
            else:
                bear_score += 0.10

        # ── Momentum ─────────────────────────────────────────────────────────
        if f.momentum > 0.05:
            bull_score += 0.05
        elif f.momentum < -0.05:
            bear_score += 0.05

        # ── Market quality gates ──────────────────────────────────────────────
        if f.atr_pct < settings.min_atr_pct:
            reasons.append(f"ATR too compressed ({f.atr_pct:.4f})")
            bull_score *= 0.55
            bear_score *= 0.55

        if f.atr_pct > settings.max_atr_pct:
            reasons.append(f"ATR too elevated ({f.atr_pct:.4f})")
            bull_score *= 0.45
            bear_score *= 0.45

        if f.volume_ratio < settings.min_volume_ratio:
            reasons.append(f"Volume below baseline ({f.volume_ratio:.2f}x)")
            bull_score *= 0.7
            bear_score *= 0.7

        # ── Normalize ─────────────────────────────────────────────────────────
        total = bull_score + bear_score
        if total > 0:
            bull_norm = bull_score / (total + 0.001)
            bear_norm = bear_score / (total + 0.001)
        else:
            bull_norm = bear_norm = 0.5

        strength = abs(bull_score - bear_score)
        confidence_proxy = max(bull_norm, bear_norm)
        reward = settings.tp_percent / 100
        risk = settings.sl_percent / 100
        trading_cost = (settings.maker_taker_fee * 2) + (settings.slippage_pct * 2)
        expected_value = (confidence_proxy * reward) - ((1 - confidence_proxy) * risk) - trading_cost

        if (
            bull_score > bear_score
            and bull_score > 0.3
            and strength >= settings.min_signal_strength
            and expected_value > 0
        ):
            signal = "long"
        elif (
            bear_score > bull_score
            and bear_score > 0.3
            and strength >= settings.min_signal_strength
            and expected_value > 0
        ):
            signal = "short"
        else:
            signal = "neutral"

        return SignalOutput(
            features=f,
            bullish_score=bull_norm,
            bearish_score=bear_norm,
            signal=signal,
            strength=strength,
            reasons=reasons,
            expected_value=expected_value,
        )

    def get_status(self) -> Dict[str, Any]:
        return {
            "name": "SignalAgent",
            "status": self.status,
            "last_signal": self.last_signal.signal if self.last_signal else None,
        }
