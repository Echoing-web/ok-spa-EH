"""Pure rules for the manual Trade Port (银河商港 / 内幕交换) purchase task.

Only free Silver Coins (银币) may be spent, and only on whitelisted items.
Every purchase must keep the configured Silver reserve.  The module has no
side effects: readers classify OCR rows and the runner applies these results
only after re-reading a fresh frame.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import unicodedata

WIDTH = 1280
HEIGHT = 720

PAGE_TITLE_ROI = (40, 15, 260, 73)
ENTRY_ROI = (140, 260, 1160, 560)
SILVER_BALANCE_ROI = (1040, 22, 1145, 60)
SILVER_BALANCE_MODAL_ROI = (1155, 22, 1260, 60)
PAID_GUARD_ROI = (40, 15, 1240, 695)
MODAL_TITLE_ROI = (300, 175, 430, 215)
MODAL_ITEM_NAME_ROI = (545, 212, 855, 252)
MODAL_PRICE_ROI = (860, 375, 970, 410)
MODAL_STOCK_ROI = (570, 445, 710, 480)
MODAL_BUTTON_ROI = (470, 465, 930, 545)
GRID_ROI = (35, 130, 1245, 690)
REWARD_OVERLAY_ROI = (280, 140, 1000, 660)

TAB_MATERIALS = (112, 98)
TAB_GIFTS = (265, 97)
MODAL_CONFIRM = (754, 503)
MODAL_CANCEL = (524, 503)
OVERLAY_DISMISS = (640, 620)

ITEMS_RECOMMENDED = "recommended"
ITEMS_ALL_MATS = "all_mats"
ITEMS_ALL_WITH_GIFTS = "all_with_gifts"
ITEMS_GIFTS_ONLY = "gifts_only"
ITEM_PRESETS = (ITEMS_RECOMMENDED, ITEMS_ALL_MATS, ITEMS_ALL_WITH_GIFTS, ITEMS_GIFTS_ONLY)
PRESET_CATEGORIES = {
    ITEMS_RECOMMENDED: ("reactor_crystals", "keys"),
    ITEMS_ALL_MATS: ("reactor_crystals", "keys", "exp_books"),
    ITEMS_ALL_WITH_GIFTS: ("reactor_crystals", "keys", "exp_books", "gifts"),
    ITEMS_GIFTS_ONLY: ("gifts",),
}

RESERVE_NONE = "0"
RESERVE_100K = "100000"
RESERVE_250K = "250000"
RESERVE_OPTIONS = (RESERVE_NONE, RESERVE_100K, RESERVE_250K)
RESERVE_VALUES = {RESERVE_NONE: 0, RESERVE_100K: 100000, RESERVE_250K: 250000}
DEFAULT_RESERVE = RESERVE_100K
MAX_PURCHASES_DEFAULT = 12

PAGE_TITLE_WORDS = ("银河商港", "内幕交换", "tradeport", "insiderexchange")
MODAL_TITLE_WORDS = ("道具详情", "itemdetails")
MODAL_CONFIRM_WORDS = ("确认", "确定")
MODAL_CANCEL_WORDS = ("取消",)
SOLD_OUT_WORDS = ("已售罄", "售罄", "soldout")
REWARD_OVERLAY_WORDS = ("点击空白区域关闭", "taptocontinue", "clickblank")
PAID_REDLINE_WORDS = (
    "哲人石", "哲石炼取", "礼包中心", "当期特选", "思绪兑换", "破幕",
    "¥", "￥", "topup", "paid", "充值", "支付", "付费", "抽卡", "现金",
)

WHITELIST = {
    "reactor_crystals": {
        "tab": "materials",
        "keywords": ("反应釜晶体", "晶体", "reactorcrystal"),
    },
    "keys": {
        "tab": "materials",
        "keywords": (
            "启迪的金钥匙", "洞彻的银钥匙", "初识的铜钥匙",
            "金钥匙", "银钥匙", "铜钥匙", "钥匙", "key",
        ),
    },
    "exp_books": {
        "tab": "materials",
        "keywords": (
            "《万物研究》拓展篇", "《万物研究》进阶篇",
            "演绎的镀金书签", "叙诡的蓝钢书签",
            "万物研究", "书签", "exp", "manual", "bookmark",
        ),
    },
    "gifts": {
        "tab": "gifts",
        "keywords": (
            "永生花束", "柔蜜金酒", "小型训练器械组", "袖珍液银卡尺",
            "观赏型液银生物", "关键情报", "限量口红", "精致的异国衣装",
            "珍稀热带水果", "大耳兔奶糖", "花边杂志", "科学前沿",
            "观叶植物", "自律机械猫咪玩偶", "复古唱片", "珐琅怀表",
            "好运护符", "魔术扑克", "gift",
        ),
    },
}


@dataclass(frozen=True)
class TradePortModal:
    title: str = ""
    item: str = ""
    price_text: str = ""
    stock_text: str = ""
    balance_text: str = ""
    confirm_point: tuple[int, int] | None = None
    cancel_point: tuple[int, int] | None = None
    texts: tuple[str, ...] = ()


@dataclass(frozen=True)
class TradePortReading:
    state: str = "unknown"
    rows: tuple[tuple[str, int, int], ...] = ()
    texts: tuple[str, ...] = ()
    paid_hit: str = ""
    modal: TradePortModal | None = None
    balance: int | None = None
    entry_point: tuple[int, int] | None = None


@dataclass(frozen=True)
class ItemTarget:
    name: str
    category: str
    keyword: str
    point: tuple[int, int]


@dataclass(frozen=True)
class OfferDecision:
    allowed: bool
    reason: str
    price: int | None = None
    balance: int | None = None
    remaining_stock: int | None = None
    category: str = ""
    keyword: str = ""


def normalize_text(value) -> str:
    text = unicodedata.normalize("NFKC", "" if value is None else str(value))
    return re.sub(r"\s+", "", text).casefold()


def normalize_preset(value) -> str | None:
    if not isinstance(value, str):
        return None
    folded = value.strip().casefold()
    return folded if folded in PRESET_CATEGORIES else None


def categories_for(value) -> tuple[str, ...] | None:
    preset = normalize_preset(value)
    return PRESET_CATEGORIES[preset] if preset is not None else None


def min_reserve_value(value) -> int | None:
    if isinstance(value, bool):
        return None
    text = str(value).strip() if isinstance(value, (str, int)) else ""
    return RESERVE_VALUES.get(text)


def has_gifts(categories) -> bool:
    return "gifts" in tuple(categories or ())


def has_materials(categories) -> bool:
    return any(WHITELIST[name]["tab"] == "materials"
               for name in tuple(categories or ()) if name in WHITELIST)


def parse_non_negative_int(text) -> int | None:
    folded = unicodedata.normalize("NFKC", "" if text is None else str(text))
    cleaned = re.sub(r"[,\s]", "", folded)
    match = re.search(r"\d+", cleaned)
    if not match:
        return None
    try:
        return int(match.group(0))
    except ValueError:
        return None


def parse_stock_remaining(text) -> int | None:
    folded = unicodedata.normalize("NFKC", "" if text is None else str(text))
    cleaned = re.sub(r"[,\s]", "", folded)
    match = re.search(r"(\d+)[/／](\d+)", cleaned)
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def can_afford_within_reserve(balance, cost, min_reserve) -> bool:
    try:
        balance, cost, min_reserve = int(balance), int(cost), int(min_reserve)
    except (TypeError, ValueError):
        return False
    return cost > 0 and balance >= cost and (balance - cost) >= max(min_reserve, 0)


def paid_redline_hit(texts) -> str:
    if isinstance(texts, str):
        texts = (texts,)
    for raw in texts or ():
        folded = normalize_text(raw)
        if not folded:
            continue
        for keyword in PAID_REDLINE_WORDS:
            if normalize_text(keyword) in folded:
                return keyword
    return ""


def _inside(roi, x, y):
    left, top, right, bottom = roi
    return left <= x <= right and top <= y <= bottom


def _unique_point(matches, *, exact_words=None):
    if exact_words is not None:
        wanted = {normalize_text(word) for word in exact_words}
        matches = [item for item in matches if item[0] in wanted]
    if not matches:
        return None
    anchor = matches[0]
    if any(abs(x - anchor[1]) > 24 or abs(y - anchor[2]) > 24
           for _, x, y in matches[1:]):
        return None
    return int(anchor[1]), int(anchor[2])


def match_category(text, categories) -> tuple[str, str] | None:
    folded = normalize_text(text)
    if not folded:
        return None
    for category in tuple(categories or ()):
        spec = WHITELIST.get(category)
        if not spec:
            continue
        for keyword in spec["keywords"]:
            normalized = normalize_text(keyword)
            if normalized and normalized in folded:
                return category, keyword
    return None


def whitelist_keywords(categories) -> tuple[str, ...]:
    keywords = []
    for category in tuple(categories or ()):
        spec = WHITELIST.get(category)
        if spec:
            keywords.extend(spec["keywords"])
    return tuple(dict.fromkeys(keywords))


def grid_targets(rows, categories, attempted=()) -> tuple[ItemTarget, ...]:
    """Every whitelisted item card visible in the grid, in reading order."""
    attempted_keys = {normalize_text(item) for item in attempted}
    targets = []
    for raw in rows or ():
        text, x, y = raw[0], raw[1], raw[2]
        folded = normalize_text(text)
        if not folded or not _inside(GRID_ROI, x, y):
            continue
        if any(word in folded for word in map(normalize_text, SOLD_OUT_WORDS)):
            continue
        if folded in attempted_keys:
            continue
        matched = match_category(text, categories)
        if matched is None:
            continue
        category, keyword = matched
        targets.append(ItemTarget(folded, category, keyword, (int(x), int(y))))
    return tuple(sorted(targets, key=lambda target: (target.point[1], target.point[0])))


def modal_from_rows(rows):
    """Build a modal observation from OCR rows already split into field ROIs.

    The reader passes the exact field texts/points extracted from the modal;
    this helper only normalises the button labels.  Kept here so tests can
    exercise the same unique-button rule without OpenCV or OCR.
    """
    modal = TradePortModal(
        title=normalize_text(rows.get("title", "")),
        item=normalize_text(rows.get("item", "")),
        price_text=normalize_text(rows.get("price", "")),
        stock_text=normalize_text(rows.get("stock", "")),
        balance_text=normalize_text(rows.get("balance", "")),
        texts=tuple(normalize_text(value) for value in rows.get("texts", ()) if value),
    )
    return modal


def evaluate_offer(modal: TradePortModal, categories, min_reserve) -> OfferDecision:
    """Apply the four purchase guards to one read-only modal observation."""
    all_texts = (
        modal.title, modal.item, modal.price_text, modal.stock_text,
        modal.balance_text, *modal.texts,
    )
    if paid_redline_hit(all_texts):
        return OfferDecision(False, "paid_redline")
    title = normalize_text(modal.title)
    if not any(normalize_text(word) in title for word in MODAL_TITLE_WORDS):
        return OfferDecision(False, "modal_not_confirmed")
    if any(word in normalize_text("".join(all_texts))
           for word in map(normalize_text, SOLD_OUT_WORDS)):
        return OfferDecision(False, "sold_out")
    matched = match_category(modal.item, categories)
    if matched is None:
        return OfferDecision(False, "item_not_whitelisted")
    category, keyword = matched
    remaining = parse_stock_remaining(modal.stock_text)
    if remaining is not None and remaining <= 0:
        return OfferDecision(False, "stock_exhausted", category=category, keyword=keyword)
    balance = parse_non_negative_int(modal.balance_text)
    price = parse_non_negative_int(modal.price_text)
    if balance is None:
        return OfferDecision(False, "balance_unreadable", price=price,
                             category=category, keyword=keyword)
    if price is None or price <= 0:
        return OfferDecision(False, "price_unreadable", balance=balance,
                             category=category, keyword=keyword)
    try:
        reserve = int(min_reserve)
    except (TypeError, ValueError):
        return OfferDecision(False, "reserve_invalid", price=price, balance=balance,
                             remaining_stock=remaining, category=category, keyword=keyword)
    if balance < price:
        return OfferDecision(False, "insufficient_balance", price=price, balance=balance,
                             remaining_stock=remaining, category=category, keyword=keyword)
    if balance - price < max(reserve, 0):
        return OfferDecision(False, "reserve_guard", price=price, balance=balance,
                             remaining_stock=remaining, category=category, keyword=keyword)
    if not can_afford_within_reserve(balance, price, reserve):
        return OfferDecision(False, "budget_blocked", price=price, balance=balance,
                             remaining_stock=remaining, category=category, keyword=keyword)
    return OfferDecision(True, "approved", price=price, balance=balance,
                         remaining_stock=remaining, category=category, keyword=keyword)


__all__ = [
    "DEFAULT_RESERVE", "GRID_ROI", "ITEM_PRESETS", "MAX_PURCHASES_DEFAULT",
    "MODAL_CANCEL", "MODAL_CONFIRM", "OfferDecision", "PRESET_CATEGORIES",
    "RESERVE_OPTIONS", "TAB_GIFTS", "TAB_MATERIALS", "TradePortModal",
    "TradePortReading", "can_afford_within_reserve",
    "categories_for", "evaluate_offer", "grid_targets", "has_gifts",
    "has_materials", "match_category", "min_reserve_value", "normalize_preset",
    "normalize_text", "parse_non_negative_int", "parse_stock_remaining",
    "paid_redline_hit", "whitelist_keywords",
]
