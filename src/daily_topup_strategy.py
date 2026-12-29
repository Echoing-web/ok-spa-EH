"""Pure planning for filling daily activity from available free/owned paths.

The planner never clicks or consumes anything.  It combines the current
activity score, the next activity reward thresholds, the remaining budget and
today's unfinished tasks into a bounded, prioritized list of actions.  Callers
must still enforce authorization, the pending-charge ledger and every receipt
check before dispatching a click.

Peak coffee fills activity by spending idle-schedule points (行程).  One share
costs two points; daily-activity top-up accepts 10-30 points in one shift.
When the remaining activity or the budget is lower than the full 30 points,
the planner lowers the displayed share count in 2-point steps down to the
minimum of 10, or reports that no safe action is available.
"""
from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType

ACTIVITY_THRESHOLDS = (20, 40, 60, 80, 100)
ACTIVITY_GOAL = 100
PEAK_MIN_COST = 10
PEAK_MAX_COST = 30
PEAK_COST_PER_SHARE = 2
DEFAULT_PATH_PRIORITY = ("consumable", "coffee", "training")
DEFAULT_PATH_LIMITS = MappingProxyType({"consumable": 1, "coffee": 1, "training": 1})
DEFAULT_PATH_GAINS = MappingProxyType({"consumable": 10, "coffee": None, "training": 20})
KNOWN_PATHS = frozenset(DEFAULT_PATH_PRIORITY)


def _valid_count(value, upper=None):
    return (type(value) is int and value >= 0
            and (upper is None or value <= upper))


@dataclass(frozen=True)
class TopupAction:
    path: str
    limit: int
    expected_gain: int
    target_cost: int | None = None


@dataclass(frozen=True)
class TopupPlan:
    outcome: str  # ready | complete | unavailable | unknown
    remaining: int
    thresholds: tuple[int, ...]
    actions: tuple[TopupAction, ...] = ()
    reasons: tuple[str, ...] = ()

    def action_for(self, path):
        for action in self.actions:
            if action.path == path:
                return action
        return None

    @property
    def target_cost(self):
        action = self.action_for("coffee")
        return action.target_cost if action is not None else None


def _coffee_target(remaining, *, budget, idle_balance, reserve):
    """Return an even 10-30 point cost, or ``(None, reason)``."""
    allowed = min(PEAK_MAX_COST, budget)
    if idle_balance is not None:
        if type(idle_balance) is not int or idle_balance < 0:
            return None, "coffee_balance_unknown"
        if type(reserve) is not int or reserve < 0:
            return None, "coffee_reserve_unknown"
        allowed = min(allowed, idle_balance - reserve)
    allowed -= allowed % PEAK_COST_PER_SHARE
    if allowed < PEAK_MIN_COST:
        return None, "coffee_budget_insufficient"
    desired = min(PEAK_MAX_COST, max(PEAK_MIN_COST, remaining))
    desired += desired % PEAK_COST_PER_SHARE
    target = min(desired, allowed)
    if target < PEAK_MIN_COST:
        return None, "coffee_budget_insufficient"
    return target, ""


def plan_activity_topup(
    *,
    score,
    energy,
    leisure,
    item,
    goal=ACTIVITY_GOAL,
    budget=PEAK_MAX_COST,
    path_priority=DEFAULT_PATH_PRIORITY,
    path_limits=None,
    path_gains=None,
    authorized=(),
    training_available=False,
    idle_balance=None,
    reserve=0,
):
    """Build a fail-closed top-up plan for one fresh activity reading.

    ``authorized`` lists the path names the caller has explicitly enabled.
    Unknown readings for an authorized path make the whole plan ``unknown``
    rather than guessing.  ``budget`` is the maximum idle-schedule cost for
    the single Peak shift (capped at 30); ``reserve`` is kept unspent.
    """
    if not _valid_count(goal, ACTIVITY_GOAL) or goal < 1:
        return TopupPlan("unknown", 0, (), reasons=("bad_goal",))
    if not _valid_count(score, ACTIVITY_GOAL):
        return TopupPlan("unknown", 0, (), reasons=("score_unknown",))
    if not _valid_count(energy):
        return TopupPlan("unknown", 0, (), reasons=("energy_unknown",))
    if not _valid_count(budget):
        return TopupPlan("unknown", 0, (), reasons=("budget_unknown",))
    if type(reserve) is not int or reserve < 0:
        return TopupPlan("unknown", 0, (), reasons=("reserve_unknown",))
    remaining = max(0, goal - score)
    thresholds = tuple(t for t in ACTIVITY_THRESHOLDS if score < t <= goal)
    if remaining == 0:
        return TopupPlan("complete", 0, ())

    try:
        priorities = tuple(str(name) for name in path_priority)
    except TypeError:
        return TopupPlan("unknown", remaining, thresholds, reasons=("bad_priority",))
    if any(name not in KNOWN_PATHS for name in priorities):
        return TopupPlan("unknown", remaining, thresholds, reasons=("bad_priority",))
    limits = dict(DEFAULT_PATH_LIMITS)
    limits.update(path_limits or {})
    if any(not _valid_count(value) for value in limits.values()):
        return TopupPlan("unknown", remaining, thresholds, reasons=("bad_limit",))
    gains = dict(DEFAULT_PATH_GAINS)
    gains.update(path_gains or {})
    allowed_paths = set(authorized or ())
    actions = []
    reasons = []
    left = remaining

    def _unknown_if_required(path, value, reason):
        if path in allowed_paths and value is None:
            return reason
        return ""

    for path in priorities:
        if limits.get(path, 0) <= 0:
            reasons.append(f"{path}_limit_zero")
            continue
        if path not in allowed_paths:
            reasons.append(f"{path}_disabled")
            continue
        if left <= 0:
            break
        if path == "consumable":
            error = _unknown_if_required(path, item, "item_unknown")
            if error:
                return TopupPlan("unknown", remaining, thresholds, reasons=(error,))
            if energy >= 150:
                reasons.append("energy_task_done")
                continue
            if not _valid_count(item):
                return TopupPlan("unknown", remaining, thresholds, reasons=("item_unknown",))
            if item >= 1:
                reasons.append("item_task_done")
                continue
            gain = gains.get("consumable")
            if not _valid_count(gain, ACTIVITY_GOAL) or gain < 1:
                return TopupPlan("unknown", remaining, thresholds, reasons=("item_gain_unknown",))
            gain = min(gain, left)
            actions.append(TopupAction("consumable", limits[path], gain))
            left -= gain
            continue
        if path == "coffee":
            error = _unknown_if_required(path, leisure, "leisure_unknown")
            if error:
                return TopupPlan("unknown", remaining, thresholds, reasons=(error,))
            if energy >= 150:
                reasons.append("energy_task_done")
                continue
            if not _valid_count(leisure):
                return TopupPlan("unknown", remaining, thresholds, reasons=("leisure_unknown",))
            if leisure >= 10:
                reasons.append("leisure_task_done")
                continue
            target, why = _coffee_target(
                left, budget=budget, idle_balance=idle_balance, reserve=reserve)
            if target is None:
                reasons.append(why)
                continue
            gain = min(target, left)
            actions.append(TopupAction("coffee", limits[path], gain, target_cost=target))
            left -= gain
            continue
        if path == "training":
            if energy >= 150:
                reasons.append("energy_task_done")
                continue
            if not training_available:
                reasons.append("training_unavailable")
                continue
            gain = gains.get("training")
            if not _valid_count(gain, ACTIVITY_GOAL) or gain < 1:
                return TopupPlan("unknown", remaining, thresholds, reasons=("training_gain_unknown",))
            gain = min(gain, left)
            actions.append(TopupAction("training", limits[path], gain))
            left -= gain
            continue

    if actions:
        return TopupPlan("ready", remaining, thresholds, tuple(actions), tuple(reasons))
    if any(reason.endswith("_unknown") for reason in reasons):
        return TopupPlan("unknown", remaining, thresholds, reasons=tuple(reasons))
    return TopupPlan("unavailable", remaining, thresholds, reasons=tuple(reasons))


__all__ = [
    "ACTIVITY_GOAL",
    "ACTIVITY_THRESHOLDS",
    "DEFAULT_PATH_GAINS",
    "DEFAULT_PATH_LIMITS",
    "DEFAULT_PATH_PRIORITY",
    "KNOWN_PATHS",
    "PEAK_COST_PER_SHARE",
    "PEAK_MAX_COST",
    "PEAK_MIN_COST",
    "TopupAction",
    "TopupPlan",
    "plan_activity_topup",
]
