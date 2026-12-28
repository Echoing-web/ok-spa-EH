"""Validation and parsing for AutoGatherRouteTask settings."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from .routes import RouteError, clean_name, clean_start

MODE_PLAYBACK = "Playback"
MODE_RECORD = "Record"
MODES = (MODE_PLAYBACK, MODE_RECORD)
MIN_ROUNDS = 1
MAX_ROUNDS = 99
MAX_START_SEGMENT = 999
MIN_COMBAT_TIMEOUT = 10
MAX_COMBAT_TIMEOUT = 900
DEFAULT_COMBAT_TIMEOUT = 180


@dataclass(frozen=True)
class PatrolSettings:
    mode: str = MODE_PLAYBACK
    routes: tuple[str, ...] = ()
    rounds: int = 1
    start_segment: int = 0
    record_name: str = ""
    start_note: str = ""
    fight_when_attacked: bool = True
    combat_timeout: int = DEFAULT_COMBAT_TIMEOUT


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def validate_setting(key: str, value: Any):
    """Return an English validation message for ``key``, or ``None`` when valid."""
    if key == "Mode":
        if value not in MODES:
            return "Mode must be Playback or Record."
        return None
    if key == "Routes":
        if not isinstance(value, (list, tuple)):
            return "Routes must be a list of saved route names."
        seen = set()
        for item in value:
            if not isinstance(item, str):
                return "Routes must contain only saved route names."
            try:
                name = clean_name(item)
            except RouteError:
                return "Routes contains an invalid route name."
            folded = name.casefold()
            if folded in seen:
                return "Routes must not contain duplicate names."
            seen.add(folded)
        return None
    if key == "Rounds":
        if not _is_int(value) or not MIN_ROUNDS <= value <= MAX_ROUNDS:
            return "Rounds must be an integer from 1 to 99."
        return None
    if key == "Start Segment":
        if not _is_int(value) or not 0 <= value <= MAX_START_SEGMENT:
            return "Start Segment must be an integer from 0 to 999."
        return None
    if key == "Record Name":
        if not isinstance(value, str):
            return "Record Name must be text."
        if value.strip():
            try:
                clean_name(value)
            except RouteError:
                return (
                    "Record Name may contain up to 32 letters, digits, Chinese characters, "
                    "spaces, underscores or hyphens, and cannot be a reserved Windows name."
                )
        return None
    if key == "Start Note":
        if not isinstance(value, str):
            return "Start Note must be text."
        try:
            clean_start(value)
        except RouteError:
            return "Start Note must be at most 120 printable characters and no control characters."
        return None
    if key == "Fight When Attacked":
        if not isinstance(value, bool):
            return "Fight When Attacked must be true or false."
        return None
    if key == "Combat Timeout (seconds)":
        if not _is_int(value) or not MIN_COMBAT_TIMEOUT <= value <= MAX_COMBAT_TIMEOUT:
            return "Combat Timeout (seconds) must be an integer from 10 to 900."
        return None
    return None


def parse_settings(config: Mapping[str, Any]) -> PatrolSettings:
    """Parse task config into validated settings, failing closed on bad values."""
    values = {
        "Mode": config.get("Mode", MODE_PLAYBACK),
        "Routes": config.get("Routes", []),
        "Rounds": config.get("Rounds", 1),
        "Start Segment": config.get("Start Segment", 0),
        "Record Name": config.get("Record Name", ""),
        "Start Note": config.get("Start Note", ""),
        "Fight When Attacked": config.get("Fight When Attacked", True),
        "Combat Timeout (seconds)": config.get(
            "Combat Timeout (seconds)", DEFAULT_COMBAT_TIMEOUT,
        ),
    }
    for key, value in values.items():
        error = validate_setting(key, value)
        if error:
            raise ValueError(error)
    routes = []
    seen = set()
    for item in values["Routes"]:
        name = clean_name(item)
        folded = name.casefold()
        if folded in seen:
            raise ValueError("Routes must not contain duplicate names.")
        seen.add(folded)
        routes.append(name)
    record_name = values["Record Name"].strip()
    if record_name:
        record_name = clean_name(record_name)
    return PatrolSettings(
        mode=values["Mode"],
        routes=tuple(routes),
        rounds=int(values["Rounds"]),
        start_segment=int(values["Start Segment"]),
        record_name=record_name,
        start_note=clean_start(values["Start Note"]),
        fight_when_attacked=bool(values["Fight When Attacked"]),
        combat_timeout=int(values["Combat Timeout (seconds)"]),
    )
