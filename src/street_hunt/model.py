"""Shared constants and the fail-closed exit type for the street hunt."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Tuple

REFERENCE_WIDTH = 1920
REFERENCE_HEIGHT = 1080

ALL_PATROL_POINTS: Tuple[int, ...] = tuple(range(1, 17))
PATROL_POINT_COUNT = len(ALL_PATROL_POINTS)

DEFAULT_HUNT_LIMIT = 3
DEFAULT_CLAIM_LIMIT = 0
MAX_HUNT_LIMIT = 99
MAX_CLAIM_LIMIT = 99

# Claim costs (空闲行程) the task is allowed to pay; anything else stops.
CLAIM_COST_CHOICES: Tuple[int, ...] = (10, 20)
WORTH = 1000  # each idle trip point pays 1000 古董币
# Idle-stamina ("空闲行程") read from the bar is shown as x/300.
IDLE_STAMINA_MAX = 300

# Page names returned by the real-frame vision adapter.
PAGE_WORLD = "world"
PAGE_UNKNOWN = "unknown"


class HuntExit(RuntimeError):
    """A fail-closed stop: after this is raised no further input is sent."""


@dataclass
class HuntResult:
    """What one run of the hunt did, as reported back to the task."""

    reason: str
    caught: int
    claims: int
    visited: int
    skipped: int = 0
    walked: bool = False

    def message(self) -> str:
        parts = [f"抓取 {self.caught} 次", f"已领奖 {self.claims} 次"]
        if self.visited:
            parts.append(f"到访巡逻点 {self.visited} 个")
        if self.skipped:
            parts.append(f"跳过未打开巡逻点 {self.skipped} 个")
        return f"自动刷狼人结束（{self.reason}）：" + "，".join(parts) + "。"