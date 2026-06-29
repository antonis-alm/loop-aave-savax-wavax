"""Dashboard UI for Lending-Loop-Aave-sAVAX-WAVAX."""

from __future__ import annotations

from decimal import Decimal
from typing import Any


def _as_float(value: Any, default: float) -> float:
    try:
        return float(Decimal(str(value)))
    except Exception:  # noqa: BLE001
        return default


def _load_lending_templates() -> tuple[Any, Any]:
    from almanak.framework.dashboard.templates import get_aave_v3_config, render_lending_dashboard

    return get_aave_v3_config, render_lending_dashboard


def render_custom_dashboard(
    deployment_id: str,
    strategy_config: dict[str, Any],
    api_client: Any,
    session_state: dict[str, Any],
) -> None:
    del api_client

    get_aave_v3_config, render_lending_dashboard = _load_lending_templates()

    config = get_aave_v3_config(
        collateral_token=str(strategy_config.get("collateral_token", "SAVAX")),
        borrow_token=str(strategy_config.get("borrow_token", "WAVAX")),
        chain=str(strategy_config.get("chain", "avalanche")),
    )
    config.safe_threshold = _as_float(strategy_config.get("health_factor_target"), 1.3)
    config.liquidation_threshold = _as_float(
        strategy_config.get("health_factor_emergency_hard"),
        1.1,
    )

    render_lending_dashboard(deployment_id, strategy_config, session_state, config)
