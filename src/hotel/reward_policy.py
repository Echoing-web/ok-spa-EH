"""Per-run stamina budget and lodging-reward choice rules.

The engine verifies the displayed stamina balance before using these helpers;
this module owns only deterministic accounting and preference rules.
"""
from __future__ import annotations

from dataclasses import dataclass

STAMINA_CAP = 240
REWARD_COSTS = {"single": 60, "double": 120}
REWARD_MODES = ("decline", "single", "double", "prefer_double")
VALID_BUDGETS = (0, 60, 120, 240)


@dataclass(frozen=True)
class RewardDecision:
    choice: str
    note: str = ""


def reward_label(choice: str) -> str:
    if choice == "double":
        return "双倍领取"
    if choice == "single":
        return "单倍领取"
    raise ValueError(f"住宿激励档位无效：{choice}")


class RewardBudget:
    """Shared per-run budget; zero keeps the legacy unlimited behaviour."""

    def __init__(self, mode: str = "decline", limit: int = 0):
        if mode not in REWARD_MODES:
            raise ValueError("旅馆结算奖励设置无效")
        if type(limit) is not int or limit not in VALID_BUDGETS:
            raise ValueError("旅馆单局精力预算设置无效")
        self.mode = mode
        self.limit = limit
        self.spent = 0

    @property
    def remaining(self) -> int | None:
        if self.limit == 0:
            return None
        return max(0, self.limit - self.spent)

    @property
    def unlimited(self) -> bool:
        return self.limit == 0

    def minimum_cost(self) -> int:
        if self.mode == "decline":
            return 0
        if self.mode == "double":
            return REWARD_COSTS["double"]
        return REWARD_COSTS["single"]

    def allows_claim(self) -> bool:
        """Whether another offer could still be paid within this run."""
        cost = self.minimum_cost()
        if cost == 0:
            return False
        remaining = self.remaining
        return remaining is None or remaining >= cost

    def record(self, cost: int) -> None:
        """Count a claim immediately when its click is dispatched."""
        if type(cost) is not int or cost <= 0:
            raise ValueError("住宿激励费用无效")
        if self.limit and self.spent + cost > self.limit:
            raise ValueError("住宿激励费用超过本轮预算")
        self.spent += cost

    def choose(self, balance: int | None) -> RewardDecision:
        """Choose a tier from the stable balance reading and remaining budget."""
        mode = self.mode
        if mode == "decline":
            return RewardDecision("decline")
        remaining = self.remaining
        if mode in ("single", "double"):
            cost = REWARD_COSTS[mode]
            label = reward_label(mode)
            if remaining is not None and remaining < cost:
                return RewardDecision(
                    "decline",
                    f"本轮剩余精力预算 {remaining} 不足以领取{label}（需要 {cost}）",
                )
            if balance is None:
                return RewardDecision("decline", "")
            if balance < cost:
                return RewardDecision(
                    "decline",
                    f"当前精力 {balance}/{STAMINA_CAP} 不足以领取{label}（需要 {cost}）",
                )
            return RewardDecision(mode)
        if remaining is not None and remaining < REWARD_COSTS["single"]:
            return RewardDecision(
                "decline",
                f"本轮剩余精力预算 {remaining} 不足以领取单倍领取（需要 60）",
            )
        if balance is None:
            return RewardDecision("decline", "")
        if (remaining is None or remaining >= REWARD_COSTS["double"]) and balance >= REWARD_COSTS["double"]:
            return RewardDecision("double")
        if (remaining is None or remaining >= REWARD_COSTS["single"]) and balance >= REWARD_COSTS["single"]:
            return RewardDecision("single")
        if balance < REWARD_COSTS["single"]:
            return RewardDecision(
                "decline",
                f"当前精力 {balance}/{STAMINA_CAP} 不足以领取单倍领取（需要 60）",
            )
        return RewardDecision(
            "decline",
            f"本轮剩余精力预算 {remaining} 不足以领取单倍领取（需要 60）",
        )
