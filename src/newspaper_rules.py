"""Pure newspaper-page rules for the manual daily publishing task.

Coordinates follow the 1280x720 reference client layout calibrated upstream
from the Simplified Chinese game UI.  Nothing in this module sends input or
reads pixels; the reader and runner translate these decisions into guarded
OCR observations and clicks.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import unicodedata

WIDTH = 1280
HEIGHT = 720

STRATEGY_AUTO = "auto_synergy"
STRATEGY_QUICK = "quick_fill"
STRATEGIES = (STRATEGY_AUTO, STRATEGY_QUICK)

# Regions are (left, top, right, bottom) in the 1280x720 reference client.
TITLE_ROI = (40, 15, 180, 65)
ENTRY_ROI = (140, 260, 1160, 560)
MENU_PAGE1_ROI = (220, 285, 370, 350)
CANDIDATE_HEADER_ROI = (945, 32, 1105, 72)
CANDIDATE_PANEL_ROI = (945, 80, 1270, 630)
PUBLISH_CTA_ROI = (945, 642, 1270, 690)
COMPLETE_WORK_ROI = (945, 620, 1270, 700)
NO_MESSAGES_ROI = (1030, 370, 1210, 430)
PUBLISHED_ROI = (940, 32, 1260, 692)
LEAVE_MODAL_ROI = (400, 200, 880, 470)
PUBLISH_CONFIRM_ROI = (400, 170, 880, 470)
REWARD_OVERLAY_ROI = (280, 180, 1000, 620)

# Calibrated click and drag points from the upstream empirical layout.
MENU_NEXT_PAGE = (1126, 349)
CANDIDATE_CARD = (1110, 145)
DROP_SLOTS = ((580, 222), (462, 502), (710, 416), (710, 598))
PUBLISH_BUTTON = (1080, 668)
COMPLETE_WORK_BUTTON = (1140, 658)
CLOSE_X = (1231, 40)
OVERLAY_DISMISS = (640, 660)

DRAG_DURATION = 0.45
DRAG_SETTLE = 0.40

TITLE_WORDS = ("发报", "newspaper", "telegraph")
CANDIDATE_HEADER_WORDS = ("待选讯息", "candidates")
INCOMPLETE_CTA_WORDS = ("未完成版面选稿", "incomplete")
PUBLISH_READY_WORDS = ("交付印版", "deliver")
COMPLETE_WORK_WORDS = ("完成工作", "completework")
NO_MESSAGES_WORDS = ("暂无讯息",)
LEAVE_MODAL_WORDS = ("离开印版", "是否确认离开本期印版")
PUBLISH_CONFIRM_WORDS = ("是否确认交付印版", "已选的讯息将无法再次发行")
PUBLISHED_WORDS = ("已发行", "本期报纸已成功发行", "读者们给出的评价")
REWARD_OVERLAY_WORDS = (
    "获得奖励", "获得以下", "点击空白", "点击任意处",
    "reward", "taptocontinue",
)
CONFIRM_WORDS = ("确认", "确定")
CANCEL_WORDS = ("取消",)
MENU_PAGE1_WORDS = ("城中大事",)
MENU_ENTRY_WORDS = ("发报",)

BOARD_STATES = frozenset({
    "page", "page_unknown", "ready", "no_messages", "publish_ready",
    "complete_work", "published",
})
MODAL_STATES = frozenset({"leave_modal", "publish_confirm"})


CANDIDATE_SKIP_WORDS = (
    "待选讯息", "candidates", "暂无讯息", "未完成版面选稿",
    "交付印版", "完成工作", "发报", "newspaper", "telegraph",
)
SYNERGY_SCORE_PATTERN = re.compile(r"(?:协同|联动|synergy)[:+]?(\d{1,2})")

# Only the top candidate card's drag origin has been calibrated upstream.
# Lower candidates are still observed for explicit synergy scores, but their
# origins stay uncalibrated until live evidence supplies them.
CALIBRATED_CANDIDATE_ORIGINS = (CANDIDATE_CARD,)


@dataclass(frozen=True)
class CandidateCard:
    """One visible candidate news card used by the selection strategies."""

    text: str
    point: tuple[int, int] | None = None
    score: int | None = None


@dataclass(frozen=True)
class DragPlan:
    """Pure decision for one newspaper drag step."""

    strategy: str
    source: str
    action: str
    origin: tuple[int, int] | None
    slot: tuple[int, int] | None
    reason: str
    selected_text: str = ""
    selected_score: int | None = None

    @property
    def fallback(self) -> bool:
        return self.source == "verified_fallback"


@dataclass(frozen=True)
class NewspaperReading:
    """One decoded newspaper flow observation."""

    state: str = "unknown"
    point: tuple[int, int] | None = None
    confirm_point: tuple[int, int] | None = None
    cancel_point: tuple[int, int] | None = None
    texts: tuple[str, ...] = ()
    candidates: tuple[CandidateCard, ...] = ()


def normalize_text(value) -> str:
    text = unicodedata.normalize("NFKC", "" if value is None else str(value))
    return re.sub(r"\s+", "", text).casefold()


def normalize_strategy(value) -> str | None:
    if not isinstance(value, str):
        return None
    folded = value.strip().casefold()
    return folded if folded in STRATEGIES else None


def slot_sequence(strategy) -> tuple[tuple[int, int], ...]:
    """Verified four-slot fill order shared as the default/fallback sequence.

    Candidate selection is independent per step through :func:`plan_drag`;
    this sequence stays the calibrated main-slot-first schedule that both
    strategies fall back to when no explicit candidate difference exists.
    """
    canonical = normalize_strategy(strategy)
    if canonical is None:
        raise ValueError(f"unsupported newspaper strategy: {strategy!r}")
    return DROP_SLOTS


def parse_candidates(rows, *, point=CANDIDATE_CARD) -> tuple[CandidateCard, ...]:
    """Read visible candidate cards inside the right-hand candidate panel.

    Only the top-most observed row receives the calibrated top-card drag
    point; lower rows are kept with ``point=None`` so selection can notice an
    explicit higher-synergy card without inventing uncalibrated drag origins.
    """
    panel = []
    for raw in rows or ():
        if not raw:
            continue
        text, x, y = raw[0], raw[1], raw[2]
        folded = normalize_text(text)
        if not folded or not _inside(CANDIDATE_PANEL_ROI, int(x), int(y)):
            continue
        if any(word in folded for word in CANDIDATE_SKIP_WORDS):
            continue
        panel.append((int(y), int(x), str(text), folded))
    panel.sort(key=lambda item: (item[0], item[1]))
    result = []
    for index, (_, _, raw_text, folded) in enumerate(panel):
        match = SYNERGY_SCORE_PATTERN.search(folded)
        score = int(match.group(1)) if match else None
        result.append(CandidateCard(
            text=raw_text, point=point if index == 0 else None, score=score))
    return tuple(result)


def plan_drag(strategy, *, candidates=(), slot=None, slot_index=0,
              fallback_origin=CANDIDATE_CARD) -> DragPlan:
    """Choose the origin and slot for one fill step without sending input.

    ``quick_fill`` never inspects candidate scores and always drags from the
    verified top-candidate origin.  ``auto_synergy`` uses explicit distinct
    synergy score markers on visible candidates: it picks the highest-scoring
    candidate whose drag origin is calibrated, blocks safely when the best
    candidate has no calibrated origin, and falls back to the verified
    top-candidate four-slot order with an explicit reason when no distinct
    score difference is visible.
    """
    canonical = normalize_strategy(strategy)
    if canonical is None:
        raise ValueError(f"unsupported newspaper strategy: {strategy!r}")
    if slot is None:
        if slot_index < 0 or slot_index >= len(DROP_SLOTS):
            raise ValueError(f"slot index out of range: {slot_index!r}")
        slot = DROP_SLOTS[slot_index]
    slot = (int(slot[0]), int(slot[1]))
    index_label = slot_index + 1
    cards = tuple(candidates or ())
    origin = (int(fallback_origin[0]), int(fallback_origin[1]))

    if canonical == STRATEGY_QUICK:
        top_text = cards[0].text if cards else ""
        return DragPlan(
            strategy=canonical, source="quick_fill", action="drag",
            origin=origin, slot=slot,
            reason=(
                f"quick_fill：第 {index_label} 栏直接拖拽已验证顶部候选卡，"
                "不读取候选协同分值。"),
            selected_text=top_text, selected_score=None,
        )

    scored = [card for card in cards if card.score is not None]
    distinct = sorted({card.score for card in scored})
    if len(distinct) < 2:
        return DragPlan(
            strategy=canonical, source="verified_fallback", action="drag",
            origin=origin, slot=slot,
            reason=(
                f"auto_synergy：第 {index_label} 栏未读到可区分的候选协同分值，"
                "回退已验证的顶部候选卡四槽顺序（依据：上游仅校准顶部候选卡"
                "拖拽起点，且客户端接受任意讯息进入任意空白栏位）。"),
            selected_text=cards[0].text if cards else "", selected_score=None,
        )

    best_score = max(distinct)
    best = next(card for card in scored if card.score == best_score)
    if best.point is None:
        return DragPlan(
            strategy=canonical, source="auto_synergy_uncalibrated",
            action="block", origin=None, slot=slot,
            reason=(
                f"auto_synergy：第 {index_label} 栏明确协同分值最高的候选"
                f"（{best_score}）没有已校准拖拽起点；未拖放并停止。"),
            selected_text=best.text, selected_score=best_score,
        )
    best_origin = (int(best.point[0]), int(best.point[1]))
    return DragPlan(
        strategy=canonical, source="auto_synergy", action="drag",
        origin=best_origin, slot=slot,
        reason=(
            f"auto_synergy：第 {index_label} 栏按明确协同分值 {best_score} "
            f"选择候选「{best.text}」。"),
        selected_text=best.text, selected_score=best_score,
    )


def _inside(roi, x, y):
    left, top, right, bottom = roi
    return left <= x <= right and top <= y <= bottom


def _matching(rows, words, roi):
    wanted = tuple(normalize_text(word) for word in words)
    result = []
    for raw in rows or ():
        text, x, y = raw[0], raw[1], raw[2]
        folded = normalize_text(text)
        if not folded or not _inside(roi, x, y):
            continue
        if any(word and word in folded for word in wanted):
            result.append((folded, int(x), int(y)))
    return result


def _unique_point(matches, *, exact_words=None):
    if exact_words is not None:
        wanted = {normalize_text(word) for word in exact_words}
        matches = [item for item in matches if item[0] in wanted]
    if not matches:
        return None
    points = [(x, y) for _, x, y in matches]
    anchor = points[0]
    if any(abs(x - anchor[0]) > 24 or abs(y - anchor[1]) > 24 for x, y in points[1:]):
        return None
    return anchor


def _any(rows, words, roi):
    return bool(_matching(rows, words, roi))


def classify_rows(rows) -> NewspaperReading:
    """Classify one full-screen OCR row list without sending any input."""
    rows = tuple(rows or ())
    texts = tuple(sorted({normalize_text(row[0]) for row in rows if row and row[0]}))

    if _any(rows, REWARD_OVERLAY_WORDS, REWARD_OVERLAY_ROI):
        return NewspaperReading("reward_overlay", texts=texts)
    if _any(rows, LEAVE_MODAL_WORDS, LEAVE_MODAL_ROI):
        return NewspaperReading(
            "leave_modal",
            confirm_point=_unique_point(
                _matching(rows, CONFIRM_WORDS, LEAVE_MODAL_ROI), exact_words=CONFIRM_WORDS),
            cancel_point=_unique_point(
                _matching(rows, CANCEL_WORDS, LEAVE_MODAL_ROI), exact_words=CANCEL_WORDS),
            texts=texts,
        )
    if _any(rows, PUBLISH_CONFIRM_WORDS, PUBLISH_CONFIRM_ROI):
        return NewspaperReading(
            "publish_confirm",
            confirm_point=_unique_point(
                _matching(rows, CONFIRM_WORDS, PUBLISH_CONFIRM_ROI), exact_words=CONFIRM_WORDS),
            cancel_point=_unique_point(
                _matching(rows, CANCEL_WORDS, PUBLISH_CONFIRM_ROI), exact_words=CANCEL_WORDS),
            texts=texts,
        )
    if (_any(rows, PUBLISHED_WORDS, PUBLISHED_ROI)
            or any(
                word in normalize_text(text)
                for text in texts
                for word in ("本期报纸已成功发行", "读者们给出的评价")
            )):
        return NewspaperReading("published", texts=texts)

    if _any(rows, TITLE_WORDS, TITLE_ROI):
        complete = _matching(rows, COMPLETE_WORK_WORDS, COMPLETE_WORK_ROI)
        if complete:
            return NewspaperReading(
                "complete_work", point=_unique_point(complete), texts=texts)
        publish = _matching(rows, PUBLISH_READY_WORDS, PUBLISH_CTA_ROI)
        if publish:
            return NewspaperReading(
                "publish_ready", point=_unique_point(publish), texts=texts)
        if _any(rows, NO_MESSAGES_WORDS, NO_MESSAGES_ROI):
            return NewspaperReading("no_messages", texts=texts)
        ready = (_matching(rows, CANDIDATE_HEADER_WORDS, CANDIDATE_HEADER_ROI)
                 or _matching(rows, INCOMPLETE_CTA_WORDS, PUBLISH_CTA_ROI))
        if ready:
            return NewspaperReading("ready", texts=texts)
        return NewspaperReading("page_unknown", texts=texts)

    entry = _matching(rows, MENU_ENTRY_WORDS, ENTRY_ROI)
    if entry:
        return NewspaperReading("menu_entry", point=_unique_point(entry), texts=texts)
    if _any(rows, MENU_PAGE1_WORDS, MENU_PAGE1_ROI):
        return NewspaperReading("menu_page1", texts=texts)
    return NewspaperReading("unknown", texts=texts)


__all__ = [
    "BOARD_STATES", "CALIBRATED_CANDIDATE_ORIGINS", "CANDIDATE_CARD",
    "CANDIDATE_HEADER_ROI", "CANDIDATE_PANEL_ROI", "CANDIDATE_SKIP_WORDS",
    "CandidateCard", "COMPLETE_WORK_BUTTON", "COMPLETE_WORK_ROI", "CLOSE_X",
    "DRAG_DURATION", "DRAG_SETTLE", "DROP_SLOTS", "DragPlan", "ENTRY_ROI",
    "INCOMPLETE_CTA_WORDS", "LEAVE_MODAL_ROI", "MENU_NEXT_PAGE", "MODAL_STATES",
    "NO_MESSAGES_ROI", "NewspaperReading", "OVERLAY_DISMISS", "PUBLISH_BUTTON",
    "PUBLISHED_ROI", "PUBLISH_CTA_ROI", "STRATEGIES", "STRATEGY_AUTO",
    "STRATEGY_QUICK", "SYNERGY_SCORE_PATTERN", "classify_rows",
    "normalize_strategy", "normalize_text", "parse_candidates", "plan_drag",
    "slot_sequence",
]
