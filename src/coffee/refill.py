"""Fail-closed verification and OCR rules for optional Travel Plan refills.

The built-in Coffee session drives the 空闲行程补充 modal conservatively:
every OCR region and guard phrase is configurable through :class:`RefillLayout`
and the parser arguments below, so live calibration can be adjusted without
changing the decision rules.  Missing, ambiguous or forbidden evidence cancels
the modal and stops without consuming an item; stamina is never bought.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import unicodedata

TRAVEL_PLAN_ITEM = "行程计划表"
VALID_RECEIPTS = ("获得道具", "补充成功")

MODAL_TITLE_WORDS = ("空闲行程补充", "选择空闲行程补充方式")
CONFIRM_WORDS = ("确认", "确定")
CANCEL_WORDS = ("取消",)
FORBIDDEN_REFILL_WORDS = (
    "反应釜晶体", "哲人石", "哲石炼取", "¥", "￥",
    "充值", "购买", "付费", "支付", "扣费", "现金",
    "续费", "续订", "月卡", "购入", "直购", "抽卡", "招募",
)
FULL_WORDS = ("已满",)
INVENTORY_COUNT_PATTERNS = (
    r"(?:拥有|持有|库存|剩余|数量)[:：]?(?:x|×)?(\d{1,4})",
)
_CONSUME_PATTERN = re.compile(r"消耗(\d{1,3})(?:个)?行程计划表")
_EXCHANGE_PATTERN = re.compile(r"兑换次数[:：]?(\d{1,3})")

# Reference regions and points use the 1280x720 baseline scaled to the
# Coffee engine's 1920x1080 frame.
# Inventory, receipt and energy regions are deliberately configurable: they
# have not been calibrated live in this project and must be checked on device.
@dataclass(frozen=True)
class RefillLayout:
    title_region: tuple[int, int, int, int] = (450, 255, 1000, 390)
    description_region: tuple[int, int, int, int] = (660, 507, 1260, 621)
    cancel_region: tuple[int, int, int, int] = (628, 724, 943, 784)
    confirm_region: tuple[int, int, int, int] = (972, 682, 1287, 790)
    inventory_region: tuple[int, int, int, int] = (450, 360, 1350, 680)
    energy_region: tuple[int, int, int, int] = (1567, 33, 1878, 87)
    receipt_region: tuple[int, int, int, int] = (300, 150, 1500, 900)
    after_inventory_region: tuple[int, int, int, int] | None = None
    after_energy_region: tuple[int, int, int, int] | None = None
    card_point: tuple[int, int] = (888, 450)
    cancel_point: tuple[int, int] = (788, 763)
    confirm_point: tuple[int, int] = (1131, 755)
    poll_attempts: int = 6
    poll_interval: float = 0.35
    count_patterns: tuple[str, ...] = INVENTORY_COUNT_PATTERNS

    @property
    def after_inventory(self):
        return self.after_inventory_region or self.inventory_region

    @property
    def after_energy(self):
        return self.after_energy_region or self.energy_region


DEFAULT_REFILL_LAYOUT = RefillLayout()


@dataclass(frozen=True)
class RefillModalView:
    screen: str = "unknown"  # "select" | "exchange" | "unknown"
    title: str = ""
    desc: str = ""
    forbidden: tuple[str, ...] = ()
    already_full: bool = False
    has_item: bool = False
    consume_count: int | None = None
    exchange_count: int | None = None
    count_before: int | None = None
    energy_before: int | None = None
    cancel_found: bool = False
    confirm_found: bool = False
    reason: str = ""


@dataclass(frozen=True)
class RefillResult:
    item: str = ""
    count_before: int | None = None
    count_after: int | None = None
    energy_before: int | None = None
    energy_after: int | None = None
    receipt: str = ""


def _normalize(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text or "")))


def _joined(words):
    return _normalize("".join(str(word) for word in (words or ())))


def _parse_balance_words(words):
    from .reward import parse_balance

    readings = set()
    for raw in words or ():
        parsed = parse_balance(raw)
        if parsed is not None:
            readings.add(parsed)
    if len(readings) != 1:
        return None
    energy, cap = next(iter(readings))
    if cap <= 0 or energy < 0 or energy > cap or cap > 999:
        return None
    return energy


def parse_inventory_count(words, patterns=INVENTORY_COUNT_PATTERNS):
    """Parse one explicit owned/stock count such as ``拥有 2`` or ``库存：2``."""
    text = _joined(words)
    if not text:
        return None
    values = set()
    for pattern in patterns or ():
        try:
            matches = re.findall(pattern, text)
        except re.error:
            return None
        if len(matches) > 1:
            return None
        if len(matches) == 1:
            try:
                values.add(int(matches[0]))
            except (TypeError, ValueError):
                return None
    if len(values) != 1:
        return None
    value = next(iter(values))
    if value < 0 or value > 9999:
        return None
    return value


def _unique_count(pattern, text):
    matches = pattern.findall(text)
    if not matches:
        return None
    values = {int(value) for value in matches}
    return next(iter(values)) if len(values) == 1 else -1


def parse_modal_words(*, title_words=(), desc_words=(), cancel_words=(),
                      confirm_words=(), count_words=(), energy_words=(),
                      count_patterns=INVENTORY_COUNT_PATTERNS):
    """Decode one 空闲行程补充 modal frame without deciding or clicking."""
    title = _joined(title_words)
    desc = _joined(desc_words)
    cancel = _joined(cancel_words)
    confirm = _joined(confirm_words)
    exchange = "兑换次数" in desc
    titled = any(word in title for word in MODAL_TITLE_WORDS)
    if not titled and not exchange:
        return RefillModalView(
            reason="未识别到「空闲行程补充」弹窗", title=title, desc=desc)
    full_text = title + desc
    guard_text = full_text + cancel + confirm + _joined(count_words)
    forbidden = tuple(
        word for word in FORBIDDEN_REFILL_WORDS if word in guard_text)
    consume_count = _unique_count(_CONSUME_PATTERN, desc)
    exchange_count = _unique_count(_EXCHANGE_PATTERN, desc)
    return RefillModalView(
        screen="exchange" if exchange else "select",
        title=title,
        desc=desc,
        forbidden=forbidden,
        already_full=any(word in full_text for word in FULL_WORDS),
        has_item=TRAVEL_PLAN_ITEM in desc,
        consume_count=consume_count,
        exchange_count=exchange_count,
        count_before=parse_inventory_count(count_words, count_patterns),
        energy_before=_parse_balance_words(energy_words),
        cancel_found=any(word in cancel for word in CANCEL_WORDS),
        confirm_found=any(word in confirm for word in CONFIRM_WORDS),
    )


def decide_refill_modal(view, *, energy_before=None):
    """Return ``(action, reason)``; only fully verified modal evidence confirms."""
    if not isinstance(view, RefillModalView) or view.screen == "unknown":
        return "cancel", getattr(view, "reason", "") or "未识别到「空闲行程补充」弹窗"
    if view.forbidden:
        return "cancel", "说明命中禁用词：" + "、".join(view.forbidden)
    if view.already_full:
        return "cancel", "当前空闲行程已满"
    if not view.has_item:
        return "cancel", "说明未命中行程计划表"
    if not view.cancel_found:
        return "cancel", "未唯一识别到取消按钮"
    if not view.confirm_found:
        return "cancel", "未唯一识别到确认按钮"
    if view.screen == "select":
        if view.consume_count != 1:
            return "cancel", "未确认消耗数量为 1 个行程计划表"
        if view.exchange_count not in (None, 1):
            return "cancel", "未确认兑换次数为 1"
    elif view.screen == "exchange":
        if view.exchange_count != 1:
            return "cancel", "未确认兑换次数为 1"
        if view.consume_count not in (None, 1):
            return "cancel", "未确认消耗数量为 1 个行程计划表"
    else:
        return "cancel", "未确认补体弹窗阶段"
    if view.count_before is None:
        return "cancel", "未识别行程计划表库存数量"
    if view.count_before < 1:
        return "cancel", "库存中没有行程计划表"
    if view.energy_before is not None and energy_before is not None:
        if int(view.energy_before) != int(energy_before):
            return "cancel", "补体前空闲行程读数不一致"
    effective_energy = (
        view.energy_before if view.energy_before is not None
        else energy_before
    )
    if type(effective_energy) is not int or effective_energy < 0:
        return "cancel", "未识别补体前空闲行程"
    return "confirm", ""


def parse_refill_receipt(*, count_before, energy_before, receipt_words=(),
                         count_words=(), energy_words=(),
                         count_patterns=INVENTORY_COUNT_PATTERNS):
    """Build a :class:`RefillResult` only from explicit receipt/after evidence."""
    if type(count_before) is not int or type(energy_before) is not int:
        return None
    text = _joined(receipt_words)
    receipt = next((word for word in VALID_RECEIPTS if word in text), None)
    if receipt is None:
        return None
    if TRAVEL_PLAN_ITEM not in text and "空闲行程" not in text:
        return None
    count_after = parse_inventory_count(count_words, count_patterns)
    energy_after = _parse_balance_words(energy_words)
    if count_after is None or energy_after is None:
        return None
    result = RefillResult(
        item=TRAVEL_PLAN_ITEM,
        count_before=count_before,
        count_after=count_after,
        energy_before=energy_before,
        energy_after=energy_after,
        receipt=receipt,
    )
    ok, _ = verify_refill(result)
    return result if ok else None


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
    "CANCEL_WORDS",
    "CONFIRM_WORDS",
    "DEFAULT_REFILL_LAYOUT",
    "FORBIDDEN_REFILL_WORDS",
    "FULL_WORDS",
    "INVENTORY_COUNT_PATTERNS",
    "MODAL_TITLE_WORDS",
    "RefillLayout",
    "RefillModalView",
    "RefillResult",
    "TRAVEL_PLAN_ITEM",
    "VALID_RECEIPTS",
    "decide_refill_modal",
    "parse_inventory_count",
    "parse_modal_words",
    "parse_refill_receipt",
    "verify_refill",
]
