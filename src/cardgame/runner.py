"""Automated driver for the card game (竞秘 / 红藤秘弈).

Everything that touches the game goes through the small session protocol:

    session.screen() -> BGR uint8 ndarray, shape (1080, 1920, 3)
    session.click(x, y, delay=0.7)  # foreground click, then sleep(delay)
    session.sleep(seconds)
    session.now() -> monotonic float
    session.ocr(frame) -> [{'t', 'x', 'y', 'cx', 'cy'}, ...]
    session.log(*args)
    session.save(frame, tag)        # optional, best effort
    session.state_dir               # writable folder for state files

No screenshots, keyboard hooks, clicker sockets or OCR engines are touched by
this module.  Expected exits and safety stops raise :class:`CardGameExit`
with a user-facing Chinese message.  ``run()`` returns a short status string
for normal, intentional endings (for example ``'single_done'``).
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import os
import re

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

from src.task_control import is_task_cancel

try:  # imported as ``cardgame.runner`` / ``src.cardgame.runner``
    from . import advise, decision, market, planner, policies, recog, strategy, target_guard
    from .errors import CardGameExit, _Stop
    from .shared import (
        DISC_BTN,
        ME_BOX,
        OPP_BOX,
        PLAY_BTN,
        SHOP_NEXT,
        SHOP_REROLL,
        _ACTION_POLL,
        _CLICK_POLL,
        _DISCARD_SETTLE,
        _PLAY_SETTLE,
        _SETTLE_SLOW_POLL,
        _SETTLE_WARN_AFTER,
        _SHOP_CLICK_SETTLE,
        _UNKNOWN_PAGE_POLL,
        _UNSURE_POLL,
        _UNSURE_READS,
        _btn,
        _campaign_page,
        _continue_prompt,
        _ocr_signature,
        _text,
        check_action,
        confident,
        displayed_price,
        hand_size,
    )
    from .store import CardGameStore
except ImportError:  # pragma: no cover - direct script-style import
    import advise  # type: ignore
    import decision  # type: ignore
    import market  # type: ignore
    import planner  # type: ignore
    import policies  # type: ignore
    import recog  # type: ignore
    import strategy  # type: ignore
    import target_guard  # type: ignore
    from errors import CardGameExit, _Stop  # type: ignore
    from shared import (  # type: ignore
        DISC_BTN,
        ME_BOX,
        OPP_BOX,
        PLAY_BTN,
        SHOP_NEXT,
        SHOP_REROLL,
        _ACTION_POLL,
        _CLICK_POLL,
        _DISCARD_SETTLE,
        _PLAY_SETTLE,
        _SETTLE_SLOW_POLL,
        _SETTLE_WARN_AFTER,
        _SHOP_CLICK_SETTLE,
        _UNKNOWN_PAGE_POLL,
        _UNSURE_POLL,
        _UNSURE_READS,
        _btn,
        _campaign_page,
        _continue_prompt,
        _ocr_signature,
        _text,
        check_action,
        confident,
        displayed_price,
        hand_size,
    )
    from store import CardGameStore  # type: ignore


# Button centres measured from the 1920x1080 game client.  OCR only decides
# WHICH page is visible; these fixed buttons are never taken from OCR centres.
FIX = {
    "挑战": (1680, 950),
    "开始竞秘": (1666, 986),
    "继续游戏": (1776, 989),
    "右箭头": (1844, 530),
    "结算": (699, 969),
    "跳过": (706, 989),
    "取消": (788, 763),
    "继续": (960, 900),
    "红藤尽头": (1219, 970),
    "倍速": (206, 57),
}
MONEY_BOX = (330, 38, 430, 92)

# "已通关N/N" with OCR-tolerant spacing/noise; full completion requires the
# cleared count and the total difficulty count to be equal and greater than 0.
_DONE_RE = re.compile(r"已通[^\d|]{0,3}?(\d{1,3})\s*[/／]\s*(\d{1,3})(?!\d)")
_LOCKED_RE = re.compile(r"未解锁|解锁条件")
_DIFFICULTY_ROMANS = ("I", "II", "III", "IV", "V", "VI", "VII", "VIII")
_DIFFICULTY_NAMES = (
    "门外人大厅", "公共休息室", "静默廊道", "竞秘者沙龙",
    "圆桌小厅", "丝绒耳室", "烛照之台", "红藤深处",
)
_DIFFICULTY_UNICODE_MAP = str.maketrans({
    "Ⅰ": "I", "Ⅱ": "II", "Ⅲ": "III", "Ⅳ": "IV",
    "Ⅴ": "V", "Ⅵ": "VI", "Ⅶ": "VII", "Ⅷ": "VIII",
    "ⅰ": "I", "ⅱ": "II", "ⅲ": "III", "ⅳ": "IV",
    "ⅴ": "V", "ⅵ": "VI", "ⅶ": "VII", "ⅷ": "VIII",
})
_DIFFICULTY_TOKEN_PATTERN = (
    r"[Vv][Ii1l]{3}|[Vv][Ii1l]{2}|[Ii1l]{3}"
    r"|[Vv][Ii1l]|[Ii1l][Vv]|[Ii1l]{2}|[Vv]|[Ii1l]"
)
_DIFFICULTY_RE = re.compile(
    rf"难度\s*[:：]?\s*({_DIFFICULTY_TOKEN_PATTERN})(?![A-Za-z0-9Ⅰ-Ⅷⅰ-ⅷ])"
)
_DIFFICULTY_PIPE_RE = re.compile(
    r"难度\s*[:：]?\s*("
    r"[Vv][Ii1l|｜]{3}|[Vv][Ii1l|｜]{2}|[Ii1l|｜]{3}"
    r"|[Vv][Ii1l|｜]|[Ii1l|｜][Vv]|[Ii1l|｜]{2}"
    r")(?![A-Za-z0-9Ⅰ-Ⅷⅰ-ⅷ|｜])"
)
_DIFFICULTY_PIPE_SINGLE_RE = re.compile(
    r"难度\s*[:：]\s*([|｜])(?:\s*$)"
)
_DIFFICULTY_TOKEN_FULL_RE = re.compile(
    rf"^(?:{_DIFFICULTY_TOKEN_PATTERN})$"
)
_DIFFICULTY_DETAIL_MIN_X = 350.0
_DIFFICULTY_LIST_MAX_X = 420.0
_DIFFICULTY_LIST_MIN_Y = 100.0
_CHARACTER_NAMES = {
    "red rose": "红蔷薇", "red_rose": "红蔷薇", "01_red_rose": "红蔷薇", "红蔷薇": "红蔷薇",
    "alf": "阿芙", "02_alf": "阿芙", "阿芙": "阿芙",
    "lorin": "劳伦", "03_lorin": "劳伦", "劳伦": "劳伦",
    "bentham": "边沁", "04_bentham": "边沁", "边沁": "边沁",
    "argos": "尔阁", "argo": "尔阁", "05_argos": "尔阁", "尔阁": "尔阁",
    "gratia": "库拉蒂", "06_gratia": "库拉蒂", "库拉蒂": "库拉蒂",
}
INFORMANT_X = 339
INFORMANT_SLOT_Y = (188, 242, 296, 351, 405, 459)


def _cleared(text):
    return any(
        int(match[1]) == int(match[2]) > 0
        for match in _DONE_RE.finditer(str(text))
    )


def _progress(text):
    """Return the first (cleared, total) progress pair shown on a character page."""
    for match in _DONE_RE.finditer(str(text)):
        cleared, total = int(match[1]), int(match[2])
        if total > 0 and 0 <= cleared <= total:
            return cleared, total
    return None


def _line_cx(line, default=0.0):
    try:
        return float(line.get("cx", default))
    except (TypeError, ValueError):
        return default


def _line_cy(line, default=0.0):
    try:
        return float(line.get("cy", default))
    except (TypeError, ValueError):
        return default


def _normalize_difficulty_text(text):
    return str(text).translate(_DIFFICULTY_UNICODE_MAP)


def _parse_difficulty_token(token, *, allow_pipe=False):
    raw = _normalize_difficulty_text(token).strip().strip(":：")
    raw = re.sub(r"\s+", "", raw)
    if allow_pipe:
        raw = raw.replace("|", "I").replace("｜", "I")
    if not raw or not _DIFFICULTY_TOKEN_FULL_RE.fullmatch(raw):
        return None
    canonical = raw.upper().replace("1", "I").replace("L", "I")
    if canonical in _DIFFICULTY_ROMANS:
        return _DIFFICULTY_ROMANS.index(canonical) + 1
    return None


def _difficulty_name_index(text):
    compact = re.sub(r"[\s:：|｜]", "", str(text))
    for index, name in enumerate(_DIFFICULTY_NAMES, 1):
        if name in compact:
            return index
    return None


def _unique_difficulty_name(text):
    compact = re.sub(r"[\s:：|｜]", "", str(text))
    hits = {
        index for index, name in enumerate(_DIFFICULTY_NAMES, 1)
        if name in compact
    }
    return next(iter(hits)) if len(hits) == 1 else None


def _difficulty_from_line(text):
    """Parse a difficulty number from a single OCR box without '|' separators."""
    raw = _normalize_difficulty_text(text).replace("|", "I").replace("｜", "I")
    match = _DIFFICULTY_RE.search(raw)
    if match:
        level = _parse_difficulty_token(match.group(1))
        if level is not None:
            return level
    return None


def _difficulty_from_joined_text(text):
    """Parse ``难度`` followed by a Roman/confused token from joined text.

    Joined OCR text uses ``|`` as a field delimiter, so ``难度|II`` is treated
    as two adjacent fields while ``难度||`` / ``难度|||`` are recognised as
    OCR-confused pipe glyphs instead of empty segments.
    """
    raw = _normalize_difficulty_text(text)
    segments = [seg.strip() for seg in re.split(r"[|｜]", raw)]
    for idx in range(len(segments) - 1):
        if re.search(r"难度\s*[:：]?$", segments[idx]):
            nxt = segments[idx + 1]
            if not nxt:
                continue
            level = _parse_difficulty_token(nxt)
            if level is not None:
                return level
            compact_nxt = re.sub(r"[\s:：]", "", nxt)
            for d_idx, name in enumerate(_DIFFICULTY_NAMES, 1):
                if compact_nxt == name:
                    return d_idx
    for match in _DIFFICULTY_PIPE_RE.finditer(raw):
        token = match.group(1)
        after = raw[match.end():]
        only_pipe_v = bool(re.fullmatch(r"[Vv|｜]+", token)) and ("|" in token or "｜" in token)
        if ("|" in token or "｜" in token) and (only_pipe_v or re.match(r"^\s*$", after)):
            level = _parse_difficulty_token(token, allow_pipe=True)
            if level is not None:
                return level
    match = _DIFFICULTY_RE.search(raw)
    if match:
        level = _parse_difficulty_token(match.group(1))
        if level is not None:
            return level
    if _DIFFICULTY_PIPE_SINGLE_RE.search(raw):
        return 1
    return None


def _adjacent_difficulty(anchor, pool):
    """Match a ``难度`` anchor box against the nearest right/below value box."""
    ax, ay = _line_cx(anchor), _line_cy(anchor)
    candidates = []
    for other in pool:
        if other is anchor:
            continue
        ox, oy = _line_cx(other), _line_cy(other)
        dx, dy = ox - ax, oy - ay
        same_row = abs(dy) <= 40 and 0 <= dx <= 260
        below = 0 < dy <= 75 and abs(dx) <= 220
        if not (same_row or below):
            continue
        t = str(other.get("t", "")).strip()
        if not t:
            continue
        level = _parse_difficulty_token(t, allow_pipe=True)
        if level is None:
            compact = re.sub(r"[\s:：|｜]", "", t)
            for index, name in enumerate(_DIFFICULTY_NAMES, 1):
                if compact == name:
                    level = index
                    break
        if level is not None:
            dist = (0 if same_row else 1, abs(dy) * 3 + abs(dx))
            candidates.append((dist, level))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    return candidates[0][1]


def _detail_locked(lines):
    detail = [line for line in lines if _line_cx(line) >= _DIFFICULTY_DETAIL_MIN_X]
    target_lines = detail if detail else lines
    return bool(_LOCKED_RE.search(_text(target_lines)))


def _parse_difficulty_in_lines(target_lines, neighbor_pool):
    for line in target_lines:
        t = str(line.get("t", ""))
        if "难度" not in t:
            continue
        level = _difficulty_from_line(t)
        if level is not None:
            return level
        level = _adjacent_difficulty(line, neighbor_pool)
        if level is not None:
            return level
    return None


def _selected_difficulty(text, lines=None):
    if lines is not None:
        detail_lines = [line for line in lines if _line_cx(line) >= _DIFFICULTY_DETAIL_MIN_X]
        if detail_lines:
            level = _parse_difficulty_in_lines(detail_lines, detail_lines)
            if level is not None:
                return level
            # If the right detail area names a single unique stage, prefer it
            # over anything in the left difficulty list.
            level = _unique_difficulty_name(_text(detail_lines))
            if level is not None:
                return level
        # Fallback for layouts/tests where a "难度" box sits left of x=350.
        level = _parse_difficulty_in_lines(lines, lines)
        if level is not None:
            return level
        # Never blindly pick the first name when the left list shows multiple.
        return _unique_difficulty_name(_text(lines))
    level = _difficulty_from_joined_text(text)
    if level is not None:
        return level
    return _unique_difficulty_name(text)


def _normalize_difficulty(value):
    if value is None or isinstance(value, bool):
        if value is None:
            return 0
        raise ValueError("difficulty must be Auto Max or I through VIII")
    if isinstance(value, int):
        if value == 0:
            return 0
        if 1 <= value <= 8:
            return value
        raise ValueError("difficulty must be Auto Max or I through VIII")
    key = str(value).strip().upper().replace("难度", "")
    if key in ("", "AUTO", "AUTO MAX", "AUTO_MAX", "自动", "自动最高", "自动最高已解锁"):
        return 0
    if key in ("1", "2", "3", "4", "5", "6", "7", "8"):
        return int(key)
    if key in _DIFFICULTY_ROMANS:
        return _DIFFICULTY_ROMANS.index(key) + 1
    raw = str(value).strip()
    for index, name in enumerate(_DIFFICULTY_NAMES, 1):
        if name in raw or raw.endswith(" " + _DIFFICULTY_ROMANS[index - 1]) or raw.startswith(_DIFFICULTY_ROMANS[index - 1] + " "):
            return index
    raise ValueError("difficulty must be Auto Max or I through VIII")


def _normalize_character(value):
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError("character must be Auto or a supported character name")
    text = str(value).strip()
    if text.lower() in ("auto", "none", "自动", "沿用当前角色"):
        return None
    target = _CHARACTER_NAMES.get(text) or _CHARACTER_NAMES.get(text.lower())
    if target is None:
        raise ValueError("character must be Auto or a supported character name")
    return target


def _normalize_progression(value):
    if value is None or value == "":
        return "climb_all_characters"
    key = str(value).strip().lower().replace(" ", "_").replace("-", "_")
    aliases = {
        "single": "single", "单关重复": "single", "单局重复": "single",
        "climb_difficulties": "climb_difficulties", "climb_difficulty": "climb_difficulties",
        "单角色推图": "climb_difficulties", "单角色升难度": "climb_difficulties",
        "climb_all_characters": "climb_all_characters", "climb_characters": "climb_all_characters",
        "全角色推图": "climb_all_characters", "全角色推进": "climb_all_characters",
    }
    if key not in aliases:
        raise ValueError("progression_mode must be single, climb_difficulties or climb_all_characters")
    return aliases[key]


def _normalize_finale(value):
    if value is None or value == "":
        return "tally"
    key = str(value).strip().lower().replace(" ", "_")
    aliases = {
        "tally": "tally", "settle": "tally", "直接结算": "tally", "结算": "tally", "点击结算": "tally",
        "finale": "finale", "red_vine_end": "finale", "进入红藤之末": "finale", "红藤之末": "finale",
        "auto": "auto", "自动": "auto", "领奖时自动进入": "auto", "自动进入": "auto",
    }
    if key not in aliases:
        raise ValueError("finale_mode must be Tally, Finale or Auto")
    return aliases[key]


_STOP_WORDS = (
    "f8", "停止", "中止", "中断", "取消", "退出", "stop", "cancel", "abort",
    "interrupt", "session_locked", "会话已锁",
)
_PERMANENT_WORDS = ("模板缺失", "最小化", "尺寸变化", "分辨率", "无法独占", "session locked")
_TRANSIENT_WORDS = ("切换", "焦点", "前台", "activate", "foreground", "被占用", "遮挡", "focus", "激活")
_FOCUS_GIVE_UP = "游戏一直无法切到前台（窗口被遮挡、最小化或键鼠被占用）"

# 画面的稳定与动画等待留有余量，但避免每一步都用肉眼可见的长停顿。
_HAND_SETTLE = 0.32
_SELECT_SETTLE = 0.14
_SELECT_CONFIRM = 0.09
_SELECT_CLICK_SETTLE = 0.06
# “重置”按钮点完仍在页面上，只能用牌是否落回平放位置确认。
# 平放牌心 y 通常为 898（允许的牌顶 803..814 对应牌心 893..904）；
# 相对平放参照上抬超过 15px 的牌，牌心不高于 888。
_RESET_SELECTION_TIMEOUT = 2.0
_FLAT_CARD_MIN_Y = 890
_BALANCE_READ_DELAY = 0.3
_BALANCE_POLL_DELAYS = (0.25, 0.3, 0.35, 0.45, 0.55, 0.7, 0.9, 1.0)
# 胜利结算返回角色页后，按钮会先出现但短暂不接受点击；只延后再次挑战。
_POST_WIN_CHALLENGE_DELAY = 1.0


def _contains_any(message, words):
    low = str(message).lower()
    return any(word.lower() in low for word in words)


def _is_stop(exc):
    return _contains_any(exc, _STOP_WORDS)


def _is_permanent(exc):
    return _contains_any(exc, _PERMANENT_WORDS)


def _is_transient(exc):
    return _contains_any(exc, _TRANSIENT_WORDS)


def _font(size):
    # Use arial.ttf when available; fall back to Pillow's bundled font on hosts
    # without it; OCR here only needs the same dark-on-white context style.
    for name in ("arial.ttf", os.path.join("C:\\Windows\\Fonts", "arial.ttf"), "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # older Pillow
        return ImageFont.load_default()


def _digits(lines):
    return re.sub(r"\D", "", " ".join(str(line.get("t", "")) for line in (lines or [])))


@dataclass
class _Transition:
    action: str
    x: float
    y: float
    retries: int = 0


class CardGameRunner:
    """Play the card game through a foreground UI session.

    ``mode`` is one of:

    * ``'campaign'`` (default): navigate menus and play until all characters
      are finished, a safety stop triggers, or ``idle_timeout`` expires.
    * ``'single'``: campaign navigation, but return ``'single_done'`` after
      the first settlement page has been handled (reward/skip/retry).
    * ``'pilot'``: only play/shop the match currently on screen; return
      ``'idle'`` when a campaign-owned page (settlement, reward, refill or
      lobby) is visible or after ``pilot_idle_timeout`` without progress.

    ``run()`` returns ``'single_done'`` or ``'all_cleared'`` for campaign
    modes, and ``'idle'`` for pilot mode.  Every stop/failure raises
    :class:`CardGameExit`.

    State is persisted atomically as ``state.json`` and ``character.json``
    under ``state_dir`` (default: ``session.state_dir``).  ``state_path``
    overrides the former while keeping the latter beside it.
    """

    def __init__(
        self,
        session,
        rewards=False,
        mode="campaign",
        *,
        state_dir=None,
        state_path=None,
        pilot_idle_timeout=24.0,
        idle_timeout=90.0,
        max_losses=5,
        max_errors=6,
        max_transient=120,
        max_character_hops=8,
        experimental_strategy=False,
        allow_sell=False,
        prefer_flush=False,
        stop_after_one=False,
        strategy="classic",
        card_strategy=None,
        advice_only=False,
        difficulty="auto",
        character="auto",
        progression_mode="climb_all_characters",
        skip_cleared=True,
        reorder_informants=False,
        runs=1,
        shop_enabled=True,
        refresh_shop=True,
        auto_switch_role=True,
        continue_after_claim=True,
        speed_up=False,
        finale_mode="tally",
        total_timeout=7200.0,
    ):
        if mode not in ("campaign", "single", "pilot"):
            raise ValueError("mode must be 'campaign', 'single' or 'pilot'")
        for attr in ("screen", "click", "sleep", "now", "ocr", "log"):
            if not callable(getattr(session, attr, None)):
                raise TypeError(f"session.{attr} must be callable")
        for name, value, minimum in (
            ("pilot_idle_timeout", pilot_idle_timeout, 0.0),
            ("idle_timeout", idle_timeout, 0.0),
            ("max_losses", max_losses, 1),
            ("max_errors", max_errors, 1),
            ("max_transient", max_transient, 0),
            ("max_character_hops", max_character_hops, 1),
            ("total_timeout", total_timeout, 0.0),
        ):
            if not isinstance(value, (int, float)) or isinstance(value, bool) or value < minimum or not math.isfinite(value):
                raise ValueError(f"{name} must be a finite number >= {minimum}")
        if card_strategy is not None:
            if strategy not in ("classic", None) and decision.normalize_strategy(strategy) != decision.normalize_strategy(card_strategy):
                raise ValueError("strategy and card_strategy disagree")
            strategy = card_strategy
        try:
            resolved_strategy = decision.normalize_strategy(strategy, bool(experimental_strategy))
        except ValueError:
            raise
        if not isinstance(runs, int) or isinstance(runs, bool) or not 1 <= runs <= 99:
            raise ValueError("runs must be an integer from 1 to 99")
        if not isinstance(advice_only, bool):
            raise ValueError("advice_only must be true or false")

        self.session = session
        self.claim_budget = None
        self.rewards = bool(rewards)
        self.mode = mode
        self.pilot_idle_timeout = float(pilot_idle_timeout)
        self.idle_timeout = float(idle_timeout)
        self.max_losses = int(max_losses)
        self.max_errors = int(max_errors)
        self.max_transient = int(max_transient)
        self.max_character_hops = int(max_character_hops)
        self.experimental_strategy = bool(experimental_strategy) or resolved_strategy == decision.ES
        self.strategy_name = resolved_strategy
        self.strategy = resolved_strategy
        self.card_strategy = resolved_strategy
        # Selling is supported by the E_s and High Score shops only.
        self.allow_sell = bool(allow_sell and resolved_strategy in (decision.ES, decision.HIGH_SCORE))
        self.prefer_flush = bool(prefer_flush)
        self.stop_after_one = bool(stop_after_one)
        self.advice_only = advice_only
        self.difficulty = _normalize_difficulty(difficulty)
        self.character = _normalize_character(character)
        self.progression_mode = _normalize_progression(progression_mode)
        self.skip_cleared = bool(skip_cleared)
        self.reorder_informants = bool(reorder_informants)
        self.runs = runs
        self.shop_enabled = bool(shop_enabled)
        self.refresh_shop = bool(refresh_shop)
        self.auto_switch_role = bool(auto_switch_role)
        self.continue_after_claim = bool(continue_after_claim)
        self.speed_up = bool(speed_up)
        self.finale_mode = _normalize_finale(finale_mode)
        self.total_timeout = float(total_timeout)
        self._started = None
        self._deadline = None
        self._cleared_progress = None
        self._reordered_round = None
        self._speed_round = None
        self._speed_attempts = 0
        self._speed_done = False

        if state_path is None and state_dir is None:
            state_dir = getattr(session, "state_dir", None)
        self.store = CardGameStore(state_dir=state_dir, state_path=state_path)
        self.state_dir = self.store.state_dir
        self.state_path = self.store.state_path
        self.character_path = self.store.character_path

        self._last_frame = None
        # One already-observed OCR result may be consumed by the next _look(),
        # so an adaptive wait does not pay for the same frame twice.
        self._next_lines = None
        self._last_lines = []
        self._unconfirmed = None
        self._click_count = 0
        self._transient_failures = 0
        self.st = self._load_state()
        if __package__:
            from .pilot import CardGamePilot
            from .shop import CardGameShop
        else:  # pragma: no cover - direct script-style import
            from pilot import CardGamePilot  # type: ignore
            from shop import CardGameShop  # type: ignore

        self.pilot = CardGamePilot(self)
        self.shop = CardGameShop(self)

    # ------------------------------------------------------------------ state
    def _load_state(self):
        return self.store.load_state()

    @staticmethod
    def _atomic_write_json(path, obj, **dump):
        return CardGameStore.atomic_write_json(path, obj, **dump)

    def _save_state(self):
        self.store.save_state(self.st)

    def _read_character(self):
        return self.store.read_character()

    def _write_character(self, data):
        self.store.write_character(data)

    def _new_run(self):
        self.st = self.store.new_run(self.st)
        if self.st.get("moon_feather"):
            self.st["prefer_flush"] = self.prefer_flush
            self._save_state()

    # ------------------------------------------------------- session wrappers
    def _log(self, *args):
        try:
            self.session.log(*args)
        except Exception as exc:
            if is_task_cancel(exc):
                raise
            # Logging is diagnostic only and must never abort gameplay.
            pass

    def _sleep(self, seconds):
        self.session.sleep(float(seconds))

    def _click(self, x, y, delay=0.7, *, transition=None):
        # Only the synchronous retry inside _campaign_click can present the
        # same pending transition. Every other input must wait for confirmation.
        if self._unconfirmed is not None and (
                transition is not self._unconfirmed or transition.retries != 1
                or (x, y) != (transition.x, transition.y)):
            self._stop_unconfirmed()
        if transition is not None:
            self._unconfirmed = transition
        self._click_count += 1
        return self.session.click(float(x), float(y), delay=float(delay))

    def _click_verified(
        self,
        x,
        y,
        verify,
        *,
        name,
        timeout,
        delay=0.2,
        poll=_CLICK_POLL,
        attempts=2,
        before=None,
        confirm_reads=1,
        require_change=False,
        click=None,
        confirm_frame=None,
    ):
        """Click and verify the expected state; retry only if nothing moved.

        ``verify`` is a pure predicate over one OCR result (when supplied).
        ``confirm_frame`` is an optional additional predicate over the fresh
        frame, for effects that OCR cannot establish. A changed screen that
        does not satisfy the expected state is ambiguous and is never clicked
        again. Two consecutive changed reads are required to count as a real
        transition so a single noisy OCR frame cannot suppress a retry.
        ``require_change`` also rejects an otherwise valid state that still
        matches the pre-click OCR signature.
        """
        baseline = _ocr_signature(before if before is not None else self._look())
        lines = []
        for attempt in range(max(1, attempts)):
            if attempt:
                self._log(f"{name}点击后画面未变化，重试点击（第{attempt + 1}次）")
            if click is not None:
                click()
            else:
                self._click(x, y, delay)
            deadline = self.session.now() + float(timeout)
            confirm = 0
            changed = 0
            moved = False
            while True:
                self._sleep(poll)
                lines = self._look()
                if _ocr_signature(lines) == baseline:
                    changed = 0
                else:
                    changed += 1
                    if changed >= 2:
                        moved = True
                verified = verify is None or verify(lines)
                if verified and require_change:
                    verified = changed > 0
                if verified and confirm_frame is not None:
                    verified = confirm_frame(self._last_frame)
                if verified:
                    confirm += 1
                    if confirm >= confirm_reads:
                        self._next_lines = lines
                        return True, lines
                else:
                    confirm = 0
                if self.session.now() >= deadline:
                    break
            self._next_lines = lines
            if moved:
                self._log(f"{name}点击后画面已变化但未到预期状态，停止重试")
                return False, lines
        return False, lines

    def _screen(self):
        frame = self.session.screen()
        if (
            not isinstance(frame, np.ndarray)
            or frame.shape != (1080, 1920, 3)
            or frame.dtype != np.uint8
        ):
            raise CardGameExit("游戏最小化或尺寸变化（需要 1920x1080 BGR uint8 画面）")
        # A fresh capture invalidates any one-shot OCR result not yet consumed.
        self._next_lines = None
        self._last_frame = frame
        return frame

    def _read_lines_from_frame(self, frame):
        lines = self.session.ocr(frame)
        if lines is None:
            return []
        if not isinstance(lines, (list, tuple)):
            raise CardGameExit("OCR 返回格式无效")
        out = []
        for line in lines:
            if isinstance(line, dict) and "t" in line:
                item = dict(line)
                item["t"] = str(item["t"])
                out.append(item)
        return out

    def _look(self):
        if self._next_lines is not None:
            lines = self._next_lines
            self._next_lines = None
            self._last_lines = lines
            return lines
        frame = self._screen()
        lines = self._read_lines_from_frame(frame)
        self._last_lines = lines
        return lines

    def _ocr_image(self, image):
        """OCR an in-memory Pillow image in the frozen BGR-array protocol."""
        if image.mode != "RGB":
            image = image.convert("RGB")
        rgb = np.asarray(image, dtype=np.uint8)
        bgr = np.ascontiguousarray(rgb[:, :, ::-1])
        return self.session.ocr(bgr)

    def _save_debug(self, frame, tag):
        save = getattr(self.session, "save", None)
        if not callable(save):
            return
        try:
            save(frame, tag)
        except Exception as exc:
            if is_task_cancel(exc):
                raise
            pass

    # ------------------------------------------------------- OCR/read numbers
    def _read_num(self, box, grab=True):
        """OCR a number inside ``box``; a new frame is read when ``grab``."""
        frame = self._screen() if (grab or self._last_frame is None) else self._last_frame
        x1, y1, x2, y2 = (int(v) for v in box)
        raw = Image.fromarray(np.ascontiguousarray(frame[y1:y2, x1:x2, ::-1]), "RGB")
        digits = _digits(self._ocr_image(raw))
        if digits:
            return int(digits)
        im = raw.convert("L")
        im = im.point(lambda v: 0 if v > 150 else 255)
        im = im.resize((im.width * 2, im.height * 2))
        canvas = Image.new("L", (im.width + 340, max(160, im.height + 40)), 255)
        canvas.paste(im, (320, 20))
        ImageDraw.Draw(canvas).text((20, 50), "Gold", fill=0, font=_font(56))
        digits = _digits(self._ocr_image(canvas))
        return int(digits) if digits else None

    def _num(self, box):
        return self._read_num(box, grab=False)

    def _money(self):
        frame = self._screen()
        x1, y1, x2, y2 = MONEY_BOX
        raw = Image.fromarray(np.ascontiguousarray(frame[y1:y2, x1:x2, ::-1]), "RGB")
        digits = _digits(self._ocr_image(raw))
        if digits:
            return int(digits)
        src = raw.convert("L")
        variants = [(150, 2), (100, 2), (190, 1.5), (None, 2)]
        for threshold, scale in variants:
            im = ImageOps.invert(src) if threshold is None else src.point(lambda v, th=threshold: 0 if v > th else 255)
            im = im.resize((int(100 * scale), int(54 * scale)), Image.LANCZOS)
            canvas = Image.new("L", (700, 200), 255)
            canvas.paste(im, (320, (200 - im.height) // 2))
            ImageDraw.Draw(canvas).text((20, 60), "Gold", fill=0, font=_font(56))
            digits = _digits(self._ocr_image(canvas))
            if digits:
                return int(digits)
        return self._read_num((342, 38, 420, 88), grab=False)

    def _stable_money(self):
        """Money read twice a short pause apart; only equal in-range reads are a balance."""
        a = self._money()
        self._sleep(_BALANCE_READ_DELAY)
        b = self._money()
        if a == b and a is not None and 0 <= a <= 150:
            return a
        return None

    def _verify_target(self, first, previous=None, full=None):
        value = target_guard.confirmed_target(
            first, lambda: self._read_num(OPP_BOX, grab=True), previous, full, self._log
        )
        if value is None:
            raise CardGameExit("目标分未确认")
        return value

    def _settled_balance(self, expected):
        """Wait for the purchase animation to show the expected balance."""
        balance = self._money()
        # Poll sooner, but keep the original ~4.5 s worst-case observation
        # window: a static longer sleep can miss a fast UI and is slower than
        # necessary, while shortening the deadline would weaken verification.
        for delay in _BALANCE_POLL_DELAYS:
            if balance == expected:
                return balance
            self._sleep(delay)
            balance = self._money()
        return balance

    def _balance_click(self, x, y, before, expected, *, name, attempts=2):
        """Click a balance-changing control, retrying only when nothing changed.

        A successful transaction can take several seconds to settle, so use
        the existing full balance window before deciding the click was lost.
        Once any different balance is observed the UI has acknowledged the
        input; never click again, even if the result is not the one expected.
        An unreadable balance is likewise not proof that the click failed.
        """
        after = before
        for attempt in range(attempts):
            if attempt:
                self._log(f"{name}点击后余额未变化，重试点击（第{attempt + 1}次）")
            self._click(x, y, _SHOP_CLICK_SETTLE)
            after = self._settled_balance(expected)
            if after == expected or after != before:
                return after
        return after

    def _price(self, btn):
        """Read only the price digits, preserving anti-aliased strokes."""
        if self._last_frame is None:
            self._screen()
        frame = self._last_frame
        x, y = btn
        raw = Image.fromarray(np.ascontiguousarray(frame[y - 12:y + 12, x - 36:x - 5, ::-1]), "RGB")
        gray = ImageOps.autocontrast(raw.convert("L"))
        gray = gray.resize((gray.width * 5, gray.height * 5), Image.Resampling.LANCZOS)
        lines = self._ocr_image(gray) or []
        if len(lines) == 1:
            price_text = str(lines[0].get("t", "")).strip()
            if re.fullmatch(r"[1-9]|1[0-8]", price_text):
                return int(price_text)
        return 99

    # ----------------------------------------------------------- hand/select
    def _hand(self, stable=True):
        """Return (last BGR frame, recognised hand); retry while still moving."""
        prev = None
        hand = []
        frame = None
        for _ in range(8):
            frame = self._screen()
            try:
                hand = recog.read_hand(frame)
            except SystemExit as exc:  # template validation in recog.templates()
                raise CardGameExit(str(exc) or "卡牌模板缺失，请重新安装") from exc
            sig = [(c.get("x"), c.get("card")) for c in hand]
            if not stable or (sig == prev and hand):
                return frame, hand
            prev = sig
            self._sleep(_HAND_SETTLE)
        return frame, hand

    def _select(self, idx, before=None):
        """Select exactly the 1-based card positions in ``idx`` before acting.

        ``before`` is the confirmed pre-selection hand.  With it, raised cards
        are verified against that known layout (raised-corner crop and the
        lower-edge strip) instead of trusting the reader's own flags; without
        it the reader's flags are used as before.
        """
        desired = set(idx)
        tpls = None
        if before is not None:
            try:
                tpls = recog.templates()
            except SystemExit as exc:
                raise CardGameExit(str(exc) or "卡牌模板缺失，请重新安装") from exc

        def scan():
            frame, hand = self._hand(stable=False)
            if before is not None:
                return hand, recog.checked_selection(frame, hand, before, tpls=tpls)

            def raised(cards):
                return {i + 1 for i, card in enumerate(cards) if card.get("selected")}

            return hand, raised(hand)

        got = None
        for attempt in range(4):
            self._sleep(_SELECT_SETTLE)
            hand, got = scan()
            if got is None:
                continue
            if attempt or got:
                self._sleep(_SELECT_CONFIRM)
                other, confirmed = scan()
                if len(other) != len(hand) or confirmed != got:
                    got = None
                    continue
            if got == desired:
                return
            if attempt == 3 or not desired.issubset(range(1, len(hand) + 1)):
                break
            for i in sorted(got ^ desired):
                card = hand[i - 1]
                if before is not None and i not in got:
                    # A false top may place the observed click point above the card.
                    card = before[i - 1]
                # A raised card's centre moved up by about 60px.
                self._click(card["x"], card["y"] - (60 if i in got else 0))
                self._sleep(_SELECT_CLICK_SETTLE)
        if got is None:
            raise CardGameExit("选牌后牌面或位置无法确认，未出牌")
        raise CardGameExit(f"选中不符: 想要 {sorted(idx)} 实际 {sorted(got)}，未出牌")

    def _selection_cleared(self, frame):
        """确认新画面里所有牌都已落回平放，而不是仍处于选牌状态。"""
        try:
            hand = recog.read_hand(frame)
        except SystemExit as exc:
            raise CardGameExit(str(exc) or "卡牌模板缺失，请重新安装") from exc
        # 整手牌都抬起时没有平放参照，read_hand 的 selected 会全为 False；
        # 牌心绝对高度仍能区分“全部抬起”和“全部落回”。
        return bool(hand) and all(
            not card.get("selected") and card.get("y", 0) >= _FLAT_CARD_MIN_Y
            for card in hand
        )

    def _reset_selection(self, x, y, *, before):
        """点“重置”并以手牌回落为成功依据；按钮或其字样仍在不算失败。"""
        return self._click_verified(
            x,
            y,
            None,
            name="重置选牌",
            timeout=_RESET_SELECTION_TIMEOUT,
            delay=0.2,
            before=before,
            confirm_reads=2,
            confirm_frame=self._selection_cleared,
        )

    def _deselect_raised(self):
        """在界面无“重置”按钮时，逐张点击已抬起手牌使其落回平放。"""
        for _ in range(2):
            _, hand = self._hand(stable=False)
            raised = [
                card for card in hand
                if card.get("selected") or card.get("y", _FLAT_CARD_MIN_Y) < _FLAT_CARD_MIN_Y
            ]
            if not raised:
                return True
            for card in raised:
                self._click(card["x"], min(card["y"], _FLAT_CARD_MIN_Y - 50))
                self._sleep(_SELECT_CLICK_SETTLE)
            self._sleep(_SELECT_SETTLE)
            if self._selection_cleared(self._screen()):
                return True
        return self._selection_cleared(self._screen())

    # --------------------------------------------------------------- game text
    @staticmethod
    def _status(lines):
        """Port of game.status: round/plays/discards from one OCR result."""
        joined = " | ".join(str(line.get("t", "")) for line in lines)
        status = {}
        patterns = [
            ("round", r"回合\s*(\d+)\s*[/／]\s*(\d+)"),
            ("opp", r"对方\W*(\d+)"),
            ("me", r"我方\W*(\d+)"),
            ("plays", r"出牌\W*(\d+)"),
            ("discards", r"弃牌\W*(\d+)"),
            ("deck", r"(\d+)\s*[/／]\s*52"),
        ]
        for key, pattern in patterns:
            match = re.search(pattern, joined)
            if match:
                status[key] = "/".join(match.groups())
        if "me" not in status:
            anchor = next((line for line in lines if "方" in str(line.get("t", "")) and line.get("cx", 9999) < 1700 and line.get("cy", 9999) < 200), None)
            if anchor:
                nums = [
                    line for line in lines
                    if re.fullmatch(r"[\d,，]+", str(line.get("t", "")).replace(" ", ""))
                    and abs(line.get("cy", 1e9) - anchor["cy"]) < 20
                    and 0 < line.get("cx", -1e9) - anchor["cx"] < 200
                ]
                if nums:
                    status["me"] = re.sub(r"\D", "", str(nums[0]["t"]))
        return status, joined

    @staticmethod
    def _next_round_btn(lines):
        return any(
            str(line.get("t", "")).replace(" ", "") == "下一回合"
            and abs(line.get("cx", 1e9) - 1203) < 25
            and abs(line.get("cy", 1e9) - 967) < 20
            for line in lines
        )

    @staticmethod
    def _offer_present(rows, name, x, y):
        return any(tuple(row[1:4]) == (name, x, y) for row in rows)

    # ------------------------------------------------------------------ pilot
    def _settle_action(self, action):
        return self.pilot.settle_action(action)

    def _wait_markers_gone(self, markers, timeout):
        return self.pilot.wait_markers_gone(markers, timeout)

    def _table_click(self, x, y, markers, timeout, *, verify=None):
        return self.pilot.table_click(x, y, markers, timeout, verify=verify)

    def _pilot_hand(self, ls, status):
        return self.pilot.hand(ls, status)

    def _shop(self, ls):
        return self.shop.run(ls)

    def _pilot_run(self):
        return self.pilot.run()

    # --------------------------------------------------------------- campaign
    def _stop_unconfirmed(self):
        pending = self._unconfirmed
        message = (f"过场未确认，已停止：{pending.action} ({pending.x}, {pending.y})，"
                   f"重试 {pending.retries} 次")
        self._log(message)
        self._save_debug(self._last_frame, "campaign_unconfirmed")
        if self.claim_budget and self.claim_budget.pending:
            message += f"，请核对待核记录 {self.claim_budget.pending}"
        raise _Stop(message)

    @staticmethod
    def _transition_seen(lines, action, baseline):
        if _btn(lines, action):
            return False
        if action in ("领取奖励", "跳过"):
            # A loading frame or unrelated OCR change cannot settle a claim.
            text = _text(lines)
            if action == "领取奖励" and _btn(lines, "取消") and any(
                    word in text for word in ("补充", "购买", "不足")):
                return True
            return bool(_btn(lines, "重新挑战") and _btn(lines, "退出")
                        and not _btn(lines, "领取奖励") and not _btn(lines, "跳过"))
        return any(label and label not in baseline and "加载中" not in label
                   for label in (_text([row]) for row in lines))

    def _wait_control_gone(self, before, action, timeout):
        baseline = {_text([item]) for item in before}
        deadline = self.session.now() + timeout
        confirmed = 0
        while True:
            self._sleep(_CLICK_POLL)
            lines = self._look()
            confirmed = confirmed + 1 if self._transition_seen(lines, action, baseline) else 0
            if confirmed >= 2:
                self._next_lines = lines
                return True
            if self.session.now() >= deadline:
                return False

    def _campaign_click(self, x, y, wait=4, *, action, retry=False, balance=None):
        if self._unconfirmed is not None:
            self._stop_unconfirmed()
        before = self._last_lines
        control = _btn(before, action)
        if not control:
            raise _Stop(f"未识别操作目标，已停止：{action}")
        transition = _Transition(action, x, y)
        while True:
            if action == "领取奖励" and self.claim_budget is not None:
                if type(balance) is not int or not 5 <= balance <= 300:
                    raise _Stop("无法核对行程，已停止")
                if transition.retries == 0:
                    try:
                        self.claim_budget.dispatch(
                            lambda: self._click(x, y, 0.0, transition=transition),
                            kind="red_vine", travel_passes=5, balance=balance,
                        )
                    except CardGameExit as exc:
                        raise _Stop(str(exc)) from exc
                else:
                    # Retry the same physical click after an unchanged receipt,
                    # never a second budget dispatch.
                    self._click(x, y, 0.0, transition=transition)
            else:
                self._click(x, y, 0.0, transition=transition)
            if self._wait_control_gone(before, action, wait):
                self._unconfirmed = None
                return
            if transition.retries:
                self._stop_unconfirmed()
            # Compare the OCR box to its own baseline, not to the fixed click
            # position. The start button text can be far from its action point.
            for refresh in (False, True):
                lines = self._look() if refresh else self._last_lines
                current = _btn(lines, action)
                if (not current or any(abs(current[k] - control[k]) > 12 for k in ("cx", "cy"))
                        or any(word in _text(lines) for word in
                               ("购买", "补充", "领取奖励", "取消", "确认", "回合", "重新挑战"))):
                    self._stop_unconfirmed()
            transition.retries = 1
            self._log(f"{action}点击后画面未变化，重试点击（第2次）")

    def _verify_claim(self, reward, energy):
        self._sleep(_CLICK_POLL)
        lines = self._look()
        fresh = _btn(lines, "领取奖励")
        if (not fresh or self._stamina(lines) != energy
                or not (_btn(lines, "跳过") or _btn(lines, "重新挑战"))
                or any(word in _text(lines) for word in ("补充", "购买", "取消", "不足", "退出"))
                or any(abs(fresh[k] - reward[k]) > 12 for k in ("cx", "cy"))):
            raise _Stop("领奖页面或行程读数变化，未领取")
        return fresh

    @staticmethod
    def _stamina(ls):
        readings = set()
        for item in ls:
            if item.get("cx", 0) < 1480 or item.get("cy", 9999) > 130:
                continue
            match = re.search(r"(?<!\d)(\d{1,3})[/／]300(?!\d)", str(item.get("t", "")).replace(" ", ""))
            if match and int(match[1]) <= 300:
                readings.add(int(match[1]))
        return readings.pop() if len(readings) == 1 else None

    def _switch_character(self):
        """Advance past every cleared character; return switched/all_cleared."""
        seen_characters = set()
        for _hop in range(self.max_character_hops):
            before = self._look()
            current_character = self._page_character(_text(before))
            if current_character is not None:
                seen_characters.add(current_character)

            def next_character(lines):
                text = _text(lines)
                if _LOCKED_RE.search(text):
                    return True
                if not _btn(lines, "挑战"):
                    return False
                next_name = self._page_character(text)
                if current_character is not None:
                    return next_name is not None and next_name != current_character
                return _ocr_signature(lines) != _ocr_signature(before)

            ok, ls2 = self._click_verified(
                *FIX["右箭头"],
                next_character,
                name="切换角色",
                timeout=4.5,
                delay=1.65,
                poll=1.5,
                attempts=1,
                before=before,
                confirm_reads=2,
                require_change=True,
            )
            if not ok:
                raise _Stop("切换下一个角色点击未生效（看 char_done）")
            t2 = _text(ls2)
            if _LOCKED_RE.search(t2):
                return "all_cleared"
            if _btn(ls2, "挑战") and not _cleared(t2):
                return "switched"
            next_name = self._page_character(t2)
            if next_name is not None and next_name in seen_characters:
                return "all_cleared"
        self._save_debug(self._last_frame, "char_done")
        raise _Stop("切换下一个角色失败（看 char_done）")

    # ------------------------------------------------------- extended options
    def _find_difficulty_line(self, level, lines):
        if not lines or not 1 <= level <= len(_DIFFICULTY_NAMES):
            return None
        target_name = _DIFFICULTY_NAMES[level - 1]
        left_lines = [
            line for line in lines
            if 0 <= _line_cx(line, 1e9) < _DIFFICULTY_LIST_MAX_X
            and _line_cy(line, 0.0) >= _DIFFICULTY_LIST_MIN_Y
        ]
        for line in left_lines:
            compact = re.sub(r"[\s:：|｜]", "", str(line.get("t", "")))
            if target_name in compact:
                return line
        for line in left_lines:
            t = str(line.get("t", ""))
            if "难度" in t and _difficulty_from_line(t) == level:
                return line
        for line in left_lines:
            t = str(line.get("t", ""))
            if "/" in t or "／" in t:
                continue
            token = re.sub(r"[\s:：]", "", t)
            if not token:
                continue
            # Avoid mistaking a lone stage digit like "1" for Roman "I" in
            # arbitrary list text; accept real Roman glyphs and multi-char
            # OCR confusions (e.g. "11", "ll", "||", "111", "lll").
            if re.fullmatch(r"[1-9]", token):
                continue
            if _parse_difficulty_token(token, allow_pipe=True) == level:
                return line
        return None

    def _difficulty_point(self, level, lines=None):
        line = self._find_difficulty_line(level, lines)
        if line is not None:
            return (int(round(_line_cx(line))), int(round(_line_cy(line))))
        return (158, 177 + 111 * (level - 1))

    def _choose_finale(self):
        if self.finale_mode == "finale":
            return True
        if self.finale_mode == "auto":
            return bool(self.rewards)
        return False

    def _select_difficulty(self, ls, text):
        selected = _selected_difficulty(text, ls)
        target = self.difficulty
        if target == 0:
            if self._cleared_progress:
                cleared, total = self._cleared_progress
                target = min(cleared + 1, total)
            else:
                return ls
        if not 1 <= target <= 8:
            raise _Stop("目标难度无效，已停止")
        label = _DIFFICULTY_ROMANS[target - 1]
        target_name = _DIFFICULTY_NAMES[target - 1]
        if selected == target:
            self._log("难度已选中", label)
            return ls
        matched_line = self._find_difficulty_line(target, ls)
        if self.difficulty == 0 and selected is None and matched_line is None:
            self._log("难度自动：当前难度未识别，沿用当前选择")
            return ls
        x, y = self._difficulty_point(target, ls)
        before_detail = [line for line in ls if _line_cx(line) >= _DIFFICULTY_DETAIL_MIN_X]
        before_detail_compact = re.sub(r"[\s:：|｜]", "", _text(before_detail))
        before_sig = _ocr_signature(ls)

        def _confirmed(fresh):
            if _detail_locked(fresh):
                return False
            if _selected_difficulty(_text(fresh), fresh) == target:
                return True
            detail_lines = [line for line in fresh if _line_cx(line) >= _DIFFICULTY_DETAIL_MIN_X]
            if not detail_lines:
                return False
            detail_compact = re.sub(r"[\s:：|｜]", "", _text(detail_lines))
            return target_name in detail_compact and target_name not in before_detail_compact

        ok, lines = self._click_verified(
            x,
            y,
            _confirmed,
            name=f"选择难度{label}",
            timeout=2.0,
            delay=0.2,
            poll=0.12,
            attempts=2,
            before=ls,
        )
        if not ok:
            if _detail_locked(lines):
                raise _Stop(f"难度 {label} 未解锁，已停止")
            if _ocr_signature(lines) == before_sig:
                raise _Stop(f"难度 {label} 点击后画面未变化，已停止")
            raise _Stop(f"难度 {label} 选择未确认，已停止")
        self._log("选择难度", label)
        return lines

    @staticmethod
    def _page_character(text):
        for name in dict.fromkeys(_CHARACTER_NAMES.values()):
            if name in text:
                return name
        return None

    def _select_target_character(self, ls, text):
        if self.character is None:
            return text, ls
        if self._page_character(text) == self.character:
            return text, ls
        for _hop in range(self.max_character_hops):
            before = self._look()
            ok, ls2 = self._click_verified(
                *FIX["右箭头"],
                lambda lines: bool(_btn(lines, "挑战") or _LOCKED_RE.search(_text(lines))),
                name="查找指定角色",
                timeout=4.5,
                delay=1.65,
                poll=1.5,
                attempts=1,
                before=before,
                confirm_reads=2,
                require_change=True,
            )
            if not ok:
                raise _Stop("切换角色点击未生效（查找指定角色）")
            t2 = _text(ls2)
            if _LOCKED_RE.search(t2):
                raise _Stop(f"未找到指定角色 {self.character}（已到未解锁角色）")
            if self._page_character(t2) == self.character:
                self._log("已切换到指定角色", self.character)
                return t2, ls2
            text, ls = t2, ls2
        raise _Stop(f"未找到指定角色 {self.character}")

    def _maybe_reorder_knowers(self, rnd):
        if not self.reorder_informants or self._reordered_round == rnd:
            return
        self._reordered_round = rnd
        knowers = self.st.get("knowers") or []
        if len(knowers) < 2 or len(knowers) > len(INFORMANT_SLOT_Y):
            return
        order = policies.reorder_order(knowers, self.st)
        if list(order) == list(range(len(knowers))):
            return
        drag = getattr(self.session, "drag", None)
        if not callable(drag):
            self._log("当前会话不支持拖动，跳过知者重排")
            return
        current = list(range(len(knowers)))
        for target, wanted in enumerate(order):
            at = current.index(wanted)
            if at == target:
                continue
            drag(float(INFORMANT_X), float(INFORMANT_SLOT_Y[at]),
                 float(INFORMANT_X), float(INFORMANT_SLOT_Y[target]))
            self._sleep(0.15)
            current.insert(target, current.pop(at))
        self.st["knowers"] = [knowers[i] for i in order]
        self._save_state()
        self._log("知者重排完成", [k.get("name") for k in self.st["knowers"]])

    @staticmethod
    def _speed_value(lines):
        for line in lines:
            if abs(float(line.get("cx", 1e9)) - FIX["倍速"][0]) > 55:
                continue
            if abs(float(line.get("cy", 1e9)) - FIX["倍速"][1]) > 35:
                continue
            text = str(line.get("t", "")).strip().replace(" ", "").lower()
            match = re.fullmatch(r"([12])(?:\.0)?[xX倍]?", text)
            if match:
                return int(match[1])
        return None

    def _ensure_speed(self, ls, rnd):
        if not self.speed_up:
            return ls
        if self._speed_round != rnd:
            self._speed_round = rnd
            self._speed_attempts = 0
            self._speed_done = False
        if self._speed_done:
            return ls
        value = self._speed_value(ls)
        if value == 2:
            self._speed_done = True
            self._log("倍速已开启")
            return ls
        if value is None:
            self._speed_done = True
            self._log("倍速未识别，按当前速度继续")
            return ls
        if self._speed_attempts >= 2:
            self._speed_done = True
            return ls
        self._speed_attempts += 1
        ok, lines = self._click_verified(
            *FIX["倍速"],
            lambda fresh: self._speed_value(fresh) == 2,
            name="切换倍速",
            timeout=1.5,
            delay=0.2,
            poll=0.12,
            before=ls,
            attempts=1,
        )
        if ok:
            self._speed_done = True
            self._log("已切换到两倍速")
            return lines
        if self._speed_attempts >= 2 or self._speed_value(lines) is None:
            self._speed_done = True
            self._log("倍速切换未确认，继续当前速度")
        return lines

    def _advice_run(self):
        """Read-only suggestion mode: never clicks, buys, or dismisses popups."""
        self._log("只看建议模式：只读取画面与手牌给出建议，不点击或购买")
        started = self.session.now()
        deadline = self._deadline
        if deadline is None and self.total_timeout:
            deadline = started + self.total_timeout
        last_sig = None
        while True:
            if deadline is not None and self.session.now() >= deadline:
                self._log("只看建议模式达到总时限，结束")
                return "advice"
            ls = self._look()
            t = _text(ls)
            sig = tuple(sorted(str(line.get("t", "")) for line in ls))
            if sig == last_sig:
                self._sleep(_UNKNOWN_PAGE_POLL)
                continue
            last_sig = sig
            if ("出牌" in t or "弃牌" in t) and ("对方" in t or "火漆" in t) and "回合" in t:
                status, _ = self._status(ls)
                rnd = status.get("round") or self.st.get("banner")
                if not rnd:
                    self._log("只看建议：回合未识别")
                    self._sleep(_UNKNOWN_PAGE_POLL)
                    continue
                try:
                    _frame, hand = self._hand()
                except CardGameExit as exc:
                    if _is_stop(exc) or is_task_cancel(exc):
                        raise
                    self._log("只看建议：手牌未识别", exc)
                    self._sleep(_UNKNOWN_PAGE_POLL)
                    continue
                cards = [card["card"] for card in hand]
                if not hand or any(card.get("selected") for card in hand):
                    self._log("只看建议：手牌不完整或已选牌，保持原样")
                    self._sleep(_UNKNOWN_PAGE_POLL)
                    continue
                st = dict(self.st)
                st.setdefault("levels", {})
                st.setdefault("knowers", [])
                st.setdefault("seen", [])
                st.setdefault("disc", st.get("max_disc", 3))
                st.setdefault("plays", st.get("max_plays", 3))
                me, opp = self._num(ME_BOX), self._num(OPP_BOX)
                need = opp - me if me is not None and opp is not None and opp > me else 1
                try:
                    if self.strategy_name == decision.ES:
                        action, idx, best = decision.choose_play(
                            cards, st, need, enhanced=True)
                    elif self.strategy_name == decision.CLASSIC:
                        action, idx, best = decision.choose_play(cards, st, need)
                    else:
                        action, idx, best = decision.choose_play(
                            cards, st, need, strategy=self.strategy_name)
                    check_action(action, idx, len(cards), st.get("disc", 3))
                except Exception as exc:
                    if is_task_cancel(exc):
                        raise
                    self._log("只看建议：计算失败", exc)
                    self._sleep(_UNKNOWN_PAGE_POLL)
                    continue
                label = decision.STRATEGY_LABELS.get(self.strategy_name, self.strategy_name)
                action_name = "出牌" if action == "play" else "弃牌"
                self._log(
                    f"建议[{label}] {rnd} {action_name} 位置{idx} "
                    f"{best.get('牌型')} {best.get('分数')} 手牌 {' '.join(cards)}"
                )
            elif "桌边服务" in t and "下一回合" in t:
                label = decision.STRATEGY_LABELS.get(self.strategy_name, self.strategy_name)
                weights = market.weights_for(self.strategy_name)
                rows = market.offers(self.st, ls, weights=weights)
                if rows:
                    suggestions = [
                        f"{name}({displayed_price(ls, x, y) or '?'})"
                        for _w, name, x, y, _rec in rows[:3]
                    ]
                    self._log(f"只看建议[{label}]：商店可考虑", "、".join(suggestions))
                else:
                    self._log(f"只看建议[{label}]：商店暂无可买项")
            else:
                self._log("只看建议：当前页面保持原样，不关闭提示", t[:100])
            self._sleep(_UNKNOWN_PAGE_POLL)

    def _advance_cleared_progress(self, played_difficulty):
        if (not self._cleared_progress
                or not isinstance(played_difficulty, int)
                or isinstance(played_difficulty, bool)):
            return
        cleared, total = self._cleared_progress
        if total <= 0 or not 1 <= played_difficulty <= total:
            return
        updated = min(max(cleared, played_difficulty), total)
        if updated != cleared:
            self._cleared_progress = (updated, total)
            self._log("通关进度推进", f"{cleared}/{total} -> {updated}/{total}")

    def _finish_completed_win(self, state):
        played = state.pop("played_difficulty", None)
        self._advance_cleared_progress(played)
        if not self.continue_after_claim:
            self._log("胜利后不继续下一关，停止")
            return "claim_done"
        if self.progression_mode == "single":
            state["runs_done"] = state.get("runs_done", 0) + 1
            if state["runs_done"] >= self.runs:
                self._log("达到设定局数，停止", state["runs_done"])
                return "runs_done"
        return None

    def _campaign_body(self, state):
        if self._unconfirmed is not None:
            self._stop_unconfirmed()
        ls = self._look()
        t = _text(ls)
        # Refill/trip/iron-coin purchase prompts: cancel only, never confirm.
        if any(word in t for word in ("补充", "行程不足", "购买铁币", "铁币不足")) or (state["tried"] and "购买" in t):
            cancel = _btn(ls, "取消")
            if not cancel:
                raise _Stop("未识别取消，不购买")
            state["tried"] = True
            self._campaign_click(cancel["cx"], cancel["cy"], 2, action="取消")
            self._log("取消补充，不购买")
            if self.claim_budget and self.claim_budget.pending:
                raise _Stop("已取消补充，请核对待核记录")
            return None
        if self.claim_budget and self.claim_budget.pending:
            # The transition guard already requires two receipt frames.
            # Recheck the cached second frame before allowing a new action.
            if not (state["tried"] and _btn(ls, "重新挑战") and _btn(ls, "退出")
                    and not any(word in t for word in ("领取奖励", "跳过", "购买", "补充", "不足", "取消"))):
                raise _Stop("领奖结果不明，请检查待核记录")
            try:
                self.claim_budget.received()
            except CardGameExit as exc:
                raise _Stop(str(exc)) from exc
            self.rewards = self.claim_budget.remaining > 0
        # A saved challenge opens on the level-select page.  Its difficulty
        # card can also OCR as "红藤尽头" and "结算", so resume must win over
        # every short-label settlement/challenge branch below.
        if _btn(ls, "继续游戏"):
            self._log("选关，继续游戏")
            if state.pop("awaiting_post_skip", False):
                ended = self._finish_completed_win(state)
                if ended is not None:
                    return ended
            state["tried"] = False
            state["last"] = None
            self._campaign_click(*FIX["继续游戏"], 5, action="继续游戏", retry=True)
            return None
        if "关卡选择" in t and not _btn(ls, "开始竞秘"):
            raise _Stop("选关界面未识别继续游戏，已停止")
        if "红藤尽头" in t and _btn(ls, "结算"):
            state["last"] = "win"
            state["losses"] = 0
            if self._choose_finale():
                end = _btn(ls, "红藤尽头")
                if (not end or abs(end.get("cx", 0) - FIX["红藤尽头"][0]) > 80
                        or abs(end.get("cy", 0) - FIX["红藤尽头"][1]) > 60):
                    raise _Stop("未识别红藤尽头按钮，未进入终局")
                self._log("通关，进入红藤之末")
                self._campaign_click(*FIX["红藤尽头"], 5, action="红藤尽头")
                return "finale"
            self._log("通关，点结算")
            self._campaign_click(*FIX["结算"], 5, action="结算")
            return None
        if _continue_prompt(t):
            if "竞秘成功" in t and "失败" not in t:
                state["last"] = "win"
                state["losses"] = 0
            prompt = "点击空白处继续" if "点击空白处继续" in t else "点击任意处继续"
            self._campaign_click(*FIX["继续"], 3, action=prompt, retry=True)
            return None
        if "领取奖励" in t:
            reward = _btn(ls, "领取奖励")
            retry = _btn(ls, "重新挑战")
            skip = _btn(ls, "跳过")
            if not reward or not (retry or skip):
                raise _Stop("结算按钮未确认")
            lost = "失败" in t or bool(retry and not skip and state["last"] != "win")
            if lost:
                state["last"] = "loss"
            energy = self._stamina(ls)
            if self.rewards and not state["tried"] and energy is not None and energy >= 5:
                state["tried"] = True
                reward = self._verify_claim(reward, energy)
                self._log("尝试领取奖励，行程", energy)
                self._campaign_click(reward["cx"], reward["cy"], 5,
                                     action="领取奖励", balance=energy)
                return None
            if self.mode == "single" and lost:
                return "single_done"
            if lost:
                state["losses"] += 1
                if state["losses"] >= self.max_losses:
                    raise _Stop("连续失败，已停止")
                if not retry:
                    raise _Stop("未识别重新挑战")
                self._new_run()
                state["tried"] = False
                self._log("失败，重新挑战")
                self._campaign_click(retry["cx"], retry["cy"], 5, action="重新挑战")
                return None
            if not skip:
                raise _Stop("未识别跳过，保留结算页")
            self._log("跳过领奖")
            self._campaign_click(skip["cx"], skip["cy"], 4, action="跳过")
            if self.mode == "single":
                return "single_done"
            if not lost and state.get("last") != "loss" and not retry:
                state["last"] = "win"
                state["losses"] = 0
            state["awaiting_post_skip"] = not lost and state.get("last") == "win"
            return None
        retry = _btn(ls, "重新挑战")
        exit_btn = _btn(ls, "退出")
        if retry and exit_btn:  # after claim/skip
            if self.mode == "single":
                return "single_done"
            state.pop("awaiting_post_skip", None)
            if state["last"] == "win":
                ended = self._finish_completed_win(state)
                if ended is not None:
                    return ended
            state["tried"] = False
            target = retry if state["last"] == "loss" else exit_btn
            if state["last"] == "loss":
                self._new_run()
            name = "重新挑战" if state["last"] == "loss" else "退出"
            self._log("点", name)
            self._campaign_click(target["cx"], target["cy"], 5, action=name)
            return None
        if "开始竞秘" in t:
            if state.pop("awaiting_post_skip", False):
                ended = self._finish_completed_win(state)
                if ended is not None:
                    return ended
            if (self.mode == "campaign" and self.progression_mode == "single"
                    and state.get("runs_done", 0) >= self.runs):
                self._log("达到设定局数，停止", state.get("runs_done", 0))
                return "runs_done"
            ls = self._select_difficulty(ls, t)
            t = _text(ls)
            played = _selected_difficulty(t, ls)
            if played is None and 1 <= self.difficulty <= 8:
                played = self.difficulty
            state["played_difficulty"] = played
            state["tried"] = False
            state["last"] = None
            self._new_run()
            norm_t = _normalize_difficulty_text(t)
            difficulty = _DIFFICULTY_RE.search(norm_t)
            diff_log = (
                difficulty[0] if difficulty
                else (f"难度{_DIFFICULTY_ROMANS[played - 1]}" if played else "")
            )
            self._log("开新局", diff_log)
            self._campaign_click(*FIX["开始竞秘"], 6, action="开始竞秘", retry=True)
            return None
        if _btn(ls, "挑战"):  # character page
            if state.pop("awaiting_post_skip", False):
                ended = self._finish_completed_win(state)
                if ended is not None:
                    return ended
            t, ls = self._select_target_character(ls, t)
            progress = _progress(t)
            if progress:
                self._cleared_progress = progress
            cleared = _cleared(t)
            if cleared and self.skip_cleared:  # character done
                if self.stop_after_one:
                    self._log("当前角色已通关，按设置停止")
                    return "character_cleared"
                if self.character is not None:
                    self._log("指定角色已通关，保持当前角色", self.character)
                    return "character_cleared"
                if self.progression_mode in ("climb_difficulties", "single"):
                    self._log("当前推进模式不切换角色，当前角色已通关")
                    return "character_cleared"
                if not self.auto_switch_role:
                    self._log("当前角色已通关，自动换角色已关闭")
                    return "character_cleared"
                result = self._switch_character()
                if result == "all_cleared":
                    self._log("STOP 下一个角色未解锁，全部角色已打完")
                    return "all_cleared"
                self._log("角色全通，切到下一个角色", t[:80])
                return None
            if cleared and not self.skip_cleared:
                self._log("关闭跳过已通关难度，重打当前角色")
            moon_feather = "库拉蒂" in t or ("26张月亮" in t and "26张羽毛" in t)
            no_face = "没有人物" in t or "劳伦" in t
            rules = dict(no_face=no_face)
            if moon_feather:
                rules["moon_feather"] = True
            self._write_character(rules)
            if state["last"] == "win":
                self._log("胜利返回角色页，等待挑战按钮响应")
                self._sleep(_POST_WIN_CHALLENGE_DELAY)
            self._log("点挑战")
            self._campaign_click(*FIX["挑战"], 5, action="挑战", retry=True)
            return None
        return "pilot"

    def _campaign_run(self):
        state = {"losses": 0, "errors": 0, "last": None, "tried": False, "runs_done": 0}
        kicks = 0
        transient = 0
        mark = self._click_count
        moved = self.session.now()
        started = self.session.now()
        if self._deadline is None and self.total_timeout:
            self._deadline = started + self.total_timeout
        self._log("自动推关开始")
        while True:
            if self._click_count != mark:
                mark = self._click_count
                transient = 0
                kicks = 0
                moved = self.session.now()
            now = self.session.now()
            if self._deadline is not None and now >= self._deadline:
                raise _Stop("达到总超时，已停止")
            if self.total_timeout and now - started >= self.total_timeout:
                raise _Stop("达到总超时，已停止")
            if now - moved >= self.idle_timeout:
                raise _Stop("长时间无进展（界面未识别或没有可点击的按钮），已停止")
            before = self._click_count
            try:
                action = self._campaign_body(state)
                if action == "pilot":
                    self._pilot_run()
                    if self._click_count != before:
                        kicks = 0
                    else:
                        kicks += 1
                        # The pilot spins internally on unknown pages; when it
                        # returns without a click, pause briefly so the idle
                        # deadline (rather than a hot loop) bounds retries.
                        self._sleep(_UNKNOWN_PAGE_POLL)
                    if kicks >= 120:
                        raise _Stop("长时间无可操作按钮，已停止")
                    continue
                if action in ("single_done", "all_cleared", "character_cleared",
                              "claim_done", "runs_done", "finale"):
                    if self._unconfirmed is not None:
                        self._stop_unconfirmed()
                    return action
                if self._click_count == before:
                    kicks += 1
            except _Stop:
                raise
            except CardGameExit as exc:
                if _is_stop(exc) or _is_permanent(exc):
                    raise
                if self._unconfirmed is not None:
                    self._stop_unconfirmed()
                if self.claim_budget and self.claim_budget.pending:
                    raise _Stop("领奖中断，请检查待核记录") from exc
                if _is_transient(exc):
                    transient += 1
                    if transient > self.max_transient:
                        raise CardGameExit(_FOCUS_GIVE_UP) from exc
                    self._log("窗口/焦点暂不可用，重试", transient, str(exc))
                    self._sleep(1.5)
                    continue
                state["errors"] += 1
                self._log("本轮异常", state["errors"], str(exc))
                if state["errors"] >= self.max_errors:
                    raise CardGameExit(f"异常过多，已停止：{exc}") from exc
                self._sleep(2.0)
                continue
            except Exception as exc:
                # A disabled/finished task is a terminal cancellation from
                # ok-script, not a transient game error.  Swallowing it here
                # would leave this worker clicking with no current task for
                # the framework to stop on the next sleep.
                if is_task_cancel(exc):
                    raise
                if self._unconfirmed is not None:
                    self._stop_unconfirmed()
                if self.claim_budget and self.claim_budget.pending:
                    raise _Stop("领奖中断，请检查待核记录") from exc
                state["errors"] += 1
                self._log("本轮异常", state["errors"], repr(exc))
                if state["errors"] >= self.max_errors:
                    raise CardGameExit(f"异常过多，已停止：{exc}") from exc
                self._sleep(2.0)
                continue
            except KeyboardInterrupt:
                raise CardGameExit("用户已停止（F8）") from None
            if kicks >= 120:
                raise _Stop("长时间无可操作按钮，已停止")

    def run(self):
        """Run the configured mode.  Returns a status; raises CardGameExit."""
        if self.total_timeout:
            self._deadline = self.session.now() + self.total_timeout
        if self.advice_only:
            return self._advice_run()
        if self.mode == "pilot":
            return self._pilot_run()
        return self._campaign_run()


__all__ = ["CardGameExit", "CardGameRunner", "FIX", "PLAY_BTN", "DISC_BTN"]
