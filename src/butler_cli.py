"""Butler/CLI argument handling for one-shot ok-spa runs.

The normal GUI entry point keeps ok-script's original ``-t <index> -e``
behaviour.  This module only takes over when an extended CLI option is present
(``--check-config``, ``--budget``, ``--headless``, the coffee/card/hotel
options, or a schedule snapshot token) so the butler commands and the task
scheduler use one explicit, testable contract.

All configuration changes made here are ephemeral: the task receives a plain
dict copy for the duration of the run and the original ok-script Config object
is restored afterwards.  Nothing writes task settings, clears the pending
charge ledger, or relaxes a task's own claim/authorization checks.
"""
from __future__ import annotations

import argparse
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, field
import importlib
import json
from pathlib import Path
import re
import sys

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2

EXTENDED_FLAGS = frozenset({
    "--check-config",
    "--budget",
    "--coffee-budget",
    "--coffee-mode",
    "--coffee-rounds",
    "--headless",
    "--dispatch",
    "--close-game",
    "--no-shop",
    "--daily",
    "--coffee",
    "--schedule-snapshot",
})

_TASK_ALIASES = {
    "daily": "src.tasks.AutoDailyTask.AutoDailyTask",
    "training": "src.tasks.AutoTrainingTask.AutoTrainingTask",
    "estate": "src.tasks.AutoEstateTask.AutoEstateTask",
    "redvine": "src.tasks.AutoCardGameTask.AutoCardGameTask",
    "vine": "src.tasks.AutoCardGameTask.AutoCardGameTask",
    "cardgame": "src.tasks.AutoCardGameTask.AutoCardGameTask",
    "coffee": "src.tasks.AutoCoffeeTask.AutoCoffeeTask",
    "coffee_idle": "src.tasks.AutoCoffeeIdleTask.AutoCoffeeIdleTask",
    "coffee-idle": "src.tasks.AutoCoffeeIdleTask.AutoCoffeeIdleTask",
    "hotel": "src.tasks.AutoHotelTask.AutoHotelTask",
    "bounty": "src.tasks.AutoBountyTask.AutoBountyTask",
    "street": "src.tasks.AutoStreetHuntTask.AutoStreetHuntTask",
    "street_hunt": "src.tasks.AutoStreetHuntTask.AutoStreetHuntTask",
    "street-hunt": "src.tasks.AutoStreetHuntTask.AutoStreetHuntTask",
    "profile": "src.tasks.TaskProfileTask.TaskProfileTask",
    "profiles": "src.tasks.TaskProfileTask.TaskProfileTask",
    "queue": "src.tasks.TaskProfileTask.TaskProfileTask",
    "inspect": "src.tasks.AutoInspectTask.AutoInspectTask",
    "newspaper": "src.tasks.AutoNewspaperTask.AutoNewspaperTask",
    "tradeport": "src.tasks.AutoTradePortTask.AutoTradePortTask",
    "assist": "src.tasks.DailyAssistanceTask.DailyAssistanceTask",
    "redeem": "src.tasks.AutoRedeemCodeTask.AutoRedeemCodeTask",
}

_COFFEE_MODES = {
    "daily": "Daily",
    "fast": "Fast",
    "peak": "Peak",
}

# Pending-charge groups a task may spend against.  The training runner and
# daily training step additionally block on any pending record (legacy
# records without a group); callers treat ``AllPending`` as a wildcard.
_ALL_PENDING = "*"
_TASK_LEDGER_GROUPS = {
    "AutoCardGameTask": ("red_vine",),
    "AutoCoffeeTask": ("coffee",),
    "AutoCoffeeIdleTask": ("coffee_idle",),
    "AutoHotelTask": ("hotel_reward", "hotel_weekly", "hotel_perk"),
    "AutoTrainingTask": ("training", "training_energy"),
    "AutoStreetHuntTask": ("street_hunt",),
    "AutoNewspaperTask": ("newspaper_claim",),
    "AutoTradePortTask": ("tradeport_claim",),
    "AutoDailyTask": (
        "daily_roam", "daily_pass", "daily_plan", "daily_signin", "daily_forecast",
        "daily_monthly", "daily_reputation", "daily_achievement", "daily_mail",
        "daily_estate_assist", "daily_topup_coffee", "daily_consumable_topup",
        "partner_gifts", "red_vine", "coffee", "hotel_reward", "training",
        "training_energy", _ALL_PENDING,
    ),
}


class CliError(Exception):
    """A parameter or pre-run error with an explicit process exit code."""

    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class CliOptions:
    task: str
    exit_after: bool = False
    headless: bool = False
    resize: str | None = None
    check_config: bool = False
    budget: int | None = None
    coffee_budget: int | None = None
    coffee_mode: str | None = None
    coffee_rounds: int | None = None
    dispatch: bool = False
    close_game: bool = False
    no_shop: bool = False
    schedule_snapshot: str | None = None

    @property
    def budget_value(self) -> int | None:
        return self.budget if self.budget is not None else self.coffee_budget


@dataclass(frozen=True)
class TaskSpec:
    selector: str
    index: int
    module: str
    class_name: str

    @property
    def task_id(self) -> str:
        return f"{self.module}.{self.class_name}"


@dataclass
class OverridePlan:
    overrides: dict = field(default_factory=dict)
    skip: bool = False
    skip_reason: str = ""
    messages: list[str] = field(default_factory=list)


@dataclass
class CheckResult:
    ok: bool
    task_id: str
    lines: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        raise CliError(EXIT_USAGE, message)

    def exit(self, status=0, message=None):
        if status:
            raise CliError(EXIT_USAGE, (message or "").strip() or "invalid arguments")
        raise CliError(EXIT_OK, (message or "").strip())


def is_extended_cli(argv=None) -> bool:
    """Whether argv asks for the butler/CLI layer instead of the normal GUI."""
    tokens = sys.argv[1:] if argv is None else list(argv)
    for token in tokens:
        if not isinstance(token, str):
            continue
        name = token.split("=", 1)[0]
        if name in EXTENDED_FLAGS:
            return True
    return False


def parse_cli_args(argv=None) -> CliOptions:
    parser = _ArgumentParser(prog="main.py", add_help=False)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("-t", "--task", dest="task", default=None)
    group.add_argument("--daily", dest="task", action="store_const", const="daily")
    group.add_argument("--coffee", dest="task", action="store_const", const="coffee")
    parser.add_argument("-e", "--exit", dest="exit_after", action="store_true")
    parser.add_argument("-h", "--headless", dest="headless", action="store_true")
    parser.add_argument("-r", "--resize", dest="resize", default=None)
    parser.add_argument("--check-config", dest="check_config", action="store_true")
    budget = parser.add_mutually_exclusive_group()
    budget.add_argument("--budget", dest="budget", type=int, default=None)
    budget.add_argument("--coffee-budget", dest="coffee_budget", type=int, default=None)
    parser.add_argument("--coffee-mode", dest="coffee_mode", default=None)
    parser.add_argument("--coffee-rounds", dest="coffee_rounds", type=int, default=None)
    parser.add_argument("--dispatch", dest="dispatch", action="store_true")
    parser.add_argument("--close-game", dest="close_game", action="store_true")
    parser.add_argument("--no-shop", dest="no_shop", action="store_true")
    parser.add_argument("--schedule-snapshot", dest="schedule_snapshot", default=None)

    args = parser.parse_args(list(argv) if argv is not None else sys.argv[1:])
    selector = (args.task or "").strip()
    if not selector:
        raise CliError(EXIT_USAGE, "未指定任务（-t <序号/类名>、--daily 或 --coffee）。")
    if args.resize is not None:
        if not re.fullmatch(r"[1-9]\d{2,4}x[1-9]\d{2,4}", str(args.resize)):
            raise CliError(EXIT_USAGE, "窗口分辨率格式应为 WIDTHxHEIGHT，例如 1920x1080。")
    if args.schedule_snapshot is not None:
        if not re.fullmatch(r"[A-Za-z0-9_-]{4,64}", args.schedule_snapshot):
            raise CliError(EXIT_USAGE, "计划任务快照标识格式无效。")
    return CliOptions(
        task=selector,
        exit_after=bool(args.exit_after),
        headless=bool(args.headless),
        resize=args.resize,
        check_config=bool(args.check_config),
        budget=args.budget,
        coffee_budget=args.coffee_budget,
        coffee_mode=args.coffee_mode,
        coffee_rounds=args.coffee_rounds,
        dispatch=bool(args.dispatch),
        close_game=bool(args.close_game),
        no_shop=bool(args.no_shop),
        schedule_snapshot=args.schedule_snapshot,
    )


def _registered_task_entries(onetime_tasks=None):
    if onetime_tasks is None:
        from src.config import config as app_config

        onetime_tasks = app_config.get("onetime_tasks", [])
    entries = []
    for item in onetime_tasks or []:
        if isinstance(item, (list, tuple)) and len(item) == 2:
            module, class_name = item
        elif isinstance(item, str) and "." in item:
            module, class_name = item.rsplit(".", 1)
        else:
            continue
        if isinstance(module, str) and isinstance(class_name, str) and module and class_name:
            entries.append((module, class_name))
    return entries


def resolve_task(selector: str, onetime_tasks=None) -> TaskSpec:
    entries = _registered_task_entries(onetime_tasks)
    if not entries:
        raise CliError(EXIT_FAILED, "没有注册任何一次性任务，无法解析 -t。")
    raw = str(selector).strip()
    if raw.isdigit():
        index = int(raw)
        if index < 1 or index > len(entries):
            raise CliError(EXIT_USAGE, f"任务序号 {index} 超出范围（1-{len(entries)}）。")
        module, class_name = entries[index - 1]
        return TaskSpec(raw, index, module, class_name)

    alias_target = _TASK_ALIASES.get(raw.lower())
    if alias_target is not None:
        wanted_module, wanted_class = alias_target.rsplit(".", 1)
        matches = [
            i for i, (module, class_name) in enumerate(entries, 1)
            if class_name == wanted_class and module == wanted_module
        ]
        if not matches:
            raise CliError(EXIT_USAGE, f"当前版本没有注册任务 {alias_target}（{raw}）。")
        index = matches[0]
        module, class_name = entries[index - 1]
        return TaskSpec(raw, index, module, class_name)

    lowered = raw.lower()
    if "." in lowered:
        matches = [
            i for i, (module, class_name) in enumerate(entries, 1)
            if f"{module}.{class_name}".lower() == lowered
        ]
    else:
        matches = [
            i for i, (module, class_name) in enumerate(entries, 1)
            if class_name.lower() == lowered
        ]
    if not matches and "." in lowered:
        # Same fallback as ok-script: a moved module still resolves a unique
        # class name, but ambiguity or a missing match is rejected.
        matches = [
            i for i, (module, class_name) in enumerate(entries, 1)
            if class_name.lower() == lowered.rsplit(".", 1)[-1]
        ]
    if not matches:
        raise CliError(EXIT_USAGE, f"找不到任务：{raw}。请使用任务序号、类名或模块.类名。")
    if len(matches) > 1:
        raise CliError(EXIT_USAGE, f"任务标识 {raw} 不唯一，请使用完整序号或模块.类名。")
    index = matches[0]
    module, class_name = entries[index - 1]
    return TaskSpec(raw, index, module, class_name)


class _DummyExecutor:
    """Minimal executor for constructing a task's schema without loading Config."""

    scene = None
    method = None
    device_manager = None
    interaction = None


def load_task_schema(spec: TaskSpec):
    """Import the task class and build an unpersisted schema instance."""
    try:
        module = importlib.import_module(spec.module)
        task_class = getattr(module, spec.class_name)
    except Exception as exc:
        raise CliError(EXIT_FAILED, f"无法加载任务类 {spec.task_id}：{exc}") from exc
    try:
        task = task_class(_DummyExecutor(), None)
    except Exception as exc:
        raise CliError(EXIT_FAILED, f"无法初始化任务元数据 {spec.class_name}：{exc}") from exc
    defaults = deepcopy(dict(getattr(task, "default_config", {}) or {}))
    return task, defaults


def config_file_path(class_name: str, config_folder=None) -> Path:
    folder = config_folder
    if folder is None:
        try:
            from src.config import config as app_config

            folder = app_config.get("config_folder", "configs")
        except Exception:
            folder = "configs"
    return Path(folder or "configs") / f"{class_name}.json"


def read_saved_config(class_name: str, config_folder=None):
    """Read a task config file without ok-script Config's write-on-load."""
    path = config_file_path(class_name, config_folder)
    if not path.exists():
        return {}, None
    try:
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        return {}, f"配置文件 {path.name} 不是有效的 UTF-8：{exc}"
    except OSError as exc:
        return {}, f"无法读取配置文件 {path.name}：{exc}"
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        return {}, f"配置文件 {path.name} 不是有效 JSON：{exc.msg}"
    if not isinstance(data, dict):
        return {}, f"配置文件 {path.name} 顶层必须是 JSON 对象。"
    return data, None


def effective_config(task, defaults, config_folder=None):
    """Merge the saved JSON read-only over task defaults."""
    class_name = type(task).__name__
    saved, error = read_saved_config(class_name, config_folder)
    if error:
        return None, error, []
    effective = deepcopy(defaults)
    warnings = []
    for key, value in saved.items():
        if key in effective:
            effective[key] = deepcopy(value)
        elif not key.startswith("_"):
            warnings.append(f"配置包含未识别的键：{key}")
    return effective, None, warnings


def _validate_value(task, key, value):
    try:
        message = task.validate_config(key, value)
    except Exception as exc:
        return f"{key} 校验异常：{exc}"
    if message:
        return str(message)
    return None


def _daily_rows_with_changes(base_config, *, disable_training=False, enable_assist=False):
    """Return ephemeral daily queue rows with only the requested CLI changes."""
    from src import daily_queue

    rows, error = daily_queue.load_rows(base_config)
    if error:
        return None, error
    changed = False
    if disable_training:
        for row in rows:
            if ((row.get("kind") == "builtin" and row.get("target") == "training")
                    or (row.get("kind") == "task" and row.get("target") == "AutoTrainingTask")):
                row["enabled"] = False
                changed = True
    if enable_assist:
        key = daily_queue.BUILTIN_PREFIX + "estate_assist"
        if not any(row["key"] == key for row in rows):
            rows = daily_queue.add_builtin(rows, "estate_assist")
            changed = True
        for row in rows:
            if row["key"] == key and not row.get("enabled"):
                row["enabled"] = True
                changed = True
    if not changed:
        return None, None
    return daily_queue.normalize_rows(rows), None


def build_override_plan(options: CliOptions, spec: TaskSpec, base_config=None) -> OverridePlan:
    """Validate CLI options for a task and produce ephemeral config overrides."""
    plan = OverridePlan()
    class_name = spec.class_name
    config = base_config if isinstance(base_config, Mapping) else {}
    budget = options.budget
    coffee_budget = options.coffee_budget
    combined_budget = options.budget_value

    if coffee_budget is not None and class_name != "AutoCoffeeTask":
        raise CliError(EXIT_USAGE, "--coffee-budget 仅支持 Coffee Workshop（AutoCoffeeTask）。")
    if options.coffee_mode is not None and class_name != "AutoCoffeeTask":
        raise CliError(EXIT_USAGE, "--coffee-mode 仅支持 Coffee Workshop（AutoCoffeeTask）。")
    if options.coffee_rounds is not None and class_name != "AutoCoffeeTask":
        raise CliError(EXIT_USAGE, "--coffee-rounds 仅支持 Coffee Workshop（AutoCoffeeTask）。")
    if options.dispatch and class_name != "AutoDailyTask":
        raise CliError(EXIT_USAGE, "--dispatch 仅支持每日任务（--daily / AutoDailyTask）。")
    if options.close_game and class_name != "AutoDailyTask":
        raise CliError(EXIT_USAGE, "--close-game 仅支持每日任务（--daily / AutoDailyTask）。")
    if (options.dispatch or options.close_game) and not (options.exit_after or options.headless):
        raise CliError(EXIT_USAGE, "--dispatch/--close-game 需要同时指定 -e 或 --headless。")
    if options.no_shop and class_name != "AutoCardGameTask":
        raise CliError(EXIT_USAGE, "--no-shop 仅支持红藤卡牌任务（AutoCardGameTask）。")

    # --coffee-budget/--budget are mutually exclusive by the parser; both are
    # accepted for the coffee task and map to its confirmed claim limit.
    if class_name == "AutoCoffeeTask":
        if combined_budget is not None:
            if isinstance(combined_budget, bool) or not 0 <= combined_budget <= 99:
                raise CliError(EXIT_USAGE, "咖啡预算必须是 0 到 99 的整数（领奖次数上限）。")
            plan.overrides["Reward Claim Limit"] = int(combined_budget)
        if options.coffee_mode is not None:
            key = str(options.coffee_mode).strip().lower()
            if key not in _COFFEE_MODES:
                raise CliError(EXIT_USAGE, "--coffee-mode 仅支持 daily、fast 或 peak。")
            plan.overrides["Mode"] = _COFFEE_MODES[key]
        if options.coffee_rounds is not None:
            rounds = options.coffee_rounds
            if isinstance(rounds, bool) or not 1 <= rounds <= 99:
                raise CliError(EXIT_USAGE, "--coffee-rounds 必须是 1 到 99 的整数。")
            effective_limit = plan.overrides.get(
                "Reward Claim Limit", config.get("Reward Claim Limit", 0),
            )
            if effective_limit <= 0 and rounds > 15:
                raise CliError(EXIT_USAGE, "不领奖时 --coffee-rounds 必须在 1 到 15 之间。")
            plan.overrides["Max Runs"] = int(rounds)
    elif class_name == "AutoTrainingTask":
        if combined_budget is not None:
            if isinstance(combined_budget, bool) or not 0 <= combined_budget <= 480:
                raise CliError(EXIT_USAGE, "历练预算必须是 0 到 480 的整数（体力上限）。")
            if combined_budget == 0:
                plan.skip = True
                plan.skip_reason = "预算为 0，跳过独立历练任务，不消耗体力。"
            else:
                plan.overrides["Training Total Stamina Budget"] = int(combined_budget)
    elif class_name == "AutoDailyTask":
        if combined_budget is not None:
            if isinstance(combined_budget, bool) or not 0 <= combined_budget <= 480:
                raise CliError(EXIT_USAGE, "每日预算是 0 到 480 的整数（历练体力上限）。")
            plan.overrides["Training Total Stamina Budget"] = int(combined_budget)
            if combined_budget == 0:
                plan.overrides["Run Auto Training"] = False
        if options.dispatch:
            plan.overrides["Run Estate Assistance"] = True
        if combined_budget == 0 or options.dispatch:
            # Apply both changes to one queue so dispatch cannot re-enable training.
            rows, error = _daily_rows_with_changes(
                config, disable_training=combined_budget == 0, enable_assist=options.dispatch,
            )
            if rows is not None:
                plan.overrides["Daily Task Queue"] = rows
                plan.overrides["Daily Task Queue Version"] = 1
            elif error and options.dispatch:
                raise CliError(EXIT_FAILED, f"无法解析每日队列，不能安全启用 --dispatch：{error}")
            elif error:
                plan.messages.append(f"每日队列无法解析，未能在预算为 0 时禁用队列中的历练：{error}")
        if options.close_game:
            plan.overrides["Close Game After Daily Tasks"] = True
    elif class_name == "AutoCardGameTask":
        if combined_budget is not None:
            if isinstance(combined_budget, bool) or not 0 <= combined_budget <= 99:
                raise CliError(EXIT_USAGE, "红藤预算是 0 到 99 的整数（确认领奖次数上限，每次消耗 5 张通行证）。")
            plan.overrides["Reward Claim Limit"] = int(combined_budget)
        if options.no_shop:
            plan.overrides["Shop Enabled"] = False
            plan.overrides["Refresh Shop"] = False
    elif class_name == "AutoHotelTask":
        if combined_budget is not None:
            if isinstance(combined_budget, bool) or combined_budget not in (0, 60, 120, 240):
                raise CliError(EXIT_USAGE, "旅馆预算必须是 0、60、120 或 240（单局精力上限）。")
            if combined_budget == 0:
                plan.overrides["Stamina Budget"] = "60"
                plan.overrides["Final Reward"] = "Decline (Free)"
            else:
                plan.overrides["Stamina Budget"] = str(combined_budget)
    elif combined_budget is not None:
        raise CliError(EXIT_USAGE, f"--budget 不支持任务 {class_name}。")
    return plan


def apply_overrides(task, effective: dict, overrides: Mapping, *, label="覆盖项"):
    """Validate and apply overrides onto ``effective``; return (ok, errors)."""
    errors = []
    for key, value in overrides.items():
        message = _validate_value(task, key, value)
        if message:
            errors.append(f"{label} {key} 无效：{message}")
            continue
        effective[key] = deepcopy(value)
    return not errors, errors


def load_snapshot_settings(spec: TaskSpec, token: str, config_folder=None):
    """Read and validate a schedule snapshot for ``token`` without modifying it."""
    from src.schedule_snapshots import SnapshotError, apply_snapshot_to_config, load_snapshot

    try:
        entry = load_snapshot(token, config_folder=config_folder)
    except SnapshotError as exc:
        raise CliError(EXIT_FAILED, str(exc)) from exc
    task, defaults = load_task_schema(spec)
    effective, error, _ = effective_config(task, defaults, config_folder)
    if error:
        raise CliError(EXIT_FAILED, error)
    if entry.task != spec.task_id:
        raise CliError(
            EXIT_FAILED,
            f"计划任务快照属于 {entry.task}，与 -t 目标 {spec.task_id} 不一致，已拒绝启动。",
        )
    try:
        settings = apply_snapshot_to_config(task, entry.settings)
    except SnapshotError as exc:
        raise CliError(EXIT_FAILED, str(exc)) from exc
    return settings, effective


def check_configuration(options: CliOptions, spec: TaskSpec, *, config_folder=None,
                        ledger_path=None, onetime_tasks=None) -> CheckResult:
    """Read-only configuration, override, task mapping and pending-ledger check."""
    result = CheckResult(ok=True, task_id=spec.task_id)
    try:
        task, defaults = load_task_schema(spec)
    except CliError as exc:
        result.ok = False
        result.errors.append(exc.message)
        return result
    effective, error, warnings = effective_config(task, defaults, config_folder)
    if error:
        result.ok = False
        result.errors.append(error)
        return result
    result.lines.append(f"任务映射：-t {spec.selector} → #{spec.index} {spec.task_id}")
    for warning in warnings:
        result.lines.append(f"提示：{warning}")

    saved, _ = read_saved_config(spec.class_name, config_folder)
    for key, value in saved.items():
        if key in defaults:
            message = _validate_value(task, key, value)
            if message:
                result.errors.append(f"已保存配置 {key} 无效：{message}")
    for key, value in defaults.items():
        if key.startswith("_"):
            continue
        message = _validate_value(task, key, value)
        if message and key not in saved:
            result.errors.append(f"默认配置 {key} 无效：{message}")

    snapshot_settings = {}
    if options.schedule_snapshot:
        try:
            snapshot_settings, _ = load_snapshot_settings(spec, options.schedule_snapshot, config_folder)
            result.lines.append(f"计划快照：{options.schedule_snapshot}（{len(snapshot_settings)} 项设置）")
            for key, value in snapshot_settings.items():
                effective[key] = deepcopy(value)
        except CliError as exc:
            if exc.code == EXIT_USAGE:
                raise
            result.ok = False
            result.errors.append(exc.message)

    plan = None
    try:
        plan = build_override_plan(options, spec, effective)
    except CliError as exc:
        if exc.code == EXIT_USAGE:
            raise
        result.ok = False
        result.errors.append(exc.message)
    if plan is not None:
        ok, errors = apply_overrides(task, effective, plan.overrides)
        result.errors.extend(errors)
        if plan.skip:
            result.lines.append(f"运行结果：跳过（{plan.skip_reason}）")
        if plan.overrides:
            result.lines.append("临时覆盖项：" + "；".join(
                f"{key}={value!r}" for key, value in plan.overrides.items()
                if key not in ("Daily Task Queue", "Daily Task Queue Version")
            ) if any(key not in ("Daily Task Queue", "Daily Task Queue Version") for key in plan.overrides)
                else "临时覆盖项：每日队列")
        result.lines.extend(plan.messages)

    for key, value in effective.items():
        if key.startswith("_"):
            continue
        if key in saved or key in defaults or key in (plan.overrides if plan else ()) or key in snapshot_settings:
            message = _validate_value(task, key, value)
            if message and not any(key in err and message in err for err in result.errors):
                result.errors.append(f"有效配置 {key} 无效：{message}")

    ok, ledger_lines, ledger_error = _check_pending_ledger(
        spec.class_name, effective, config_folder, ledger_path,
    )
    result.lines.extend(ledger_lines)
    if ledger_error:
        result.errors.append(ledger_error)
    if result.errors:
        result.ok = False
    return result


def _read_pending_snapshot(config_folder=None, ledger_path=None):
    from src.pending_charges import PendingSnapshot, _valid_state

    path = Path(ledger_path) if ledger_path is not None else None
    if path is None:
        folder = config_folder
        if folder is None:
            try:
                from src.config import config as app_config

                folder = app_config.get("config_folder", "configs")
            except Exception:
                folder = "configs"
        path = Path(folder or "configs") / "recovery" / "pending_charges.json"
    if not path.exists():
        return PendingSnapshot(), path
    try:
        text = path.read_text(encoding="utf-8")
        state = json.loads(text)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return PendingSnapshot(corrupt=True, error=f"待核账本无法读取或损坏：{type(exc).__name__}"), path
    if not _valid_state(state):
        return PendingSnapshot(corrupt=True, error="待核账本格式不受支持或内容无效"), path
    return PendingSnapshot(pending=tuple(state.get("pending", ())),
                           archives=tuple(state.get("archives", ()))), path


def _spend_groups(task_class: str, effective: Mapping) -> tuple[str, ...]:
    """Pending-charge groups a run may actually use under ``effective``."""
    if task_class == "AutoCoffeeTask":
        return ("coffee",) if effective.get("Reward Claim Limit", 0) else ()
    if task_class == "AutoCoffeeIdleTask":
        return ("coffee_idle",)
    if task_class == "AutoCardGameTask":
        if (effective.get("Advice Only") is True
                or effective.get("Claim Rewards") is not True
                or not effective.get("Reward Claim Limit", 0)):
            return ()
        return ("red_vine",)
    if task_class == "AutoHotelTask":
        groups = []
        if (effective.get("Run Mode") == "Full Run"
                and effective.get("Final Reward", "Decline (Free)") != "Decline (Free)"
                and str(effective.get("Stamina Budget", "60")) != "0"):
            groups.append("hotel_reward")
        if effective.get("Weekly Free Rewards"):
            groups.append("hotel_weekly")
        if effective.get("Auto Membership Perks"):
            groups.append("hotel_perk")
        return tuple(groups)
    if task_class == "AutoStreetHuntTask":
        if effective.get("Claim Rewards") is True and effective.get("Claim Limit", 0):
            return ("street_hunt",)
        return ()
    if task_class == "AutoTradePortTask":
        return ("tradeport_claim",) if effective.get("Allow Silver Purchases") else ()
    if task_class == "AutoNewspaperTask":
        return ("newspaper_claim",)
    if task_class == "AutoDailyTask":
        if effective.get("Read Only (No Claim)", True):
            return ()
        return _TASK_LEDGER_GROUPS["AutoDailyTask"]
    return _TASK_LEDGER_GROUPS.get(task_class, ())


def _check_pending_ledger(task_class, effective, config_folder, ledger_path):
    groups = _spend_groups(task_class, effective)
    if task_class == "AutoDailyTask" and effective.get("Read Only (No Claim)", True):
        groups = ()
    if not groups:
        snapshot, _path = _read_pending_snapshot(config_folder, ledger_path)
        if snapshot.corrupt:
            return False, [], f"待核账本损坏或不可读（{snapshot.error}）；不会在 --check-config 中修改它。"
        return True, [], None
    snapshot, _path = _read_pending_snapshot(config_folder, ledger_path)
    if snapshot.corrupt:
        return False, [], f"待核账本损坏或不可读（{snapshot.error}）；不会在 --check-config 中修改它。"
    if not snapshot.pending:
        return True, ["待核账本：无待核记录。"], None
    if task_class == "AutoDailyTask" and effective.get("Read Only (No Claim)", True):
        # Read Only skips every claim step except free estate preview, which
        # does not use a pending-charge group.
        return True, [f"待核账本：{len(snapshot.pending)} 条待核记录；只读预览下不会领取。"], None
    wildcard = _ALL_PENDING in groups
    blockers = []
    for record in snapshot.pending:
        recorded = record.get("group") if isinstance(record, dict) else None
        if wildcard and not isinstance(recorded, str):
            blockers.append(str(record.get("id", "?")))
        elif isinstance(recorded, str) and recorded in groups:
            blockers.append(str(record.get("id", "?")))
    if blockers:
        return False, [], (
            f"待核账本阻塞：待核记录 {', '.join(blockers)} 未核对，"
            "不会放宽授权或绕过待核账本；请先在界面中人工核对。"
        )
    return True, [f"待核账本：{len(snapshot.pending)} 条待核记录（与目标任务无关）。"], None


def existing_instance_pid():
    """Return a live same-project owner PID without terminating it."""
    try:
        import hashlib
        import os
        import tempfile
        import psutil
    except Exception:
        return None
    try:
        digest = hashlib.md5(os.getcwd().encode()).hexdigest()
        owner = Path(tempfile.gettempdir()) / f"ok-script-{digest}.pid"
        if not owner.exists():
            return None
        raw = owner.read_text(encoding="ascii").strip()
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
        if isinstance(data, dict):
            pid = data.get("pid")
            created = data.get("create_time")
        elif isinstance(data, int):
            pid, created = data, None
        else:
            return None
        if type(pid) is not int or pid <= 0 or pid == os.getpid():
            return None
        process = psutil.Process(pid)
        if created is not None and process.create_time() != created:
            return None
        return pid
    except Exception:
        return None


def _print_lines(lines, stream):
    for line in lines:
        print(line, file=stream)


class _DailyRunConfig(dict):
    """Detach temporary settings without losing the daily recovery journal's location."""

    def __init__(self, values, config_file):
        super().__init__(values)
        self.config_file = config_file


def run_headless_task(spec: TaskSpec, overrides: Mapping, options: CliOptions, *,
                      config_folder=None, runtime_factory=None):
    """Run one registered task once through ok-script's headless lifecycle."""
    if existing_instance_pid() is not None:
        raise CliError(EXIT_USAGE, "已有 ok-spa 实例正在运行，拒绝并发启动（退出码 2）。")

    if runtime_factory is not None:
        return runtime_factory(spec, overrides, options, config_folder)

    import ok as ok_module
    from src.compat.ok_script import install as install_ok_compat
    from src.config import config as app_config

    headless_config = dict(app_config)
    headless_config.pop("gui", None)
    headless_config["use_gui"] = False
    headless_config["check_mutex"] = True
    if config_folder is not None:
        headless_config["config_folder"] = str(config_folder)
    install_ok_compat()
    try:
        runtime = ok_module.OK(headless_config)
    except RuntimeError as exc:
        raise CliError(EXIT_USAGE, f"无法启动独立运行：{exc}") from exc
    installed = False
    try:
        install_ok_compat(runtime, rid=headless_config.get("mirrorchyan_rid"))
        installed = True
        task = runtime.get_onetime_task(spec.task_id)
        original_config = task.config
        base = dict(original_config) if isinstance(original_config, Mapping) else {}
        if overrides:
            base = deepcopy(base)
            for key, value in overrides.items():
                base[key] = deepcopy(value)
            if spec.class_name == "AutoDailyTask":
                base = _DailyRunConfig(base, getattr(original_config, "config_file", None))
            task.config = base
        observed = {"called": False, "value": None, "error": None}
        original_run = task.run

        def observed_run(*args, **kwargs):
            observed["called"] = True
            try:
                value = original_run(*args, **kwargs)
            except BaseException as exc:  # noqa: BLE001 - re-raised to ok-script lifecycle
                observed["error"] = exc
                raise
            observed["value"] = value
            return value

        task.run = observed_run
        try:
            runtime.run_task(task, exit_after=bool(options.exit_after))
        finally:
            task.config = original_config
        return _outcome_exit_code(task, observed)
    finally:
        try:
            runtime.quit()
        except Exception:
            pass
        if not installed:
            pass


def _outcome_exit_code(task, observed) -> int:
    from ok.task.exceptions import TaskDisabledException

    if observed.get("error") is not None:
        if isinstance(observed["error"], TaskDisabledException):
            print("任务已停止，未完成。", file=sys.stderr)
        else:
            print(f"任务异常：{observed['error']}", file=sys.stderr)
        return EXIT_FAILED
    if not observed.get("called"):
        print("任务未执行。", file=sys.stderr)
        return EXIT_FAILED
    value = observed.get("value")
    if value is False:
        reason = getattr(task, "last_error", "") or _task_result_text(task)
        print(f"任务失败：{reason or '任务返回 False'}", file=sys.stderr)
        return EXIT_FAILED
    last_error = getattr(task, "last_error", None)
    if last_error:
        print(f"任务失败：{last_error}", file=sys.stderr)
        return EXIT_FAILED
    result = getattr(task, "last_result", None)
    if result is not None and getattr(result, "success", True) is False:
        print(f"任务失败：{getattr(result, 'reason', '')}", file=sys.stderr)
        return EXIT_FAILED
    return EXIT_OK


def _task_result_text(task) -> str:
    info = getattr(task, "info", None)
    if isinstance(info, Mapping):
        return str(info.get("Task Result", "") or "").strip()
    return ""


def main(argv=None, *, stdout=None, stderr=None, onetime_tasks=None, config_folder=None,
         ledger_path=None, runtime_factory=None) -> int:
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    try:
        options = parse_cli_args(argv)
        spec = resolve_task(options.task, onetime_tasks)
        if options.check_config:
            result = check_configuration(
                options, spec, config_folder=config_folder, ledger_path=ledger_path,
                onetime_tasks=onetime_tasks,
            )
            _print_lines(result.lines, out)
            if result.errors:
                _print_lines([f"错误：{item}" for item in result.errors], err)
                return EXIT_FAILED
            print("配置检查通过。", file=out)
            return EXIT_OK

        task, defaults = load_task_schema(spec)
        effective, error, _ = effective_config(task, defaults, config_folder)
        if error:
            raise CliError(EXIT_FAILED, error)
        snapshot_settings = {}
        if options.schedule_snapshot:
            snapshot_settings, _ = load_snapshot_settings(
                spec, options.schedule_snapshot, config_folder,
            )
            effective = dict(effective)
            effective.update(deepcopy(snapshot_settings))
        plan = build_override_plan(options, spec, effective)
        if plan.skip:
            print(plan.skip_reason, file=out)
            return EXIT_OK
        for message in plan.messages:
            print(message, file=out)
        combined = dict(snapshot_settings)
        combined.update(plan.overrides)
        ok, errors = apply_overrides(task, effective, combined)
        if not ok:
            raise CliError(EXIT_USAGE, "；".join(errors))
        return run_headless_task(
            spec, combined, options, config_folder=config_folder,
            runtime_factory=runtime_factory,
        )
    except CliError as exc:
        if exc.message:
            print(exc.message, file=err)
        return int(exc.code)
    except KeyboardInterrupt:
        print("任务已中断。", file=err)
        return EXIT_FAILED
    except Exception as exc:
        print(f"运行失败：{type(exc).__name__}: {exc}", file=err)
        return EXIT_FAILED


__all__ = [
    "CheckResult",
    "CliError",
    "CliOptions",
    "EXIT_FAILED",
    "EXIT_OK",
    "EXIT_USAGE",
    "EXTENDED_FLAGS",
    "OverridePlan",
    "TaskSpec",
    "build_override_plan",
    "check_configuration",
    "is_extended_cli",
    "load_snapshot_settings",
    "main",
    "parse_cli_args",
    "resolve_task",
]
