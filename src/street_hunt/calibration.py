"""Resolution/action calibration table for the real street hunt.

The four glyph templates shipped under ``assets/street_hunt/templates``
(AGPL-3.0-or-later, see the licence note next to the assets) are cropped
1920x1080 glyph patches, not native full-frame captures.  No profile has a
native 16:9 full-frame street-hunt sample, so every profile stays unverified
and ``verified`` remains ``false`` until real native calibration exists.  All
builds (packaged releases and source/dev checkouts) may trial an unverified
registered profile for real-device use without turning it into a verified
profile; geometry, template completeness and fail-closed unknown-frame checks
still apply (rescaled or synthetic composites never count as evidence).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Mapping, Optional, Tuple

from .model import HuntExit

ASSET_ROOT = Path(__file__).resolve().parents[2] / "assets" / "street_hunt"
TEMPLATE_ROOT = ASSET_ROOT / "templates"
CALIBRATION_FILE = ASSET_ROOT / "calibration.json"
ASPECT = "16:9"
EXPECTED_PROFILES: Tuple[Tuple[int, int], ...] = (
    (2304, 1296),
    (1920, 1080),
    (1280, 720),
)

# The four real glyph templates used by street_vision.py (same 1920x1080 space).
STREET_TEMPLATES: Dict[str, str] = {
    "aim": "sp_auto_street_aim_1920x1080_937_24.png",
    "lock": "sp_auto_street_lock_1920x1080_929_27.png",
    "expose": "sp_auto_street_expose_1920x1080_922_900.png",
    "mark": "sp_auto_street_mark_1920x1080_948_392.png",
}
REQUIRED_TEMPLATES: Tuple[str, ...] = tuple(STREET_TEMPLATES)


class CalibrationError(RuntimeError):
    """The calibration table is missing, malformed or incomplete."""


@dataclass(frozen=True)
class ActionBindings:
    """Inputs sent by the hunt, in ok-script key names."""

    back: str = "esc"
    walk_forward: str = "w"
    walk_back: str = "s"
    strafe_left: str = "a"
    strafe_right: str = "d"
    interact: str = "f"
    observe: str = "right"
    expose: str = "left"

    def validate(self) -> None:
        for name in (
            "back", "walk_forward", "walk_back", "strafe_left", "strafe_right",
            "interact", "observe", "expose",
        ):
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
    templates: Mapping[str, str] = field(default_factory=lambda: dict(STREET_TEMPLATES))

    @property
    def template_dir(self) -> Path:
        return TEMPLATE_ROOT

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
    action_fields = (
        "back", "walk_forward", "walk_back", "strafe_left", "strafe_right",
        "interact", "observe", "expose",
    )
    unknown = set(raw_actions) - set(action_fields)
    if unknown:
        raise CalibrationError(f"标定档 {width}x{height} 含未知动作绑定：{sorted(unknown)}")
    defaults = ActionBindings()
    actions = ActionBindings(**{
        name: str(raw_actions.get(name, getattr(defaults, name)))
        for name in action_fields
    })
    actions.validate()
    if "templates" in entry:
        raw_templates = entry["templates"]
        if not isinstance(raw_templates, Mapping):
            raise CalibrationError(f"标定档 {width}x{height} 的 templates 必须是对象。")
        templates = {str(key): str(value) for key, value in raw_templates.items()}
    else:
        # The shipped 1920x1080 glyph registry is the default for every profile.
        templates = dict(STREET_TEMPLATES)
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


def unverified_attempts_allowed() -> bool:
    """All builds may trial registered unverified profiles.

    Packaged releases and source/dev checkouts alike start the task on the
    unverified profiles for real-device use.  The trial does not mark the
    profile ``verified`` or rewrite calibration data; confidence stays an
    explicit provenance flag until real native full-frame calibration exists.
    """
    return True


def resolve_profile(
    width: int, height: int, calibration: Optional[Calibration] = None,
    *, allow_unverified: bool = False,
) -> ProfileSpec:
    """Return a registered, complete profile, or fail closed.

    Unverified profiles remain refused unless the caller explicitly passes
    ``allow_unverified=True`` (the task policy enables this for all builds).
    Template completeness and geometry checks still apply to those trials.
    """
    table = calibration if calibration is not None else load_calibration()
    profile = table.profile_for(int(width), int(height))
    if profile is None:
        known = " / ".join(f"{p.name}" for p in table.profiles)
        raise HuntExit(
            f"当前游戏画面 {width}x{height} 不在已登记的 16:9 标定档（{known}）内，"
            "未开始自动刷狼人，也未发送任何输入。"
        )
    missing = profile.missing_template_keys()
    if missing:
        raise HuntExit(f"分辨率档 {profile.name} 缺少模板登记：{', '.join(missing)}，不启动自动刷狼人。")
    missing_files = profile.missing_template_files()
    if missing_files:
        raise HuntExit(
            f"分辨率档 {profile.name} 缺少真实模板文件：{missing_files[0].name}，不启动自动刷狼人。"
        )
    if not profile.verified and not allow_unverified:
        raise HuntExit(
            f"分辨率档 {profile.name} 尚未取得原生 16:9 实机整帧样本（裁剪模板与合成画面不算验证），"
            "按未验证处理，不启动自动刷狼人，也未发送任何输入。"
        )
    return profile
