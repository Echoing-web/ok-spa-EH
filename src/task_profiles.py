"""Ordered task plans with cycles, a resource ledger and portable presets.

Checkpoints contain no task settings or account data.  Task settings are only
exported through an explicit whitelist and never include paths or secrets.
"""
import hashlib
import json
import os
import re
import time
from pathlib import Path
from tempfile import NamedTemporaryFile

from src import daily_queue


TASKS = {"estate": "AutoEstateTask", "daily": "AutoDailyTask", "training": "AutoTrainingTask",
         "redvine": "AutoCardGameTask", "coffee": "AutoCoffeeTask"}
CYCLE_DEFAULTS = {"repeat": 1, "interval": 0, "cooldown": 0, "weekdays": []}
CYCLE_LIMITS = {"repeat": (1, 99), "interval": (0, 86400), "cooldown": (0, 86400)}
CYCLE_KEYS = {
    "repeat": "Profile Repeat",
    "interval": "Profile Interval (s)",
    "cooldown": "Profile Cooldown (s)",
    "weekdays": "Profile Weekdays",
}
EXPORT_FORMAT = "ok-spa-task-profiles"
EXPORT_VERSION = 1
PROFILE_LIBRARY_KEY = "_Profile Library"
PROFILE_LIBRARY_VERSION = 1
SELECTED_NAMED_PROFILE_KEY = "Selected Named Profile"
PROFILE_NAME_MAX_LENGTH = 32
SNAPSHOT_TASKS = (
    "AutoEstateTask", "AutoDailyTask", "AutoTrainingTask",
    "AutoCardGameTask", "AutoCoffeeTask", "AutoCoffeeIdleTask",
    "AutoHotelTask", "AutoBountyTask", "AutoStreetHuntTask",
    "AutoNewspaperTask", "AutoTradePortTask",
)
_SAFE_QUEUE_SETTING_KEYS = frozenset((
    "Allow Task Spending",
    "Skip Coffee Reward on Handoff",
    "Abandon Red Vine Loss Reward on Handoff",
))
_INTERNAL_SETTING_KEYS = frozenset(("Daily Task Queue", "Daily Task Queue Version"))
_SENSITIVE_KEY_RE = re.compile(
    r"(?i)(path|folder|dir|token|secret|password|passwd|account|uid|phone|"
    r"cookie|url|webhook|proxy|credential|auth|login|session|email|license|"
    r"mirror|key)"
)
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_UID_RE = re.compile(r"(?i)(?:uid|账号|账户)\s*[:：]?\s*\d{4,}")
_MISSING = object()



class ProfileError(RuntimeError):
    pass


def validate_profile_name(name):
    """Return a trimmed 1-32 character profile name without control chars."""
    if not isinstance(name, str):
        raise ProfileError("A profile name must be text.")
    value = name.strip()
    if not value or len(value) > PROFILE_NAME_MAX_LENGTH:
        raise ProfileError(
            f"A profile name must contain 1 to {PROFILE_NAME_MAX_LENGTH} characters."
        )
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ProfileError("A profile name cannot contain control characters.")
    return value


def _normalize_steps(value):
    if isinstance(value, str):
        steps = parse_plan(value)
    elif isinstance(value, (list, tuple)) and all(isinstance(item, str) for item in value):
        steps = parse_plan(",".join(value))
    else:
        raise ProfileError("Profile steps must be a list of supported task names.")
    if not steps:
        raise ProfileError("A profile needs at least one step.")
    return list(steps)


def _portable_task_settings(tasks):
    task_settings = {}
    for name, task in sorted((tasks or {}).items()):
        if name not in SNAPSHOT_TASKS:
            continue
        defaults = dict(getattr(task, "default_config", {}) or {})
        values = dict(getattr(task, "config", {}) or {})
        portable = {}
        for key in sorted(defaults):
            if key.startswith("_") or key not in values or key in _INTERNAL_SETTING_KEYS:
                continue
            if _SENSITIVE_KEY_RE.search(str(key)):
                continue
            value = values[key]
            if _portable_value(value):
                portable[key] = _clean_value(value)
        if portable:
            task_settings[name] = portable
    return task_settings


def _validate_task_settings(raw_tasks, defaults_by_task, validator=None):
    if raw_tasks is None:
        raw_tasks = {}
    if not isinstance(raw_tasks, dict):
        raise ProfileError("The task settings have an invalid shape.")
    task_updates = {}
    for task_name, values in raw_tasks.items():
        if task_name not in SNAPSHOT_TASKS or task_name not in (defaults_by_task or {}):
            raise ProfileError(f"The profile file names an unknown task: {task_name}.")
        if not isinstance(values, dict):
            raise ProfileError(f"The settings for {task_name} have an invalid shape.")
        defaults = defaults_by_task[task_name]
        checked = {}
        for key, value in values.items():
            if (not isinstance(key, str) or key.startswith("_")
                    or key not in defaults or key in _INTERNAL_SETTING_KEYS
                    or _SENSITIVE_KEY_RE.search(key)):
                raise ProfileError(f"{task_name} carries a setting that cannot be imported: {key}.")
            if not _portable_value(value) or not _valid_task_value(defaults[key], value):
                raise ProfileError(f"The {key} setting of {task_name} has the wrong type or content.")
            if callable(validator):
                problem = validator(task_name, key, value)
                if problem:
                    raise ProfileError(f"The {key} setting of {task_name} is invalid: {problem}.")
            checked[key] = _clean_value(value)
        task_updates[task_name] = checked
    return task_updates


def _validate_daily_queue_snapshot(value, *, allow_none=True):
    if value is None and allow_none:
        return None
    if not isinstance(value, dict) or set(value) != {"rows"}:
        raise ProfileError("The daily queue snapshot must contain only rows.")
    try:
        rows = daily_queue.normalize_rows(value["rows"])
    except ValueError as exc:
        raise ProfileError(f"The daily queue snapshot is invalid: {exc}") from exc
    return {"rows": rows}


def validate_profile_entry(entry, defaults_by_task=None, validator=None):
    if not isinstance(entry, dict):
        raise ProfileError("A profile must be an object.")
    if not {"steps", "cycles", "task_settings"} <= set(entry):
        raise ProfileError("A profile is missing steps, cycles or task settings.")
    if not set(entry) <= {"steps", "cycles", "task_settings", "daily_queue"}:
        raise ProfileError("A profile contains unsupported fields.")
    steps = _normalize_steps(entry["steps"])
    cycles = cycle_settings(entry["cycles"])
    if defaults_by_task is not None:
        task_settings = _validate_task_settings(
            entry["task_settings"], defaults_by_task, validator)
    else:
        raw = entry["task_settings"]
        if not isinstance(raw, dict):
            raise ProfileError("The task settings have an invalid shape.")
        for task_name, values in raw.items():
            if task_name not in SNAPSHOT_TASKS or not isinstance(values, dict):
                raise ProfileError(f"The profile names an unknown task: {task_name}.")
            for key, value in values.items():
                if (not isinstance(key, str) or key.startswith("_")
                        or _SENSITIVE_KEY_RE.search(key) or not _portable_value(value)):
                    raise ProfileError(
                        f"{task_name} carries a setting that cannot be exported: {key}.")
        task_settings = {
            name: {key: _clean_value(value) for key, value in values.items()}
            for name, values in raw.items()
        }
    result = {"steps": steps, "cycles": cycles, "task_settings": task_settings}
    snapshot = _validate_daily_queue_snapshot(entry.get("daily_queue"))
    if snapshot is not None:
        result["daily_queue"] = snapshot
    return result


def validate_profile_library(value, defaults_by_task=None, validator=None):
    if value is None:
        return {"version": PROFILE_LIBRARY_VERSION, "profiles": {}}
    if not isinstance(value, dict) or set(value) != {"version", "profiles"}:
        raise ProfileError("The profile library has an invalid shape.")
    version = value["version"]
    if type(version) is not int or version != PROFILE_LIBRARY_VERSION:
        raise ProfileError("The profile library version is unsupported.")
    profiles = value["profiles"]
    if not isinstance(profiles, dict):
        raise ProfileError("The profile library profiles must be an object.")
    clean = {}
    for raw_name, entry in profiles.items():
        name = validate_profile_name(raw_name)
        if name in clean:
            raise ProfileError(f"Duplicate profile name: {name}.")
        clean[name] = validate_profile_entry(entry, defaults_by_task, validator)
    return {"version": PROFILE_LIBRARY_VERSION, "profiles": clean}


def capture_profile(name, *, plan_text, cycles_source, tasks=None, daily_task=None):
    """Build one portable named-profile snapshot from live settings."""
    name = validate_profile_name(name)
    steps = list(parse_plan(plan_text))
    cycles = cycle_settings(cycles_source or {})
    entry = {
        "steps": steps,
        "cycles": cycles,
        "task_settings": _portable_task_settings(tasks),
    }
    if daily_task is not None:
        try:
            rows, error = daily_queue.load_rows(daily_task.config)
        except Exception as exc:
            raise ProfileError(f"The daily queue could not be read: {exc}") from exc
        if error:
            raise ProfileError(f"The daily queue could not be saved into the profile: {error}")
        entry["daily_queue"] = {"rows": rows}
    # Re-validate the captured value so capture can never persist a bad snapshot.
    return validate_profile_entry(entry)


def parse_plan(text):
    steps = tuple(part.strip() for part in str(text).split(","))
    if len(set(steps)) != len(steps) or any(step not in TASKS for step in steps):
        raise ProfileError("Use supported task names only, without duplicates.")
    if any(step in ("coffee", "redvine") for step in steps[:-1]):
        raise ProfileError("Coffee or Card Game must be the last step.")
    return steps


def parse_weekdays(value):
    """Accept a comma-separated list of 1-7 (Monday-Sunday), or an empty value."""
    if isinstance(value, (list, tuple)):
        parts = [str(item).strip() for item in value]
    else:
        raw = str(value or "").strip()
        parts = [] if not raw else [part.strip() for part in raw.split(",")]
    if not parts:
        return ()
    if any(not re.fullmatch(r"[1-7]", part) for part in parts):
        raise ProfileError("Weekdays must be 1-7 (Monday-Sunday), separated by commas.")
    return tuple(sorted({int(part) for part in parts}))


def cycle_settings(values):
    """Validate cycle settings from a config dict or already-mapped dict."""
    source = {}
    for key, config_key in CYCLE_KEYS.items():
        if key in values:
            source[key] = values[key]
        elif config_key in values:
            source[key] = values[config_key]
        else:
            source[key] = CYCLE_DEFAULTS[key]
    out = {}
    for key, (low, high) in CYCLE_LIMITS.items():
        value = source[key]
        if type(value) is not int or not low <= value <= high:
            raise ProfileError(f"{key} must be an integer between {low} and {high}.")
        out[key] = value
    out["weekdays"] = list(parse_weekdays(source["weekdays"]))
    return out


def _signature(profile, steps, settings, cycles):
    payload = [profile, steps, settings]
    if cycles != CYCLE_DEFAULTS:
        payload.append(cycles)
    raw = json.dumps(payload, sort_keys=True, allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def save(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as f:
        json.dump(state, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


def execute(path: Path, profile, steps, settings, action, ready, run_step, *,
            cycles=None, sleep=None, weekday=None, ledger=None, resource_for_step=None):
    """An interrupted step may have spent resources. Never replay it on resume."""
    cycles = cycle_settings(cycles or {})
    repeat = cycles["repeat"]
    total = len(steps) * repeat
    signature = _signature(profile, steps, settings, cycles)
    state = {"plan": signature, "next": 0, "pending": False, "done": False}
    unfinished = False
    if path.exists():
        try:
            old = json.loads(path.read_text("utf-8"))
        except (ValueError, OSError) as exc:
            raise ProfileError("The saved progress cannot be read; check it by hand.") from exc
        if (not isinstance(old, dict) or type(old.get("pending")) is not bool
                or type(old.get("next")) is not int or old["next"] < 0
                or type(old.get("done")) is not bool or not isinstance(old.get("plan"), str)):
            raise ProfileError("The saved progress is corrupt; check it by hand.")
        if old["done"] and old["pending"]:
            raise ProfileError("The saved progress conflicts with the plan; check it by hand.")
        if not old["done"]:
            unfinished = True
            if old["plan"] != signature or old["next"] >= total:
                raise ProfileError("The task order or settings changed; restore the original plan.")
            state = old
        elif action != "Start":
            raise ProfileError("The plan is already complete.")
    elif action != "Start":
        raise ProfileError("There is no saved progress to resume.")

    if action == "Start" and cycles["weekdays"] and weekday is not None:
        if (int(weekday) + 1) not in cycles["weekdays"]:
            raise ProfileError("Today is not one of the plan weekdays; nothing was run.")

    if ledger is not None:
        snapshot = ledger.snapshot()
        if snapshot["corrupt"]:
            raise ProfileError("The profile resource ledger cannot be read or is corrupt; check it by hand.")
        if snapshot["pending"] and not state["pending"]:
            # The checkpoint settled but the ledger did not, so only the
            # resource record is outstanding. Confirm and Skip may archive it
            # without replaying anything; nothing else may.
            if action != "Confirm and Skip":
                raise ProfileError("The profile resource ledger has an unresolved entry; check it first.")
            try:
                ledger.skip()
            except Exception as exc:
                raise ProfileError(str(exc)) from exc
            return "Archived the resource record that needed a check; nothing new was run."

    if state["pending"]:
        if action != "Confirm and Skip":
            raise ProfileError("Check the previous step result first, then choose Confirm and Skip.")
        if ledger is not None and ledger.snapshot()["pending"]:
            try:
                ledger.skip()
            except Exception as exc:
                raise ProfileError(str(exc)) from exc
        state["next"] += 1
        state.update(pending=False, done=state["next"] >= total)
        save(path, state)
        return "Skipped a step that needed a human check; nothing new was run."
    if action == "Confirm and Skip" or (action == "Start" and unfinished):
        raise ProfileError("Progress exists: resume instead of replaying finished steps.")
    if action not in ("Start", "Resume"):
        raise ProfileError("Choose Start or Resume.")
    wait = sleep or time.sleep
    for index in range(state["next"], total):
        step = steps[index % len(steps)]
        cycle = index // len(steps) + 1
        if not ready():
            raise ProfileError("Check the pending charges, the connection and the open world, then retry.")
        state.update(pending=True, done=False)
        save(path, state)
        resources = ()
        if ledger is not None and resource_for_step is not None:
            resources = tuple(resource_for_step(step) or ())
            if resources:
                try:
                    ledger.begin(cycle, step, resources)
                except Exception as exc:
                    raise ProfileError(str(exc)) from exc
        if run_step(step) is not True:
            raise ProfileError(f"{step} was not confirmed finished; paused for you to check it.")
        if resources:
            try:
                ledger.settle()
            except Exception as exc:
                raise ProfileError(str(exc)) from exc
        state.update(next=index + 1, pending=False, done=index + 1 >= total)
        save(path, state)
        if index + 1 < total:
            delay = cycles["interval"] if (index + 1) % len(steps) == 0 else cycles["cooldown"]
            if delay:
                wait(delay)
    return "The plan is complete."


def _portable_value(value):
    if isinstance(value, bool):
        return True
    if type(value) in (int, float):
        return True
    if isinstance(value, str):
        return (
            len(value) <= 200
            and "\\" not in value
            and "/" not in value
            and not _EMAIL_RE.match(value)
            and not _UID_RE.search(value)
        )
    if isinstance(value, (list, tuple)) and len(value) <= 64:
        return all(_portable_value(item) for item in value)
    return False


def _clean_value(value):
    if isinstance(value, (list, tuple)):
        return [_clean_value(item) for item in value]
    return value


def export_profiles(config, tasks=None):
    """Return a portable whitelist-only snapshot of profiles and task settings."""
    plans = {}
    for key in ("Plan A", "Plan B"):
        text = str(config.get(key, ""))
        parse_plan(text)
        plans[key] = text
    cycles = cycle_settings(config)
    defaults_by_task = {
        name: dict(getattr(task, "default_config", {}) or {})
        for name, task in (tasks or {}).items()
        if name in SNAPSHOT_TASKS
    }
    library = validate_profile_library(
        config.get(PROFILE_LIBRARY_KEY, None), defaults_by_task,
    )
    task_settings = _portable_task_settings(tasks)
    selected = config.get("Selected Profile")
    result = {
        "format": EXPORT_FORMAT,
        "version": EXPORT_VERSION,
        "selected": selected if selected in ("A", "B") else "A",
        "plans": plans,
        "cycles": cycles,
        "task_settings": task_settings,
        "library": library,
    }
    daily_task = (tasks or {}).get("AutoDailyTask")
    if daily_task is not None:
        try:
            rows, error = daily_queue.load_rows(daily_task.config)
        except Exception as exc:
            raise ProfileError(f"The daily queue could not be exported: {exc}") from exc
        if error:
            raise ProfileError(f"The daily queue could not be exported: {error}")
        result["daily_queue"] = {"rows": rows}
    return result


def export_profiles_text(config, tasks=None):
    return json.dumps(export_profiles(config, tasks), ensure_ascii=False, indent=2)


def _valid_task_value(default, value):
    if isinstance(default, bool):
        return isinstance(value, bool)
    if type(default) is int:
        return type(value) is int
    if type(default) is float:
        return type(value) in (int, float) and not isinstance(value, bool)
    if isinstance(default, str):
        return isinstance(value, str)
    if isinstance(default, (list, tuple)):
        return isinstance(value, list) and all(
            type(item) in (int, float, str, bool) for item in value)
    return False


def import_profiles_text(text, defaults_by_task, validator=None):
    """Validate a portable profile JSON and return atomic updates.

    Old version-1 documents without the named library or daily queue snapshot
    keep importing unchanged.  New optional fields are validated strictly, and
    paths, credentials, account identifiers and unknown keys are rejected.
    """
    try:
        data = json.loads(text)
    except (TypeError, ValueError) as exc:
        raise ProfileError("The profile file is not valid JSON.") from exc
    if not isinstance(data, dict):
        raise ProfileError("The profile file has an invalid shape.")
    if data.get("format") != EXPORT_FORMAT or data.get("version") != EXPORT_VERSION:
        raise ProfileError("The profile file version or format is unsupported.")
    allowed_top = {
        "format", "version", "selected", "plans", "cycles", "task_settings",
        "library", "daily_queue",
    }
    extra = set(data) - allowed_top
    if extra:
        raise ProfileError(f"The profile file carries unsupported fields: {sorted(extra)[0]}.")
    plans = data.get("plans")
    if not isinstance(plans, dict) or set(plans) != {"Plan A", "Plan B"}:
        raise ProfileError("The profile file is missing Plan A / Plan B.")
    for text_plan in plans.values():
        if not isinstance(text_plan, str):
            raise ProfileError("A plan order must be text.")
        parse_plan(text_plan)
    cycles = cycle_settings(data.get("cycles") or {})
    selected = data.get("selected", "A")
    if selected not in ("A", "B"):
        raise ProfileError("The selected profile is invalid.")
    task_updates = _validate_task_settings(
        data.get("task_settings"), defaults_by_task, validator,
    )
    for task_name, values in task_updates.items():
        if task_name == "AutoDailyTask":
            for key in _SAFE_QUEUE_SETTING_KEYS:
                if key in values:
                    values[key] = False
    profile = {
        "Plan A": plans["Plan A"],
        "Plan B": plans["Plan B"],
        "Selected Profile": selected,
        "Profile Repeat": cycles["repeat"],
        "Profile Interval (s)": cycles["interval"],
        "Profile Cooldown (s)": cycles["cooldown"],
        "Profile Weekdays": ",".join(str(day) for day in cycles["weekdays"]),
        "Allow Task Spending": False,
    }
    result = {"profile": profile, "tasks": task_updates}
    if "library" in data:
        result["library"] = validate_profile_library(
            data["library"], defaults_by_task, validator,
        )
    if "daily_queue" in data:
        snapshot = _validate_daily_queue_snapshot(data["daily_queue"], allow_none=False)
        result["daily_queue"] = snapshot
    return result
