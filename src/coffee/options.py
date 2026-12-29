"""Option values and validation for Coffee Workshop tasks."""
from __future__ import annotations

MODES = ("Daily", "Fast", "Peak")

LEVEL_AUTO = "Auto"
LEVEL_HIGHEST = "Highest Unlocked"
LEVELS = tuple(f"Level {index}" for index in range(1, 8))
LEVEL_OPTIONS = (LEVEL_AUTO, LEVEL_HIGHEST, *LEVELS)

NAV_ENTER_STAY = "Enter and Stay"
NAV_ENTER_EXIT = "Enter and Exit"
NAV_LOBBY_ONLY = "Lobby Only"
NAVIGATION_OPTIONS = (NAV_ENTER_STAY, NAV_ENTER_EXIT, NAV_LOBBY_ONLY)

MAX_RUNS_MIN = 0
MAX_RUNS_MAX = 99
RESERVE_MIN = 0
RESERVE_MAX = 300
TOTAL_TIMEOUT_MIN = 60
TOTAL_TIMEOUT_MAX = 86400
TOTAL_TIMEOUT_DEFAULT = 1800
IDLE_TOTAL_TIMEOUT_DEFAULT = 3600

IDLE_CONSUME_ALL = "All"
IDLE_CONSUME_PARTIAL = "Partial"
IDLE_CONSUME_OPTIONS = (IDLE_CONSUME_ALL, IDLE_CONSUME_PARTIAL)
IDLE_PARTIAL_MIN = 1
IDLE_PARTIAL_MAX = 15
IDLE_MAX_CLAIMS = 15
IDLE_COST = 20


def valid_int(value, minimum, maximum):
    return type(value) is int and minimum <= value <= maximum


def parse_level(value):
    """Return ``None`` for Auto, ``"highest"`` for Highest Unlocked, or 0-based."""
    if value == LEVEL_AUTO:
        return None
    if value == LEVEL_HIGHEST:
        return "highest"
    if isinstance(value, str) and value in LEVELS:
        return LEVELS.index(value)
    raise ValueError("invalid level")


def validate_mode(value):
    if value not in MODES:
        return "Mode must be Daily, Fast, or Peak."
    return None


def validate_level(value):
    try:
        parse_level(value)
    except ValueError:
        return "Level must be Auto, Highest Unlocked, or Level 1 through Level 7."
    return None


def validate_navigation(value):
    if value not in NAVIGATION_OPTIONS:
        return "Navigation must be Enter and Stay, Enter and Exit, or Lobby Only."
    return None


def validate_consumption(value):
    if value not in IDLE_CONSUME_OPTIONS:
        return "Consumption Mode must be All or Partial."
    return None


def idle_claim_limit(consumption_mode, partial_limit):
    if consumption_mode == IDLE_CONSUME_ALL:
        return IDLE_MAX_CLAIMS
    if consumption_mode == IDLE_CONSUME_PARTIAL and valid_int(
        partial_limit, IDLE_PARTIAL_MIN, IDLE_PARTIAL_MAX
    ):
        return partial_limit
    return 0
