"""Queue-level spending authorization and handoff policy.

The daily queue and task profiles share these rules.  When the queue-level
authorization switch is off, a step either runs with every spending setting
forced to its non-consuming value or is skipped without sending any input.
Unknown tasks fail closed.  Handoff helpers only allow abandoning a coffee
reward or a lost Red Vine reward when the current run provably did not spend,
finished its configured work, and another enabled queue row still follows.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from src import gift_rules

ALLOW_SPENDING_KEY = "Allow Task Spending"
SKIP_COFFEE_REWARD_KEY = "Skip Coffee Reward on Handoff"
SKIP_RED_VINE_LOSS_KEY = "Abandon Red Vine Loss Reward on Handoff"
QUEUE_OPTION_DEFAULTS = {
    ALLOW_SPENDING_KEY: False,
    SKIP_COFFEE_REWARD_KEY: False,
    SKIP_RED_VINE_LOSS_KEY: False,
}
SPENDING_UNAUTHORIZED_REASON = (
    "Queue spending is not authorized; this step was skipped without consuming anything."
)
UNSUPPORTED_SPENDING_REASON = (
    "This task has no safe no-spending mode and was skipped because queue spending is not authorized."
)

COFFEE_TARGETS = ("AutoCoffeeTask", "AutoCoffeeIdleTask")
RED_VINE_TARGET = "AutoCardGameTask"
BUILTIN_ALWAYS_CONSUMING = frozenset(("training", "coffee_topup", "consumable_topup"))
BUILTIN_PREVIEW_ONLY = frozenset(("estate",))

# Applied when a saved profile is activated and the caller did not explicitly
# ask to restore the snapshot's spending switches.  These keys mirror the
# game-resource spending controls; free claims stay untouched.
SAFE_SPENDING_DEFAULTS: dict[str, dict[str, Any]] = {
    "AutoCardGameTask": {
        "Claim Rewards": False,
        "Reward Claim Limit": 0,
        "Shop Enabled": False,
        "Refresh Shop": False,
    },
    "AutoCoffeeTask": {
        "Reward Claim Limit": 0,
        "Allow Travel Plan Refill": False,
    },
    "AutoStreetHuntTask": {
        "Claim Rewards": False,
        "Claim Limit": 0,
    },
    "AutoTrainingTask": {
        "Allow Stamina Item Use": False,
        "Training Stabilizer Limit": 0,
    },
    "AutoHotelTask": {
        "Final Reward": "Decline (Free)",
    },
    "AutoDailyTask": {
        "Allow Stamina Item Use": False,
        "Training Stabilizer Limit": 0,
        "Daily Stabilizer Limit": 0,
        ALLOW_SPENDING_KEY: False,
        SKIP_COFFEE_REWARD_KEY: False,
        SKIP_RED_VINE_LOSS_KEY: False,
    },
    "TaskProfileTask": {
        ALLOW_SPENDING_KEY: False,
    },
}


def option_enabled(config: Mapping[str, Any], key: str) -> bool:
    """Strictly read one opt-in boolean option; anything else is off."""
    return bool(isinstance(config, Mapping) and config.get(key, False) is True)


@dataclass(frozen=True)
class SpendingPlan:
    """How one queue row may run when queue spending is unauthorized."""

    runnable: bool
    overrides: Mapping[str, Any] = field(default_factory=dict)
    would_spend: bool = False
    reason: str = ""


def _override(overrides: Mapping[str, Any], key: str, value: Any) -> dict:
    result = dict(overrides)
    result[key] = value
    return result


def builtin_spending_plan(step_id: str, config: Mapping[str, Any] | None = None) -> SpendingPlan:
    config = config or {}
    if step_id in BUILTIN_ALWAYS_CONSUMING:
        return SpendingPlan(False, {}, True, UNSUPPORTED_SPENDING_REASON)
    if step_id == "gifts":
        buy = config.get(gift_rules.CONFIG_KEY_BUY, True) is True
        if buy:
            return SpendingPlan(
                True,
                {gift_rules.CONFIG_KEY_BUY: False},
                True,
                "",
            )
        return SpendingPlan(True, {}, False, "")
    return SpendingPlan(True, {}, False, "")


def task_spending_plan(task_id: str, config: Mapping[str, Any] | None = None) -> SpendingPlan:
    config = config or {}
    if task_id == "AutoCoffeeTask":
        limit = config.get("Reward Claim Limit", 0)
        refill = config.get("Allow Travel Plan Refill", False) is True
        would_spend = (isinstance(limit, int) and not isinstance(limit, bool) and limit > 0) or refill
        return SpendingPlan(
            True,
            {"Reward Claim Limit": 0, "Allow Travel Plan Refill": False},
            would_spend,
            "",
        )
    if task_id == "AutoCoffeeIdleTask":
        return SpendingPlan(False, {}, True, UNSUPPORTED_SPENDING_REASON)
    if task_id == "AutoTrainingTask":
        return SpendingPlan(False, {}, True, UNSUPPORTED_SPENDING_REASON)
    if task_id == "AutoHotelTask":
        return SpendingPlan(False, {}, True, UNSUPPORTED_SPENDING_REASON)
    if task_id == "AutoCardGameTask":
        limit = config.get("Reward Claim Limit", 0)
        claims = config.get("Claim Rewards", True) is True and (
            not isinstance(limit, int) or isinstance(limit, bool) or limit > 0
        )
        shop = config.get("Shop Enabled", True) is True
        refresh = config.get("Refresh Shop", True) is True
        return SpendingPlan(
            True,
            {
                "Claim Rewards": False,
                "Reward Claim Limit": 0,
                "Shop Enabled": False,
                "Refresh Shop": False,
                "Finale Mode": "Tally",
            },
            bool(claims or shop or refresh),
            "",
        )
    if task_id == "AutoStreetHuntTask":
        claims = config.get("Claim Rewards", False) is True
        return SpendingPlan(
            True,
            {"Claim Rewards": False, "Claim Limit": 0},
            claims,
            "",
        )
    if task_id == "AutoDailyTask":
        would_spend = any(
            config.get(key) is True
            for key in (
                "Run Auto Training",
                "Top Up Activity with Coffee",
                "Top Up Activity with Consumable",
            )
        ) or config.get(gift_rules.CONFIG_KEY_BUY, True) is True
        return SpendingPlan(
            True,
            {
                ALLOW_SPENDING_KEY: False,
                SKIP_COFFEE_REWARD_KEY: False,
                SKIP_RED_VINE_LOSS_KEY: False,
            },
            would_spend,
            "",
        )
    if task_id in ("AutoBountyTask", "AutoEstateTask"):
        return SpendingPlan(True, {}, False, "")
    if task_id in ("AutoNewspaperTask", "AutoTradePortTask"):
        return SpendingPlan(True, {}, False, "")
    return SpendingPlan(False, {}, False, UNSUPPORTED_SPENDING_REASON)


def row_spending_plan(row: Mapping[str, Any], config: Mapping[str, Any] | None) -> SpendingPlan:
    if row.get("kind") == "builtin":
        return builtin_spending_plan(str(row.get("target", "")), config)
    return task_spending_plan(str(row.get("target", "")), config)


def daily_item_overrides(saved: Mapping[str, Any]) -> dict[str, int]:
    """A partial or older snapshot cannot borrow a bottle allowance from the live task."""
    required = (ALLOW_SPENDING_KEY, "Read Only (No Claim)", "Allow Stamina Item Use",
                "Training Stabilizer Limit", "Daily Stabilizer Limit")
    return {} if all(key in saved for key in required) else {"Daily Stabilizer Limit": 0}


def safe_spending_overrides(task_name: str, defaults: Mapping[str, Any]) -> dict[str, Any]:
    """Only keep safe-override keys that the task actually declares."""
    return {
        key: value
        for key, value in SAFE_SPENDING_DEFAULTS.get(task_name, {}).items()
        if key in defaults
    }


@dataclass(frozen=True)
class QueueHandoff:
    """Facts available when a completed manual row hands control to the queue."""

    target: str
    has_later: bool = False
    allow_spending: bool = False
    skip_coffee_reward: bool = False
    skip_red_vine_loss: bool = False
    child_succeeded: bool = False
    child_reason: str = ""
    child_config: Mapping[str, Any] = field(default_factory=dict)
    child_rounds_confirmed: bool | None = None
    loss_confirmed: bool = False


def coffee_reward_skip_allowed(context: QueueHandoff | None) -> bool:
    if context is None or not context.skip_coffee_reward:
        return False
    if context.target != "AutoCoffeeTask":
        # Auto Coffee Idle always claims; it can never prove a no-consumption run.
        return False
    if not context.has_later or not context.child_succeeded:
        return False
    config = context.child_config if isinstance(context.child_config, Mapping) else {}
    limit = config.get("Reward Claim Limit", 0)
    if isinstance(limit, bool) or not isinstance(limit, int) or limit != 0:
        return False
    if config.get("Allow Travel Plan Refill", False) is True:
        return False
    if context.child_rounds_confirmed is not True:
        return False
    return True


def red_vine_loss_skip_allowed(context: QueueHandoff | None) -> bool:
    if context is None or not context.skip_red_vine_loss:
        return False
    if context.target != RED_VINE_TARGET:
        return False
    if not context.has_later or context.child_succeeded or not context.loss_confirmed:
        return False
    config = context.child_config if isinstance(context.child_config, Mapping) else {}
    if config.get("Claim Rewards", True) is True:
        limit = config.get("Reward Claim Limit", 0)
        if not isinstance(limit, int) or isinstance(limit, bool) or limit > 0:
            return False
    return True
