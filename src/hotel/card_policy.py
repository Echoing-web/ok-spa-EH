"""Data-driven 礼宾卡 / 催化剂评分，用于旅馆选卡决策。

词条和分数来自 ``assets/hotel/cards_policy.json``。这里只决定选卡页按哪个数字键：
不从输出推断策略，不增加预算、余额、核价或确认门禁。OCR 读不全、同名词条不能
唯一确定、三张都没有正分时返回 ``None``，由引擎沿用既有中间键兜底。
"""

from __future__ import annotations

import json
import math
import re
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

import numpy as np

POLICY_PATH = Path(__file__).resolve().parents[2] / "assets" / "hotel" / "cards_policy.json"
GIFT_TITLE = "礼宾卡选择"
CARD_TITLE = "催化剂选择"
CARD_STAGE_BY_TITLE = {GIFT_TITLE: "gift", CARD_TITLE: "cards"}

# 头像/档案 id（英文目录名）→ 评分表里的四位角色代号。
ROLE_IDS = {
    "alf": "1004", "ashley": "1501", "bentham": "1008",
    "captain_kaboom": "1009", "cordelia": "1011", "cynthia_ii": "1505",
    "firtho": "1003", "feys": "1014", "gratia": "1502", "grimm": "1005",
    "gucia": "1016", "lorin": "1006", "rex": "1503", "skink": "1010",
    "susan": "1013", "tinsley": "1509", "argos": "1007", "detective": "1001",
}

# 评分常量与优先级。不要按本局结果改这些数字。
BASE_WEIGHTS = {
    "主控 · 增益": 4, "主控 · 特效": 3, "协战 · 增益": 2, "协战 · 生存": 1,
}
UPGRADE_BASE = 30
EXCLUSIVE_ACTIVE = 65
EXCLUSIVE_PARTNER = 24
MAIN_ELEMENT_BONUS = 28
PARTNER_ELEMENT_BONUS = 12
MAIN_SKILL_BONUS = 8
MAIN_RESONANCE_BONUS = 8
AMBUSH_BONUS = 4
LINKED_TAGS = {"高频", "低频", "破韧", "持续"}
LINKED_GIFT = 45
LINKED_GIFT_LEVEL = 15
LINKED_CARD_LEVEL = 8
COMMON_TAG_BONUS = 10
GENERIC_TAG_BONUS = {"普攻", "技能", "绝技", "暴击", "护盾", "治疗"}
WHEEL_INTERVAL = 0.45

# OCR 的 1280x720 参考坐标。
CENTRES = {"gift": (342, 640, 938), "cards": (332, 640, 948)}
# 读牌在 1280x720 的帧上按这些坐标裁剪；本地 FrameView 只接受
# 1920x1080 的实际帧，且 locate() 不会替调用方缩放裁剪框。读真实帧时
# 把裁剪框映射到实际像素，再把 OCR 中心换回 1280x720 坐标系。
REFERENCE_FRAME_SIZE = (720, 1280)
LOCAL_FRAME_SIZE = (1080, 1920)
LOCAL_TO_REFERENCE_SCALE = LOCAL_FRAME_SIZE[1] / REFERENCE_FRAME_SIZE[1]


# 部分旧版本 OCR 会把礼宾卡读成旧显示名；按规范名计分，避免整行身份丢失。
GIFT_ALIASES = {
    "烧录唱片": "刻录唱片",
    "齿轮啮合": "齿轮咬合",
    "默默成长": "隐秘的成长",
    "多工作业": "多线程工作",
    "转动扳手": "拧动扳手",
}
_TITLE_PUNCTUATION = str.maketrans("", "", "·・•‧")


def _clean(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", str(text)).translate(_TITLE_PUNCTUATION)
    return "".join(normalized.split()).lower()


@dataclass(frozen=True)
class Offer:
    stage: str
    cid: str
    name: str
    tag: str
    base: float
    level: int = 0
    previous: int = 0


@dataclass(frozen=True)
class Selection:
    stage: str
    index: int
    offer: Offer
    score: float
    scores: tuple[float, ...]
    reason: str


@dataclass(frozen=True)
class _Confirmed:
    stage: str
    offer: Offer


def _row_words(view, box, scale: float, threshold: float = .80):
    """Return ``(clean text, centre x, centre y)`` for one OCR crop."""
    try:
        raw = view.locate(tuple(int(v) for v in box), scale=scale, threshold=threshold) or ()
    except Exception:
        return []
    out = []
    for word in raw:
        try:
            values = [float(getattr(word, k)) for k in ("x", "y", "width", "height")]
        except (TypeError, ValueError, AttributeError):
            continue
        if not all(math.isfinite(v) for v in values) or values[2] <= 0 or values[3] <= 0:
            continue
        x, y, width, height = values
        text = _clean(getattr(word, "text", "") or getattr(word, "name", ""))
        if text:
            out.append((text, x + width / 2.0, y + height / 2.0))
    return out


def _unique_by_name(rows: dict, *, score: bool = False, aliases: dict | None = None) -> dict:
    """同名不同词条不能拿来做稳定的无徽章身份。"""
    counts: dict[str, int] = {}
    for value in rows.values():
        key = _clean(value[0])
        counts[key] = counts.get(key, 0) + 1
    out = {}
    for cid, value in rows.items():
        key = _clean(value[0])
        if counts[key] != 1:
            out[key] = None
            continue
        base = float(value[1]) if score else float(BASE_WEIGHTS.get(value[1], 0))
        out[key] = (str(cid), value[0], base)
    for alias, canonical in (aliases or {}).items():
        target = _clean(canonical)
        if target in out:
            out[_clean(alias)] = out[target]
    return out


def _read_offers(stage: str, reader, data: dict, *, high_res: bool = False):
    ys = (265, 305) if stage == "gift" else (264, 325)
    scale = (3.0 if high_res else 2.0) if stage == "gift" else 1.75
    xs = CENTRES[stage]
    slots = [[], [], []]
    levels = [[], [], []]
    for text, cx, cy in reader((205, ys[0], 1075, ys[1]), scale):
        if not ys[0] <= cy < ys[1]:
            continue
        i = min(range(3), key=lambda j: abs(xs[j] - cx))
        if abs(xs[i] - cx) > 60:
            continue
        if stage == "cards" and abs(cy - 281) < 10:
            # "Lv1→Lv2" / "Lv2"；不能把不连续等级当成升级牌。
            lv = re.fullmatch(r"lv([1-3])(?:[>›→]lv([2-3]))?", text, re.I)
            if not lv:
                return None
            old, new = lv.groups()
            if new and int(new) != int(old) + 1:
                return None
            levels[i].append((int(new or old), int(old) if new else 0))
        else:
            if stage == "cards":
                # 游戏字体繁简混排；用该替换保证同一名称可比较。
                text = text.replace("煙", "烟")
            slots[i].append((cx, text))
    if any(not slot for slot in slots):
        return None
    # 带间隔号的卡名可能被 OCR 拆成多个词框；按横坐标拼回同一列的完整标题。
    titles = ["".join(text for _, text in sorted(slot)) for slot in slots]
    if len(set(titles)) != 3:
        return None
    if stage == "gift" or not any(levels):
        index = _unique_by_name(
            data[stage], score=(stage == "gift"),
            aliases=GIFT_ALIASES if stage == "gift" else None,
        )
        cards = [index.get(title) for title in titles]
        # 个别整帧 2x 会漏掉「鸣铳」一类的细笔画；只在其余两列身份不变时用
        # 新的 3x 整行读数，避免把错字也留住。这是读取重试，不是购买门禁。
        if stage == "gift" and not high_res and cards.count(None) == 1:
            other = _read_offers(stage, reader, data, high_res=True)
            if other is not None and all(
                card is None or card[0] == new.cid for card, new in zip(cards, other)
            ):
                return other
        if not all(cards):
            return None
        return tuple(
            Offer(stage, cid, name, "礼宾卡" if stage == "gift" else data[stage][cid][1], base)
            for cid, name, base in cards
        )
    if not all(len(level) == 1 for level in levels):
        return None
    rows = reader((205, 420, 1075, 492), 1.75)
    result = []
    for i, x in enumerate(xs):
        badges = sorted((u, y, text) for text, u, y in rows if abs(u - x) < 115)
        if len(badges) != 2:
            return None
        (u, y, a), (v, z, b) = badges
        # 两个图标固定在卡面列的左右下角；位置错位或互相挤压说明不是这一列的两枚。
        if abs(u - (x - 49)) > 20 or abs(v - (x + 49)) > 20 or abs(y - z) > 6:
            return None
        if min(abs(y - 443), abs(y - 474)) > 9:
            return None
        matches = [
            (cid, name, tag) for cid, (name, tag) in data["cards"].items()
            if _clean(name) == titles[i] and _clean(tag) == _clean(a + b)
        ]
        # 同名普通/升级牌靠显示的两个徽章区分；仍不唯一则宁可交回兜底。
        if len(matches) != 1:
            return None
        cid, name, tag = matches[0]
        level, previous = levels[i][0]
        result.append(Offer("cards", str(cid), name, tag, float(UPGRADE_BASE), level, previous))
    return tuple(result)


def offers_for_view(stage: str, view, data: dict):
    """读三张牌的身份；返回三张完整 Offer，或 None 表示不得猜着评分。"""
    if stage not in CENTRES or view is None:
        return None

    # 测试替身也可能持有 1920x1080 的占位帧，却按 1280x720 坐标返回脚本
    # 结果；只有真正调用 task.ocr 的 FrameView 才需要换算物理裁剪框。
    from .vision import FrameView

    real_frame = isinstance(view, FrameView) and view.valid()

    def reader(box, scale):
        if not real_frame:
            return _row_words(view, box, scale)
        pixels = tuple(int(round(v * LOCAL_TO_REFERENCE_SCALE)) for v in box)
        return [
            (text, cx / LOCAL_TO_REFERENCE_SCALE, cy / LOCAL_TO_REFERENCE_SCALE)
            for text, cx, cy in _row_words(view, pixels, scale)
        ]

    return _read_offers(stage, reader, data)


class CardPolicy:
    """一局的队伍/已确认词条，以及纯评分。"""

    def __init__(self, data: dict | None = None):
        self._data = data
        self._templates = None
        self._templates_failed = False
        self.buffs: dict[tuple[str, str], int] = {}
        self.team: tuple[str | None, ...] = ()
        self._sample: tuple[str | None, ...] | None = None
        self._last_scan = -math.inf
        self._confirmed: _Confirmed | None = None
        self._active_stage: str | None = None
        self._last_offers: tuple[Offer, ...] | None = None
        self._picked: Selection | None = None

    @property
    def data(self) -> dict:
        if self._data is None:
            self._data = json.loads(POLICY_PATH.read_text(encoding="utf-8"))
        return self._data

    @property
    def team_signature(self):
        """兼容引擎的确认标志；返回可日志化的规范角色代号。"""
        return self.team or None

    # ---- 队伍读取与一局状态 -------------------------------------------------
    def reset_stay(self) -> None:
        self.buffs.clear()
        self.team = ()
        self._sample = None
        self._last_scan = -math.inf
        self._confirmed = None
        self._active_stage = None
        self._last_offers = None
        self._picked = None

    def _lock(self) -> None:
        if self._confirmed is None:
            return
        c = self._confirmed
        key = (c.stage, c.offer.cid)
        self.buffs[key] = max(self.buffs.get(key, 0), c.offer.level or 1)
        self._confirmed = None

    def leave_selection_page(self, *, verified_change: bool = False) -> None:
        """选卡页消失/已确认并翻到新的一页。只有真实页面变化才把已确认牌转成词条。"""
        if verified_change:
            self._lock()
        self._active_stage = None
        self._last_offers = None
        self._picked = None

    def observe_party(self, matches: Sequence) -> bool:
        """轮盘只认连续两帧完全相同、槽位第一张已识别且无重复角色的证据。"""
        if self.team:
            return True
        ids: list[str | None] = []
        for match in list(matches)[:4]:
            slug = getattr(match, "char_id", "") if getattr(match, "hit", False) else ""
            ids.append(ROLE_IDS.get(slug))
        seen = tuple(ids)
        if len(seen) != 4 or not seen[0] or len(set(filter(None, seen))) != sum(map(bool, seen)):
            self._sample = None
            return False
        if seen == self._sample:
            self.team = seen
            return True
        self._sample = seen
        return False

    def observe_party_frame(self, frame, now: float | None = None) -> bool:
        if self.team:
            return True
        now = time.monotonic() if now is None else float(now)
        if now - self._last_scan < WHEEL_INTERVAL:
            return False
        if not (isinstance(frame, np.ndarray) and frame.ndim == 3 and frame.shape[:2] == (1080, 1920)):
            return False
        self._last_scan = now
        if self._templates is None and not self._templates_failed:
            try:
                from .shop import load_avatar_matcher
                self._templates = load_avatar_matcher()
            except Exception:
                self._templates_failed = True
        if self._templates is None:
            return False
        try:
            from .shop import scan_squad_wheel
            return self.observe_party(scan_squad_wheel(frame, self._templates))
        except Exception:
            self._sample = None
            return False

    # ---- 评分 --------------------------------------------------------------
    def score(self, offer: Offer, offers: Sequence[Offer] | None = None) -> float:
        data = self.data
        effects = data["hotel_effects"][offer.stage]
        tags = effects.get(offer.cid, []) or ()
        traits: dict[str, int] = {}
        for (stage, cid), level in self.buffs.items():
            for tag in data["hotel_effects"][stage].get(cid, []) or ():
                traits[tag] = max(level, traits.get(tag, 0))
        # 升级行证明已经在用的词条；只按升级前等级，不能把本次下一等级当已有词条。
        for card in offers or ():
            if card.previous:
                for tag in effects.get(card.cid, []) or ():
                    traits[tag] = max(card.previous, traits.get(tag, 0))
        team = self.team or (None,)
        main = data["roles"].get(team[0]) if team[0] else None
        partners = [data["roles"][k] for k in team[1:] if k and k in data["roles"]]
        value = float(offer.base)
        owner = data["exclusive"].get(offer.cid) if offer.stage == "gift" else None
        if owner:
            if not main or owner not in team:
                return -1.0
            value += EXCLUSIVE_ACTIVE if owner == team[0] else EXCLUSIVE_PARTNER
        if main:
            if main.get("element") in tags:
                value += MAIN_ELEMENT_BONUS
            if any(p.get("element") in tags for p in partners):
                value += PARTNER_ELEMENT_BONUS
            if "技能" in tags and "战技" in str(main.get("role", "")):
                value += MAIN_SKILL_BONUS
            if "谐振" in tags and "谐振" in str(main.get("role", "")):
                value += MAIN_RESONANCE_BONUS
            if "奇袭技" in tags:
                value += AMBUSH_BONUS * len(partners)
        value += 9 * offer.previous + 3 * offer.level
        linked = max((traits.get(t, 0) for t in tags if t in LINKED_TAGS), default=0)
        if linked:
            value += (LINKED_GIFT + LINKED_GIFT_LEVEL * linked) if offer.stage == "gift" else LINKED_CARD_LEVEL * linked
        if any(t in traits for t in tags if t in GENERIC_TAG_BONUS):
            value += COMMON_TAG_BONUS
        return float(value)

    def rank(self, stage: str, offers: Sequence[Offer]):
        offers = tuple(offers)
        scores = tuple(self.score(card, offers) for card in offers)
        if not scores:
            return None, ()
        # 同分优先中间列。
        best = max(range(len(offers)), key=lambda i: (scores[i], i == 1))
        if scores[best] <= 0:
            return None, scores
        card = offers[best]
        kind = "升级" if card.stage == "cards" and card.previous else ("礼宾卡" if card.stage == "gift" else "普通牌")
        return Selection(stage, best, card, scores[best], scores, f"{kind} {card.name} {scores[best]:g} 分"), scores

    def choose(self, stage: str, offers):
        """OCR 抖动时保持本次评分；换了阶段或出现不同的已识别页面才重新评分。"""
        if not offers:
            return self._picked if self._active_stage == stage else None
        offers = tuple(offers)
        if self._last_offers == offers and offers[0].stage == stage:
            # 同一盘升级行连续两次读到才把「升级前等级」作为已在用的词条；
            # 当前候选的下一等级只在真正确认并翻页后入账。
            for card in offers:
                if card.previous:
                    for tag in self.data["hotel_effects"][stage].get(card.cid, []) or ():
                        key = (stage, card.cid)
                        self.buffs[key] = max(self.buffs.get(key, 0), card.previous)
        if self._confirmed is not None and (self._confirmed.stage != stage or self._active_stage != stage):
            self._lock()
        if self._active_stage != stage or self._last_offers != offers:
            if self._confirmed is not None:
                self._lock()
            self._active_stage, self._last_offers, self._picked = stage, offers, None
        if self._picked is None:
            self._picked, _ = self.rank(stage, offers)
        return self._picked

    def confirm(self) -> None:
        """引擎确实按下 F 后标记候选；到账词条要等已验证的新页面再记。"""
        if self._picked is not None and self._last_offers is not None and self._picked.stage == self._active_stage:
            self._confirmed = _Confirmed(self._active_stage, self._picked.offer)
