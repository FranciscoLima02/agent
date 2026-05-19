import sys
import asyncio
from pathlib import Path

import pytest


BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from agents.execution_agent import ExecutionAgent  # noqa: E402
from config import settings  # noqa: E402
from exchange.mexc_futures_client import ContractSpec  # noqa: E402


class FakeClient:
    def __init__(self, spec: ContractSpec):
        self._spec = spec

    async def get_contract_spec(self, symbol: str) -> ContractSpec:
        return self._spec


@pytest.fixture
def hard_cap_settings(monkeypatch):
    monkeypatch.setattr(settings, "max_trade_notional_usdt", 20.0)


def test_normalize_entry_order_vol_keeps_approved_size_when_safe(hard_cap_settings):
    agent = ExecutionAgent(FakeClient(ContractSpec(symbol="ETH_USDT", contract_size=0.01, min_vol=1.0, vol_unit=1.0)), "ETH_USDT")
    vol, err = asyncio.run(
        agent._normalize_entry_order_vol(
            symbol="ETH_USDT",
            requested_vol=1.0,
            reference_price=1500.0,
        )
    )
    assert err is None
    assert vol == 1.0


def test_normalize_entry_order_vol_caps_to_hard_usdt_limit(hard_cap_settings):
    agent = ExecutionAgent(FakeClient(ContractSpec(symbol="DOGE_USDT", contract_size=100.0, min_vol=1.0, vol_unit=1.0)), "DOGE_USDT")
    vol, err = asyncio.run(
        agent._normalize_entry_order_vol(
            symbol="DOGE_USDT",
            requested_vol=3.0,
            reference_price=0.1096,
        )
    )
    assert err is None
    assert vol == 1.0


def test_normalize_entry_order_vol_rejects_when_exchange_min_breaches_cap(hard_cap_settings):
    agent = ExecutionAgent(FakeClient(ContractSpec(symbol="SIREN_USDT", contract_size=10.0, min_vol=3.0, vol_unit=1.0)), "SIREN_USDT")
    vol, err = asyncio.run(
        agent._normalize_entry_order_vol(
            symbol="SIREN_USDT",
            requested_vol=3.0,
            reference_price=1.1805,
        )
    )
    assert vol == 0.0
    assert "breaches hard USDT cap" in err


def test_normalize_entry_order_vol_rejects_when_approved_below_exchange_min(hard_cap_settings):
    agent = ExecutionAgent(FakeClient(ContractSpec(symbol="ALT_USDT", contract_size=1.0, min_vol=5.0, vol_unit=1.0)), "ALT_USDT")
    vol, err = asyncio.run(
        agent._normalize_entry_order_vol(
            symbol="ALT_USDT",
            requested_vol=4.2,
            reference_price=1.0,
        )
    )
    assert vol == 0.0
    assert "Position too small after exchange min volume" in err


def test_round_down_to_unit_never_rounds_up():
    assert ExecutionAgent._round_down_to_unit(1.999, 1.0) == 1.0
    assert ExecutionAgent._round_down_to_unit(1.999, 0.1) == pytest.approx(1.9)
