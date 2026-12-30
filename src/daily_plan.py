"""Ordering and per-step switches for the one-click daily routine.

The task keeps stable English config keys for compatibility.  A daily plan is
an ordered list of stable step ids; each id also has its own boolean switch.
Only the execution order changes here -- the individual runners still enforce
their own fail-closed confirmation rules.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class DailyGroup:
    """Execution metadata shared by adjacent steps of one runner."""

    id: str
    module: str
    label: str


DAILY_GROUPS = (
    DailyGroup("estate", "city_estate", "City Estate"),
    DailyGroup("assist", "daily_estate_assist", "Estate assistance"),
    DailyGroup("rewards", "daily_rewards", "Daily rewards"),
    DailyGroup("extras", "daily_extras", "Daily extras"),
    DailyGroup("gifts", "partner_gifts", "Partner gifts"),
    DailyGroup("training", "auto_training", "Auto Training"),
    DailyGroup("topup", "daily_topup", "Activity top-up"),
)
GROUP_BY_ID = {group.id: group for group in DAILY_GROUPS}


@dataclass(frozen=True)
class DailyStep:
    """One switch/step; UI text lives beside the execution metadata."""

    id: str
    config_key: str
    group: str                 # estate | rewards | extras | training | gifts
    default_enabled: bool
    title_zh: str
    help_zh: str
    title_en: str
    help_en: str


DAILY_STEPS = (
    DailyStep(
        "estate", "Run City Estate Income", "estate", True,
        "城市地产收益",
        "核对普通收益并领取，确认收款后返回主界面。",
        "City Estate income",
        "Check and claim ordinary income, verify the receipt, then return home.",
    ),
    DailyStep(
        "roam", "Claim Roam Rewards", "rewards", True,
        "城中漫游奖励",
        "领取已完成任务和 20–100 活跃度的免费奖励。",
        "Roam rewards",
        "Claim completed-task rewards and the free 20–100 activity tiers.",
    ),
    DailyStep(
        "pass", "Claim Pass Rewards", "rewards", True,
        "侦探行令 · 纪事与行录",
        "只领取带红点的奖励，不购买等级或通行证。",
        "Detective Pass rewards",
        "Claim red-dotted rewards only; never buy levels or passes.",
    ),
    DailyStep(
        "plan", "Claim Stage Plan Rewards", "rewards", True,
        "阶段计划奖励",
        "领取带红点的阶段奖励。",
        "Stage Plan rewards",
        "Claim the red-dotted stage rewards.",
    ),
    DailyStep(
        "monthly", "Claim Monthly Card", "extras", True,
        "小月卡每日奖励",
        "仅识别当前画面上的小月卡弹窗：明确的“点击领取”领取一次并核对回执或翻面，再关闭弹层；不在则不做任何操作，绝不点击续订或购买。",
        "Monthly card daily reward",
        "Only acts on a visible monthly card popup: click an explicit 点击领取 once, verify the receipt or flipped card, then dismiss it. Does nothing when absent and never clicks renewal or purchase controls.",
    ),
    DailyStep(
        "reputation", "Claim Reputation Rewards", "extras", False,
        "声望奖励（履迹）",
        "Esc 主菜单进入履迹，只领取当前或较低等级中明确亮起的领取/一键领取奖励，每级一次并用回执或状态变化确认；不买等级、不翻到未确认层级。",
        "Reputation rewards (履迹)",
        "Open 履迹 from the Esc menu and claim only explicitly ready 领取/一键领取 rewards at the current or a lower level, once per level with receipt or state-change verification. Never buys levels.",
    ),
    DailyStep(
        "achievement", "Claim Achievement Rewards", "extras", False,
        "成就奖励",
        "Esc 主菜单第二页进入成就总览，只点击唯一的全部领取/一键领取按钮；出现商城、购买、确认等文字或按钮状态不明确时停止。",
        "Achievement rewards",
        "Open the achievement overview from the Esc menu's second page and click only a unique 全部领取/一键领取 button. Stops when shop, purchase or confirmation wording appears or the button state is unclear.",
    ),
    DailyStep(
        "exploration", "Claim Exploration Rewards", "extras", False,
        "探索奖励（城区探索）",
        "Esc 主菜单第二页进入城区探索，只按可配置 OCR 提示词与区域识别明确显示“待领取/可领取”的宝箱并逐个核验；提示词、区域或按钮状态不明确时保守停止，不点击、不购买。",
        "Exploration rewards (城区探索)",
        "Open 城区探索 from the Esc menu's second page and claim only chests whose configurable OCR prompts and region explicitly show 待领取/可领取, verifying each claim. Unknown prompts, regions or button states stop conservatively without clicking or buying.",
    ),
    DailyStep(
        "signin", "Claim Sign-in Rewards", "extras", False,
        "开幕签到奖励",
        "在城中大事活动页只读取并领取开幕签到当天唯一明确的“待领取”奖励，校验日期顺序并核对状态变化或回执；不推断日期、不领取未到天数的奖励。",
        "Opening sign-in rewards",
        "On the 城中大事 page, read and claim only the single explicit 待领取 reward for the current 开幕签到 day, validating day order and verifying the state change or receipt. Never guesses dates or claims future days.",
    ),
    DailyStep(
        "forecast", "Claim Fourteen-day Forecast", "extras", False,
        "十四日推演奖励",
        "在城中大事活动页只领取十四日推演当前页明确的“待领取”奖励，逐项点击并以回执或两帧状态变化确认；布局不完整时不点击。",
        "Fourteen-day forecast rewards",
        "On the 城中大事 page, claim explicit 待领取 rewards on the visible 十四日推演 page one at a time, with receipt or two-frame state verification. Unknown or partial layouts stop without input.",
    ),
    DailyStep(
        "mail", "Claim Mail Rewards", "extras", False,
        "邮件一键领取",
        "实验性 OCR：仅认单个“领取全部 / 一键领取”按钮，不处理单封附件；请先校准。",
        "Mail claim-all",
        "Experimental OCR: one 领取全部 / 一键领取 button only; no single attachments. Calibrate first.",
    ),
    DailyStep(
        "training", "Run Auto Training", "training", False,
        "自动历练",
        "选择副本、模式与倍率后执行；会真实消耗体力并按计划领取奖励，只读预览开启时跳过。",
        "Auto Training",
        "Run the selected dungeon, mode and multiplier; spends stamina and claims rewards. Skipped in read-only preview.",
    ),
    DailyStep(
        "gifts", "Send Partner Gifts", "gifts", False,
        "同谋赠礼",
        "按角色列表或指定名单核对默契与今日余量，按爱心偏好选礼，缺件可按古董币预算补购；未开启赠礼或处于只读模式时跳过。",
        "Partner gifts",
        "Check rapport and daily limits in role-list order, choose heart-liked gifts, and buy missing pieces only within the Antique Coin budget. Skipped when gifts are off or in read-only mode.",
    ),
    DailyStep(
        "estate_assist", "Run Estate Assistance", "assist", False,
        "地产协助（领取 + 派遣）",
        "默认关闭。领取已完成的协助并点“一键协助”让原队继续，再为空闲地产选两人开始协助；每步留待核记录并核验，从不点击召回。",
        "Estate assistance (claim + dispatch)",
        "Off by default. Claim finished assistance, use 一键协助 to send the same team back, then assign two characters to each free estate. Every mutating click is ledgered and verified; 召回 is never clicked.",
    ),
    DailyStep(
        "coffee_topup", "Top Up Activity with Coffee", "topup", False,
        "补活跃 · 峰值咖啡",
        "默认关闭。仅当活跃度低于 100、当日精力消耗低于 150 且空闲行程任务未完成时，运行一局峰值营业并核对一次领奖；空闲行程消耗会在 10–30 之间以 2 为步长按剩余活跃与预算下调（默认补活跃优先级：消耗品→咖啡→历练，每条路径上限 1 次）。读数未知或不足时跳过/停止且不消费，绝不改为日常营业。",
        "Activity top-up · Peak coffee",
        "Off by default. Only when activity < 100, daily energy spent < 150 and the idle-schedule task is incomplete, runs one Peak Service shift and verifies one claim; the idle-schedule cost is lowered in 2-point steps between 10 and 30 to fit the remaining activity and budget (default top-up priority: consumable → coffee → training, one use per path). Skips or stops without consuming when readings are unknown or insufficient; never switches to Daily Service.",
    ),
    DailyStep(
        "consumable_topup", "Top Up Activity with Consumable", "topup", False,
        "补活跃 · 绿色消耗品",
        "默认关闭。仅当活跃度低于 100、当日精力消耗低于 150 且“使用任意 1 个消耗品”为 0/1 时，使用一个可见的绿色品质物品并核对库存减 1（默认补活跃优先级：消耗品→咖啡→历练，每条路径上限 1 次）。读数未知或路径上限不足时停止且不消费；不购买、不重复确认。",
        "Activity top-up · Green consumable",
        "Off by default. Only when activity < 100, daily energy spent < 150 and 使用任意 1 个消耗品 is 0/1, uses one visible green-quality item and verifies inventory drops by one (default top-up priority: consumable → coffee → training, one use per path). Unknown readings or path limits stop without consuming; never buys or repeats confirmation.",
    ),
)
STEP_BY_ID = {step.id: step for step in DAILY_STEPS}
# Keep the opt-in training step ahead of the daily claims, as it was when it
# ran as an embedded option.  It can still be moved anywhere on the page.
DEFAULT_PLAN_ORDER = (
    "training", "monthly", "estate", "estate_assist", "gifts", "roam", "pass",
    "plan", "reputation", "achievement", "exploration", "signin", "forecast",
    "mail", "coffee_topup", "consumable_topup",
)
# Retired v7 step. These snapshots still include it so older saved orders can
# be recognized, upgraded, and stripped without reordering any kept step.
_V8_PLAN_ORDER = ("training", "estate", "gifts", "roam", "pass", "plan", "activity", "mail")
_V6_PLAN_ORDER = ("training", "estate", "roam", "pass", "plan", "activity", "mail", "gifts", "coffee_idle")
_V5_PLAN_ORDER = ("training", "estate", "roam", "pass", "plan", "signin", "mail", "forecast", "gifts", "coffee_idle")
_V4_PLAN_ORDER = ("training", "estate", "roam", "pass", "plan", "signin", "mail", "forecast", "gifts")
_V3_PLAN_ORDER = ("training", "estate", "roam", "pass", "plan", "signin", "mail", "gifts")
_V2_PLAN_ORDER = ("training", "estate", "roam", "pass", "plan", "signin", "mail")
_ACTIVITY_LEGACY_IDS = ("signin", "forecast")
_OLD_ACTIVITY_KEYS = ("Claim Sign-in Rewards", "Claim Fourteen-day Forecast")
ACTIVITY_CONFIG_KEY = "Claim Activity Rewards"
# Steps introduced when the former merged activity step was split into the
# two independent sign-in / forecast steps.  Older saved orders are completed
# with these at their default relative positions without moving any kept step.
_V9_ADDED_IDS = (
    "monthly", "estate_assist", "reputation", "achievement",
    "coffee_topup", "consumable_topup",
)
_V10_ADDED_IDS = ("exploration",)
STEP_CONFIG_KEYS = tuple(step.config_key for step in DAILY_STEPS)


def step_text(step_id: str) -> tuple[str, str, str, str]:
    """Return (Chinese title, Chinese help, English title, English help)."""
    step = STEP_BY_ID[step_id]
    return step.title_zh, step.help_zh, step.title_en, step.help_en


ORDER_KEY = "Daily Plan Order"
VERSION_KEY = "Daily Plan Version"
PLAN_VERSION = 10
RETIRED_STEP_IDS = ("coffee_idle",)
_LEGACY_PLAN_ORDER = ("estate", "roam", "pass", "plan", "signin", "mail")
# Compatibility key from the original single-master implementation. It is read
# once during migration and is deliberately ignored after that: the
# individual step switches are the only runtime authority.
LEGACY_MASTER_KEY = "Claim Daily Rewards"
PROGRESS_CURRENT_KEY = "Daily Plan Current"
PROGRESS_DONE_KEY = "Daily Plan Done"
PROGRESS_TOTAL_KEY = "Daily Plan Total"
PROGRESS_PREFIX = "Daily Plan State: "
RESULT_REASON_PREFIX = "Daily Plan Reason: "


def step_state_key(step_id: str) -> str:
    """Stable task-info key holding the last published state of one step."""
    return f"{PROGRESS_PREFIX}{step_id}"


def step_reason_key(step_id: str) -> str:
    """Stable task-info key holding the failure/skip explanation for one step."""
    return f"{RESULT_REASON_PREFIX}{step_id}"


def validate_order(value) -> str | None:
    """Return a diagnostic, or None when ``value`` lists every step once."""
    if not isinstance(value, (list, tuple)):
        return f"{ORDER_KEY} must be a list of daily step ids."
    if any(not isinstance(item, str) for item in value):
        return f"{ORDER_KEY} must contain only daily step ids."
    duplicates = sorted({item for item in value if value.count(item) > 1})
    if duplicates:
        return f"{ORDER_KEY} contains duplicate steps: {', '.join(duplicates)}."
    unknown = sorted(set(value).difference(STEP_BY_ID))
    if unknown:
        return f"{ORDER_KEY} contains unknown steps: {', '.join(unknown)}."
    missing = [item for item in DEFAULT_PLAN_ORDER if item not in value]
    if missing:
        return f"{ORDER_KEY} is missing steps: {', '.join(missing)}."
    return None


def _collapse_activity(order):
    """Map legacy sign-in and forecast ids to one activity step in place."""
    result = []
    for item in order:
        if item in _ACTIVITY_LEGACY_IDS:
            if "activity" not in result:
                result.append("activity")
        else:
            result.append(item)
    return result


def _split_activity(order):
    """Replace the former merged activity id with independent sign-in and forecast."""
    result = []
    for item in order:
        if item == "activity":
            for child in _ACTIVITY_LEGACY_IDS:
                if child not in result:
                    result.append(child)
        elif item in _ACTIVITY_LEGACY_IDS and item in result:
            continue
        else:
            result.append(item)
    return result


def _insert_missing_default(order):
    """Add newly introduced steps at their default relative positions."""
    result = list(order)
    for index, step_id in enumerate(DEFAULT_PLAN_ORDER):
        if step_id in result:
            continue
        position = len(result)
        for later in DEFAULT_PLAN_ORDER[index + 1:]:
            if later in result:
                position = result.index(later)
                break
        result.insert(position, step_id)
    return result


def upgrade_order(value):
    """Accept complete legacy permutations; keep all user ordering.

    Legacy six/seven/eight-step orders are expanded to the current step set:
    the merged ``activity`` row becomes the two independent ``signin`` and
    ``forecast`` rows at the same position, then newly introduced steps are
    inserted at their default relative positions.  The retired ``coffee_idle``
    row is dropped while every kept step retains its relative position.
    """
    if not (isinstance(value, (list, tuple)) and all(isinstance(x, str) for x in value)):
        return value
    original = list(value)
    retired = any(item in RETIRED_STEP_IDS for item in original)
    kept = [item for item in original if item not in RETIRED_STEP_IDS]
    base = None
    if len(kept) == len(_V8_PLAN_ORDER) and set(kept) == set(_V8_PLAN_ORDER):
        base = kept
    elif len(original) == len(_V6_PLAN_ORDER) and set(original) == set(_V6_PLAN_ORDER):
        base = _collapse_activity(kept)
    elif len(original) == len(_V5_PLAN_ORDER) and set(original) == set(_V5_PLAN_ORDER):
        base = _collapse_activity(kept)
    elif len(original) == len(_V4_PLAN_ORDER) and set(original) == set(_V4_PLAN_ORDER):
        base = _collapse_activity(kept)
    elif len(original) == len(_V3_PLAN_ORDER) and set(original) == set(_V3_PLAN_ORDER):
        base = _collapse_activity([*kept, "forecast"])
    elif len(original) == len(_V2_PLAN_ORDER) and set(original) == set(_V2_PLAN_ORDER):
        base = _collapse_activity([*kept, "gifts", "forecast"])
    elif len(original) == len(_LEGACY_PLAN_ORDER) and set(original) == set(_LEGACY_PLAN_ORDER):
        base = _collapse_activity(["training", *kept, "gifts", "forecast"])
    elif retired:
        base = kept
    elif set(kept) == set(DEFAULT_PLAN_ORDER) and len(kept) == len(DEFAULT_PLAN_ORDER):
        base = kept
    if base is None:
        return value
    if "activity" in base:
        base = _split_activity(base)
    if set(base) == set(STEP_BY_ID):
        return base
    if set(base) <= set(STEP_BY_ID):
        # Only complete known legacy orders reach here; an arbitrary shorter
        # custom list stays invalid so validate_order rejects it.
        known_legacy = (set(_V8_PLAN_ORDER) - {"activity"}
                        | set(_ACTIVITY_LEGACY_IDS))
        if known_legacy <= set(base) or {"signin", "forecast"} <= set(base):
            return _insert_missing_default(base)
    return value


def normalize_order(value) -> list[str]:
    """Use a valid saved order, otherwise fall back to the known default."""
    value = upgrade_order(value)
    if validate_order(value) is None:
        return list(value)
    return list(DEFAULT_PLAN_ORDER)


def legacy_bool(value, name: str) -> bool:
    """Read an old persisted switch without treating ``"false"`` as true."""
    if type(value) is bool:
        return value
    if type(value) is str and value.strip().lower() in {"true", "false"}:
        return value.strip().lower() == "true"
    if type(value) is int and value in (0, 1):
        return bool(value)
    raise ValueError(f"legacy switch {name!r} is not a boolean")


def migrate_plan(config) -> bool:
    """Upgrade legacy switches and preserve the order of existing steps.

    Keeping this explicit avoids a surprising upgrade: a user who had turned
    the old master off should not silently start claiming rewards again.
    A saved six-step order keeps that exact order with training in its former
    embedded position at the front.  The compatibility flag is re-armed
    afterwards and ignored, so visible switch changes never get overridden.
    """
    try:
        version = int(config.get(VERSION_KEY, 0))
    except (TypeError, ValueError):
        version = 0
    if version >= PLAN_VERSION:
        saved_order = config.get(ORDER_KEY)
        if isinstance(saved_order, (list, tuple)) and any(
            item in RETIRED_STEP_IDS for item in saved_order
        ):
            upgraded = upgrade_order(saved_order)
            if upgraded != saved_order:
                config[ORDER_KEY] = upgraded
                return True
        return False
    saved_order = config.get(ORDER_KEY)
    fresh_current_order = (
        isinstance(saved_order, (list, tuple))
        and len(saved_order) == len(DEFAULT_PLAN_ORDER)
        and set(saved_order) == set(DEFAULT_PLAN_ORDER)
    )
    merged = version < 9 and legacy_bool(config.get(ACTIVITY_CONFIG_KEY, False), ACTIVITY_CONFIG_KEY)
    if version < 2 and not legacy_bool(config.get(LEGACY_MASTER_KEY, True), LEGACY_MASTER_KEY):
        # The legacy master also governed sign-in/forecast.  An old off master
        # must not silently re-enable either activity switch.
        config[_OLD_ACTIVITY_KEYS[0]] = False
        config[_OLD_ACTIVITY_KEYS[1]] = False
        for step in DAILY_STEPS:
            # The legacy master only governed the original six steps. Training
            # and new opt-in steps remain independently controlled.
            if step.id in _LEGACY_PLAN_ORDER and step.group != "estate":
                config[step.config_key] = False
    elif not fresh_current_order:
        # An installation that never ran the merged eight-step plan still
        # has version 0. The SDK has already filled both new switches with
        # False, so only infer the old format from its complete step set.
        unrun_merged = (
            version == 0 and merged
            and isinstance(saved_order, (list, tuple))
            and len(saved_order) == len(_V8_PLAN_ORDER)
            and all(isinstance(item, str) for item in saved_order)
            and set(saved_order) == set(_V8_PLAN_ORDER)
            and not any(config.get(key) for key in _OLD_ACTIVITY_KEYS)
        )
        if 6 <= version < 9 or unrun_merged:
            # v6-v8 had one merged activity switch; turning it on claimed both
            # sections, so expand it into both independent switches.
            config[_OLD_ACTIVITY_KEYS[0]] = merged
            config[_OLD_ACTIVITY_KEYS[1]] = merged
        elif version < 6:
            # Versions before the merged activity row had independent sign-in
            # and forecast switches.  Preserve them exactly when present; only
            # fall back to the merged compatibility switch if neither exists.
            legacy_keys = [key for key in _OLD_ACTIVITY_KEYS if key in config]
            if legacy_keys:
                if len(legacy_keys) < 2 and ACTIVITY_CONFIG_KEY in config:
                    for key in _OLD_ACTIVITY_KEYS:
                        if key not in config:
                            config[key] = merged
            elif ACTIVITY_CONFIG_KEY in config:
                config[_OLD_ACTIVITY_KEYS[0]] = merged
                config[_OLD_ACTIVITY_KEYS[1]] = merged
    elif merged:
        # A fresh current-order config may still carry the old merged switch
        # (for example an upgrade where the saved order was replaced).  Seed
        # both independent switches only when neither has been enabled.
        if not any(bool(config.get(key, False)) for key in _OLD_ACTIVITY_KEYS):
            for key in _OLD_ACTIVITY_KEYS:
                config[key] = True
    if version < 7 and isinstance(saved_order, (list, tuple)) and list(saved_order) == list(_V6_PLAN_ORDER):
        # One-time move of the former built-in order: gifts now run before
        # roam/footprint rewards. Any other saved permutation is custom and
        # keeps its exact order.
        config[ORDER_KEY] = list(DEFAULT_PLAN_ORDER)
        saved_order = config[ORDER_KEY]
    upgraded = upgrade_order(saved_order)
    if upgraded != saved_order:
        config[ORDER_KEY] = upgraded
    config[LEGACY_MASTER_KEY] = True
    config[VERSION_KEY] = PLAN_VERSION
    return True


def plan_order(config) -> list[str]:
    """Return the configured step order, migrating older configs first."""
    migrate_plan(config)
    return normalize_order(config.get(ORDER_KEY, DEFAULT_PLAN_ORDER))


def enabled_steps(config) -> list[DailyStep]:
    """Return enabled steps in their configured execution order."""
    migrate_plan(config)
    order = normalize_order(config.get(ORDER_KEY, DEFAULT_PLAN_ORDER))
    return [
        STEP_BY_ID[step_id]
        for step_id in order
        if bool(config.get(STEP_BY_ID[step_id].config_key,
                          STEP_BY_ID[step_id].default_enabled))
    ]


def execution_groups(steps: list[DailyStep]) -> list[tuple[str, tuple[str, ...]]]:
    """Coalesce adjacent reward/extra steps while preserving the exact order."""
    groups: list[tuple[str, tuple[str, ...]]] = []
    for step in steps:
        if groups and step.group != "estate" and groups[-1][0] == step.group:
            kind, members = groups[-1]
            groups[-1] = (kind, (*members, step.id))
        else:
            groups.append((step.group, (step.id,)))
    return groups


def coerce_order(value) -> list[str]:
    """Return a mutable valid order for UI interactions."""
    return normalize_order(value)


def move_step(order, step_id: str, target_id: str) -> list[str]:
    """Move ``step_id`` into ``target_id``'s position in the saved order."""
    order = normalize_order(order)
    if step_id not in order or target_id not in order or step_id == target_id:
        return order
    target = order.index(target_id)
    order.remove(step_id)
    order.insert(target, step_id)
    return order


def place_step(order, step_id: str, target_id: str, before: bool) -> list[str]:
    """Place a dragged step immediately before or after ``target_id``."""
    order = normalize_order(order)
    if step_id not in order or target_id not in order or step_id == target_id:
        return order
    order.remove(step_id)
    target = order.index(target_id)
    order.insert(target if before else target + 1, step_id)
    return order


def shift_step(order, step_id: str, offset: int) -> list[str]:
    """Move one row by one position for keyboard/button reordering."""
    order = normalize_order(order)
    if step_id not in order:
        return order
    source = order.index(step_id)
    target = max(0, min(len(order) - 1, source + int(offset)))
    if source == target:
        return order
    order[source], order[target] = order[target], order[source]
    return order
