import sys
from pathlib import Path

import pytest


BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import agents.orchestrator as orchestrator_module  # noqa: E402
from agents.orchestrator import Orchestrator  # noqa: E402
from config import settings  # noqa: E402


@pytest.fixture
def kronos_patch_settings(monkeypatch):
    monkeypatch.setattr(settings, "kronos_manager_min_loss_progress", 0.20)
    monkeypatch.setattr(settings, "KRONOS_REVERSAL_FORCE_CLOSE_LOSS_PROGRESS", 0.12)
    monkeypatch.setattr(settings, "kronos_manager_min_age_seconds", 120)
    monkeypatch.setattr(settings, "kronos_min_traction_mfe_pct", 0.0008)
    monkeypatch.setattr(settings, "kronos_max_early_mae_pct", 0.0015)
    monkeypatch.setattr(settings, "kronos_min_traction_observation_seconds", 300)


def evaluate_patch(
    *,
    new_direction="neutral",
    edge=0.0,
    rr=0.0,
    loss_progress=0.0,
    manager_ready=True,
    trade_age_seconds=120.0,
    unrealised_pnl=-0.01,
    full_cost_buffer_usdt=0.03,
    close_deferred_by_cost_buffer=False,
    mfe_pct=0.0,
    mae_pct=0.0,
):
    return Orchestrator._kronos_manager_patch_evaluation(
        new_direction=new_direction,
        edge=edge,
        rr=rr,
        loss_progress=loss_progress,
        manager_ready=manager_ready,
        trade_age_seconds=trade_age_seconds,
        unrealised_pnl=unrealised_pnl,
        full_cost_buffer_usdt=full_cost_buffer_usdt,
        close_deferred_by_cost_buffer=close_deferred_by_cost_buffer,
        mfe_pct=mfe_pct,
        mae_pct=mae_pct,
    )


def evaluate_strong_reversal_close(
    *,
    opposite=True,
    manager_ready=True,
    edge=1.0,
    rr=3.0,
    loss_progress=0.0,
    trade_age_seconds=120.0,
    min_reversal_edge=0.1,
):
    return (
        opposite
        and manager_ready
        and edge >= (min_reversal_edge * 1.50)
        and rr >= max(settings.kronos_brain_min_rr * 1.50, settings.kronos_brain_min_rr + 1.0)
        and (
            loss_progress >= settings.KRONOS_REVERSAL_FORCE_CLOSE_LOSS_PROGRESS
            or (
                loss_progress >= 0.05
                and trade_age_seconds >= settings.kronos_manager_min_age_seconds
            )
        )
    )


def make_orchestrator_for_patch_e():
    orchestrator = Orchestrator.__new__(Orchestrator)
    orchestrator._symbol_post_loss_cooldown_until = {}
    return orchestrator


def test_closes_when_neutral_edge0_loss10pct(kronos_patch_settings):
    result = evaluate_patch(loss_progress=0.10, manager_ready=True)
    assert result["close_reason"] == "kronos_manager_close"
    assert result["close_detail"] == "neutral_no_edge_loss: loss_progress=10% age=120s"


def test_holds_when_neutral_edge0_loss9pct(kronos_patch_settings):
    result = evaluate_patch(loss_progress=0.09, manager_ready=True)
    assert result["close_reason"] is None
    assert result["close_detail"] is None


def test_holds_when_directional_edge0(kronos_patch_settings):
    result = evaluate_patch(new_direction="short", edge=0.0, rr=0.0, loss_progress=0.25, manager_ready=True)
    assert result["close_reason"] is None
    assert result["close_detail"] is None


def test_holds_when_neutral_edge0_not_ready(kronos_patch_settings):
    result = evaluate_patch(loss_progress=0.15, manager_ready=False)
    assert result["close_reason"] is None
    assert result["close_detail"] is None


def test_bleeding_hard_triggers_at_40pct_normal_age(kronos_patch_settings):
    result = evaluate_patch(
        new_direction="short",
        edge=0.8,
        rr=2.5,
        loss_progress=0.40,
        manager_ready=True,
        trade_age_seconds=120.0,
    )
    assert result["bleeding_hard_close"] is True
    assert result["close_reason"] == "kronos_manager_close"
    assert result["close_detail"] == "bleeding_hard: loss_progress=40% age=120s"


def test_bleeding_hard_triggers_at_20pct_double_age(kronos_patch_settings):
    result = evaluate_patch(
        new_direction="short",
        edge=0.8,
        rr=2.5,
        loss_progress=0.20,
        manager_ready=True,
        trade_age_seconds=240.0,
    )
    assert result["bleeding_hard_close"] is True
    assert result["close_reason"] == "kronos_manager_close"
    assert result["close_detail"] == "bleeding_hard: loss_progress=20% age=240s"


def test_bleeding_hard_no_trigger_below_20pct(kronos_patch_settings):
    result = evaluate_patch(
        new_direction="short",
        edge=0.8,
        rr=2.5,
        loss_progress=0.19,
        manager_ready=True,
        trade_age_seconds=240.0,
    )
    assert result["bleeding_hard_close"] is False
    assert result["close_reason"] is None
    assert result["close_detail"] is None


def test_closes_reversal_when_neutral_despite_cost_buffer(kronos_patch_settings):
    result = evaluate_patch(
        new_direction="neutral",
        edge=0.0,
        rr=0.0,
        loss_progress=0.05,
        manager_ready=True,
        unrealised_pnl=-0.012345,
        full_cost_buffer_usdt=0.0321,
        close_deferred_by_cost_buffer=True,
    )
    assert result["close_reason"] == "kronos_manager_close"
    assert result["close_detail"] == "neutral_cost_buffer_override: pnl=-0.012345 cost_buffer=0.032100 loss_progress=5%"


def test_defers_reversal_when_directional_with_cost_buffer(kronos_patch_settings):
    result = evaluate_patch(
        new_direction="short",
        edge=0.4,
        rr=2.0,
        loss_progress=0.15,
        manager_ready=True,
        unrealised_pnl=-0.012345,
        full_cost_buffer_usdt=0.0321,
        close_deferred_by_cost_buffer=True,
    )
    assert result["close_reason"] is None
    assert result["close_detail"] is None


def test_strong_reversal_blocks_when_lp0_age480s(kronos_patch_settings):
    result = evaluate_strong_reversal_close(
        opposite=True,
        manager_ready=True,
        edge=1.0,
        rr=3.0,
        loss_progress=0.00,
        trade_age_seconds=480.0,
        min_reversal_edge=0.1,
    )
    assert result is False


def test_strong_reversal_blocks_when_lp4_age480s(kronos_patch_settings):
    result = evaluate_strong_reversal_close(
        opposite=True,
        manager_ready=True,
        edge=1.0,
        rr=3.0,
        loss_progress=0.04,
        trade_age_seconds=480.0,
        min_reversal_edge=0.1,
    )
    assert result is False


def test_strong_reversal_allows_when_lp5_age120s(kronos_patch_settings):
    result = evaluate_strong_reversal_close(
        opposite=True,
        manager_ready=True,
        edge=1.0,
        rr=3.0,
        loss_progress=0.05,
        trade_age_seconds=120.0,
        min_reversal_edge=0.1,
    )
    assert result is True


def test_strong_reversal_allows_when_lp12_age0s(kronos_patch_settings):
    result = evaluate_strong_reversal_close(
        opposite=True,
        manager_ready=True,
        edge=1.0,
        rr=3.0,
        loss_progress=0.12,
        trade_age_seconds=0.0,
        min_reversal_edge=0.1,
    )
    assert result is True


def test_strong_reversal_blocks_when_not_opposite(kronos_patch_settings):
    result = evaluate_strong_reversal_close(
        opposite=False,
        manager_ready=True,
        edge=1.0,
        rr=3.0,
        loss_progress=0.50,
        trade_age_seconds=9999.0,
        min_reversal_edge=0.1,
    )
    assert result is False


def test_arms_cooldown_after_bleeding_hard_close(kronos_patch_settings):
    orchestrator = make_orchestrator_for_patch_e()
    assert Orchestrator._should_arm_symbol_post_loss_cooldown(
        close_reason="kronos_manager_close",
        pnl=-0.05,
        manager_reason="[KRONOS] bleeding_hard=yes force_close loss_progress=24% age=283s",
    ) is True
    orchestrator._arm_symbol_post_loss_cooldown("ETH_USDT")
    assert orchestrator._is_symbol_post_loss_cooldown("ETH_USDT") is True


def test_arms_cooldown_after_stop_loss(kronos_patch_settings):
    orchestrator = make_orchestrator_for_patch_e()
    assert Orchestrator._should_arm_symbol_post_loss_cooldown(
        close_reason="stop_loss",
        pnl=-0.10,
        manager_reason=None,
    ) is True
    orchestrator._arm_symbol_post_loss_cooldown("ETH_USDT")
    assert orchestrator._is_symbol_post_loss_cooldown("ETH_USDT") is True


def test_does_not_arm_after_take_profit(kronos_patch_settings):
    assert Orchestrator._should_arm_symbol_post_loss_cooldown(
        close_reason="take_profit",
        pnl=0.10,
        manager_reason=None,
    ) is False


def test_does_not_arm_after_profitable_manager_close(kronos_patch_settings):
    assert Orchestrator._should_arm_symbol_post_loss_cooldown(
        close_reason="kronos_manager_close",
        pnl=0.02,
        manager_reason="[KRONOS] bleeding_hard=yes force_close loss_progress=24% age=283s",
    ) is False


def test_blocks_entry_while_cooldown_active(kronos_patch_settings):
    orchestrator = make_orchestrator_for_patch_e()
    orchestrator._arm_symbol_post_loss_cooldown("ETH_USDT")
    assert orchestrator._is_symbol_post_loss_cooldown("ETH_USDT") is True


def test_allows_entry_after_cooldown_expires(kronos_patch_settings, monkeypatch):
    orchestrator = make_orchestrator_for_patch_e()
    monkeypatch.setattr(settings, "kronos_post_loss_symbol_cooldown_seconds", 1)
    base_time = 1_000_000.0
    monkeypatch.setattr(orchestrator_module.time, "time", lambda: base_time)
    orchestrator._arm_symbol_post_loss_cooldown("ETH_USDT")
    monkeypatch.setattr(orchestrator_module.time, "time", lambda: base_time + 2.0)
    assert orchestrator._is_symbol_post_loss_cooldown("ETH_USDT") is False


def test_prevents_eth_reentry_after_4s(kronos_patch_settings, monkeypatch):
    orchestrator = make_orchestrator_for_patch_e()
    base_time = 2_000_000.0
    monkeypatch.setattr(orchestrator_module.time, "time", lambda: base_time)
    assert Orchestrator._should_arm_symbol_post_loss_cooldown(
        close_reason="kronos_manager_close",
        pnl=-0.060118,
        manager_reason="[KRONOS] bleeding_hard=yes force_close loss_progress=88% age=1692s",
    ) is True
    orchestrator._arm_symbol_post_loss_cooldown("ETH_USDT")
    monkeypatch.setattr(orchestrator_module.time, "time", lambda: base_time + 4.7)
    assert orchestrator._is_symbol_post_loss_cooldown("ETH_USDT") is True


def test_no_traction_close_triggers_correctly(kronos_patch_settings):
    result = evaluate_patch(
        new_direction="short",
        edge=0.8,
        rr=2.5,
        loss_progress=0.08,
        manager_ready=True,
        trade_age_seconds=300.0,
        mfe_pct=0.0005,
        mae_pct=0.002,
    )
    assert result["close_reason"] == "kronos_manager_close"
    assert "no_traction_close" in result["close_detail"]


def test_no_traction_holds_when_mfe_sufficient(kronos_patch_settings):
    result = evaluate_patch(
        new_direction="short",
        edge=0.8,
        rr=2.5,
        loss_progress=0.08,
        manager_ready=True,
        trade_age_seconds=300.0,
        mfe_pct=0.001,
        mae_pct=0.002,
    )
    assert result["close_reason"] is None
    assert result["close_detail"] is None


def test_no_traction_holds_when_mae_low(kronos_patch_settings):
    result = evaluate_patch(
        new_direction="short",
        edge=0.8,
        rr=2.5,
        loss_progress=0.08,
        manager_ready=True,
        trade_age_seconds=300.0,
        mfe_pct=0.0005,
        mae_pct=0.001,
    )
    assert result["close_reason"] is None
    assert result["close_detail"] is None


def test_no_traction_holds_when_too_young(kronos_patch_settings):
    result = evaluate_patch(
        new_direction="short",
        edge=0.8,
        rr=2.5,
        loss_progress=0.08,
        manager_ready=True,
        trade_age_seconds=299.0,
        mfe_pct=0.0005,
        mae_pct=0.002,
    )
    assert result["close_reason"] is None
    assert result["close_detail"] is None


def test_no_traction_holds_when_loss_progress_too_low(kronos_patch_settings):
    result = evaluate_patch(
        new_direction="short",
        edge=0.8,
        rr=2.5,
        loss_progress=0.04,
        manager_ready=True,
        trade_age_seconds=300.0,
        mfe_pct=0.0005,
        mae_pct=0.002,
    )
    assert result["close_reason"] is None
    assert result["close_detail"] is None


def test_no_traction_does_not_duplicate_bleeding_hard(kronos_patch_settings):
    result = evaluate_patch(
        new_direction="short",
        edge=0.8,
        rr=2.5,
        loss_progress=0.40,
        manager_ready=True,
        trade_age_seconds=300.0,
        mfe_pct=0.0005,
        mae_pct=0.002,
    )
    assert result["bleeding_hard_close"] is True
    assert result["close_reason"] == "kronos_manager_close"
    assert result["close_detail"] == "bleeding_hard: loss_progress=40% age=300s"
