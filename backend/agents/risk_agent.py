"""
Risk Agent — Position sizing, leverage validation, liquidation checks, veto logic.
"""

import logging
from dataclasses import dataclass
from typing import Optional, Dict, Any, Tuple

from exchange.mexc_futures_client import Balance, Position
from agents.decision_agent import Decision
from data.feature_engineering import SignalFeatures
from config import settings

logger = logging.getLogger(__name__)


@dataclass
class RiskParameters:
    approved: bool
    reason: str
    leverage: int
    position_size: float   # in contracts
    tp_price: float
    sl_price: float
    entry_price: float
    risk_amount: float
    kelly_fraction: float

    def to_dict(self) -> Dict[str, Any]:
        return {
            "approved": self.approved,
            "reason": self.reason,
            "leverage": self.leverage,
            "position_size": round(self.position_size, 4),
            "tp_price": round(self.tp_price, 4),
            "sl_price": round(self.sl_price, 4),
            "entry_price": round(self.entry_price, 4),
            "risk_amount": round(self.risk_amount, 2),
            "kelly_fraction": round(self.kelly_fraction, 4),
        }


class RiskAgent:
    """
    Validates and sizes trades according to Kelly criterion and capital rules.
    Can veto trades that exceed risk parameters.
    """

    def __init__(self):
        self.status = "idle"
        self.last_params: Optional[RiskParameters] = None
        self.consecutive_losses = 0
        self.max_consecutive_losses = 5

    def evaluate(
        self,
        decision: Decision,
        balance: Balance,
        features: SignalFeatures,
        open_positions: list,
        win_rate: float = 0.5,
        contract_size: float = 1.0,
    ) -> RiskParameters:
        self.status = "running"
        try:
            params = self._evaluate(decision, balance, features, open_positions, win_rate, contract_size)
            self.last_params = params
            self.status = "ok"
            return params
        except Exception as exc:
            self.status = "error"
            logger.error(f"RiskAgent error: {exc}", exc_info=True)
            return RiskParameters(
                approved=False,
                reason=f"Risk evaluation error: {exc}",
                leverage=settings.default_leverage,
                position_size=0.0,
                tp_price=0.0,
                sl_price=0.0,
                entry_price=0.0,
                risk_amount=0.0,
                kelly_fraction=0.0,
            )

    def _evaluate(
        self,
        decision: Decision,
        balance: Balance,
        features: SignalFeatures,
        open_positions: list,
        win_rate: float,
        contract_size: float,
    ) -> RiskParameters:
        price = features.last_price
        equity = balance.equity
        contract_size = max(float(contract_size or 1.0), 0.00000001)

        # ── Veto: no API key / zero balance ──────────────────────────────────
        if equity <= 0:
            return self._veto("Zero or negative equity")

        # ── Veto: too many open positions ─────────────────────────────────────
        if len(open_positions) >= settings.max_open_positions:
            return self._veto(f"Too many open positions (max {settings.max_open_positions})")

        for pos in open_positions:
            pos_side = "long" if pos.side == 1 else "short"
            if pos_side == decision.action:
                return self._veto(f"Already have an open {pos_side} position")

        # ── Veto: confidence too low ──────────────────────────────────────────
        if decision.confidence < settings.min_confidence:
            return self._veto(f"Confidence {decision.confidence:.2f} < {settings.min_confidence}")

        # ── Veto: excessive volatility ────────────────────────────────────────
        if features.atr_pct > settings.max_atr_pct:
            return self._veto(f"Volatility too high (ATR% {features.atr_pct:.4f})")

        if features.atr_pct < settings.min_atr_pct:
            return self._veto(f"Volatility too low (ATR% {features.atr_pct:.4f})")

        if features.volume_ratio < settings.min_volume_ratio:
            return self._veto(f"Volume too low ({features.volume_ratio:.2f}x average)")

        # ── Veto: consecutive losses circuit breaker ──────────────────────────
        if self.consecutive_losses >= self.max_consecutive_losses:
            return self._veto(f"Circuit breaker: {self.consecutive_losses} consecutive losses")

        # ── Dynamic TP/SL from current volatility ─────────────────────────────
        tp_percent, sl_percent = self._dynamic_exit_percents(features)
        reward_risk = tp_percent / sl_percent if sl_percent > 0 else 0
        trading_cost_pct = (settings.maker_taker_fee * 2 + settings.slippage_pct * 2) * 100

        if reward_risk < settings.min_reward_risk:
            return self._veto(f"Reward/risk {reward_risk:.2f} < {settings.min_reward_risk:.2f}")

        # ── Kelly Criterion (quarter kelly for safety) ────────────────────────
        # Kelly f* = (p * b - q) / b, where b = win/loss ratio, p = win_rate, q = 1-p
        estimated_win_rate = max(float(win_rate or 0), decision.confidence * 0.85)
        estimated_win_rate = max(0.0, min(0.75, estimated_win_rate))
        win_ratio = max(0.01, (tp_percent - trading_cost_pct) / (sl_percent + trading_cost_pct))
        q = 1 - estimated_win_rate
        kelly_full = (estimated_win_rate * win_ratio - q) / win_ratio if win_ratio > 0 else 0
        if kelly_full <= 0:
            return self._veto(f"Negative expectancy after costs (Kelly {kelly_full:.4f})")

        kelly_quarter = kelly_full * 0.25  # Quarter Kelly
        kelly_fraction = min(kelly_quarter, settings.max_capital_risk)

        # ── Capital at risk ────────────────────────────────────────────────────
        risk_amount = equity * kelly_fraction
        risk_amount = min(risk_amount, equity * settings.max_capital_risk)  # Hard cap at 2%

        # ── Leverage selection based on volatility ────────────────────────────
        if features.atr_pct < 0.003:
            leverage = min(settings.max_leverage, 10)
        elif features.atr_pct < 0.006:
            leverage = 7
        elif features.atr_pct < 0.010:
            leverage = 5
        else:
            leverage = settings.min_leverage

        leverage = max(settings.min_leverage, min(settings.max_leverage, leverage))

        # ── Position size in contracts ────────────────────────────────────────
        # SL distance in USDT per contract.
        sl_distance = price * contract_size * sl_percent / 100
        if sl_distance <= 0:
            return self._veto("Invalid SL distance")

        contracts = risk_amount / sl_distance
        contracts = max(0.001, round(contracts, 3))

        # ── TP / SL prices ────────────────────────────────────────────────────
        if decision.action == "long":
            tp_price = price * (1 + tp_percent / 100)
            sl_price = price * (1 - sl_percent / 100)
        elif decision.action == "short":
            tp_price = price * (1 - tp_percent / 100)
            sl_price = price * (1 + sl_percent / 100)
        else:
            return self._veto("Action is not directional")

        # ── Liquidation distance check ────────────────────────────────────────
        liq_distance_pct = 1.0 / leverage
        sl_distance_pct = sl_percent / 100

        if sl_distance_pct > liq_distance_pct * 0.8:
            return self._veto(
                f"SL ({sl_distance_pct:.3f}) too close to liquidation ({liq_distance_pct:.3f})"
            )

        # ── Margin check ──────────────────────────────────────────────────────
        required_margin = price * contracts * contract_size / leverage
        if required_margin > balance.available * 0.9:
            # Scale down
            contracts = (balance.available * 0.9 * leverage / (price * contract_size)) * 0.5
            contracts = max(0.001, round(contracts, 3))
            risk_amount = contracts * sl_distance

        return RiskParameters(
            approved=True,
            reason="Risk checks passed",
            leverage=leverage,
            position_size=contracts,
            tp_price=tp_price,
            sl_price=sl_price,
            entry_price=price,
            risk_amount=risk_amount,
            kelly_fraction=kelly_fraction,
        )

    def _dynamic_exit_percents(self, features: SignalFeatures) -> Tuple[float, float]:
        atr_percent = features.atr_pct * 100
        tp_percent = atr_percent * settings.atr_tp_multiplier
        sl_percent = atr_percent * settings.atr_sl_multiplier

        tp_percent = min(settings.max_tp_percent, max(settings.min_tp_percent, tp_percent))
        sl_percent = min(settings.max_sl_percent, max(settings.min_sl_percent, sl_percent))

        if tp_percent / sl_percent < settings.min_reward_risk:
            tp_percent = min(settings.max_tp_percent, sl_percent * settings.min_reward_risk)

        return tp_percent, sl_percent

    def _veto(self, reason: str) -> RiskParameters:
        logger.info(f"RiskAgent VETO: {reason}")
        return RiskParameters(
            approved=False,
            reason=reason,
            leverage=settings.default_leverage,
            position_size=0.0,
            tp_price=0.0,
            sl_price=0.0,
            entry_price=0.0,
            risk_amount=0.0,
            kelly_fraction=0.0,
        )

    def record_trade_outcome(self, won: bool):
        if won:
            self.consecutive_losses = 0
        else:
            self.consecutive_losses += 1

    def get_status(self) -> Dict[str, Any]:
        return {
            "name": "RiskAgent",
            "status": self.status,
            "consecutive_losses": self.consecutive_losses,
            "last_approved": self.last_params.approved if self.last_params else None,
            "last_reason": self.last_params.reason if self.last_params else None,
        }
