from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from strategy import LendingLoopAaveSAVAXWAVAXStrategy


def _intent(kind: str, **attrs):
    base = {"intent_type": SimpleNamespace(value=kind)}
    base.update(attrs)
    return SimpleNamespace(**base)


@pytest.fixture
def strategy_config() -> dict:
    return {
        "chain": "avalanche",
        "lending_protocol": "aave_v3",
        "collateral_token": "sAVAX",
        "borrow_token": "WAVAX",
        "health_factor_lower_bound": "1.2",
        "health_factor_target": "1.3",
        "health_factor_upper_bound": "1.4",
        "health_factor_emergency_soft": "1.15",
        "health_factor_emergency_hard": "1.1",
        "resume_threshold": "1.2",
        "initial_supply_pct_of_collateral_balance": "1.0",
        "min_resulting_hf_after_borrow": "1.3",
        "min_action_borrow_token": "0.01",
        "borrow_when_hf_above_upper": True,
        "repay_when_hf_below_lower": True,
        "borrow_or_repay_to_target_hf": True,
        "avoid_over_repay_above_target": True,
        "suspend_new_borrows_in_emergency": True,
        "repay_with_available_borrow_asset": True,
        "force_action": "",
    }


@pytest.fixture
def strategy(strategy_config):
    return LendingLoopAaveSAVAXWAVAXStrategy(
        config=strategy_config,
        chain="avalanche",
        wallet_address="0x" + "1" * 40,
    )


@pytest.fixture
def market():
    m = MagicMock()
    m.balance.side_effect = lambda token: SimpleNamespace(
        balance=Decimal("10") if token == "sAVAX" else Decimal("5")
    )
    m.price.return_value = Decimal("20")
    return m


def test_initial_supply_uses_full_collateral_balance(strategy, market, monkeypatch):
    monkeypatch.setattr(strategy, "_read_position_health", lambda _: None)
    monkeypatch.setattr(
        "strategy.Intent.supply",
        lambda **kwargs: _intent("SUPPLY", **kwargs),
    )

    intent = strategy.decide(market)

    assert intent.intent_type.value == "SUPPLY"
    assert intent.token == "sAVAX"
    assert intent.amount == Decimal("10")


def test_borrow_when_hf_above_upper_targets_hf(strategy, market, monkeypatch):
    health = SimpleNamespace(
        health_factor=Decimal("1.5"),
        debt_value_usd=Decimal("100"),
        collateral_value_usd=Decimal("500"),
        max_borrow_usd=Decimal("200"),
    )
    monkeypatch.setattr(strategy, "_initial_supply_intent", lambda _: None)
    monkeypatch.setattr(strategy, "_read_position_health", lambda _: health)
    monkeypatch.setattr(
        "strategy.Intent.borrow",
        lambda **kwargs: _intent("BORROW", **kwargs),
    )

    intent = strategy.decide(market)

    assert intent.intent_type.value == "BORROW"
    assert intent.borrow_token == "WAVAX"
    assert intent.borrow_amount > Decimal("0")


def test_repay_when_hf_below_lower_no_over_repay(strategy, market, monkeypatch):
    health = SimpleNamespace(
        health_factor=Decimal("1.18"),
        debt_value_usd=Decimal("130"),
        collateral_value_usd=Decimal("500"),
        max_borrow_usd=Decimal("300"),
    )
    monkeypatch.setattr(strategy, "_initial_supply_intent", lambda _: None)
    monkeypatch.setattr(strategy, "_read_position_health", lambda _: health)
    monkeypatch.setattr(
        "strategy.Intent.repay",
        lambda **kwargs: _intent("REPAY", **kwargs),
    )

    intent = strategy.decide(market)

    assert intent.intent_type.value == "REPAY"
    # target debt = (hf*debt)/target_hf => (1.18*130)/1.3 = 118, repay_usd=12 => 0.6 WAVAX at $20
    assert intent.amount <= Decimal("0.6")


def test_soft_emergency_suspends_borrow_and_prioritizes_repay(strategy, market, monkeypatch):
    health = SimpleNamespace(
        health_factor=Decimal("1.14"),
        debt_value_usd=Decimal("110"),
        collateral_value_usd=Decimal("500"),
        max_borrow_usd=Decimal("250"),
    )
    monkeypatch.setattr(strategy, "_initial_supply_intent", lambda _: None)
    monkeypatch.setattr(strategy, "_read_position_health", lambda _: health)
    monkeypatch.setattr(
        "strategy.Intent.repay",
        lambda **kwargs: _intent("REPAY", **kwargs),
    )

    intent = strategy.decide(market)

    assert intent.intent_type.value == "REPAY"


def test_hard_emergency_mode_persists_until_resume_threshold(strategy, market, monkeypatch):
    low_health = SimpleNamespace(
        health_factor=Decimal("1.09"),
        debt_value_usd=Decimal("100"),
        collateral_value_usd=Decimal("400"),
        max_borrow_usd=Decimal("200"),
    )
    mid_health = SimpleNamespace(
        health_factor=Decimal("1.19"),
        debt_value_usd=Decimal("80"),
        collateral_value_usd=Decimal("400"),
        max_borrow_usd=Decimal("200"),
    )
    high_health = SimpleNamespace(
        health_factor=Decimal("1.21"),
        debt_value_usd=Decimal("70"),
        collateral_value_usd=Decimal("400"),
        max_borrow_usd=Decimal("200"),
    )

    states = iter([low_health, mid_health, high_health])
    monkeypatch.setattr(strategy, "_initial_supply_intent", lambda _: None)
    monkeypatch.setattr(strategy, "_read_position_health", lambda _: next(states))
    monkeypatch.setattr(
        "strategy.Intent.repay",
        lambda **kwargs: _intent("REPAY", **kwargs),
    )

    strategy.decide(market)
    assert strategy._emergency_mode is True

    strategy.decide(market)
    assert strategy._emergency_mode is True

    strategy.decide(market)
    assert strategy._emergency_mode is False


def test_force_action_branch_supports_only_supply_borrow_repay(strategy_config, market, monkeypatch):
    strategy_config["force_action"] = "borrow"
    strat = LendingLoopAaveSAVAXWAVAXStrategy(
        config=strategy_config,
        chain="avalanche",
        wallet_address="0x" + "2" * 40,
    )

    health = SimpleNamespace(
        health_factor=Decimal("1.5"),
        debt_value_usd=Decimal("100"),
        collateral_value_usd=Decimal("500"),
        max_borrow_usd=Decimal("250"),
    )
    monkeypatch.setattr(strat, "_read_position_health", lambda _: health)
    monkeypatch.setattr(
        "strategy.Intent.borrow",
        lambda **kwargs: _intent("BORROW", **kwargs),
    )

    borrow_intent = strat.decide(market)
    assert borrow_intent.intent_type.value == "BORROW"

    strat.force_action = "repay"
    monkeypatch.setattr(
        "strategy.Intent.repay",
        lambda **kwargs: _intent("REPAY", **kwargs),
    )
    repay_intent = strat.decide(market)
    assert repay_intent.intent_type.value == "REPAY"

    strat.force_action = "unsupported"
    hold_intent = strat.decide(market)
    assert hold_intent.intent_type.value == "HOLD"


def test_teardown_repays_then_withdraws(strategy, monkeypatch):
    market = MagicMock()
    health = SimpleNamespace(
        health_factor=Decimal("1.3"),
        debt_value_usd=Decimal("100"),
        collateral_value_usd=Decimal("250"),
        max_borrow_usd=Decimal("300"),
    )
    monkeypatch.setattr(strategy, "_read_position_health", lambda _: health)
    repay_calls = []
    withdraw_calls = []

    def _repay(**kwargs):
        repay_calls.append(kwargs)
        return _intent("REPAY", **kwargs)

    def _withdraw(**kwargs):
        withdraw_calls.append(kwargs)
        return _intent("WITHDRAW", **kwargs)

    monkeypatch.setattr("strategy.Intent.repay", _repay)
    monkeypatch.setattr("strategy.Intent.withdraw", _withdraw)

    intents = strategy.generate_teardown_intents(market=market)

    assert [i.intent_type.value for i in intents] == ["REPAY", "WITHDRAW"]
    assert repay_calls[0]["repay_full"] is True
    assert withdraw_calls[0]["withdraw_all"] is True


def test_get_open_positions_reports_borrow_and_supply(strategy, monkeypatch):
    health = SimpleNamespace(
        health_factor=Decimal("1.3"),
        debt_value_usd=Decimal("90"),
        collateral_value_usd=Decimal("300"),
        max_borrow_usd=Decimal("250"),
    )
    monkeypatch.setattr(strategy, "create_market_snapshot", lambda: MagicMock())
    monkeypatch.setattr(strategy, "_read_position_health", lambda _: health)

    summary = strategy.get_open_positions()

    assert len(summary.positions) == 2
    assert summary.positions[0].position_type.value == "BORROW"
    assert summary.positions[1].position_type.value == "SUPPLY"
