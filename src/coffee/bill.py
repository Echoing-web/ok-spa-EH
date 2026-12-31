"""Strict bill parsing for Peak Service activity top-up.

A Peak bill shows the selected share count / maximum, the idle-schedule cost
(two points per share), the silver reward (1000 per point) and the current
idle-schedule balance.  The activity top-up policy accepts only a cost from
10 to 30 points and may lower the share count with the minus control, one
share at a time, verifying the fresh bill after every click.

Only explicit OCR evidence authorizes an adjustment or claim; unknown fields
return ``None`` and callers must stop without consuming stamina.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

PEAK_MIN_COST = 10
PEAK_MAX_COST = 30
PEAK_COST_PER_SHARE = 2
CURRENCY_PER_COST = 1000
PEAK_MINUS_POINT = (795, 525)  # 1920x1080 canonical, scaled from 720p (530, 350)
PEAK_MINUS_REGION = (720, 470, 880, 580)
PEAK_BALANCE_REGION = (1735, 29, 1843, 91)
PEAK_BALANCE_WIDE_REGION = (1567, 33, 1878, 87)
PEAK_FRACTION_REGION = (895, 574, 1026, 657)
PEAK_COINS_REGION = (890, 710, 1040, 765)
PEAK_COST_REGION = (1190, 900, 1384, 953)
_MINUS_TOKENS = ("-", "−", "－", "—")


def _clean(words):
    from src.coffee.reward import normalize_text
    return normalize_text("".join(str(word) for word in words or ()))


def _parse_balance(words):
    from src.coffee.reward import parse_balance
    if len(tuple(words or ())) != 1:
        return None
    return parse_balance(tuple(words)[0])


def _parse_fraction(words):
    text = _clean(words)
    for phrase in ("耗费空闲行程", "消耗空闲行程", "空闲行程", "份数", "耗费", "消耗", "行程"):
        text = text.replace(phrase, "")
    match = re.fullmatch(r"(\d{1,3})[/／](\d{1,3})", text)
    if not match:
        return None
    count, maximum = map(int, match.groups())
    if count < 1 or maximum < 1 or count > maximum or maximum > 999:
        return None
    return count, maximum


def _parse_coins(words):
    text = _clean(words).replace(",", "")
    if not re.fullmatch(r"[1-9]\d{2,6}", text):
        return None
    return int(text)


def _parse_cost(words):
    text = _clean(words).replace("：", ":").lstrip(":")
    if text.startswith("消耗"):
        text = text[2:].lstrip(":")
    text = text.replace("空闲行程", "")
    if not re.fullmatch(r"[1-9]\d{0,3}", text):
        return None
    return int(text)


@dataclass(frozen=True)
class PeakBill:
    balance: int
    cap: int
    count: int
    maximum: int
    cost: int
    coins: int
    adjustable: bool = False


def parse_peak_bill(
    *,
    balance_words=(),
    fraction_words=(),
    coins_words=(),
    cost_words=(),
    minus_words=(),
):
    """Build a validated Peak bill from normalized OCR word groups."""
    balance = _parse_balance(balance_words)
    fraction = _parse_fraction(fraction_words)
    coins = _parse_coins(coins_words)
    cost = _parse_cost(cost_words)
    if balance is None or fraction is None or coins is None or cost is None:
        return None
    energy, cap = balance
    count, maximum = fraction
    if cost != count * PEAK_COST_PER_SHARE:
        return None
    if coins != cost * CURRENCY_PER_COST:
        return None
    minus = tuple(minus_words or ())
    adjustable = len(minus) == 1 and _clean(minus) in _MINUS_TOKENS
    return PeakBill(energy, cap, count, maximum, cost, coins, adjustable)


def read_peak_bill(frame, read_words):
    """Read one Peak claim frame through ``read_words(region)``."""
    if frame is None or getattr(frame, "shape", None) is None:
        return None
    if tuple(frame.shape[:2]) != (1080, 1920):
        return None
    balance_words = read_words(PEAK_BALANCE_REGION)
    if _parse_balance(balance_words) is None:
        wide = read_words(PEAK_BALANCE_WIDE_REGION)
        if wide:
            balance_words = wide
    return parse_peak_bill(
        balance_words=balance_words,
        fraction_words=read_words(PEAK_FRACTION_REGION),
        coins_words=read_words(PEAK_COINS_REGION),
        cost_words=read_words(PEAK_COST_REGION),
        minus_words=read_words(PEAK_MINUS_REGION),
    )


def verify_peak_receipt(before, after):
    """Verify the paid receipt matches the Peak bill, allowing one recovery point."""
    if not isinstance(before, PeakBill) or after is None:
        return False
    from src.coffee.reward import RECEIPT_RECOVERY_TOLERANCE
    deducted = before.balance - after.energy
    return (
        getattr(after, "state", None) == "paid"
        and after.cost == before.cost
        and after.amount == before.coins
        and after.cap == before.cap
        and 0 <= after.energy < before.balance
        and before.cost - RECEIPT_RECOVERY_TOLERANCE <= deducted <= before.cost
    )


__all__ = [
    "CURRENCY_PER_COST",
    "PEAK_BALANCE_REGION",
    "PEAK_BALANCE_WIDE_REGION",
    "PEAK_COINS_REGION",
    "PEAK_COST_PER_SHARE",
    "PEAK_COST_REGION",
    "PEAK_FRACTION_REGION",
    "PEAK_MAX_COST",
    "PEAK_MIN_COST",
    "PEAK_MINUS_POINT",
    "PEAK_MINUS_REGION",
    "PeakBill",
    "parse_peak_bill",
    "read_peak_bill",
    "verify_peak_receipt",
]
