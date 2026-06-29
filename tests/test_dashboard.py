from types import SimpleNamespace

from dashboard.ui import render_custom_dashboard


def test_dashboard_uses_aave_lending_template(monkeypatch):
    captured = {}

    def fake_get_aave_v3_config(collateral_token, borrow_token, chain):
        captured["preset_args"] = (collateral_token, borrow_token, chain)
        return SimpleNamespace(
            protocol="aave_v3",
            chain=chain,
            collateral_token=collateral_token,
            borrow_token=borrow_token,
            safe_threshold=1.5,
            liquidation_threshold=1.0,
        )

    def fake_render(deployment_id, strategy_config, session_state, config):
        captured["deployment_id"] = deployment_id
        captured["strategy_config"] = strategy_config
        captured["session_state"] = session_state
        captured["config"] = config

    monkeypatch.setattr(
        "dashboard.ui._load_lending_templates",
        lambda: (fake_get_aave_v3_config, fake_render),
    )

    strategy_config = {
        "chain": "avalanche",
        "collateral_token": "SAVAX",
        "borrow_token": "WAVAX",
        "health_factor_target": "1.3",
        "health_factor_emergency_hard": "1.1",
    }
    session_state = {"health_factor": "1.29"}

    render_custom_dashboard(
        deployment_id="dep-123",
        strategy_config=strategy_config,
        api_client=object(),
        session_state=session_state,
    )

    assert captured["preset_args"] == ("SAVAX", "WAVAX", "avalanche")
    assert captured["deployment_id"] == "dep-123"
    assert captured["strategy_config"] is strategy_config
    assert captured["session_state"] is session_state

    config = captured["config"]
    assert config.protocol == "aave_v3"
    assert config.chain == "avalanche"
    assert config.collateral_token == "SAVAX"
    assert config.borrow_token == "WAVAX"
    assert config.safe_threshold == 1.3
    assert config.liquidation_threshold == 1.1


def test_dashboard_threshold_fallbacks(monkeypatch):
    captured = {}

    def fake_get_aave_v3_config(collateral_token, borrow_token, chain):
        return SimpleNamespace(
            protocol="aave_v3",
            chain=chain,
            collateral_token=collateral_token,
            borrow_token=borrow_token,
            safe_threshold=1.5,
            liquidation_threshold=1.0,
        )

    def fake_render(_deployment_id, _strategy_config, _session_state, config):
        captured["config"] = config

    monkeypatch.setattr(
        "dashboard.ui._load_lending_templates",
        lambda: (fake_get_aave_v3_config, fake_render),
    )

    render_custom_dashboard(
        deployment_id="dep-456",
        strategy_config={"chain": "avalanche"},
        api_client=None,
        session_state={},
    )

    config = captured["config"]
    assert config.collateral_token == "SAVAX"
    assert config.borrow_token == "WAVAX"
    assert config.safe_threshold == 1.3
    assert config.liquidation_threshold == 1.1
