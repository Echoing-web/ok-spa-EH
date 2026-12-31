"""Strict OCR parsing and receipt verification for Coffee reward pages.

The parser accepts normalized OCR words from fixed 1920x1080 regions.  Any
missing, ambiguous or mismatched reading returns ``None`` so callers stop
before clicking a claim or before settling a pending charge.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import unicodedata

COSTS = (4, 6, 15, 20)
CURRENCY_PER_COST = 1000
BALANCE_REGION = (1735, 29, 1843, 91)
# Fallback spanning both lobby (1621..1759) and settlement (1738..1868) balance pills.
BALANCE_WIDE_REGION = (1567, 33, 1878, 87)
# Idle stamina keeps recovering during the claim click and receipt animation.
# One point can arrive between the ready and paid OCR reads, so the receipt may
# show a deduction one point smaller than the displayed cost.  Larger drift is
# still treated as an unverified charge.
RECEIPT_RECOVERY_TOLERANCE = 1


@dataclass(frozen=True)
class RewardView:
    state: str  # "ready" or "paid"
    energy: int
    cap: int
    cost: int
    amount: int
    two_buttons: bool = False


def normalize_text(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text or "")))


def parse_balance(text):
    """Parse an idle-stamina ``current/cap`` balance or return ``None``."""
    value = normalize_text(text).replace(",", "")
    match = re.search(r"(?:空闲行程)?(\d{1,4})[/／](\d{1,4})", value)
    if not match:
        return None
    energy, cap = map(int, match.groups())
    if cap <= 0 or cap > 999 or energy < 0 or energy > cap:
        return None
    return energy, cap


def _number(words):
    text = normalize_text("".join(words)).replace(",", "")
    match = re.fullmatch(r"(?:获得)?(\d{1,6})", text)
    return int(match.group(1)) if match else None


def _cost(words):
    text = normalize_text("".join(words)).replace("：", ":").replace("消耗", "")
    text = text.lstrip(":")
    if not re.fullmatch(r"\d{1,2}", text):
        return None
    value = int(text)
    return value if value in COSTS else None


def _claim_suffix(words, expected):
    text = normalize_text("".join(words))
    if expected not in text:
        return False
    return True


def parse_reward(
    *,
    balance_words,
    title_words=(),
    cost_words=(),
    count_words=(),
    amount_words=(),
    button_words=(),
    two_buttons=False,
    expected_cost=None,
    allow_peak_cost=False,
):
    """Turn OCR word groups into a validated ready/paid reward view.

    Ready pages require the claim button, 1/1 portion text, a calibrated cost
    tier and matching 1000-per-point reward amount.  Paid receipts require the
    obtained-item title and a matching amount.  The obtained-item title also
    appears on the ready page, so the complete ready signature is checked
    first and the title only selects the paid fallback.  Anything else is
    rejected.
    """
    if len(tuple(balance_words)) != 1:
        return None
    balance = parse_balance(tuple(balance_words)[0])
    if balance is None:
        return None
    energy, cap = balance
    title = normalize_text("".join(title_words))
    amount = _number(amount_words)

    # The ready page also shows the "获得道具" heading (the reward is the
    # idle-stamina item), so the heading cannot tell ready from paid.  Accept
    # the complete ready signature first; only a page without the claim
    # button/cost/count can be the post-claim receipt.
    cost = _cost(cost_words)
    count = normalize_text("".join(count_words))
    if (
        cost is not None
        and (expected_cost is None or cost == expected_cost)
        and _claim_suffix(button_words, "领取奖励")
        and "1/1" in count
        and "空闲行程" in count
        and amount == cost * CURRENCY_PER_COST
    ):
        return RewardView("ready", energy, cap, cost, amount, two_buttons)
    if "获得道具" not in title or amount is None:
        return None
    if amount % CURRENCY_PER_COST:
        return None
    cost = amount // CURRENCY_PER_COST
    if allow_peak_cost:
        if (cost < 10 or cost > 30 or cost % 2
                or cost * CURRENCY_PER_COST != amount):
            return None
    elif cost not in COSTS:
        return None
    if expected_cost is not None and cost != expected_cost:
        return None
    return RewardView("paid", energy, cap, cost, amount, two_buttons)


def verify_paid(before, after):
    """Verify the receipt deducted the displayed cost, allowing one recovery point."""
    if not isinstance(before, RewardView) or not isinstance(after, RewardView):
        return False
    deducted = before.energy - after.energy
    return (
        before.state == "ready"
        and after.state == "paid"
        and before.cost in COSTS
        and before.amount == before.cost * CURRENCY_PER_COST
        and after.cost == before.cost
        and after.amount == before.cost * CURRENCY_PER_COST
        and after.cap == before.cap
        and 0 <= after.energy < before.energy <= 999
        and before.cost - RECEIPT_RECOVERY_TOLERANCE <= deducted <= before.cost
    )


def read_reward(frame, read_words, *, two_buttons=False, expected_cost=None,
                allow_peak_cost=False):
    """Read one reward/receipt frame through ``read_words(region)``.

    ``read_words`` takes a ``(x, y, right, bottom)`` reference region and
    returns normalized OCR words.  The shift for the two-button layout is
    derived from the confirmed claim button position.  Ready regions are
    tried first; the receipt-only amount region is read only when the title
    says ``获得道具`` and the ready signature did not match.
    """
    if frame is None or getattr(frame, "shape", None) is None:
        return None
    if tuple(frame.shape[:2]) != (1080, 1920):
        return None
    balance_words = read_words(BALANCE_REGION)
    if len(tuple(balance_words or ())) != 1 or parse_balance(tuple(balance_words)[0]) is None:
        wide = read_words(BALANCE_WIDE_REGION)
        if wide:
            balance_words = wide
    if not balance_words:
        return None
    dx = -93 if two_buttons else 0
    title_words = read_words((864, 372, 1054, 450))
    ready = parse_reward(
        balance_words=balance_words,
        title_words=title_words,
        cost_words=read_words((1190 + dx, 900, 1384 + dx, 953)),
        count_words=read_words((895, 574, 1026, 657)),
        amount_words=read_words((895, 705, 1034, 768)),
        button_words=read_words((1228 + dx, 958, 1346 + dx, 1012)),
        two_buttons=two_buttons,
        expected_cost=expected_cost,
    )
    if ready is not None:
        return ready
    if "获得道具" not in normalize_text("".join(title_words)):
        return None
    return parse_reward(
        balance_words=balance_words,
        title_words=title_words,
        amount_words=read_words((899, 534, 1026, 648)),
        two_buttons=two_buttons,
        expected_cost=expected_cost,
        allow_peak_cost=allow_peak_cost,
    )


__all__ = [
    "BALANCE_REGION",
    "BALANCE_WIDE_REGION",
    "COSTS",
    "CURRENCY_PER_COST",
    "RECEIPT_RECOVERY_TOLERANCE",
    "RewardView",
    "normalize_text",
    "parse_balance",
    "parse_reward",
    "read_reward",
    "verify_paid",
]
