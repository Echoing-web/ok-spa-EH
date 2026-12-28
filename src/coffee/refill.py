"""Fail-closed verification for optional Travel Plan (行程计划表) refills.

The built-in Coffee session does not yet include a calibrated backpack/modal
adapter, so the engine only calls a session-provided ``refill_travel_plan``
hook and verifies its structured receipt here.  Missing hooks or uncertain
inventory/count/receipt evidence stop without consuming an item.
"""
from __future__ import annotations

from dataclasses import dataclass

TRAVEL_PLAN_ITEM = "行程计划表"
VALID_RECEIPTS = ("获得道具", "补充成功")


@dataclass(frozen=True)
class RefillResult:
    item: str = ""
    count_before: int | None = None
    count_after: int | None = None
    energy_before: int | None = None
    energy_after: int | None = None
    receipt: str = ""


def verify_refill(result):
    """Return ``(ok, reason)`` for one proposed travel-plan refill outcome."""
    if not isinstance(result, RefillResult):
        return False, "没有结构化的补体回执"
    if result.item != TRAVEL_PLAN_ITEM:
        return False, "使用的道具不是行程计划表"
    for value in (result.count_before, result.count_after):
        if type(value) is not int or value < 0:
            return False, "库存数量未确认"
    if result.count_before < 1:
        return False, "库存中没有行程计划表"
    if result.count_after != result.count_before - 1:
        return False, "库存扣减数量不是 1"
    for value in (result.energy_before, result.energy_after):
        if type(value) is not int or value < 0:
            return False, "补体前后空闲行程未确认"
    if result.energy_after <= result.energy_before:
        return False, "空闲行程没有增加"
    if result.receipt not in VALID_RECEIPTS:
        return False, "到账回执未确认"
    return True, ""


__all__ = [
    "TRAVEL_PLAN_ITEM",
    "VALID_RECEIPTS",
    "RefillResult",
    "verify_refill",
]
