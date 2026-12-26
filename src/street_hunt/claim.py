"""Claim boundary checks and pending-charge accounting for the street hunt."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Optional

from src.claim_budget import ClaimBudget

from .model import (
    CLAIM_COST_CHOICES,
    HuntExit,
    IDLE_STAMINA_MAX,
)

LEDGER_GROUP = "street_hunt"
LEDGER_KIND = "street_hunt_reward"


@dataclass(frozen=True)
class ClaimDecision:
    allowed: bool
    reason: str = ""


def evaluate_claim(*, remaining: int, price: Any, balance: Any) -> ClaimDecision:
    """Decide from the recognised offer and balance whether a claim is allowed.

    Only a strictly recognised claim price of exactly 10 or 20 idle-stamina
    and a balance in 0..300 that covers it may be paid; everything else fails
    closed.  The real callback point (``街.receipt`` receipts) is the upstream
    ``street_ui.offer`` gate, which only returns 10/20 prices.
    """
    if remaining <= 0:
        return ClaimDecision(False, "领奖次数已用完")
    if type(price) is not int or price not in CLAIM_COST_CHOICES:
        return ClaimDecision(
            False,
            f"未识别到有效的领奖消耗（{price!r}）：只支持 10 或 20 空闲行程，未点击领奖。",
        )
    if balance is None:
        return ClaimDecision(False, "未识别到剩余空闲行程，未点击领奖。")
    if isinstance(balance, bool) or not isinstance(balance, int) or balance < 0 or balance > IDLE_STAMINA_MAX:
        return ClaimDecision(
            False, f"剩余空闲行程 {balance!r} 超出 0-{IDLE_STAMINA_MAX} 范围，未点击领奖。",
        )
    if balance < price:
        return ClaimDecision(
            False,
            f"剩余空闲行程 {balance} 不足以支付本次 {price} 空闲行程，未点击领奖。",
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

    def can_claim(self, price: Any, balance: Any) -> ClaimDecision:
        return evaluate_claim(remaining=self.budget.remaining, price=price, balance=balance)

    def dispatch(self, click: Callable[[], None]) -> None:
        self.budget.dispatch(click, kind=LEDGER_KIND, source="street_hunt")

    def received(self) -> None:
        self.budget.received()

    def check_complete(self) -> None:
        self.budget.check_complete()

    def with_pending(self, message: str) -> str:
        return self.budget.with_pending(message)
