"""Shared value types and exit type for the automatic street werewolf hunt."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Tuple

REFERENCE_WIDTH = 1920
REFERENCE_HEIGHT = 1080

ALL_PATROL_POINTS: Tuple[int, ...] = tuple(range(1, 17))
PATROL_POINT_COUNT = len(ALL_PATROL_POINTS)

DEFAULT_HUNT_LIMIT = 3
DEFAULT_CLAIM_LIMIT = 0
MAX_HUNT_LIMIT = 99
MAX_CLAIM_LIMIT = 99
MAX_EXPOSE_PRESSES = 3

SCREEN_UNKNOWN = "unknown"
SCREEN_WORLD = "world"
SCREEN_BATTLE = "battle"
SCREEN_DEFEAT = "defeat"
SCREEN_RESULTS = "results"
SCREEN_CLAIM_OFFER = "claim_offer"
SCREEN_CLAIM_RECEIPT = "claim_receipt"

SCREENS = (
    SCREEN_WORLD,
    SCREEN_BATTLE,
    SCREEN_DEFEAT,
    SCREEN_RESULTS,
    SCREEN_CLAIM_OFFER,
    SCREEN_CLAIM_RECEIPT,
)
# Screens shown after a fight has already been decided.
SETTLEMENT_SCREENS = frozenset({
    SCREEN_RESULTS,
    SCREEN_CLAIM_OFFER,
    SCREEN_CLAIM_RECEIPT,
})

# Claim costs (空闲行程) the task is allowed to pay; anything else stops.
CLAIM_COST_CHOICES: Tuple[int, ...] = (10, 20)
# Idle-stamina ("空闲行程") read from the top bar is shown as x/300.
IDLE_STAMINA_MAX = 300

REASON_HUNT_LIMIT = "hunt_limit_reached"
REASON_CLAIM_LIMIT = "claim_limit_reached"


class HuntExit(RuntimeError):
    """A fail-closed stop: after this is raised no further input is sent."""


@dataclass(frozen=True)
class PatrolPin:
    """A patrol-point marker matched on the map (1920x1080 logical coords)."""

    point: int
    x: int
    y: int
    score: float = 1.0


@dataclass(frozen=True)
class TargetSignal:
    """A disguised werewolf / wax corpse / banshee marker in the world."""

    x: int
    y: int
    kind: str = "werewolf"
    score: float = 1.0


@dataclass(frozen=True)
class ButtonSignal:
    """A clickable button centre in 1920x1080 logical coordinates."""

    x: int
    y: int
    score: float = 1.0


@dataclass(frozen=True)
class Observation:
    """One frame reduced to the facts the state machine acts on.

    Signals that are not present are ``None``/empty; an empty observation is
    always the unknown screen and never triggers an input.
    """

    screen: str = SCREEN_UNKNOWN
    target: Optional[TargetSignal] = None
    expose_prompt: bool = False
    claim_button: Optional[ButtonSignal] = None
    claim_cost: Optional[int] = None
    idle_remaining: Optional[int] = None
    patrol: Tuple[PatrolPin, ...] = ()

    @property
    def is_settlement(self) -> bool:
        return self.screen in SETTLEMENT_SCREENS


@dataclass(frozen=True)
class HuntResult:
    """Summary of one finished run (normal stop, not an error)."""

    caught: int
    claims: int
    reason: str

    def message(self) -> str:
        if self.reason == REASON_CLAIM_LIMIT:
            return (
                f"领奖次数已用完：本轮共揭发 {self.caught} 个目标，"
                f"确认到账 {self.claims} 次领奖，已停止。"
            )
        return (
            f"已达到本轮揭发数量上限：共揭发 {self.caught} 个目标，"
            f"确认到账 {self.claims} 次领奖，已停止。"
        )
