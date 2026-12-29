"""Schedule-time settings snapshots for ok-script's Windows scheduler.

ok-script schedules one-time tasks with ``-t <identifier> -e``.  When a
schedule is created or replaced from this project, the relevant settings of
the task are captured in ``configs/schedule_snapshots.json`` and the generated
Windows Task Scheduler command receives ``--schedule-snapshot <token>``.  The
butler CLI applies that snapshot as an ephemeral overlay for the one run; the
saved task configuration is never modified and is restored when the process
exits.

Only an explicit per-task whitelist is captured.  Values are validated through
the task's own ``validate_config`` on restore, unknown keys are refused, and
the pending-charge ledger / claim authorization checks still run normally.
A broken or missing snapshot fails closed when its token is passed.
"""
from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from functools import wraps
import hashlib
import inspect
import json
from pathlib import Path
import re
import threading
import time

SNAPSHOT_VERSION = 1
SNAPSHOT_FILENAME = "schedule_snapshots.json"
_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{4,64}")
_CONTEXT = threading.local()


class SnapshotError(RuntimeError):
    """A schedule snapshot could not be captured, restored or validated."""


@dataclass(frozen=True)
class SnapshotEntry:
    token: str
    task: str
    name: str
    settings: dict
    saved_at: str = ""


SNAPSHOT_WHITELIST = {
    "AutoEstateTask": (
        "Read Only (No Claim)", "Accept One Extra Column", "OCR Threshold",
        "Navigation Timeout (s)", "Step Timeout (s)", "Loading Timeout (s)",
    ),
    "AutoDailyTask": (
        "Read Only (No Claim)", "Run Estate Assistance", "Run Auto Training",
        "Training Dungeon Category", "Training Mode", "Training Runs",
        "Training Claim Multiplier", "Training Total Stamina Budget",
        "Training Reserved Stamina", "Training Combat Timeout (s)",
        "Training Queue Enabled", "Training Queue",
        "Daily Task Queue", "Daily Task Queue Version",
        "Close Game After Daily Tasks",
    ),
    "AutoTrainingTask": (
        "Training Dungeon Category", "Training Mode", "Training Runs",
        "Training Claim Multiplier", "Training Reserved Stamina",
        "Training Combat Timeout (s)", "Training Queue Enabled", "Training Queue",
        "Training Total Stamina Budget", "Allow Stamina Item Use",
        "Training Stabilizer Limit",
    ),
    "AutoCardGameTask": (
        "Claim Rewards", "Reward Claim Limit", "Card Strategy", "Difficulty",
        "Character", "Progression Mode", "Runs", "Retry On Defeat",
        "Shop Enabled", "Refresh Shop", "Stop After One Character",
        "Use E_s Strategy", "Kurati Flush Strategy", "Finale Mode",
    ),
    "AutoCoffeeTask": (
        "Mode", "Reward Claim Limit", "Reserve Idle Stamina", "Max Runs",
        "Shop Level", "Navigation",
    ),
    "AutoCoffeeIdleTask": (
        "Consumption Mode", "Partial Claim Limit", "Total Timeout (s)",
    ),
    "AutoHotelTask": (
        "Difficulty", "Tier Offset", "Level", "Team", "Final Reward",
        "Max Rooms", "Runs", "Run Mode", "Stamina Budget",
        "Weekly Free Rewards", "Auto Membership Perks",
    ),
    "AutoBountyTask": (
        "Max Bounties", "Wait for Board Refresh", "Skip Bounties",
        "Bounty Scope", "Combat Timeout (seconds)",
    ),
    "AutoStreetHuntTask": (
        "Hunts Per Run", "Patrol Points", "Claim Rewards", "Claim Limit",
        "Search Window (seconds)", "Expose Timeout (seconds)",
        "Combat Timeout (seconds)", "Settlement Timeout (seconds)",
        "Street Hunt Poll Interval (seconds)",
    ),
    "TaskProfileTask": (
        "Selected Profile", "Plan A", "Plan B", "Profile Action",
        "Profile Repeat", "Profile Interval (s)", "Profile Cooldown (s)",
        "Profile Weekdays",
    ),
    "DailyAssistanceTask": ("Assistance Mode",),
    "AutoInspectTask": (
        "Navigation Timeout (s)", "Step Timeout (s)", "Read Timeout (s)",
        "Unknown Page Grace (s)",
    ),
    "AutoNewspaperTask": ("Newspaper Strategy",),
    "AutoTradePortTask": (
        "Allow Silver Purchases", "Trade Port Items", "Minimum Silver Reserve",
        "Max Purchases Per Run",
    ),
}


def allowed_keys(class_name: str) -> tuple[str, ...]:
    keys = list(SNAPSHOT_WHITELIST.get(class_name, ()))
    if class_name in ("AutoDailyTask", "AutoTrainingTask"):
        try:
            from src import training_options

            keys.extend(training_options.SELECTION_KEYS)
        except Exception:
            pass
    # Keep order stable and remove duplicates without changing the whitelist
    # into a wildcard.
    return tuple(dict.fromkeys(keys))


def snapshot_store_path(config_folder=None) -> Path:
    folder = config_folder
    if folder is None:
        try:
            from src.config import config as app_config

            folder = app_config.get("config_folder", "configs")
        except Exception:
            folder = "configs"
    return Path(folder or "configs") / SNAPSHOT_FILENAME


def snapshot_token(task_identifier: str, task_name: str) -> str:
    raw = f"{task_identifier}\0{task_name}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _json_settings(settings: Mapping) -> dict:
    try:
        # Round-trip through JSON so values are exactly what the runtime reads.
        return json.loads(json.dumps(dict(settings), allow_nan=False))
    except (TypeError, ValueError) as exc:
        raise SnapshotError(f"任务设置无法序列化为快照：{exc}") from exc


def capture_settings(task, config: Mapping) -> dict:
    """Return the whitelisted, JSON-safe subset of ``config`` for ``task``."""
    class_name = type(task).__name__
    settings = {}
    for key in allowed_keys(class_name):
        if key in config:
            settings[key] = deepcopy(config[key])
    return _json_settings(settings) if settings else {}


def _load_store(path: Path) -> dict:
    if not path.exists():
        return {"version": SNAPSHOT_VERSION, "snapshots": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SnapshotError(f"计划任务快照文件无法读取或已损坏：{path.name}") from exc
    if (not isinstance(data, dict) or data.get("version") != SNAPSHOT_VERSION
            or not isinstance(data.get("snapshots"), dict)):
        raise SnapshotError(f"计划任务快照文件格式不受支持：{path.name}")
    return data


def _save_store(path: Path, data: dict):
    from src.config_guard import atomic_write_json

    try:
        atomic_write_json(path, data)
    except OSError as exc:
        raise SnapshotError(f"无法保存计划任务快照：{exc}") from exc


def save_snapshot(task_identifier: str, task_name: str, settings: Mapping,
                  *, config_folder=None) -> str:
    """Persist one snapshot and return its command-line token."""
    if not isinstance(task_identifier, str) or not task_identifier:
        raise SnapshotError("计划任务缺少稳定任务标识。")
    if not isinstance(task_name, str) or not task_name.strip():
        raise SnapshotError("计划任务缺少名称。")
    cleaned = _json_settings(settings)
    if not cleaned:
        raise SnapshotError("没有可快照的任务设置。")
    token = snapshot_token(task_identifier, task_name.strip())
    path = snapshot_store_path(config_folder)
    store = _load_store(path)
    store["snapshots"][token] = {
        "task": task_identifier,
        "name": task_name.strip(),
        "settings": cleaned,
        "saved_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    _save_store(path, store)
    return token


def previous_snapshot(token: str, *, config_folder=None):
    path = snapshot_store_path(config_folder)
    try:
        store = _load_store(path)
    except SnapshotError:
        return None
    entry = store["snapshots"].get(token)
    return deepcopy(entry) if isinstance(entry, dict) else None


def restore_snapshot_entry(token: str, previous, *, config_folder=None):
    """Rollback a snapshot written for a scheduler creation that failed."""
    path = snapshot_store_path(config_folder)
    try:
        store = _load_store(path)
    except SnapshotError:
        return
    if previous is None:
        store["snapshots"].pop(token, None)
    else:
        store["snapshots"][token] = previous
    try:
        _save_store(path, store)
    except SnapshotError:
        pass


def remove_snapshot_name(task_name: str, *, config_folder=None):
    path = snapshot_store_path(config_folder)
    try:
        store = _load_store(path)
    except SnapshotError:
        return
    changed = False
    for token in list(store["snapshots"]):
        entry = store["snapshots"].get(token)
        if isinstance(entry, dict) and entry.get("name") == task_name:
            store["snapshots"].pop(token, None)
            changed = True
    if changed:
        try:
            _save_store(path, store)
        except SnapshotError:
            pass


def load_snapshot(token: str, *, config_folder=None) -> SnapshotEntry:
    if not isinstance(token, str) or not _TOKEN_RE.fullmatch(token):
        raise SnapshotError("计划任务快照标识格式无效。")
    path = snapshot_store_path(config_folder)
    store = _load_store(path)
    entry = store["snapshots"].get(token)
    if not isinstance(entry, dict):
        raise SnapshotError(f"计划任务快照 {token} 不存在；未启动任务，请重新创建或修改计划任务。")
    task = entry.get("task")
    name = entry.get("name", "")
    settings = entry.get("settings")
    if not isinstance(task, str) or not task or not isinstance(name, str):
        raise SnapshotError(f"计划任务快照 {token} 内容不完整。")
    if not isinstance(settings, dict) or not settings:
        raise SnapshotError(f"计划任务快照 {token} 没有任务设置。")
    return SnapshotEntry(token=token, task=task, name=name,
                         settings=deepcopy(settings), saved_at=str(entry.get("saved_at", "")))


def apply_snapshot_to_config(task, settings: Mapping) -> dict:
    """Validate snapshot keys/values through the task schema and return a copy."""
    if not isinstance(settings, Mapping):
        raise SnapshotError("计划任务快照设置必须是对象。")
    class_name = type(task).__name__
    allowed = set(allowed_keys(class_name))
    cleaned = {}
    for key, value in settings.items():
        if key not in allowed:
            raise SnapshotError(f"计划任务快照包含 {class_name} 不允许的键：{key}")
        try:
            message = task.validate_config(key, value)
        except Exception as exc:
            raise SnapshotError(f"计划任务快照设置 {key} 校验异常：{exc}") from exc
        if message:
            raise SnapshotError(f"计划任务快照设置 {key} 无效：{message}")
        cleaned[key] = deepcopy(value)
    if class_name in ("AutoDailyTask", "TaskProfileTask"):
        # A Windows snapshot captures no item grant. Never fill that gap
        # from later settings or accept new spending keys from the file.
        from src.queue_policy import daily_item_overrides

        cleaned.update(daily_item_overrides(cleaned))
    return cleaned


def inject_snapshot_argument(xml: str, token: str) -> str:
    """Append ``--schedule-snapshot <token>`` to the generated main.py action."""
    if not isinstance(xml, str) or not token or "--schedule-snapshot" in xml:
        return xml
    pattern = re.compile(r"(<Arguments>)([^<]*main\.py[^<]*)(</Arguments>)")

    def repl(match):
        args = match.group(2).rstrip()
        return f"{match.group(1)}{args} --schedule-snapshot {token}{match.group(3)}"

    return pattern.sub(repl, xml, count=1)


def _manager_config_folder(manager) -> str:
    config = getattr(manager, "config", None)
    if isinstance(config, Mapping):
        folder = config.get("config_folder")
        if isinstance(folder, str) and folder:
            return folder
    try:
        from ok.util.config import Config

        return str(getattr(Config, "config_folder", "") or "configs")
    except Exception:
        return "configs"


def _resolve_live_task(task_identifier, task_index):
    try:
        from ok import og

        executor = getattr(og, "executor", None)
        tasks = list(getattr(executor, "onetime_tasks", None) or ())
    except Exception:
        return None, None
    if isinstance(task_identifier, str) and task_identifier.strip():
        wanted = task_identifier.strip().lower()
        matches = [
            task for task in tasks
            if f"{type(task).__module__}.{type(task).__name__}".lower() == wanted
            or type(task).__name__.lower() == wanted.rsplit(".", 1)[-1]
        ]
        if len(matches) == 1:
            task = matches[0]
            return task, f"{type(task).__module__}.{type(task).__name__}"
    try:
        index = int(task_index)
    except (TypeError, ValueError):
        return None, None
    if 1 <= index <= len(tasks):
        task = tasks[index - 1]
        return task, f"{type(task).__module__}.{type(task).__name__}"
    return None, None


def install_schedule_snapshots() -> bool:
    """Wrap ok-script's WindowsScheduleManager behind the compat facade."""
    from ok import Logger
    from src.ui_patch_guard import SCHEDULE_SNAPSHOT_REQUIREMENTS, guard_ui_patch

    logger = Logger.get_logger(__name__)
    if not guard_ui_patch("schedule task snapshots", SCHEDULE_SNAPSHOT_REQUIREMENTS):
        return False
    from ok.util.windows_schedule import WindowsScheduleManager

    cls = WindowsScheduleManager
    if getattr(cls.create_task, "_okspa_schedule_snapshot_wrapped", False):
        return True
    original_create = cls.create_task
    original_generate = cls._generate_task_xml
    original_delete = cls.delete_task
    create_signature = inspect.signature(original_create)

    @wraps(original_create)
    def create_task(self, *args, **kwargs):
        try:
            bound = create_signature.bind_partial(self, *args, **kwargs)
            arguments = bound.arguments
            task_name = arguments.get("task_name", "")
            task_identifier = arguments.get("task_identifier")
            task_index = arguments.get("task_index")
        except Exception:
            task_name, task_identifier, task_index = "", None, None
        token = None
        previous = None
        folder = _manager_config_folder(self)
        try:
            live_task, identifier = _resolve_live_task(task_identifier, task_index)
            if live_task is not None and identifier:
                settings = capture_settings(live_task, dict(getattr(live_task, "config", {}) or {}))
                if settings:
                    candidate = snapshot_token(identifier, str(task_name or "").strip())
                    previous = previous_snapshot(candidate, config_folder=folder)
                    token = save_snapshot(
                        identifier, str(task_name or ""), settings, config_folder=folder,
                    )
                    logger.info(
                        f"Captured schedule settings snapshot {token} for {identifier} ({len(settings)} keys)")
        except Exception as exc:
            logger.warning(f"Could not capture schedule settings snapshot: {exc}")
            token = None
            previous = None
        previous_token = getattr(_CONTEXT, "token", None)
        _CONTEXT.token = token
        try:
            success = original_create(self, *args, **kwargs)
        finally:
            _CONTEXT.token = previous_token
        if token and not success:
            try:
                restore_snapshot_entry(token, previous, config_folder=folder)
            except Exception as exc:
                logger.warning(f"Could not roll back schedule snapshot {token}: {exc}")
        return success

    @wraps(original_generate)
    def _generate_task_xml(self, *args, **kwargs):
        xml = original_generate(self, *args, **kwargs)
        token = getattr(_CONTEXT, "token", None)
        if token:
            xml = inject_snapshot_argument(xml, token)
        return xml

    @wraps(original_delete)
    def delete_task(self, task_name, *args, **kwargs):
        success = original_delete(self, task_name, *args, **kwargs)
        if success:
            try:
                remove_snapshot_name(str(task_name), config_folder=_manager_config_folder(self))
            except Exception as exc:
                logger.warning(f"Could not remove schedule snapshot for {task_name}: {exc}")
        return success

    create_task._okspa_schedule_snapshot_wrapped = True
    cls.create_task = create_task
    cls._generate_task_xml = _generate_task_xml
    cls.delete_task = delete_task
    return True


__all__ = [
    "SNAPSHOT_FILENAME",
    "SNAPSHOT_VERSION",
    "SNAPSHOT_WHITELIST",
    "SnapshotEntry",
    "SnapshotError",
    "allowed_keys",
    "apply_snapshot_to_config",
    "capture_settings",
    "inject_snapshot_argument",
    "install_schedule_snapshots",
    "load_snapshot",
    "remove_snapshot_name",
    "save_snapshot",
    "snapshot_store_path",
    "snapshot_token",
]
