"""Persistent, ordered rows for the Daily Automation task queue.

The queue mixes the built-in daily reward steps with a small, explicit
allow-list of standalone manual tasks.  This module is deliberately free of
Qt, ok-script and device imports so the UI and the runner validate the same
data.  Existing installations are migrated in memory from the legacy
``Daily Plan Order`` and per-step switches on first read.  Reading never writes
the configuration; only an explicit ``save_rows`` persists the new queue.
"""
from __future__ import annotations

from dataclasses import dataclass
import copy
import logging

from src.daily_plan import DAILY_STEPS, STEP_BY_ID, legacy_bool, migrate_plan, normalize_order, ORDER_KEY

QUEUE_KEY = "Daily Task Queue"
QUEUE_VERSION_KEY = "Daily Task Queue Version"
QUEUE_VERSION = 1
INCOMPLETE_SAVE = "Daily Task Queue has rows but no saved version."
SAVE_REJECTED = "The daily queue settings were rejected."
SAVE_FAILED = "The daily queue file could not be saved."
BUILTIN_PREFIX = "builtin:"
TASK_PREFIX = "task:"
_ROW_FIELDS = {"key", "kind", "target", "enabled"}


@dataclass(frozen=True)
class TaskOption:
    """A manually runnable task that the queue may instantiate."""

    task_id: str
    title_zh: str
    title_en: str

    @property
    def key(self) -> str:
        return TASK_PREFIX + self.task_id


# Manual tasks with a verified run/exit boundary.  Every one of them is
# followed by exactly one bounded handoff attempt in the queue runtime; tasks
# whose final page is not a shared resting page use their own page-verified
# adapter in ``src.daily_queue_exit`` and never send guessed input.
TASK_OPTIONS = (
    TaskOption("AutoCoffeeTask", "咖啡工坊", "Coffee Workshop"),
    TaskOption("AutoCoffeeIdleTask", "速清空闲行程", "Coffee Idle Cleanup"),
    TaskOption("AutoTrainingTask", "自动历练", "Auto Training"),
    TaskOption("AutoCardGameTask", "红藤卡牌", "Redvine Card Game"),
    TaskOption("AutoHotelTask", "希尔伯特旅馆", "Hilbert Hotel"),
    TaskOption("AutoBountyTask", "自动悬赏", "Auto Bounty"),
    TaskOption("AutoStreetHuntTask", "自动刷狼人", "Auto Street Hunt"),
    TaskOption("AutoEstateTask", "城市地产收益", "City Estate Income"),
)
TASK_BY_ID = {option.task_id: option for option in TASK_OPTIONS}


def builtin_row(step_id: str, enabled: bool = True) -> dict:
    if step_id not in STEP_BY_ID:
        raise ValueError(f"unknown daily step: {step_id!r}")
    if type(enabled) is not bool:
        raise ValueError("enabled must be a boolean")
    return {"key": BUILTIN_PREFIX + step_id, "kind": "builtin",
            "target": step_id, "enabled": enabled}


def task_row(task_id: str, enabled: bool = True) -> dict:
    if task_id not in TASK_BY_ID:
        raise ValueError(f"unsupported queue task: {task_id!r}")
    if type(enabled) is not bool:
        raise ValueError("enabled must be a boolean")
    return {"key": TASK_PREFIX + task_id, "kind": "task",
            "target": task_id, "enabled": enabled}


def _legacy_rows(config) -> list[dict]:
    # Preview the same migration as AutoDailyTask.run without persisting it
    # when opening the page or exporting a profile.
    config = dict(config)
    migrate_plan(config)
    order = normalize_order(config.get(ORDER_KEY))
    return [builtin_row(step.id, legacy_bool(config.get(step.config_key, step.default_enabled),
                                            step.config_key))
            for step in (STEP_BY_ID[step_id] for step_id in order)]


def state_key(row: dict) -> str:
    """Stable row identity, and the suffix used for per-row progress info.

    This is **not** itself an info dictionary key.  The runtime publishes
    ``step_state_key(state_key(row))`` for progress and
    ``step_reason_key(state_key(row))`` for its reason.  Built-in rows thus
    keep historical ``Daily Plan State: <step_id>`` entries; tasks use
    ``Daily Plan State: task:<TaskId>``.
    """
    return row["target"] if row["kind"] == "builtin" else row["key"]


def normalize_rows(value, *, config=None) -> list[dict]:
    """Validate a persisted queue and return fresh dicts; raise ``ValueError``.

    Rows have exactly ``key``, ``kind``, ``target`` and a real boolean
    ``enabled``.  Unknown targets, mismatched keys, duplicate rows and loose
    truthy values are rejected instead of guessed.  ``config`` is accepted
    only for callers of the earlier draft; validation never mutates it.
    """
    if type(value) not in (list, tuple):
        raise ValueError("daily queue must be a list")
    rows, seen = [], set()
    for item in value:
        if type(item) is not dict:
            raise ValueError("queue row must be an object")
        if set(item) != _ROW_FIELDS:
            raise ValueError("queue row must contain only key, kind, target and enabled")
        kind, target, key, enabled = item["kind"], item["target"], item["key"], item["enabled"]
        if type(enabled) is not bool:
            raise ValueError(f"queue row enabled must be a boolean: {key!r}")
        if type(target) is not str or type(key) is not str:
            raise ValueError("queue row key and target must be strings")
        if kind == "builtin" and target in STEP_BY_ID:
            row = builtin_row(target, enabled)
        elif kind == "task" and target in TASK_BY_ID:
            row = task_row(target, enabled)
        else:
            raise ValueError(f"unsupported queue row: {kind!r}/{target!r}")
        if key != row["key"]:
            raise ValueError(f"queue row key does not match its target: {key!r}")
        if row["key"] in seen:
            raise ValueError(f"duplicate queue row: {row['key']}")
        seen.add(row["key"])
        rows.append(row)
    return rows


def _upgrade_saved_activity(rows):
    """Split the former combined activity row as in daily_plan.upgrade_order.

    A saved queue can omit or reorder steps. Preserve its exact selection
    and let normalize_rows reject collisions with either existing child.
    """
    if type(rows) not in (list, tuple):
        return rows
    result = []
    for row in rows:
        if (type(row) is dict and set(row) == _ROW_FIELDS and row["kind"] == "builtin"
                and row["target"] == "activity" and row["key"] == BUILTIN_PREFIX + "activity"):
            result.append(builtin_row("signin", row["enabled"]))
            result.append(builtin_row("forecast", row["enabled"]))
        else:
            result.append(row)
    return result


def load_rows(config) -> tuple[list[dict], str]:
    """Return ``(rows, error)``.  Version 0 is migrated from the legacy plan."""
    raw_version = config.get(QUEUE_VERSION_KEY, 0)
    if type(raw_version) is bool or not isinstance(raw_version, (int, str)):
        return [], "Daily Task Queue Version is invalid."
    try:
        version = int(raw_version)
    except (TypeError, ValueError):
        return [], "Daily Task Queue Version is invalid."
    if version < 0:
        return [], "Daily Task Queue Version is invalid."
    if version == 0:
        # Older releases wrote rows first. An interrupted first save must
        # not silently dispatch a different selection from legacy switches.
        if config.get(QUEUE_KEY):
            return [], INCOMPLETE_SAVE
        try:
            return _legacy_rows(config), ""
        except ValueError as exc:
            return [], str(exc)
    if version > QUEUE_VERSION:
        return [], "Daily Task Queue was saved by a newer version."
    try:
        saved = copy.deepcopy(config.get(QUEUE_KEY, []))
        return normalize_rows(_upgrade_saved_activity(saved)), ""
    except ValueError as exc:
        return [], str(exc)


def has_queue_storage(config) -> bool:
    """Distinguish a file-backed Config from CLI overrides carrying only a path."""
    return bool(getattr(config, "config_file", None)) and callable(getattr(config, "validate", None))


def save_rows(config, rows) -> str | None:
    """Persist the selection and its version together, including an empty queue."""
    try:
        clean = normalize_rows(rows)
    except ValueError as exc:
        return str(exc)
    if has_queue_storage(config):
        # Config.__setitem__ saves one key at a time and hides write failures.
        # Validate both fields, then publish the same snapshot on disk and in
        # memory. Neither an old selection nor legacy defaults are intermediate.
        from src.config_guard import atomic_write_json

        update = {QUEUE_KEY: clean, QUEUE_VERSION_KEY: QUEUE_VERSION}
        for key, value in update.items():
            if not config.validate(key, value):
                logging.getLogger(__name__).warning("Queue setting refused: %s", key)
                return SAVE_REJECTED
        try:
            atomic_write_json(config.config_file, {**config, **update})
        except (OSError, TypeError, ValueError) as exc:
            logging.getLogger(__name__).warning("Daily queue save failed: %s", type(exc).__name__)
            return SAVE_FAILED
        config.update(update)
        return None
    config[QUEUE_KEY] = clean
    config[QUEUE_VERSION_KEY] = QUEUE_VERSION
    return None


def add_task(rows, task_id: str) -> list[dict]:
    """Append an enabled task row; adding an existing task is a no-op."""
    result = copy.deepcopy(list(rows))
    key = TASK_PREFIX + task_id
    if not any(row["key"] == key for row in result):
        result.append(task_row(task_id))
    return result


def add_builtin(rows, step_id: str) -> list[dict]:
    """Append an enabled built-in row when removed; an existing row is kept."""
    result = copy.deepcopy(list(rows))
    key = BUILTIN_PREFIX + step_id
    if not any(row["key"] == key for row in result):
        result.append(builtin_row(step_id))
    return result


def remove_row(rows, key: str) -> list[dict]:
    return [copy.deepcopy(row) for row in rows if row["key"] != key]


def set_enabled(rows, key: str, enabled: bool) -> list[dict]:
    if type(enabled) is not bool:
        raise ValueError("enabled must be a boolean")
    result = copy.deepcopy(list(rows))
    for row in result:
        if row["key"] == key:
            row["enabled"] = enabled
    return result


def shift_row(rows, key: str, offset: int) -> list[dict]:
    """Move one row by ``offset`` positions, preserving all other rows."""
    if type(offset) is not int:
        raise ValueError("offset must be an integer")
    result = copy.deepcopy(list(rows))
    index = next((i for i, row in enumerate(result) if row["key"] == key), None)
    if index is None:
        return result
    target = max(0, min(len(result) - 1, index + offset))
    if target != index:
        result.insert(target, result.pop(index))
    return result


# Explicit read name shared with the UI.  The tuple layout is identical to
# load_rows: (fresh rows, error text).  Neither function mutates the config.
read_rows = load_rows
