"""Lending-Loop-Aave-sAVAX-WAVAX strategy."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from decimal import ROUND_DOWN, Decimal
from typing import Any

from almanak.framework.data import MarketSnapshotError, PriceUnavailableError
from almanak.framework.intents import Intent
from almanak.framework.market import MarketSnapshot
from almanak.framework.strategies import IntentStrategy, almanak_strategy

logger = logging.getLogger(__name__)


@almanak_strategy(
    name="lending_loop_aave_s_a_v_a_x_w_a_v_a_x",
    description="Aave V3 sAVAX/WAVAX health-factor-managed lending loop on Avalanche",
    version="1.0.0",
    author="Almanak",
    tags=["lending", "aave_v3", "avalanche", "health-factor"],
    supported_chains=["avalanche"],
    supported_protocols=["aave_v3"],
    intent_types=["SUPPLY", "BORROW", "REPAY", "WITHDRAW", "HOLD"],
    default_chain="avalanche",
    quote_asset="USD",
)
class LendingLoopAaveSAVAXWAVAXStrategy(IntentStrategy):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.lending_protocol = str(self.get_config("lending_protocol", "aave_v3"))
        self.collateral_token = str(self.get_config("collateral_token", "sAVAX"))
        self.borrow_token = str(self.get_config("borrow_token", "WAVAX"))

        self.hf_lower = Decimal(str(self.get_config("health_factor_lower_bound", "1.2")))
        self.hf_target = Decimal(str(self.get_config("health_factor_target", "1.3")))
        self.hf_upper = Decimal(str(self.get_config("health_factor_upper_bound", "1.4")))
        self.hf_emergency_soft = Decimal(str(self.get_config("health_factor_emergency_soft", "1.15")))
        self.hf_emergency_hard = Decimal(str(self.get_config("health_factor_emergency_hard", "1.1")))
        self.resume_threshold = Decimal(str(self.get_config("resume_threshold", "1.2")))

        self.initial_supply_pct = Decimal(
            str(self.get_config("initial_supply_pct_of_collateral_balance", "1.0"))
        )
        self.min_resulting_hf_after_borrow = Decimal(
            str(self.get_config("min_resulting_hf_after_borrow", "1.3"))
        )
        self.min_action_borrow_token = Decimal(str(self.get_config("min_action_borrow_token", "0.01")))

        self.borrow_when_hf_above_upper = bool(self.get_config("borrow_when_hf_above_upper", True))
        self.repay_when_hf_below_lower = bool(self.get_config("repay_when_hf_below_lower", True))
        self.borrow_or_repay_to_target_hf = bool(
            self.get_config("borrow_or_repay_to_target_hf", True)
        )
        self.avoid_over_repay_above_target = bool(
            self.get_config("avoid_over_repay_above_target", True)
        )
        self.suspend_new_borrows_in_emergency = bool(
            self.get_config("suspend_new_borrows_in_emergency", True)
        )
        self.repay_with_available_borrow_asset = bool(
            self.get_config("repay_with_available_borrow_asset", True)
        )

        self.force_action = str(self.get_config("force_action", "") or "").strip().lower()

        self._emergency_mode = False
        self._last_hf = Decimal("0")

    def _collateral_balance(self, market: MarketSnapshot) -> Decimal | None:
        token = str(self.collateral_token)
        candidates = [token]
        candidates.append(token.upper())
        candidates.append(token.lower())
        if token:
            candidates.append(token[0].upper() + token[1:])

        seen: set[str] = set()
        for symbol in candidates:
            if symbol in seen:
                continue
            seen.add(symbol)
            try:
                return Decimal(str(market.balance(symbol).balance))
            except (ValueError, KeyError, MarketSnapshotError):
                continue
        return None

    def decide(self, market: MarketSnapshot) -> Intent:
        if self.force_action:
            return self._forced_intent(market)

        initial_supply = self._initial_supply_intent(market)
        if initial_supply is not None:
            return initial_supply

        health = self._read_position_health(market)
        if health is None:
            return Intent.hold(reason="Position health unavailable")

        hf = Decimal(str(health.health_factor))
        debt_usd = Decimal(str(health.debt_value_usd))
        collateral_usd = Decimal(str(health.collateral_value_usd))
        self._last_hf = hf

        if hf < self.hf_emergency_hard:
            self._emergency_mode = True
        elif self._emergency_mode and hf > self.resume_threshold:
            self._emergency_mode = False

        if collateral_usd <= 0 and debt_usd <= 0:
            return Intent.hold(reason="No active lending position")

        if self._emergency_mode or hf < self.hf_emergency_soft:
            repay_intent = self._repay_to_target_intent(health, market, emergency=True)
            if repay_intent is not None:
                return repay_intent
            return Intent.hold(reason="Emergency deleverage active, no repay capacity")

        if self.repay_when_hf_below_lower and hf < self.hf_lower:
            repay_intent = self._repay_to_target_intent(health, market, emergency=False)
            if repay_intent is not None:
                return repay_intent
            return Intent.hold(reason="HF below lower bound, but no repay capacity")

        borrowing_suspended = self.suspend_new_borrows_in_emergency and hf < self.hf_emergency_soft
        if (
            self.borrow_when_hf_above_upper
            and not borrowing_suspended
            and hf > self.hf_upper
        ):
            borrow_intent = self._borrow_to_target_intent(health, market)
            if borrow_intent is not None:
                return borrow_intent
            return Intent.hold(reason="HF above upper bound, but no safe borrow capacity")

        return Intent.hold(reason="HF within policy band")

    def _forced_intent(self, market: MarketSnapshot) -> Intent:
        if self.force_action == "supply":
            intent = self._initial_supply_intent(market)
            if intent is not None:
                return intent
            return Intent.hold(reason="force_action=supply but no collateral balance")

        health = self._read_position_health(market)
        if health is None:
            return Intent.hold(reason=f"force_action={self.force_action} needs position health")

        if self.force_action == "borrow":
            intent = self._borrow_to_target_intent(health, market)
            if intent is not None:
                return intent
            return Intent.hold(reason="force_action=borrow produced no safe borrow")

        if self.force_action == "repay":
            intent = self._repay_available_intent(health, market)
            if intent is not None:
                return intent
            return Intent.hold(reason="force_action=repay produced no repay amount")

        return Intent.hold(reason=f"Unsupported force_action: {self.force_action}")

    def _initial_supply_intent(self, market: MarketSnapshot) -> Intent | None:
        collateral_balance = self._collateral_balance(market)
        if collateral_balance is None:
            return Intent.hold(reason="Collateral balance unavailable")

        if collateral_balance <= 0:
            return None

        health = self._read_position_health(market)
        if health is not None and Decimal(str(health.collateral_value_usd)) > 0:
            return None

        supply_amount = (collateral_balance * self.initial_supply_pct).quantize(
            Decimal("0.000000000000000001"), rounding=ROUND_DOWN
        )
        if supply_amount <= 0:
            return None

        return Intent.supply(
            protocol=self.lending_protocol,
            token=self.collateral_token,
            amount=supply_amount,
            use_as_collateral=True,
            chain=self.chain,
        )

    def _read_position_health(self, market: MarketSnapshot) -> Any | None:
        try:
            return market.position_health(protocol=self.lending_protocol, market_id="")
        except (ValueError, KeyError, MarketSnapshotError):
            return None

    def _target_debt_usd(self, health: Any) -> Decimal:
        debt_usd = Decimal(str(health.debt_value_usd))
        if debt_usd > 0:
            hf = Decimal(str(health.health_factor))
            liquidation_usd = hf * debt_usd
            return liquidation_usd / self.hf_target
        max_borrow_usd = Decimal(str(getattr(health, "max_borrow_usd", Decimal("0"))))
        if max_borrow_usd <= 0:
            return Decimal("0")
        return max_borrow_usd / self.hf_target

    def _borrow_to_target_intent(self, health: Any, market: MarketSnapshot) -> Intent | None:
        if not self.borrow_or_repay_to_target_hf:
            logger.info("borrow_guard blocked: borrow_or_repay_to_target_hf disabled")
            return None

        hf = Decimal(str(health.health_factor))
        debt_usd = Decimal(str(health.debt_value_usd))
        target_debt_usd = self._target_debt_usd(health)
        requested_borrow_usd = target_debt_usd - debt_usd
        if requested_borrow_usd <= 0:
            logger.info(
                "borrow_guard blocked: no target debt gap (hf=%s, debt_usd=%s, target_debt_usd=%s)",
                hf,
                debt_usd,
                target_debt_usd,
            )
            return None

        max_borrow_usd = Decimal(str(getattr(health, "max_borrow_usd", Decimal("0"))))
        available_capacity_usd = max(Decimal("0"), max_borrow_usd - debt_usd)
        borrow_usd = min(requested_borrow_usd, available_capacity_usd)
        if borrow_usd <= 0:
            logger.warning(
                "borrow_guard blocked: no available borrow capacity (hf=%s, debt_usd=%s, max_borrow_usd=%s, requested_borrow_usd=%s, available_capacity_usd=%s)",
                hf,
                debt_usd,
                max_borrow_usd,
                requested_borrow_usd,
                available_capacity_usd,
            )
            return None

        try:
            borrow_price = Decimal(str(market.price(self.borrow_token)))
        except (PriceUnavailableError, MarketSnapshotError, ValueError, KeyError):
            logger.warning(
                "borrow_guard blocked: price unavailable for %s",
                self.borrow_token,
            )
            return None
        if borrow_price <= 0:
            logger.warning(
                "borrow_guard blocked: non-positive borrow price for %s (%s)",
                self.borrow_token,
                borrow_price,
            )
            return None

        liquidation_usd = hf * debt_usd if debt_usd > 0 else max_borrow_usd
        projected_hf = liquidation_usd / (debt_usd + borrow_usd)
        if projected_hf < self.min_resulting_hf_after_borrow:
            logger.info(
                "borrow_guard blocked: projected_hf below minimum (projected_hf=%s, min_resulting_hf_after_borrow=%s, borrow_usd=%s, debt_usd=%s)",
                projected_hf,
                self.min_resulting_hf_after_borrow,
                borrow_usd,
                debt_usd,
            )
            return None

        borrow_amount = (borrow_usd / borrow_price).quantize(
            Decimal("0.000000000000000001"), rounding=ROUND_DOWN
        )
        if borrow_amount < self.min_action_borrow_token:
            logger.info(
                "borrow_guard blocked: borrow amount below minimum action size (borrow_amount=%s, min_action_borrow_token=%s, borrow_usd=%s, borrow_price=%s)",
                borrow_amount,
                self.min_action_borrow_token,
                borrow_usd,
                borrow_price,
            )
            return None

        logger.info(
            "borrow_guard pass: creating borrow intent (hf=%s, debt_usd=%s, target_debt_usd=%s, max_borrow_usd=%s, available_capacity_usd=%s, borrow_usd=%s, borrow_price=%s, borrow_amount=%s)",
            hf,
            debt_usd,
            target_debt_usd,
            max_borrow_usd,
            available_capacity_usd,
            borrow_usd,
            borrow_price,
            borrow_amount,
        )

        return Intent.borrow(
            protocol=self.lending_protocol,
            collateral_token=self.collateral_token,
            collateral_amount=Decimal("0"),
            borrow_token=self.borrow_token,
            borrow_amount=borrow_amount,
            interest_rate_mode="variable",
            chain=self.chain,
        )

    def _repay_available_intent(self, health: Any, market: MarketSnapshot) -> Intent | None:
        debt_usd = Decimal(str(health.debt_value_usd))
        if debt_usd <= 0:
            return None

        try:
            borrow_price = Decimal(str(market.price(self.borrow_token)))
            wallet_borrow_balance = Decimal(str(market.balance(self.borrow_token).balance))
        except (PriceUnavailableError, MarketSnapshotError, ValueError, KeyError):
            return None

        if borrow_price <= 0 or wallet_borrow_balance < self.min_action_borrow_token:
            return None

        debt_token_estimate = (debt_usd / borrow_price).quantize(
            Decimal("0.000000000000000001"), rounding=ROUND_DOWN
        )
        repay_amount = min(wallet_borrow_balance, debt_token_estimate)
        if repay_amount < self.min_action_borrow_token:
            return None

        return Intent.repay(
            protocol=self.lending_protocol,
            token=self.borrow_token,
            amount=repay_amount,
            repay_full=False,
            interest_rate_mode="variable",
            chain=self.chain,
        )

    def _repay_to_target_intent(
        self,
        health: Any,
        market: MarketSnapshot,
        *,
        emergency: bool,
    ) -> Intent | None:
        debt_usd = Decimal(str(health.debt_value_usd))
        if debt_usd <= 0:
            return None

        try:
            borrow_price = Decimal(str(market.price(self.borrow_token)))
        except (PriceUnavailableError, MarketSnapshotError, ValueError, KeyError):
            return None
        if borrow_price <= 0:
            return None

        target_debt_usd = self._target_debt_usd(health)
        repay_usd_needed = max(Decimal("0"), debt_usd - target_debt_usd)

        if emergency and repay_usd_needed <= 0:
            repay_usd_needed = debt_usd

        repay_amount = (repay_usd_needed / borrow_price).quantize(
            Decimal("0.000000000000000001"), rounding=ROUND_DOWN
        )

        try:
            wallet_borrow_balance = Decimal(str(market.balance(self.borrow_token).balance))
        except (ValueError, KeyError, MarketSnapshotError):
            return None

        debt_token_estimate = (debt_usd / borrow_price).quantize(
            Decimal("0.000000000000000001"), rounding=ROUND_DOWN
        )

        if self.repay_with_available_borrow_asset:
            repay_amount = min(repay_amount, wallet_borrow_balance)

        if self.avoid_over_repay_above_target and not emergency:
            repay_amount = min(repay_amount, repay_usd_needed / borrow_price)

        repay_amount = min(repay_amount, debt_token_estimate)
        if repay_amount < self.min_action_borrow_token:
            return None

        return Intent.repay(
            protocol=self.lending_protocol,
            token=self.borrow_token,
            amount=repay_amount,
            repay_full=False,
            interest_rate_mode="variable",
            chain=self.chain,
        )

    def supports_teardown(self) -> bool:
        return True

    def get_open_positions(self):
        from almanak.framework.teardown import PositionInfo, PositionType, TeardownPositionSummary

        positions: list[PositionInfo] = []
        market = self.create_market_snapshot()
        health = self._read_position_health(market)

        if health is not None:
            collateral_usd = Decimal(str(health.collateral_value_usd))
            debt_usd = Decimal(str(health.debt_value_usd))

            if debt_usd > 0:
                positions.append(
                    PositionInfo(
                        position_type=PositionType.BORROW,
                        position_id="aave_v3_wavax_borrow",
                        chain=self.chain,
                        protocol=self.lending_protocol,
                        value_usd=debt_usd,
                        details={"asset": self.borrow_token},
                    )
                )

            if collateral_usd > 0:
                positions.append(
                    PositionInfo(
                        position_type=PositionType.SUPPLY,
                        position_id="aave_v3_savax_supply",
                        chain=self.chain,
                        protocol=self.lending_protocol,
                        value_usd=collateral_usd,
                        details={"asset": self.collateral_token},
                    )
                )

        return TeardownPositionSummary(
            deployment_id=getattr(self, "deployment_id", self.STRATEGY_NAME),
            timestamp=datetime.now(UTC),
            positions=positions,
        )

    def generate_teardown_intents(self, mode=None, market=None) -> list[Intent]:
        snapshot = market if market is not None else self.create_market_snapshot()
        health = self._read_position_health(snapshot)
        if health is None:
            return []

        intents: list[Intent] = []
        debt_usd = Decimal(str(health.debt_value_usd))
        collateral_usd = Decimal(str(health.collateral_value_usd))

        if debt_usd > 0:
            intents.append(
                Intent.repay(
                    protocol=self.lending_protocol,
                    token=self.borrow_token,
                    repay_full=True,
                    interest_rate_mode="variable",
                    chain=self.chain,
                )
            )

        if collateral_usd > 0:
            intents.append(
                Intent.withdraw(
                    protocol=self.lending_protocol,
                    token=self.collateral_token,
                    withdraw_all=True,
                    chain=self.chain,
                )
            )

        return intents

    def get_persistent_state(self) -> dict[str, str]:
        return {
            "emergency_mode": str(self._emergency_mode).lower(),
            "last_hf": str(self._last_hf),
        }

    def load_persistent_state(self, state: dict[str, Any]) -> None:
        if not state:
            return
        self._emergency_mode = str(state.get("emergency_mode", "false")).lower() == "true"
        self._last_hf = Decimal(str(state.get("last_hf", "0")))

    def get_status(self) -> dict[str, Any]:
        return {
            "strategy": self.STRATEGY_NAME,
            "chain": self.chain,
            "collateral_token": self.collateral_token,
            "borrow_token": self.borrow_token,
            "emergency_mode": self._emergency_mode,
            "last_hf": str(self._last_hf),
        }
