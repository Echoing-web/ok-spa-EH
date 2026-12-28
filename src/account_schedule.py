"""Timed account-rotation schedule (interval or daily wall-clock time).

Scheduling is evaluated by the existing Auto Login trigger task on its normal
frame cadence; there is no separate timer thread or scheduler.  Missed
triggers are not replayed: a due check that passes moves the anchor to the
current time, so a closed app waits for the next interval or daily slot
instead of firing a burst on startup.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time as wall_time
from typing import Mapping

from src.game_server import (
    GameServerError,
    ServerProfile,
    format_clock_minutes,
    format_weekdays_list,
    parse_clock_minutes,
    parse_weekdays_list,
)

SCHEDULE_OFF = "off"
SCHEDULE_INTERVAL = "interval"
SCHEDULE_DAILY = "daily"
SCHEDULE_MODES = (SCHEDULE_OFF, SCHEDULE_INTERVAL, SCHEDULE_DAILY)
INTERVAL_MIN_MINUTES = 1
INTERVAL_MAX_MINUTES = 7 * 24 * 60
DEFAULT_INTERVAL_MINUTES = 240
DEFAULT_DAILY_TIME = 4 * 60 + 30


class ScheduleError(ValueError):
    """A rotation schedule is not valid."""


def normalize_schedule_mode(value) -> str:
    if value is None:
        return SCHEDULE_OFF
    if isinstance(value, str):
        text = value.strip().lower()
        if not text:
            return SCHEDULE_OFF
        if text in ("off", "none", "disabled", "manual", "关闭", "关闭定时"):
            return SCHEDULE_OFF
        if text in ("interval", "every", "定时", "间隔", "按间隔"):
            return SCHEDULE_INTERVAL
        if text in ("daily", "day", "每天", "每日", "按天"):
            return SCHEDULE_DAILY
    raise ScheduleError(f"不支持的定时模式：{value}")


def epoch_seconds(value) -> float:
    if value is None:
        return datetime.now().timestamp()
    if isinstance(value, bool):
        raise ScheduleError("时间参数无效")
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.astimezone()
        return value.timestamp()
    raise ScheduleError("时间参数必须是时间戳或 datetime")


@dataclass(frozen=True)
class RotationSchedule:
    mode: str = SCHEDULE_OFF
    interval_minutes: int = DEFAULT_INTERVAL_MINUTES
    daily_time: int = DEFAULT_DAILY_TIME
    weekdays: tuple[int, ...] = ()

    def __post_init__(self):
        try:
            mode = normalize_schedule_mode(self.mode)
            interval = self.interval_minutes
            if isinstance(interval, bool) or not isinstance(interval, int):
                raise ScheduleError("轮换间隔需要整数分钟")
            if not INTERVAL_MIN_MINUTES <= interval <= INTERVAL_MAX_MINUTES:
                raise ScheduleError(
                    f"轮换间隔需要在 {INTERVAL_MIN_MINUTES}–{INTERVAL_MAX_MINUTES} 分钟之间"
                )
            daily = parse_clock_minutes(self.daily_time)
            raw_weekdays = self.weekdays
            if raw_weekdays is None:
                raw_weekdays = ()
            if isinstance(raw_weekdays, str):
                weekdays = parse_weekdays_list(raw_weekdays)
            elif isinstance(raw_weekdays, (list, tuple, set)):
                days = []
                for day in raw_weekdays:
                    if isinstance(day, bool) or not isinstance(day, int) or not 0 <= day <= 6:
                        raise ScheduleError("每周执行日需要 1–7（周一至周日）")
                    days.append(day)
                weekdays = tuple(sorted(set(days)))
            else:
                raise ScheduleError("每周执行日需要 1–7，用逗号分隔")
        except (GameServerError, ScheduleError) as error:
            raise ScheduleError(str(error)) from error
        object.__setattr__(self, "mode", mode)
        object.__setattr__(self, "interval_minutes", interval)
        object.__setattr__(self, "daily_time", daily)
        object.__setattr__(self, "weekdays", weekdays)

    @property
    def enabled(self) -> bool:
        return self.mode != SCHEDULE_OFF

    @classmethod
    def from_payload(cls, payload: Mapping | None) -> "RotationSchedule":
        if payload is None:
            return cls()
        if isinstance(payload, cls):
            return payload
        if not isinstance(payload, Mapping):
            raise ScheduleError("定时轮换配置必须是对象")
        try:
            return cls(
                mode=payload.get("mode", SCHEDULE_OFF),
                interval_minutes=payload.get("interval_minutes", DEFAULT_INTERVAL_MINUTES),
                daily_time=payload.get(
                    "time", payload.get("daily_time", format_clock_minutes(DEFAULT_DAILY_TIME)),
                ),
                weekdays=parse_weekdays_list(payload.get("weekdays", ())),
            )
        except GameServerError as error:
            raise ScheduleError(str(error)) from error

    def payload(self) -> dict:
        return {
            "mode": self.mode,
            "interval_minutes": self.interval_minutes,
            "time": format_clock_minutes(self.daily_time),
            "weekdays": [day + 1 for day in self.weekdays],
        }


def _anchor_wall(profile: ServerProfile, timestamp: float) -> datetime:
    return profile.wall_datetime(timestamp)


def rotation_due(
    schedule: RotationSchedule,
    profile: ServerProfile,
    now,
    last_triggered_ts: float = 0.0,
    armed_ts: float = 0.0,
) -> bool:
    """Whether the schedule is due at ``now``; never replays missed triggers.

    ``armed_ts`` is written when the schedule is first observed without any
    history.  It is the anchor for the first interval or daily slot, so enabling
    a schedule does not fire immediately.  An explicit trigger moves the anchor
    to the trigger time.
    """
    if not schedule.enabled:
        return False
    now_ts = epoch_seconds(now)
    anchor_ts = float(last_triggered_ts or 0.0) if last_triggered_ts else float(armed_ts or 0.0)
    if anchor_ts <= 0:
        return False
    if schedule.mode == SCHEDULE_INTERVAL:
        return now_ts - anchor_ts >= schedule.interval_minutes * 60
    if schedule.mode != SCHEDULE_DAILY:
        return False
    now_wall = profile.wall_datetime(now_ts)
    anchor_wall = _anchor_wall(profile, anchor_ts)
    if schedule.weekdays and now_wall.weekday() not in schedule.weekdays:
        return False
    slot_minutes = schedule.daily_time
    slot_time = wall_time(slot_minutes // 60, slot_minutes % 60)
    today_slot = datetime.combine(now_wall.date(), slot_time, tzinfo=now_wall.tzinfo)
    if now_wall < today_slot:
        return False
    if anchor_wall.date() < now_wall.date():
        return True
    return anchor_wall < today_slot


def next_due_hint(schedule: RotationSchedule, profile: ServerProfile, now=None) -> str:
    """Short human-readable schedule summary used by the settings page."""
    if schedule.mode == SCHEDULE_INTERVAL:
        interval = schedule.interval_minutes
        hours, minutes = divmod(interval, 60)
        if minutes == 0:
            return f"每 {hours} 小时" if hours else f"每 {interval} 分钟"
        return f"每 {hours} 小时 {minutes} 分钟"
    if schedule.mode == SCHEDULE_DAILY:
        clock = format_clock_minutes(schedule.daily_time)
        days = format_weekdays_list(schedule.weekdays)
        if not days:
            return f"每天 {clock}"
        return f"每周 {days} 的 {clock}"
    return "关闭"
