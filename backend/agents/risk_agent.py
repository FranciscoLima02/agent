"""
Risk Agent — Position sizing, leverage validation, liquidation checks, veto logic.
"""

import logging
import math
import time
from dataclasses import dataclass
from typing import Optional, Dict, Any, Tuple

from exchange.mexc_futures_client import Balance, Position
from agents.decision_agent import Decision
from data.feature_engineering import SignalFeatures
from config import effective_max_open_positions, fee_profile_value, settings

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
    planned_profit: float = 0.0
    required_margin: float = 0.0
    notional: float = 0.0
    estimated_win_rate: float = 0.0
    probe_trade: bool = False
    sl_atr_ratio_at_entry: float = 0.0
    sl_guard_triggered: bool = False
    sl_pct_original: float = 0.0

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
            "planned_profit": round(self.planned_profit, 2),
            "required_margin": round(self.required_margin, 2),
            "notional": round(self.notional, 2),
            "estimated_win_rate": round(self.estimated_win_rate, 4),
            "probe_trade": self.probe_trade,
            "sl_atr_ratio_at_entry": round(self.sl_atr_ratio_at_entry, 4),
            "sl_guard_triggered": self.sl_guard_triggered,
            "sl_pct_original": round(self.sl_pct_original, 6),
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
        self.max_consecutive_losses = settings.max_consecutive_losses
        self.last_loss_time: Optional[float] = None
        self.adaptive_params: Dict[str, Any] = {}

    def set_adaptive_params(self, params: Dict[str, Any]):
        self.adaptive_params = params or {}

    def evaluate(
        self,
        decision: Decision,
        balance: Balance,
        features: SignalFeatures,
        open_positions: list,
        win_rate: float = 0.5,
        contract_size: float = 1.0,
        symbol: Optional[str] = None,
    ) -> RiskParameters:
        self.status = "running"
        try:
            params = self._evaluate(decision, balance, features, open_positions, win_rate, contract_size, symbol)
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
        symbol: Optional[str],
    ) -> RiskParameters:
        price = features.last_price
        equity = balance.equity
        raw_contract_size = float(contract_size or 0.0)
        if raw_contract_size <= 0:
            return self._veto("Invalid contract size for risk sizing")
        safe_contract_size = max(raw_contract_size, 0.000001)
        contract_size = safe_contract_size
        # Hard notional cap: prevents contract-size outliers from bypassing loss caps.
        max_safe_notional = equity * 0.10
        if price > 0 and contract_size > 0:
            one_contract_notional = price * contract_size
            if one_contract_notional > max_safe_notional:
                return self._veto(
                    f"Contract size too large for safe sizing: "
                    f"1 contract = {one_contract_notional:.2f} USDT > cap {max_safe_notional:.2f} USDT"
                )
        improve_actions = set(self.adaptive_params.get("improve_actions") or [])
        improve_symbols = set(self.adaptive_params.get("improve_symbols") or [])
        calibration = decision.calibration or {}
        strategy_candidate = bool(calibration.get("strategy_candidate"))
        objective_override = bool(calibration.get("objective_override"))
        strategy_override = bool(calibration.get("strategy_override"))
        paper_discovery_trade = bool(calibration.get("paper_discovery_trade"))
        kronos_confirmed_discovery = bool(calibration.get("kronos_confirmed_discovery"))
        kronos_brain_trade = bool(calibration.get("kronos_brain"))
        strategy_name = str(calibration.get("strategy_name") or "").lower()
        strategy_confidence = int(calibration.get("strategy_confidence") or 0)
        strategy_setup_quality = float(calibration.get("strategy_setup_quality", 0.0) or 0.0)
        high_conviction_strategy = bool(calibration.get("high_conviction_strategy"))
        strategy_volume_surge = float(calibration.get("strategy_volume_surge", 0.0) or 0.0)
        action_quality = self.adaptive_params.get("action_quality") or {}
        symbol_quality = self.adaptive_params.get("symbol_quality") or {}
        soft_circuit_breaker_trade = False

        # ── Veto: no API key / zero balance ──────────────────────────────────
        if equity <= 0:
            return self._veto("Zero or negative equity")

        # ── Veto: too many open positions ─────────────────────────────────────
        max_open_positions = effective_max_open_positions()
        if len(open_positions) >= max_open_positions:
            return self._veto(f"Too many open positions (max {max_open_positions})")

        # KRONOS: PATCH_1 side-specific concurrent caps apply before any other open checks.
        current_shorts = sum(1 for pos in open_positions if pos.side != 1)
        current_longs = sum(1 for pos in open_positions if pos.side == 1)
        if decision.action == "short" and current_shorts >= settings.KRONOS_MAX_CONCURRENT_SHORTS:
            logger.info(
                "[KRONOS] Short cap reached (%s/%s), blocking new short",
                current_shorts,
                settings.KRONOS_MAX_CONCURRENT_SHORTS,
            )
            return self._veto("short_cap_reached")
        if decision.action == "long" and current_longs >= settings.KRONOS_MAX_CONCURRENT_LONGS:
            logger.info(
                "[KRONOS] Long cap reached (%s/%s), blocking new long",
                current_longs,
                settings.KRONOS_MAX_CONCURRENT_LONGS,
            )
            return self._veto("long_cap_reached")

        for pos in open_positions:
            pos_side = "long" if pos.side == 1 else "short"
            if (symbol is None or pos.symbol == symbol) and pos_side == decision.action:
                return self._veto(f"Already have an open {pos_side} position")

        # ── Veto: confidence too low ──────────────────────────────────────────
        min_confidence = settings.min_confidence + float(
            self.adaptive_params.get("min_confidence_delta", 0.0)
        )
        if decision.action in improve_actions and not paper_discovery_trade:
            min_confidence += 0.04
        if symbol and symbol.upper() in improve_symbols and not paper_discovery_trade:
            min_confidence += 0.04
        if settings.paper_trading and (strategy_candidate or objective_override or strategy_override):
            min_confidence = settings.min_confidence
            # In paper mode, strategy candidates should be improved through smaller sizing
            # and stricter expectancy checks, not blocked solely by historical penalties.
            # The adaptive penalties are still applied below through risk_multiplier.
        confidence_epsilon = 1e-6
        if decision.confidence + confidence_epsilon < min_confidence:
            return self._veto(
                f"Confidence {decision.confidence:.4f} < {min_confidence:.4f}"
            )

        # ── Veto: excessive volatility ────────────────────────────────────────
        if features.atr_pct > settings.max_atr_pct:
            return self._veto(f"Volatility too high (ATR% {features.atr_pct:.4f})")

        if 0 < features.atr_pct < settings.min_atr_pct and not (
            settings.paper_trading and objective_override
        ):
            return self._veto(f"Volatility too low (ATR% {features.atr_pct:.4f})")

        learned_quality_floor = float(
            self.adaptive_params.get("quality_volume_floor", settings.min_volume_ratio) or settings.min_volume_ratio
        )
        adaptive_hard_floor = min(learned_quality_floor, settings.min_quality_volume_ratio)
        min_volume_ratio = max(
            settings.min_volume_ratio * float(self.adaptive_params.get("volume_threshold_factor", 1.0)),
            adaptive_hard_floor,
        )
        if features.volume_ratio < min_volume_ratio and not (
            settings.paper_trading
            and (
                objective_override
                or strategy_override
                or high_conviction_strategy
                or (paper_discovery_trade and features.volume_ratio >= settings.paper_discovery_min_volume_ratio)
                or (
                    paper_discovery_trade
                    and kronos_confirmed_discovery
                    and features.volume_ratio >= settings.paper_kronos_probe_min_volume_ratio
                )
                or (
                    kronos_brain_trade
                    and features.volume_ratio >= settings.kronos_brain_min_volume_ratio
                )
                or (strategy_candidate and strategy_volume_surge >= 1.5)
                or (
                    strategy_candidate
                    and strategy_name == "funding_arb"
                    and strategy_confidence >= 90
                    and features.volume_ratio >= 0.30
                )
            )
        ):
            return self._veto(f"Volume too low ({features.volume_ratio:.2f}x average)")

        # ── Veto: consecutive losses circuit breaker ──────────────────────────
        if self.consecutive_losses >= self.max_consecutive_losses:
            cooldown_seconds = max(0, settings.circuit_breaker_cooldown_minutes * 60)
            elapsed = time.time() - self.last_loss_time if self.last_loss_time else 0
            if cooldown_seconds <= 0 or elapsed >= cooldown_seconds:
                logger.warning(
                    "Circuit breaker cooldown elapsed; resetting consecutive losses from %s",
                    self.consecutive_losses,
                )
                self.consecutive_losses = 0
                self.last_loss_time = None
            else:
                remaining_minutes = math.ceil((cooldown_seconds - elapsed) / 60)
                soft_circuit_breaker_trade = (
                    settings.paper_trading
                    and settings.paper_circuit_breaker_soft_mode
                    and strategy_candidate
                    and strategy_name in {"momentum", "funding_arb"}
                    and strategy_confidence >= settings.paper_circuit_breaker_min_strategy_confidence
                    and strategy_setup_quality >= settings.paper_circuit_breaker_min_setup_quality
                    and features.volume_ratio >= settings.paper_circuit_breaker_min_volume_ratio
                    and settings.min_quality_atr_pct <= features.atr_pct <= settings.max_quality_atr_pct
                )
                if not soft_circuit_breaker_trade:
                    return self._veto(
                        f"Circuit breaker cooling down: {self.consecutive_losses} consecutive losses, "
                        f"{remaining_minutes}m remaining"
                    )
                calibration["soft_circuit_breaker_trade"] = True
                logger.info(
                    "Circuit breaker soft-mode allowed reduced paper trade: "
                    "losses=%s remaining=%sm setup=%.2f volume=%.2f strategy_conf=%s",
                    self.consecutive_losses,
                    remaining_minutes,
                    strategy_setup_quality,
                    features.volume_ratio,
                    strategy_confidence,
                )

        # ── Dynamic TP/SL from current volatility ─────────────────────────────
        tp_percent, sl_percent = self._dynamic_exit_percents(features)
        tp_override = calibration.get("tp_percent_override")
        sl_override = calibration.get("sl_percent_override")
        if tp_override is not None and sl_override is not None:
            tp_percent = min(settings.max_tp_percent, max(settings.min_tp_percent, float(tp_override)))
            sl_percent = min(settings.max_sl_percent, max(settings.min_sl_percent, float(sl_override)))
        reward_risk = tp_percent / sl_percent if sl_percent > 0 else 0
        entry_fee_rate = (
            fee_profile_value("maker", settings.maker_fee)
            if settings.use_limit_orders
            else fee_profile_value("taker", settings.taker_fee)
        )
        exit_fee_rate = fee_profile_value("taker", settings.taker_fee)
        trading_cost_pct = (entry_fee_rate + exit_fee_rate + settings.slippage_pct * 2) * 100
        net_win_pct = tp_percent - trading_cost_pct
        net_loss_pct = sl_percent + trading_cost_pct
        net_reward_risk = net_win_pct / max(net_loss_pct, 0.00000001) if net_win_pct > 0 else 0.0

        if reward_risk < settings.min_reward_risk:
            return self._veto(f"Reward/risk {reward_risk:.2f} < {settings.min_reward_risk:.2f}")

        # ── Kelly Criterion (quarter kelly for safety) ────────────────────────
        # Kelly f* = (p * b - q) / b, where b = win/loss ratio, p = win_rate, q = 1-p
        estimated_win_rate = self._estimated_win_rate(
            decision=decision,
            fallback_win_rate=win_rate,
        )
        expected_value_pct = (
            estimated_win_rate * (net_win_pct / 100.0)
            - (1.0 - estimated_win_rate) * (net_loss_pct / 100.0)
        )
        if settings.risk_net_edge_gate_enabled:
            if net_win_pct / 100.0 < settings.risk_min_net_edge_pct:
                return self._veto(
                    f"Net edge too small after costs ({net_win_pct:.3f}% < {settings.risk_min_net_edge_pct * 100:.3f}%)"
                )
            if net_reward_risk < settings.risk_min_net_reward_risk:
                return self._veto(
                    f"Net reward/risk {net_reward_risk:.2f} < {settings.risk_min_net_reward_risk:.2f}"
                )
        q = 1 - estimated_win_rate
        win_ratio = max(0.0001, net_win_pct) / max(net_loss_pct, 0.0001)
        kelly_full = (estimated_win_rate * win_ratio - q) / win_ratio if win_ratio > 0 else 0
        probe_trade = False
        min_expected_value_pct = max(settings.ev_trade_threshold, settings.risk_min_expected_value_pct)
        if expected_value_pct < min_expected_value_pct:
            if self._paper_probe_allowed(decision, features):
                probe_trade = True
                kelly_full = max(settings.kelly_probe_fraction / max(settings.kelly_fractional_multiplier, 0.0001), 0.001)
            else:
                return self._veto(
                    f"Expected value after costs too small ({expected_value_pct:.4f} < {min_expected_value_pct:.4f})"
                )
        elif kelly_full <= 0:
            if self._paper_probe_allowed(decision, features):
                probe_trade = True
                kelly_full = max(settings.kelly_probe_fraction / max(settings.kelly_fractional_multiplier, 0.0001), 0.001)
            else:
                return self._veto(f"Negative Kelly after costs ({kelly_full:.4f})")

        kelly_scaled = kelly_full * settings.kelly_fractional_multiplier
        risk_multiplier = float(self.adaptive_params.get("risk_multiplier", 1.0))
        risk_multiplier *= float(calibration.get("setup_risk_multiplier", 1.0) or 1.0)
        risk_multiplier *= float((action_quality.get(decision.action) or {}).get("multiplier", 1.0) or 1.0)
        if decision.action in improve_actions:
            risk_multiplier *= 0.60
        if symbol:
            risk_multiplier *= float((symbol_quality.get(symbol.upper()) or {}).get("multiplier", 1.0) or 1.0)
            if symbol.upper() in improve_symbols:
                risk_multiplier *= 0.65
        if paper_discovery_trade:
            risk_multiplier = min(
                risk_multiplier,
                settings.paper_kronos_probe_risk_multiplier
                if kronos_confirmed_discovery
                else settings.paper_discovery_risk_multiplier,
            )
        if kronos_brain_trade:
            risk_multiplier = min(risk_multiplier, settings.kronos_brain_risk_multiplier)
            if sl_percent >= settings.kronos_brain_wide_sl_threshold_pct:
                risk_multiplier *= settings.kronos_brain_wide_sl_risk_multiplier
        if soft_circuit_breaker_trade:
            risk_multiplier = min(risk_multiplier, settings.paper_circuit_breaker_risk_multiplier)
        max_capital_risk = settings.live_max_capital_risk if not settings.paper_trading else settings.max_capital_risk
        kelly_fraction = min(kelly_scaled * risk_multiplier, max_capital_risk)

        # ── Capital at risk ────────────────────────────────────────────────────
        risk_amount = equity * kelly_fraction
        risk_amount = min(risk_amount, equity * max_capital_risk)
        max_trade_loss = equity * settings.max_loss_per_trade_pct
        if max_trade_loss <= 0:
            return self._veto("Invalid max loss per trade")
        risk_amount = min(risk_amount, max_trade_loss)

        # ── Leverage selection based on volatility ────────────────────────────
        if features.atr_pct < 0.003:
            leverage = min(settings.max_leverage, 10)
        elif features.atr_pct < 0.006:
            leverage = 7
        elif features.atr_pct < 0.010:
            leverage = 5
        else:
            leverage = settings.min_leverage

        max_leverage = (
            settings.live_max_leverage
            if not settings.paper_trading
            else min(settings.max_leverage, settings.paper_max_leverage)
        )
        leverage = max(settings.min_leverage, min(max_leverage, leverage))

        # ── Position size in contracts ────────────────────────────────────────
        # SL distance in USDT per contract.
        min_sl_pct_floor = float(getattr(settings, "min_sl_pct_floor", 0.15))
        sl_percent = max(sl_percent, min_sl_pct_floor)
        sl_distance = price * safe_contract_size * sl_percent / 100
        if sl_distance <= 0:
            return self._veto("Invalid SL distance")

        contracts = risk_amount / sl_distance
        contracts = self._round_contracts_down(contracts)
        if contracts <= 0:
            return self._veto("Position too small after max-loss cap")
        new_notional = price * contracts * contract_size

        tp_distance = price * contract_size * tp_percent / 100
        planned_loss = contracts * sl_distance
        planned_profit = contracts * tp_distance
        sl_pct_original = sl_percent / 100.0
        sl_atr_ratio_at_entry = (
            sl_pct_original / features.atr_pct
            if features.atr_pct > 0 else 0.0
        )
        sl_guard_triggered = False

        if kronos_brain_trade:
            performance = calibration.get("performance") or {}
            global_performance = calibration.get("global_performance") or {}
            avg_win_pnl = max(
                float(performance.get("avg_win_pnl", 0.0) or 0.0),
                float(global_performance.get("avg_win_pnl", 0.0) or 0.0),
            )
            sample_count = max(
                int(performance.get("trade_count", 0) or 0),
                int(global_performance.get("trade_count", 0) or 0),
            )
            max_loss_from_avg_win = avg_win_pnl * settings.kronos_brain_max_loss_to_avg_win_ratio
            if sample_count >= settings.min_training_samples and max_loss_from_avg_win > 0 and planned_loss > max_loss_from_avg_win:
                contracts = self._round_contracts_down(max_loss_from_avg_win / sl_distance)
                if contracts <= 0:
                    return self._veto(
                        f"Kronos planned loss {planned_loss:.2f} exceeds avg-win cap {max_loss_from_avg_win:.2f}"
                    )
                planned_loss = contracts * sl_distance
                planned_profit = contracts * tp_distance
                new_notional = price * contracts * contract_size

        if planned_loss > max_trade_loss:
            contracts = self._round_contracts_down(max_trade_loss / sl_distance)
            if contracts <= 0:
                return self._veto("Position too small after hard loss cap")
            planned_loss = contracts * sl_distance
            planned_profit = contracts * tp_distance
            new_notional = price * contracts * contract_size

        if (
            settings.paper_trading
            and settings.atr_sl_guard_enabled
            and features.atr_pct > 0
            and settings.atr_sl_min_multiple > 0
            and decision.action in ("long", "short")
        ):
            min_sl_pct = features.atr_pct * settings.atr_sl_min_multiple
            if sl_pct_original > 0 and sl_pct_original < min_sl_pct:
                risk_before_guard = planned_loss
                guarded_sl_distance = price * contract_size * min_sl_pct
                guarded_contracts = self._round_contracts_down(risk_before_guard / guarded_sl_distance)
                if guarded_contracts <= 0:
                    return self._veto("Position too small after ATR SL guard")
                contracts = min(contracts, guarded_contracts)
                sl_percent = min_sl_pct * 100.0
                sl_distance = guarded_sl_distance
                planned_loss = contracts * sl_distance
                planned_profit = contracts * tp_distance
                new_notional = price * contracts * contract_size
                sl_atr_ratio_at_entry = settings.atr_sl_min_multiple
                sl_guard_triggered = True

        max_trade_notional = equity * settings.max_trade_notional_pct
        if paper_discovery_trade:
            max_trade_notional *= max(0.05, min(settings.paper_discovery_risk_multiplier, 1.0))
        if kronos_brain_trade:
            max_trade_notional *= max(0.05, min(settings.kronos_brain_risk_multiplier, 1.0))
        if max_trade_notional > 0 and new_notional > max_trade_notional:
            contracts = self._round_contracts_down(max_trade_notional / (price * contract_size))
            if contracts <= 0:
                return self._veto("Position too small after notional cap")
            new_notional = price * contracts * contract_size
            planned_loss = contracts * sl_distance
            planned_profit = contracts * tp_distance

        # Hard USDT notional cap regardless of equity.
        max_notional_usdt = float(getattr(settings, "max_trade_notional_usdt", 0))
        if contract_size and float(contract_size) > 0:
            real_notional = price * contracts * float(contract_size)
        else:
            # Unknown contract_size: fall back to raw notional so the cap stays conservative.
            real_notional = price * contracts
        if max_notional_usdt > 0 and real_notional > max_notional_usdt:
            if contract_size and float(contract_size) > 0:
                contracts = self._round_contracts_down(max_notional_usdt / (price * float(contract_size)))
            else:
                contracts = self._round_contracts_down(max_notional_usdt / price)
            if contracts <= 0:
                return self._veto("Position too small after hard USDT notional cap")
            new_notional = price * contracts * (float(contract_size) if contract_size and float(contract_size) > 0 else 1.0)
            planned_loss = contracts * sl_distance
            planned_profit = contracts * tp_distance

        total_notional = 0.0
        symbol_notional = 0.0
        for pos in open_positions:
            pos_margin = abs(float(pos.margin or 0.0))
            pos_leverage = max(float(pos.leverage or 1.0), 1.0)
            pos_notional = pos_margin * pos_leverage
            if pos_notional <= 0:
                pos_notional = abs(float(pos.avg_price or 0) * float(pos.vol or 0) * contract_size)
            total_notional += pos_notional
            if symbol and pos.symbol == symbol:
                symbol_notional += pos_notional

        if total_notional + new_notional > equity * settings.max_portfolio_notional_pct:
            mode = "Live" if not settings.paper_trading else "Paper"
            return self._veto(
                f"{mode} portfolio notional cap exceeded "
                f"({total_notional + new_notional:.2f} > {equity * settings.max_portfolio_notional_pct:.2f})"
            )

        if symbol_notional + new_notional > equity * settings.max_symbol_notional_pct:
            mode = "Live" if not settings.paper_trading else "Paper"
            return self._veto(
                f"{mode} symbol notional cap exceeded for {symbol} "
                f"({symbol_notional + new_notional:.2f} > {equity * settings.max_symbol_notional_pct:.2f})"
            )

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
        max_trade_margin = min(balance.available * 0.90, equity * settings.max_margin_per_trade_pct)
        if max_trade_margin <= 0:
            return self._veto("No available margin")
        if required_margin > max_trade_margin:
            contracts = self._round_contracts_down(max_trade_margin * leverage / (price * contract_size))
            if contracts <= 0:
                return self._veto("Position too small after margin cap")
            required_margin = price * contracts * contract_size / leverage
            new_notional = price * contracts * contract_size
            planned_loss = contracts * sl_distance
            planned_profit = contracts * tp_distance

        risk_amount = planned_loss
        if planned_profit <= risk_amount:
            return self._veto(
                f"Planned reward {planned_profit:.2f} is not greater than planned risk {risk_amount:.2f}"
            )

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
            planned_profit=planned_profit,
            required_margin=required_margin,
            notional=new_notional,
            estimated_win_rate=estimated_win_rate,
            probe_trade=probe_trade,
            sl_atr_ratio_at_entry=sl_atr_ratio_at_entry,
            sl_guard_triggered=sl_guard_triggered,
            sl_pct_original=sl_pct_original,
        )

    def _dynamic_exit_percents(self, features: SignalFeatures) -> Tuple[float, float]:
        atr_percent = features.atr_pct * 100
        tp_percent = atr_percent * settings.atr_tp_multiplier
        sl_percent = atr_percent * settings.atr_sl_multiplier
        tp_percent *= float(self.adaptive_params.get("tp_multiplier_factor", 1.0))
        sl_percent *= float(self.adaptive_params.get("sl_multiplier_factor", 1.0))

        tp_percent = min(settings.max_tp_percent, max(settings.min_tp_percent, tp_percent))
        sl_percent = min(settings.max_sl_percent, max(settings.min_sl_percent, sl_percent))

        if tp_percent / sl_percent < settings.min_reward_risk:
            tp_percent = min(settings.max_tp_percent, sl_percent * settings.min_reward_risk)

        return tp_percent, sl_percent

    def _estimated_win_rate(self, decision: Decision, fallback_win_rate: float) -> float:
        calibration = decision.calibration or {}
        confidence = max(0.0, min(0.95, float(decision.confidence or 0.0)))
        historical = float(calibration.get("historical_win_rate", fallback_win_rate) or 0.0)
        ml_prob = float(calibration.get("ml_win_probability", 0.0) or 0.0)
        trade_count = int(calibration.get("trade_count", 0) or 0)
        confidence_quality = calibration.get("confidence_quality") or {}
        win_rate_override = calibration.get("estimated_win_rate_override")
        bucket_count = int(confidence_quality.get("count", 0) or 0)
        bucket_win_rate = float(confidence_quality.get("win_rate", 0.0) or 0.0)

        if trade_count < settings.min_training_samples:
            return max(0.0, min(0.70, confidence * 0.85))

        weighted_sum = confidence * 0.35
        weight = 0.35

        if historical > 0:
            weighted_sum += historical * 0.25
            weight += 0.25

        if bucket_count >= 10:
            weighted_sum += bucket_win_rate * 0.25
            weight += 0.25

        if ml_prob > 0:
            weighted_sum += ml_prob * 0.15
            weight += 0.15

        estimated = weighted_sum / max(weight, 0.00000001)

        if bucket_count >= 10 and bucket_win_rate < 0.30:
            estimated = min(estimated, bucket_win_rate + 0.12)

        if calibration.get("ml_confirmed_discovery") and ml_prob >= 0.60:
            ml_floor = ml_prob * 0.58 + confidence * 0.22 + fallback_win_rate * 0.20
            estimated = max(estimated, min(0.67, ml_floor))

        if calibration.get("kronos_confirmed_discovery"):
            kronos_conf = float(calibration.get("kronos_confidence", 0.0) or 0.0)
            kronos_floor = kronos_conf * 0.35 + confidence * 0.25 + ml_prob * 0.25 + fallback_win_rate * 0.15
            estimated = max(estimated, min(0.65, kronos_floor))

        if win_rate_override is not None:
            estimated = max(estimated, float(win_rate_override))

        return max(0.0, min(0.75, estimated))

    def _paper_probe_allowed(self, decision: Decision, features: SignalFeatures) -> bool:
        if not settings.paper_trading:
            return False
        calibration = decision.calibration or {}
        if calibration.get("kronos_brain"):
            return (
                decision.confidence >= settings.kronos_brain_min_confidence
                and features.volume_ratio >= settings.kronos_brain_min_volume_ratio
                and settings.min_quality_atr_pct <= features.atr_pct <= settings.max_quality_atr_pct
            )
        if not calibration.get("strategy_candidate"):
            return False
        if calibration.get("objective_strategy_entry"):
            strategy_name = str(calibration.get("strategy_name") or "")
            setup_quality = float(calibration.get("strategy_setup_quality", 0.0) or 0.0)
            if decision.confidence < settings.min_confidence:
                return False
            if not (settings.min_quality_atr_pct <= features.atr_pct <= settings.max_quality_atr_pct):
                return False
            if strategy_name == "momentum":
                return setup_quality >= 0.84 and features.volume_ratio >= 0.35
            if strategy_name == "funding_arb":
                return setup_quality >= 0.55 and features.volume_ratio >= 0.20
            return False
        if calibration.get("paper_discovery_trade"):
            if calibration.get("kronos_confirmed_discovery"):
                kronos_conf = float(calibration.get("kronos_confidence", 0.0) or 0.0)
                setup_quality = float(calibration.get("strategy_setup_quality", 0.0) or 0.0)
                edge_multiple = float(calibration.get("kronos_edge_multiple", 0.0) or 0.0)
                return (
                    decision.confidence >= settings.min_confidence
                    and kronos_conf >= settings.paper_kronos_probe_min_confidence
                    and edge_multiple >= settings.paper_kronos_probe_min_edge_multiple
                    and setup_quality >= settings.paper_kronos_probe_min_setup_quality
                    and features.volume_ratio >= settings.paper_kronos_probe_min_volume_ratio
                    and settings.min_quality_atr_pct <= features.atr_pct <= settings.max_quality_atr_pct
                )
            if calibration.get("starvation_discovery"):
                return (
                    decision.confidence >= settings.min_confidence
                    and float(calibration.get("ml_win_probability", 0.0) or 0.0)
                    >= settings.min_ml_win_probability
                    and float(calibration.get("hold_confidence", 0.0) or 0.0) >= 0.42
                    and float(calibration.get("strategy_setup_quality", 0.0) or 0.0)
                    >= settings.paper_discovery_starvation_min_setup_quality
                    and features.volume_ratio >= settings.paper_discovery_starvation_min_volume_ratio
                    and settings.min_quality_atr_pct <= features.atr_pct <= settings.max_quality_atr_pct
                )
            if calibration.get("ml_confirmed_discovery"):
                ml_prob = float(calibration.get("ml_win_probability", 0.0) or 0.0)
                setup_quality = float(calibration.get("strategy_setup_quality", 0.0) or 0.0)
                volume_surge = float(calibration.get("strategy_volume_surge", 0.0) or 0.0)
                if (
                    ml_prob >= 0.90
                    and setup_quality >= 0.55
                    and int(calibration.get("strategy_confidence", 0) or 0) >= 90
                    and (
                        features.volume_ratio >= 0.10
                        or volume_surge >= 1.20
                    )
                    and settings.min_quality_atr_pct <= features.atr_pct <= settings.max_quality_atr_pct
                ):
                    return True
                return (
                    decision.confidence >= settings.min_confidence
                    and ml_prob >= 0.60
                    and setup_quality >= (
                        0.58
                        if ml_prob >= 0.80
                        and features.volume_ratio >= 0.35
                        else 0.64
                    )
                    and (
                        features.volume_ratio >= 0.35
                        or volume_surge >= 1.50
                        or (
                            ml_prob >= 0.70
                            and features.volume_ratio >= 0.20
                        )
                    )
                    and settings.min_quality_atr_pct <= features.atr_pct <= settings.max_quality_atr_pct
                )
            return (
                decision.confidence >= settings.min_confidence
                and features.volume_ratio >= settings.paper_discovery_min_volume_ratio
                and settings.min_quality_atr_pct <= features.atr_pct <= settings.max_quality_atr_pct
            )
        if calibration.get("strategy_setup_quality", 0.0) < 0.80:
            return False
        if decision.confidence < max(settings.min_confidence, 0.68):
            return False
        if features.volume_ratio < max(settings.min_volume_ratio, 0.25):
            return False
        if features.atr_pct <= 0 or features.atr_pct > settings.max_quality_atr_pct:
            return False
        if calibration.get("strategy_name") == "momentum":
            if calibration.get("strategy_volume_surge", 0.0) < 1.20 and features.volume_ratio < 0.45:
                return False
        if calibration.get("strategy_name") == "funding_arb":
            if int(calibration.get("strategy_confidence", 0) or 0) < 90:
                return False
        return True

    @staticmethod
    def _round_contracts_down(value: float) -> float:
        if value <= 0:
            return 0.0
        return math.floor(value * 1000) / 1000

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
            self.last_loss_time = None
        else:
            self.consecutive_losses += 1
            self.last_loss_time = time.time()

    def get_status(self) -> Dict[str, Any]:
        return {
            "name": "RiskAgent",
            "status": self.status,
            "consecutive_losses": self.consecutive_losses,
            "max_consecutive_losses": self.max_consecutive_losses,
            "circuit_breaker_cooldown_minutes": settings.circuit_breaker_cooldown_minutes,
            "last_loss_time": self.last_loss_time,
            "last_approved": self.last_params.approved if self.last_params else None,
            "last_reason": self.last_params.reason if self.last_params else None,
            "adaptive": self.adaptive_params,
        }
