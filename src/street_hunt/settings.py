"""Parse and validate the AutoStreetHuntTask settings fail-closed."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, fields
from typing import Any, Mapping, Optional, Tuple

from .model import (
    ALL_PATROL_POINTS,
    DEFAULT_CLAIM_LIMIT,
    DEFAULT_HUNT_LIMIT,
    MAX_CLAIM_LIMIT,
    MAX_HUNT_LIMIT,
    PATROL_POINT_COUNT,
)
from .street_ui import SPOTS

# Task config keys are gettext msgids (English), like the other tasks.
CONFIG_KEYS = {
    "hunt_limit": "Hunts Per Run",
    "patrol_points": "Patrol Points",
    "claim_rewards": "Claim Rewards",
    "claim_limit": "Claim Limit",
    "search_seconds": "Search Window (seconds)",
    "expose_seconds": "Expose Timeout (seconds)",
    "combat_timeout": "Combat Timeout (seconds)",
    "settle_seconds": "Settlement Timeout (seconds)",
    "poll_seconds": "Street Hunt Poll Interval (seconds)",
}

# Help text rendered by config_description (i18n snippets are in the report).
CONFIG_DESCRIPTION = {
    "Hunts Per Run": "本轮最多揭发的目标数量（0 表示不限），达到后停止。",
    "Patrol Points": "要巡查的巡逻点（按街区与目标名称多选）；不选择时巡查全部 16 个点。",
    "Claim Rewards": "战斗后是否领取掉落的奖励；默认关闭（只抓不领）。",
    "Claim Limit": "本轮最多领奖次数（0-99）；仅勾选领奖时生效，每次消耗 10 或 20 点空闲行程，次数用完即停止。",
    "Search Window (seconds)": "到达巡逻点或外圈变红后，在目标附近寻找/等待的最长时间（秒）。",
    "Expose Timeout (seconds)": "按住右键扫描并等待「揭发」提示的最长时间（秒）。",
    "Combat Timeout (seconds)": "交接自动战斗后的最长战斗时间（秒）。",
    "Settlement Timeout (seconds)": "战斗与领奖结束后等待回到大世界并核验到账的最长时间（秒）。",
    "Street Hunt Poll Interval (seconds)": "画面观察与状态轮询间隔（秒），不会低于 0.05 秒。",
}

MIN_POLL_SECONDS = 0.05
MAX_SEARCH_SECONDS = 300.0
MAX_EXPOSE_SECONDS = 30.0
MAX_COMBAT_SECONDS = 900.0
MAX_SETTLE_SECONDS = 60.0
MAX_POLL_SECONDS = 2.0

# Options offered by the task's Patrol Points multi-selection editor.  Keep the
# same sorted location names as upstream so users can tell the map points
# apart; an empty selection still means "all 16 points".
PATROL_POINT_OPTIONS: Tuple[str, ...] = tuple(sorted(str(spot) for spot in SPOTS))
_PATROL_TEXT_RE = re.compile(r"^(?:patrol\s+point|巡逻点)?\s*(\d{1,2})$", re.IGNORECASE)


@dataclass(frozen=True)
class HuntSettings:
    hunt_limit: int = DEFAULT_HUNT_LIMIT
    patrol_points: Tuple[int, ...] = ALL_PATROL_POINTS
    claim_rewards: bool = False
    claim_limit: int = DEFAULT_CLAIM_LIMIT
    search_seconds: float = 25.0
    expose_seconds: float = 9.0
    combat_timeout: float = 600.0
    settle_seconds: float = 25.0
    poll_seconds: float = 0.1

    @property
    def resolved_patrol_points(self) -> Tuple[int, ...]:
        """Selected points, or all 16 when none were selected."""
        return self.patrol_points or ALL_PATROL_POINTS

    @property
    def effective_claim_limit(self) -> int:
        """Claims allowed this run; zero whenever claiming is disabled."""
        return self.claim_limit if self.claim_rewards else 0

    @property
    def resolved_spots(self):
        """The selected ``street_ui.Spot`` entries in map order."""
        from .street_ui import SPOTS

        return tuple(SPOTS[p - 1] for p in self.resolved_patrol_points)


DEFAULT_SETTINGS = HuntSettings()


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def parse_bool(name: str, value: Any) -> bool:
    if isinstance(value, bool):
        return value
    raise ValueError(f"配置项 {name} 必须是开关值（true/false）。")


def _bounded_int(name: str, value: Any, low: int, high: int) -> int:
    if not _is_int(value):
        raise ValueError(f"配置项 {name} 必须是整数，当前值：{value!r}。")
    if value < low or value > high:
        raise ValueError(f"配置项 {name} 必须在 {low}-{high} 之间，当前值：{value}。")
    return int(value)


def _seconds(name: str, value: Any, *, minimum: float = 0.05, maximum: float = 3600.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"配置项 {name} 必须是数字（秒）。")
    seconds = float(value)
    if not math.isfinite(seconds) or seconds < minimum or seconds > maximum:
        raise ValueError(
            f"配置项 {name} 必须在 {minimum}-{maximum} 秒之间，当前值：{value!r}。"
        )
    return seconds


def _spot_number(text: str) -> Optional[int]:
    for index, spot in enumerate(SPOTS, start=1):
        if text == str(spot):
            return index
    return None


def canonical_patrol_selection(value: Any) -> Any:
    """Return the upstream spot names for a saved Patrol Points selection.

    Empty stays empty (all points).  Legacy ``Patrol Point N`` / ``巡逻点 N``
    / integer selections are converted to their canonical display names.
    Invalid or non-list values are returned unchanged for validation to reject.
    """
    if not value:
        return []
    if not isinstance(value, (list, tuple, set, frozenset)):
        return value
    try:
        numbers = parse_patrol_points(value)
    except ValueError:
        return value
    return [str(SPOTS[number - 1]) for number in numbers]


def parse_patrol_points(value: Any) -> Tuple[int, ...]:
    """Accept a multiselect value (list, tuple, set or mapping keys).

    Items may be an upstream spot name such as ``福荣区的狼人`` or a legacy
    ``Patrol Point N`` / ``巡逻点 N`` / ``N`` entry.  An empty selection means
    "all 16 patrol points".
    """
    if value is None or value == "":
        return ALL_PATROL_POINTS
    if isinstance(value, Mapping):
        raw = list(value.keys())
    elif isinstance(value, (set, frozenset, list, tuple)):
        raw = list(value)
    else:
        raise ValueError(f"配置项 Patrol Points 必须是巡逻点编号的集合，当前值：{value!r}。")
    points = set()
    for item in raw:
        number: Optional[int] = None
        if isinstance(item, str):
            text = item.strip()
            number = _spot_number(text)
            if number is None:
                match = _PATROL_TEXT_RE.match(text)
                if match is not None:
                    number = int(match.group(1))
        elif _is_int(item):
            number = int(item)
        if number is None or number < 1 or number > PATROL_POINT_COUNT:
            raise ValueError(
                f"巡逻点必须为地图上的巡逻点名称或 1-{PATROL_POINT_COUNT} 的旧编号，当前值：{item!r}。"
            )
        points.add(number)
    if not points:
        return ALL_PATROL_POINTS
    return tuple(sorted(points))


def parse_hunt_settings(
    config: Optional[Mapping[str, Any]] = None, *, base: HuntSettings = DEFAULT_SETTINGS,
) -> HuntSettings:
    """Validate the task config into immutable settings.

    Missing keys fall back to ``base``; every present key is validated and
    invalid values raise ``ValueError`` with a readable Chinese message.
    """
    config = {} if config is None else dict(config)
    values = {field.name: getattr(base, field.name) for field in fields(HuntSettings)}
    for field_name, key in CONFIG_KEYS.items():
        if key in config and config[key] is not None:
            values[field_name] = config[key]
    # snake_case aliases are convenient for programmatic callers and tests.
    for field_name in values:
        if field_name in config and config[field_name] is not None:
            values[field_name] = config[field_name]

    hunt_limit = _bounded_int("Hunts Per Run", values["hunt_limit"], 0, MAX_HUNT_LIMIT)
    claim_limit = _bounded_int("Claim Limit", values["claim_limit"], 0, MAX_CLAIM_LIMIT)
    claim_rewards = parse_bool("Claim Rewards", values["claim_rewards"])
    if claim_rewards and claim_limit < 1:
        raise ValueError("勾选 Claim Rewards 时，Claim Limit 必须至少为 1；否则请取消勾选领奖。")
    if not claim_rewards:
        # 默认只抓不领：即使配置里残留了次数也不生效。
        claim_limit = 0
    patrol_points = parse_patrol_points(values["patrol_points"])
    search_seconds = _seconds(
        "Search Window (seconds)", values["search_seconds"], minimum=1.0, maximum=MAX_SEARCH_SECONDS,
    )
    expose_seconds = _seconds(
        "Expose Timeout (seconds)", values["expose_seconds"], minimum=3.0, maximum=MAX_EXPOSE_SECONDS,
    )
    combat_timeout = _seconds(
        "Combat Timeout (seconds)", values["combat_timeout"], minimum=10.0, maximum=MAX_COMBAT_SECONDS,
    )
    settle_seconds = _seconds(
        "Settlement Timeout (seconds)", values["settle_seconds"], minimum=5.0, maximum=MAX_SETTLE_SECONDS,
    )
    poll_seconds = _seconds(
        "Street Hunt Poll Interval (seconds)", values["poll_seconds"],
        minimum=MIN_POLL_SECONDS, maximum=MAX_POLL_SECONDS,
    )
    return HuntSettings(
        hunt_limit=hunt_limit,
        patrol_points=patrol_points,
        claim_rewards=claim_rewards,
        claim_limit=claim_limit,
        search_seconds=search_seconds,
        expose_seconds=expose_seconds,
        combat_timeout=combat_timeout,
        settle_seconds=settle_seconds,
        poll_seconds=poll_seconds,
    )
