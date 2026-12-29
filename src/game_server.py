"""Server channel, account binding and game-clock helpers.

The game ships separate launchers for the mainland official channel, the
Bilibili channel and the international channel.  ok-spa never guesses between
them when the user selected one: an installation is matched by launcher file
name, path tokens and the SDK marker DLLs bundled with the client, and an
ambiguous or mismatching directory is rejected before any process is started.

The same profile carries the server timezone and daily/weekly reset clock used
by task profiles and scheduled account rotation.  Only a masked UID is stored
for the optional bound account; full phone numbers, UIDs and credentials are
never persisted.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
import os
from pathlib import Path
import re
from typing import Mapping

CHANNEL_AUTO = "auto"
CHANNEL_OFFICIAL_CN = "official_cn"
CHANNEL_BILIBILI_CN = "bilibili_cn"
CHANNEL_GLOBAL = "global"
CHANNEL_CHOICES = (
    CHANNEL_AUTO,
    CHANNEL_OFFICIAL_CN,
    CHANNEL_BILIBILI_CN,
    CHANNEL_GLOBAL,
)
ROTATION_BLOCKED_CHANNELS = frozenset((CHANNEL_BILIBILI_CN, CHANNEL_GLOBAL))

DEFAULT_DAILY_RESET = 4 * 60  # 04:00
MAX_SERVER_NAME = 40

_MASKED_UID = re.compile(r"^\d{2}\*{3}\d{2}$")
_TIMEZONE_RE = re.compile(
    r"^(?:UTC|GMT)?\s*([+-])\s*(\d{1,2})(?::?(\d{2}))?$", re.IGNORECASE
)
_CLOCK_RE = re.compile(r"^(\d{1,2}):(\d{2})$")

_CHANNEL_ALIASES = {
    "auto": CHANNEL_AUTO, "detect": CHANNEL_AUTO, "auto detect": CHANNEL_AUTO,
    "automatic": CHANNEL_AUTO, "自动": CHANNEL_AUTO, "自动检测": CHANNEL_AUTO,
    "official_cn": CHANNEL_OFFICIAL_CN, "official": CHANNEL_OFFICIAL_CN,
    "official (cn)": CHANNEL_OFFICIAL_CN, "official cn": CHANNEL_OFFICIAL_CN,
    "cn": CHANNEL_OFFICIAL_CN, "国服": CHANNEL_OFFICIAL_CN, "官服": CHANNEL_OFFICIAL_CN,
    "bilibili_cn": CHANNEL_BILIBILI_CN, "bilibili": CHANNEL_BILIBILI_CN,
    "bilibili (cn)": CHANNEL_BILIBILI_CN, "bili": CHANNEL_BILIBILI_CN,
    "b服": CHANNEL_BILIBILI_CN, "b站": CHANNEL_BILIBILI_CN,
    "global": CHANNEL_GLOBAL, "international": CHANNEL_GLOBAL,
    "global (intl)": CHANNEL_GLOBAL, "intl": CHANNEL_GLOBAL,
    "国际服": CHANNEL_GLOBAL, "国际": CHANNEL_GLOBAL,
}

_CHANNEL_LAUNCHER_NAMES = {
    "silverpalacelaunchercn.exe": CHANNEL_OFFICIAL_CN,
    "silverpalacelauncherbilibili.exe": CHANNEL_BILIBILI_CN,
    "silverpalacelauncherglobal.exe": CHANNEL_GLOBAL,
}
_CHANNEL_SDK_MARKERS = {
    "silverpalacesdk.dll": CHANNEL_OFFICIAL_CN,
    "pcgamesdk.dll": CHANNEL_BILIBILI_CN,
    "globalsdk.dll": CHANNEL_GLOBAL,
}
_PATH_TOKENS = {
    CHANNEL_BILIBILI_CN: (
        "silverpalacelauncherbilibili", "silverpalacebilibili", "silverpalace bilibili",
        "silverpalace_bilibili", "silverpalacebili", "silverpalace_bili",
    ),
    CHANNEL_GLOBAL: (
        "silverpalacelauncherglobal", "silverpalaceglobal", "silverpalace global",
        "silverpalace_global", "launcherglobal",
    ),
    CHANNEL_OFFICIAL_CN: (
        "silverpalacelaunchercn", "silverpalacecn", "silverpalace cn",
        "silverpalace_cn", "launchercn",
    ),
}
_SDK_SEARCH_DEPTH = 5
_SDK_SEARCH_LIMIT = 4000


class GameServerError(ValueError):
    """A channel, server profile or clock value is not valid."""


def normalize_channel(value, *, default=CHANNEL_AUTO) -> str:
    """Return the canonical channel name; empty values map to ``default``."""
    if value is None:
        return default
    if isinstance(value, str):
        text = value.strip().lower()
        if not text:
            return default
        if text in _CHANNEL_ALIASES:
            return _CHANNEL_ALIASES[text]
    raise GameServerError(f"不支持的区服通道：{value}")


def parse_timezone_offset(value) -> int | None:
    """Return minutes east of UTC, or ``None`` to follow the system timezone."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise GameServerError("服务器时区无效")
    if isinstance(value, int):
        offset = value
    else:
        text = str(value).strip()
        if not text or text.lower() in {
            "system", "local", "follow", "follow system", "跟随系统", "系统", "本地",
        }:
            return None
        match = _TIMEZONE_RE.match(text)
        if match is None:
            raise GameServerError("服务器时区请留空（跟随电脑）或填写 UTC+08:00 / UTC-05:30")
        sign = 1 if match.group(1) == "+" else -1
        hours = int(match.group(2))
        minutes = int(match.group(3) or 0)
        if minutes >= 60 or hours > 14 or (hours == 14 and minutes):
            raise GameServerError("服务器时区超出范围（UTC-12:00 至 UTC+14:00）")
        offset = sign * (hours * 60 + minutes)
    if not -12 * 60 <= offset <= 14 * 60:
        raise GameServerError("服务器时区超出范围（UTC-12:00 至 UTC+14:00）")
    return offset


def format_timezone_offset(offset: int | None) -> str:
    if offset is None:
        return ""
    sign = "+" if offset >= 0 else "-"
    hours, minutes = divmod(abs(int(offset)), 60)
    return f"UTC{sign}{hours:02d}:{minutes:02d}"


def parse_clock_minutes(value, *, default: int | None = None) -> int:
    """Parse ``HH:MM`` (or an integer minute count) into minutes after midnight."""
    if value is None:
        if default is not None:
            return default
        raise GameServerError("刷新时间不能为空")
    if isinstance(value, bool):
        raise GameServerError("刷新时间无效")
    if isinstance(value, int):
        minutes = value
    else:
        text = str(value).strip()
        if not text and default is not None:
            return default
        match = _CLOCK_RE.match(text)
        if match is None:
            raise GameServerError("刷新时间请填写 HH:MM（例如 04:00）")
        hours = int(match.group(1))
        minute = int(match.group(2))
        if hours > 23 or minute > 59:
            raise GameServerError("刷新时间超出范围（00:00–23:59）")
        minutes = hours * 60 + minute
    if not 0 <= minutes <= 23 * 60 + 59:
        raise GameServerError("刷新时间超出范围（00:00–23:59）")
    return minutes


def format_clock_minutes(minutes: int) -> str:
    hours, minute = divmod(int(minutes), 60)
    return f"{hours:02d}:{minute:02d}"


_WEEKDAY_NAMES = {
    "1": 0, "mon": 0, "monday": 0, "周一": 0, "星期一": 0,
    "2": 1, "tue": 1, "tuesday": 1, "周二": 1, "星期二": 1,
    "3": 2, "wed": 2, "wednesday": 2, "周三": 2, "星期三": 2,
    "4": 3, "thu": 3, "thursday": 3, "周四": 3, "星期四": 3,
    "5": 4, "fri": 4, "friday": 4, "周五": 4, "星期五": 4,
    "6": 5, "sat": 5, "saturday": 5, "周六": 5, "星期六": 5,
    "7": 6, "sun": 6, "sunday": 6, "周日": 6, "周天": 6, "星期日": 6, "星期天": 6,
}


def normalize_weekly_weekday(value) -> int:
    """Return Monday=0 … Sunday=6 from a 1–7 value or a weekday name."""
    if isinstance(value, bool):
        raise GameServerError("每周刷新日无效")
    if isinstance(value, int):
        if 1 <= value <= 7:
            return value - 1
        raise GameServerError("每周刷新日需要 1–7（周一至周日）")
    text = str(value or "").strip().lower()
    if text in _WEEKDAY_NAMES:
        return _WEEKDAY_NAMES[text]
    raise GameServerError("每周刷新日需要 1–7（周一至周日）")


def format_weekly_weekday(weekday: int) -> str:
    return str(int(weekday) + 1)


def parse_weekdays_list(value) -> tuple[int, ...]:
    """Parse an optional list of 1–7 days into sorted Monday=0 values."""
    if value is None:
        return ()
    if isinstance(value, str):
        parts = [part.strip() for part in value.replace("，", ",").split(",") if part.strip()]
    elif isinstance(value, (list, tuple, set)):
        parts = list(value)
    else:
        raise GameServerError("每周执行日需要 1–7，用逗号分隔")
    days = {normalize_weekly_weekday(part) for part in parts}
    return tuple(sorted(days))


def format_weekdays_list(days) -> str:
    return ",".join(str(int(day) + 1) for day in sorted(set(days)))


def _path_evidence(path: str | os.PathLike | None) -> set[str]:
    if not path:
        return set()
    text = os.fspath(path)
    evidence: set[str] = set()
    name = os.path.basename(text).casefold()
    if name in _CHANNEL_LAUNCHER_NAMES:
        evidence.add(_CHANNEL_LAUNCHER_NAMES[name])
    normalized_path = text.replace("\\", "/").casefold()
    segments = [segment for segment in normalized_path.split("/") if segment]
    for segment in segments:
        for channel, tokens in _PATH_TOKENS.items():
            if any(token in segment for token in tokens):
                evidence.add(channel)
        if segment in ("bilibili", "bili"):
            evidence.add(CHANNEL_BILIBILI_CN)
        if "silverpalace" in segment or "silver palace" in segment or "白银之城" in segment:
            if segment.endswith("global") or " global" in segment or "_global" in segment:
                evidence.add(CHANNEL_GLOBAL)
    return evidence


def _marker_evidence(root: str | os.PathLike | None) -> set[str]:
    if not root:
        return set()
    folder = Path(root)
    if folder.is_file():
        folder = folder.parent
    if not folder.is_dir():
        return set()
    evidence: set[str] = set()
    seen = 0
    base_depth = len(folder.parts)
    try:
        for current, dirs, files in os.walk(folder):
            current_path = Path(current)
            depth = len(current_path.parts) - base_depth
            if depth >= _SDK_SEARCH_DEPTH:
                dirs[:] = []
            for filename in files:
                seen += 1
                if seen > _SDK_SEARCH_LIMIT:
                    return evidence
                channel = _CHANNEL_SDK_MARKERS.get(filename.casefold())
                if channel:
                    evidence.add(channel)
    except OSError:
        return evidence
    return evidence


def detect_channel_evidence(path: str | os.PathLike | None, *,
                            include_markers: bool = True) -> tuple[str | None, tuple[str, ...]]:
    """Return ``(channel, conflicting_channels)`` for one installation path.

    The channel is returned only when every signal points at the same one;
    conflicting SDK markers or directory names produce ``(None, channels)`` so
    callers can fail closed instead of picking one arbitrarily.
    """
    evidence = _path_evidence(path)
    if include_markers:
        evidence.update(_marker_evidence(path))
    if len(evidence) == 1:
        return next(iter(evidence)), tuple(sorted(evidence))
    if len(evidence) > 1:
        return None, tuple(sorted(evidence))
    return None, ()


def launcher_channel_error(path: str | os.PathLike | None, requested: str) -> str:
    """Return a user-facing reason when ``path`` cannot serve ``requested``."""
    channel = normalize_channel(requested)
    if channel == CHANNEL_AUTO:
        return ""
    inferred, conflicts = detect_channel_evidence(path)
    if conflicts and len(conflicts) > 1:
        return (
            f"无法启动《白银之城》：检测到多个区服的安装文件（{', '.join(conflicts)}），"
            f"与所选通道 {channel} 冲突，已拒绝启动。"
        )
    if inferred is None:
        if channel == CHANNEL_OFFICIAL_CN:
            # Existing CN installs may not carry an SDK marker next to the
            # launcher; absence of evidence is not treated as another channel.
            return ""
        return (
            f"无法启动《白银之城》：无法确认该安装目录属于所选通道 {channel}，已拒绝启动以避免启动错区服。"
        )
    if inferred != channel:
        return (
            f"无法启动《白银之城》：安装目录属于通道 {inferred}，"
            f"与所选通道 {channel} 不一致，已拒绝启动。"
        )
    return ""


@dataclass(frozen=True)
class ServerProfile:
    """Channel, server clock and optional bound account for the game client."""

    channel: str = CHANNEL_AUTO
    server: str = ""
    timezone_offset: int | None = None
    daily_reset: int = DEFAULT_DAILY_RESET
    weekly_weekday: int = 0
    bound_uid: str = ""

    def __post_init__(self):
        channel = normalize_channel(self.channel)
        server = str(self.server or "").strip()
        if len(server) > MAX_SERVER_NAME:
            raise GameServerError(f"区服名称最多 {MAX_SERVER_NAME} 个字符")
        if any(ord(char) < 32 for char in server):
            raise GameServerError("区服名称不能包含控制字符")
        offset = parse_timezone_offset(self.timezone_offset)
        daily = parse_clock_minutes(self.daily_reset)
        weekday = self.weekly_weekday
        if isinstance(weekday, bool) or not isinstance(weekday, int) or not 0 <= weekday <= 6:
            raise GameServerError("每周刷新日需要 1–7（周一至周日）")
        bound = str(self.bound_uid or "").strip()
        if bound and not _MASKED_UID.match(bound):
            raise GameServerError("绑定账号 UID 必须只保存脱敏值（如 12***89）")
        object.__setattr__(self, "channel", channel)
        object.__setattr__(self, "server", server)
        object.__setattr__(self, "timezone_offset", offset)
        object.__setattr__(self, "daily_reset", daily)
        object.__setattr__(self, "weekly_weekday", weekday)
        object.__setattr__(self, "bound_uid", bound)

    @classmethod
    def from_payload(cls, payload: Mapping | None) -> "ServerProfile":
        if payload is None:
            return cls()
        if isinstance(payload, cls):
            return payload
        if not isinstance(payload, Mapping):
            raise GameServerError("区服配置必须是对象")
        return cls(
            channel=payload.get("channel", CHANNEL_AUTO),
            server=payload.get("server", ""),
            timezone_offset=payload.get("timezone"),
            daily_reset=payload.get("daily_reset", format_clock_minutes(DEFAULT_DAILY_RESET)),
            weekly_weekday=normalize_weekly_weekday(payload.get("weekly_weekday", 1)),
            bound_uid=payload.get("bound_uid", ""),
        )

    def payload(self) -> dict:
        return {
            "channel": self.channel,
            "server": self.server,
            "timezone": format_timezone_offset(self.timezone_offset),
            "daily_reset": format_clock_minutes(self.daily_reset),
            "weekly_weekday": self.weekly_weekday + 1,
            "bound_uid": self.bound_uid,
        }

    def _zone(self):
        if self.timezone_offset is None:
            return None
        return timezone(timedelta(minutes=self.timezone_offset))

    def wall_datetime(self, now=None) -> datetime:
        """Return an aware datetime in the configured server timezone."""
        if now is None:
            moment = datetime.now(timezone.utc)
        elif isinstance(now, (int, float)) and not isinstance(now, bool):
            moment = datetime.fromtimestamp(float(now), timezone.utc)
        elif isinstance(now, datetime):
            moment = now
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=datetime.now().astimezone().tzinfo)
        else:
            raise GameServerError("时间参数必须是时间戳或 datetime")
        zone = self._zone()
        return moment.astimezone(zone) if zone is not None else moment.astimezone()

    def game_datetime(self, now=None) -> datetime:
        return self.wall_datetime(now) - timedelta(minutes=self.daily_reset)

    def game_day(self, now=None) -> date:
        return self.game_datetime(now).date()

    def game_weekday(self, now=None) -> int:
        """Monday=0 … Sunday=6 for the current game day."""
        return self.game_day(now).weekday()

    def game_weekday_number(self, now=None) -> int:
        """Monday=1 … Sunday=7, matching the task-profile weekday setting."""
        return self.game_weekday(now) + 1

    def week_start(self, now=None) -> date:
        day = self.game_day(now)
        delta = (day.weekday() - self.weekly_weekday) % 7
        return day - timedelta(days=delta)

    def login_policy(self) -> tuple[bool, str]:
        """Whether automatic login clicks and account rotation may run."""
        if self.channel in ROTATION_BLOCKED_CHANNELS:
            label = "B 服" if self.channel == CHANNEL_BILIBILI_CN else "国际服"
            return (
                False,
                f"当前通道为{label}，已暂停自动登录与多账号轮换，请手动完成登录",
            )
        if self.bound_uid:
            return (
                False,
                f"已绑定账号 UID {self.bound_uid}，已暂停自动登录与多账号轮换，请手动完成登录",
            )
        return True, ""

    def rotation_policy(self) -> tuple[bool, str]:
        return self.login_policy()


def server_profile_payload(profile: ServerProfile | Mapping | None) -> dict:
    if isinstance(profile, ServerProfile):
        return profile.payload()
    if isinstance(profile, Mapping):
        return ServerProfile.from_payload(profile).payload()
    return ServerProfile().payload()
