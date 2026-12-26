"""Resolution calibration table for the street werewolf hunt.

Only profiles listed here are accepted.  A profile with ``verified: false``
fails closed before any input: there are no real 16:9 screenshots of the
street hunt in this repository or the read-only upstream reference, so all
three shipped profiles stay unverified until real samples are captured.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Mapping, Optional, Tuple

from .model import ALL_PATROL_POINTS, HuntExit, SCREEN_BATTLE, SCREEN_CLAIM_OFFER, \
    SCREEN_CLAIM_RECEIPT, SCREEN_DEFEAT, SCREEN_RESULTS, SCREEN_WORLD

ASSET_ROOT = Path(__file__).resolve().parents[2] / "assets" / "street_hunt"
CALIBRATION_FILE = ASSET_ROOT / "calibration.json"
ASPECT = "16:9"
EXPECTED_PROFILES: Tuple[Tuple[int, int], ...] = (
    (2304, 1296),
    (1920, 1080),
    (1280, 720),
)

SCREEN_TEMPLATES: Dict[str, str] = {
    SCREEN_WORLD: "screen_world",
    SCREEN_BATTLE: "screen_battle",
    SCREEN_DEFEAT: "screen_defeat",
    SCREEN_RESULTS: "screen_results",
    SCREEN_CLAIM_OFFER: "screen_claim_offer",
    SCREEN_CLAIM_RECEIPT: "screen_claim_receipt",
}
TARGET_TEMPLATES: Dict[str, str] = {
    "werewolf": "target_werewolf",
    "corpse": "target_corpse",
    "banshee": "target_banshee",
}
BUTTON_CLAIM_TEMPLATE = "button_claim"
PROMPT_EXPOSE_TEMPLATE = "prompt_expose"


def patrol_template(point: int) -> str:
    return f"patrol_{int(point):02d}"


PATROL_TEMPLATES: Tuple[str, ...] = tuple(patrol_template(p) for p in ALL_PATROL_POINTS)
REQUIRED_TEMPLATES: Tuple[str, ...] = (
    tuple(SCREEN_TEMPLATES.values())
    + tuple(TARGET_TEMPLATES.values())
    + (BUTTON_CLAIM_TEMPLATE, PROMPT_EXPOSE_TEMPLATE)
    + PATROL_TEMPLATES
)


class CalibrationError(RuntimeError):
    """The calibration table is missing, malformed or incomplete."""


@dataclass(frozen=True)
class ActionBindings:
    """Inputs used by the hunt state machine (calibrated per game build)."""

    open_map: str = "m"
    expose: str = "f"
    close_settlement: str = "esc"

    def validate(self) -> None:
        for name in ("open_map", "expose", "close_settlement"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise CalibrationError(f"动作绑定 {name} 必须是非空的按键名。")


@dataclass(frozen=True)
class ProfileSpec:
    name: str
    width: int
    height: int
    verified: bool
    preferred: bool
    actions: ActionBindings = field(default_factory=ActionBindings)
    templates: Mapping[str, str] = field(default_factory=dict)

    @property
    def template_dir(self) -> Path:
        return ASSET_ROOT / self.name

    def missing_template_keys(self) -> Tuple[str, ...]:
        return tuple(key for key in REQUIRED_TEMPLATES if key not in self.templates)

    def missing_template_files(self) -> Tuple[Path, ...]:
        directory = self.template_dir
        return tuple(
            directory / self.templates[key]
            for key in REQUIRED_TEMPLATES
            if key in self.templates and not (directory / self.templates[key]).is_file()
        )


@dataclass(frozen=True)
class Calibration:
    aspect: str
    profiles: Tuple[ProfileSpec, ...]

    def profile_for(self, width: int, height: int) -> Optional[ProfileSpec]:
        for profile in self.profiles:
            if profile.width == width and profile.height == height:
                return profile
        return None


def _parse_profile(entry: object) -> ProfileSpec:
    if not isinstance(entry, Mapping):
        raise CalibrationError("标定档必须是对象。")
    try:
        width = int(entry["width"])
        height = int(entry["height"])
    except (KeyError, TypeError, ValueError) as exc:
        raise CalibrationError(f"标定档缺少有效的 width/height：{exc}") from exc
    if width <= 0 or height <= 0 or width * 9 != height * 16:
        raise CalibrationError(f"标定档 {width}x{height} 不是 16:9。")
    verified = entry.get("verified", False)
    if not isinstance(verified, bool):
        raise CalibrationError(f"标定档 {width}x{height} 的 verified 必须是 true/false。")
    raw_actions = entry.get("actions") or {}
    if not isinstance(raw_actions, Mapping):
        raise CalibrationError(f"标定档 {width}x{height} 的 actions 必须是对象。")
    unknown = set(raw_actions) - {"open_map", "expose", "close_settlement"}
    if unknown:
        raise CalibrationError(f"标定档 {width}x{height} 含未知动作绑定：{sorted(unknown)}")
    actions = ActionBindings(
        open_map=str(raw_actions.get("open_map", "m")),
        expose=str(raw_actions.get("expose", "f")),
        close_settlement=str(raw_actions.get("close_settlement", "esc")),
    )
    actions.validate()
    raw_templates = entry.get("templates") or {}
    if not isinstance(raw_templates, Mapping):
        raise CalibrationError(f"标定档 {width}x{height} 的 templates 必须是对象。")
    templates = {str(key): str(value) for key, value in raw_templates.items()}
    return ProfileSpec(
        name=f"{width}x{height}",
        width=width,
        height=height,
        verified=verified,
        preferred=bool(entry.get("preferred", False)),
        actions=actions,
        templates=templates,
    )


def load_calibration(path: Optional[Path] = None) -> Calibration:
    """Read and validate the shipped calibration table."""
    target = Path(path) if path is not None else CALIBRATION_FILE
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CalibrationError(f"无法读取画质标定文件 {target}：{exc}") from exc
    if not isinstance(data, Mapping):
        raise CalibrationError("画质标定文件顶层必须是对象。")
    aspect = str(data.get("aspect", ""))
    if aspect != ASPECT:
        raise CalibrationError(f"画质标定只支持 {ASPECT}，当前文件为 {aspect!r}。")
    entries = data.get("profiles")
    if not isinstance(entries, list) or not entries:
        raise CalibrationError("画质标定文件缺少 profiles 列表。")
    profiles = tuple(_parse_profile(entry) for entry in entries)
    sizes = {(p.width, p.height) for p in profiles}
    if len(sizes) != len(profiles):
        raise CalibrationError("画质标定文件存在重复的分辨率档。")
    return Calibration(aspect=aspect, profiles=profiles)


def resolve_profile(
    width: int, height: int, calibration: Optional[Calibration] = None,
) -> ProfileSpec:
    """Return the verified profile for a captured frame, or fail closed."""
    table = calibration if calibration is not None else load_calibration()
    profile = table.profile_for(int(width), int(height))
    if profile is None:
        known = " / ".join(f"{p.name}" for p in table.profiles)
        raise HuntExit(
            f"当前游戏画面 {width}x{height} 不在已登记的 16:9 标定档（{known}）内，"
            "未开始自动刷狼人，也未发送任何输入。"
        )
    if not profile.verified:
        raise HuntExit(
            f"分辨率档 {profile.name} 的画面标定尚未用真实样本验证，按未验证处理，"
            "不启动自动刷狼人。"
        )
    missing = profile.missing_template_keys()
    if missing:
        raise HuntExit(f"分辨率档 {profile.name} 缺少模板登记：{', '.join(missing)}，不启动自动刷狼人。")
    return profile
