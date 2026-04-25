"""
Backtest the deterministic strategy gate on historical OHLCV candles.

Usage:
    python backtest.py --csv data/BTC_USDT_1m.csv
"""

import argparse
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd

from agents.decision_agent import Decision
from agents.risk_agent import RiskAgent
from agents.signal_agent import SignalAgent
from config import settings
from data.feature_engineering import SignalFeatures, compute_features
from exchange.mexc_futures_client import Balance


@dataclass
class BacktestTrade:
    side: str
    entry_time: float
    exit_time: float
    entry: float
    exit: float
    size: float
    pnl: float
    reason: str


def load_ohlcv_csv(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path)
    required = {"open", "high", "low", "close", "volume"}
    missing = required.difference(df.columns)
    if missing:
        raise ValueError(f"CSV missing columns: {', '.join(sorted(missing))}")

    if "timestamp" not in df.columns:
        if "datetime" not in df.columns:
            raise ValueError("CSV must include timestamp or datetime")
        df["timestamp"] = pd.to_datetime(df["datetime"]).astype("int64") // 10**9

    for col in ["timestamp", "open", "high", "low", "close", "volume"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=["timestamp", "open", "high", "low", "close", "volume"])
    return df.sort_values("timestamp").reset_index(drop=True)


def resample_ohlcv(df: pd.DataFrame, minutes: int) -> pd.DataFrame:
    frame = df.copy()
    frame["datetime"] = pd.to_datetime(frame["timestamp"], unit="s")
    frame = frame.set_index("datetime")
    out = frame.resample(f"{minutes}min").agg({
        "timestamp": "last",
        "open": "first",
        "high": "max",
        "low": "min",
        "close": "last",
        "volume": "sum",
    })
    return out.dropna().reset_index(drop=True)


def higher_timeframe_confirms(action: str, features: SignalFeatures) -> bool:
    if action == "long":
        return features.ema_fast >= features.ema_slow and features.macd_hist >= 0
    if action == "short":
        return features.ema_fast <= features.ema_slow and features.macd_hist <= 0
    return False


def deterministic_confidence(action: str, signal) -> float:
    directional = signal.bullish_score if action == "long" else signal.bearish_score
    return max(0.0, min(1.0, (directional * 0.75) + 0.125))


def exit_prices(entry: float, side: str, tp_pct: float, sl_pct: float) -> tuple[float, float]:
    if side == "long":
        return entry * (1 + tp_pct / 100), entry * (1 - sl_pct / 100)
    return entry * (1 - tp_pct / 100), entry * (1 + sl_pct / 100)


def run_backtest(
    df: pd.DataFrame,
    initial_equity: float = 10_000.0,
    lookback: int = 360,
    max_hold_bars: int = 90,
) -> Dict:
    signal_agent = SignalAgent()
    risk_agent = RiskAgent()
    equity = initial_equity
    peak = initial_equity
    max_drawdown = 0.0
    trades: List[BacktestTrade] = []
    open_trade: Optional[dict] = None

    for i in range(lookback, len(df) - 1):
        candle = df.iloc[i]

        if open_trade:
            high = float(candle.high)
            low = float(candle.low)
            close = float(candle.close)
            exit_price = None
            reason = ""

            if open_trade["side"] == "long":
                hit_tp = high >= open_trade["tp"]
                hit_sl = low <= open_trade["sl"]
            else:
                hit_tp = low <= open_trade["tp"]
                hit_sl = high >= open_trade["sl"]

            if hit_tp and hit_sl:
                exit_price = open_trade["sl"]
                reason = "sl_and_tp_same_bar"
            elif hit_sl:
                exit_price = open_trade["sl"]
                reason = "stop_loss"
            elif hit_tp:
                exit_price = open_trade["tp"]
                reason = "take_profit"
            elif i - open_trade["entry_i"] >= max_hold_bars:
                exit_price = close
                reason = "time_exit"

            if exit_price is not None:
                side_mult = 1 if open_trade["side"] == "long" else -1
                gross = (exit_price - open_trade["entry"]) * open_trade["size"] * side_mult
                fees = (open_trade["entry"] + exit_price) * open_trade["size"] * settings.maker_taker_fee
                pnl = gross - fees
                equity += pnl
                peak = max(peak, equity)
                max_drawdown = max(max_drawdown, peak - equity)
                trades.append(BacktestTrade(
                    side=open_trade["side"],
                    entry_time=open_trade["entry_time"],
                    exit_time=float(candle.timestamp),
                    entry=open_trade["entry"],
                    exit=exit_price,
                    size=open_trade["size"],
                    pnl=pnl,
                    reason=reason,
                ))
                open_trade = None

        if open_trade:
            continue

        window = df.iloc[i - lookback:i].copy()
        features_1m = compute_features(window.tail(200))
        features_5m = compute_features(resample_ohlcv(window, 5).tail(120))
        if features_1m is None or features_5m is None:
            continue

        signal = signal_agent.run(features_1m)
        if signal.signal == "neutral" or not higher_timeframe_confirms(signal.signal, features_5m):
            continue

        confidence = deterministic_confidence(signal.signal, signal)
        if confidence < settings.min_confidence or signal.expected_value <= 0:
            continue

        balance = Balance(currency="USDT", equity=equity, available=equity, unrealised_pnl=0.0)
        decision = Decision(action=signal.signal, confidence=confidence, reason="backtest")
        risk = risk_agent.evaluate(decision, balance, features_1m, [], win_rate=0.5)
        if not risk.approved:
            continue

        next_open = float(df.iloc[i + 1].open)
        slippage = next_open * settings.slippage_pct
        entry = next_open + slippage if signal.signal == "long" else next_open - slippage
        tp_pct, sl_pct = risk_agent._dynamic_exit_percents(features_1m)
        tp, sl = exit_prices(entry, signal.signal, tp_pct, sl_pct)
        sl_distance = abs(entry - sl)
        if sl_distance <= 0:
            continue

        size = min(risk.position_size, risk.risk_amount / sl_distance)
        if not math.isfinite(size) or size <= 0:
            continue

        open_trade = {
            "side": signal.signal,
            "entry_i": i + 1,
            "entry_time": float(df.iloc[i + 1].timestamp),
            "entry": entry,
            "tp": tp,
            "sl": sl,
            "size": size,
        }

    wins = [t for t in trades if t.pnl > 0]
    losses = [t for t in trades if t.pnl <= 0]
    gross_profit = sum(t.pnl for t in wins)
    gross_loss = abs(sum(t.pnl for t in losses))
    profit_factor = gross_profit / gross_loss if gross_loss > 0 else None

    return {
        "initial_equity": round(initial_equity, 2),
        "final_equity": round(equity, 2),
        "net_pnl": round(equity - initial_equity, 2),
        "return_pct": round(((equity / initial_equity) - 1) * 100, 2),
        "max_drawdown": round(max_drawdown, 2),
        "trade_count": len(trades),
        "win_rate": round(len(wins) / len(trades), 4) if trades else 0.0,
        "profit_factor": round(profit_factor, 3) if profit_factor is not None else None,
        "avg_trade_pnl": round(sum(t.pnl for t in trades) / len(trades), 4) if trades else 0.0,
        "recent_trades": [t.__dict__ for t in trades[-10:]],
    }


def optimize_strategy(df: pd.DataFrame, initial_equity: float, lookback: int, max_hold_bars: int) -> Dict:
    original = {
        "min_confidence": settings.min_confidence,
        "min_signal_strength": settings.min_signal_strength,
        "min_reward_risk": settings.min_reward_risk,
    }
    candidates = []
    try:
        for min_confidence in [0.68, 0.72, 0.76, 0.80]:
            for min_strength in [0.28, 0.36, 0.44, 0.52]:
                for min_rr in [1.6, 1.8, 2.0]:
                    settings.min_confidence = min_confidence
                    settings.min_signal_strength = min_strength
                    settings.min_reward_risk = min_rr
                    result = run_backtest(
                        df,
                        initial_equity=initial_equity,
                        lookback=lookback,
                        max_hold_bars=max_hold_bars,
                    )
                    score = result["net_pnl"] - (result["max_drawdown"] * 0.35)
                    candidates.append({
                        "score": round(score, 2),
                        "settings": {
                            "MIN_CONFIDENCE": min_confidence,
                            "MIN_SIGNAL_STRENGTH": min_strength,
                            "MIN_REWARD_RISK": min_rr,
                        },
                        "result": {k: v for k, v in result.items() if k != "recent_trades"},
                    })
    finally:
        for key, value in original.items():
            setattr(settings, key, value)

    candidates.sort(key=lambda item: item["score"], reverse=True)
    return {
        "best": candidates[0] if candidates else None,
        "top_5": candidates[:5],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Backtest the crypto futures strategy")
    parser.add_argument("--csv", required=True, help="Path to OHLCV CSV with 1m candles")
    parser.add_argument("--initial-equity", type=float, default=10_000.0)
    parser.add_argument("--lookback", type=int, default=360)
    parser.add_argument("--max-hold-bars", type=int, default=90)
    parser.add_argument("--optimize", action="store_true", help="Grid-search safer strategy gates")
    args = parser.parse_args()

    df = load_ohlcv_csv(Path(args.csv))
    lookback = max(args.lookback, 300)
    if args.optimize:
        result = optimize_strategy(df, args.initial_equity, lookback, args.max_hold_bars)
    else:
        result = run_backtest(
            df,
            initial_equity=args.initial_equity,
            lookback=lookback,
            max_hold_bars=args.max_hold_bars,
        )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
