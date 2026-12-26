"""Claim boundary checks and pending-charge accounting for the street hunt."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Optional

from src.claim_budget import ClaimBudget

from .model import (
    ButtonSignal,
    CLAIM_COST_CHOICES,
    HuntExit,
    IDLE_STAMINA_MAX,
    Observation,
    SCREEN_CLAIM_OFFER,
)

LEDGER_GROUP = "street_hunt"
LEDGER_KIND = "street_hunt_reward"


@dataclass(frozen=True)
class ClaimDecision:
    allowed: bool
    reason: str = ""


def evaluate_claim(observation: Observation, *, remaining: int) -> ClaimDecision:
    """Decide from observed evidence whether a claim click is allowed.

    Only a recognised claim-offer screen with a cost of exactly 10 or 20
    idle-stamina (空闲行程) and a readable remaining balance in 0..300 that
    covers that cost may be clicked.  Everything else fails closed.
    """
    if remaining <= 0:
        return ClaimDecision(False, "领奖次数已用完")
    if observation.screen != SCREEN_CLAIM_OFFER:
        return ClaimDecision(False, "当前不是领奖界面")
    cost = observation.claim_cost
    if type(cost) is not int or cost not in CLAIM_COST_CHOICES:
        return ClaimDecision(
            False,
            f"未识别到有效的领奖消耗（{cost!r}）：只支持 10 或 20 空闲行程，未点击领奖。",
        )
    idle = observation.idle_remaining
    if idle is None:
        return ClaimDecision(False, "未识别到剩余空闲行程，未点击领奖。")
    if isinstance(idle, bool) or not isinstance(idle, int) or idle < 0 or idle > IDLE_STAMINA_MAX:
        return ClaimDecision(
            False, f"剩余空闲行程 {idle!r} 超出 0-{IDLE_STAMINA_MAX} 范围，未点击领奖。",
        )
    if idle < cost:
        return ClaimDecision(
            False,
            f"剩余空闲行程 {idle} 不足以支付本次 {cost} 空闲行程，未点击领奖。",
        )
    return ClaimDecision(True)


class StreetClaim:
    """Bounded claim count backed by the shared pending-charge ledger."""

    def __init__(
        self,
        task: Any,
        limit: int,
        *,
        ledger: Any = None,
        stop: Callable[[str], Exception] = HuntExit,
    ):
        self.budget = ClaimBudget(
            task,
            int(limit),
            stop,
            ledger=ledger,
            group=LEDGER_GROUP,
            detail={"task": "street_hunt"},
        )

    @property
    def limit(self) -> int:
        return self.budget.limit

    @property
    def remaining(self) -> int:
        return self.budget.remaining

    @property
    def confirmed(self) -> int:
        return self.budget.confirmed

    @property
    def pending(self) -> Optional[str]:
        return self.budget.pending

    def preflight(self) -> None:
        self.budget.preflight()

    def evaluate(self, observation: Observation) -> ClaimDecision:
        return evaluate_claim(observation, remaining=self.budget.remaining)

    def dispatch(self, click: Callable[[], None]) -> None:
        self.budget.dispatch(click, kind=LEDGER_KIND, source="street_hunt")

    def received(self) -> None:
        self.budget.received()

    def check_complete(self) -> None:
        self.budget.check_complete()

    def with_pending(self, message: str) -> str:
        return self.budget.with_pending(message)
