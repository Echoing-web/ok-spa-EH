"""Read-only in-game Break Records import for the Gacha Analysis page.

The importer opens the game's 「破幕记录」 view, selects each banner, pages
through the records from newest to oldest and stores what it read through
:class:`~src.gacha_store.GachaStore`.  It only clicks the record entry, the
banner dropdown and its options, and the next-page arrow: it never clicks a
pull, purchase or confirm button and never reads game files or the network.

A pool that cannot be read to the end (an unclear row, a timeout, a busy
prompt, focus loss or stop) keeps its rows as a staged *partial* entry with a
「没读全」 gap marker.  The next import re-reads that pool from the first page
and merges what is already known, clearing the marker once the pool is whole.

All coordinates are in the project's 1280x720 normalized frame.  The screen
reader is OCR/template based and is deliberately conservative: an unrecognized
page, unclear row or missing page number stops input instead of guessing.
"""

from __future__ import annotations

import re
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from src import gacha_analysis
from src.gacha_store import GachaStore, GachaStoreError

WIDTH, HEIGHT = 1280, 720
POOL_NAMES = {
    "2001": "限时剧目",
    "1001": "固定剧目",
    "3001": "限时独白",
    "1002": "固定独白",
    "4001": "首演剧目",
}
POOL_BY_NAME = {
    **{name: pool_id for pool_id, name in POOL_NAMES.items()},
    **{pool_id: pool_id for pool_id in POOL_NAMES},
}
POOL_ORDER = ("2001", "3001", "1001", "1002", "4001")
MOTIVE_POOLS = frozenset({"3001", "1002"})

# Safe fixed points on the 1280x720 normalized reference frame.  These are
# the upstream 1920x1080 controls scaled by 2/3.  Pull buttons are never
# targeted by the importer.
FIELD_POINT = (673, 253)
NEXT_POINT = (707, 533)
BACK_POINT = (572, 533)
MENU_FIRST_POINT = (161, 345)
RECORD_ICON_POINT = (261, 659)
BUSY_TEXT = "网络繁忙"
MAX_PAGE_ROWS = 5
PAGE_TIME_RE = re.compile(r"(20\d{2})[-/年.]?(\d{1,2})[-/月.]?(\d{1,2})[ T日]*(\d{1,2})[:：时](\d{1,2})(?:[:：分](\d{1,2}))?")
UID_RE = re.compile(r"UID\D?(\d{6,24})", re.IGNORECASE)
PAGE_RE = re.compile(r"(\d{1,3})\s*[/／]\s*(\d{1,3})")
TIME14_RE = re.compile(r"(20\d{2})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})")

# Upstream 1920x1080 OCR regions scaled to the 1280x720 reference frame.
_BOX_SCALE = 2 / 3


def _box(box: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    return tuple(round(value * _BOX_SCALE) for value in box)


FIELD_AREA = _box((535, 360, 760, 400))
OPTION_AREA = _box((535, 418, 760, 672))
NUMBER_AREA = _box((880, 781, 1040, 817))
NAME_X = tuple(round(value * _BOX_SCALE) for value in (624, 896))
POOL_X = tuple(round(value * _BOX_SCALE) for value in (965, 1130))
TIME_X = tuple(round(value * _BOX_SCALE) for value in (1234, 1445))
ENTRY_AREA = _box((1290, 455, 1425, 508))
BOX_AREA = _box((860, 255, 1040, 312))
HEAD_AREA = _box((1250, 460, 1430, 497))
BUSY_AREA = _box((845, 455, 1075, 512))
PAGE_NAME_AREA = _box((102, 40, 240, 92))
UID_AREA = (18, 696, 146, 718)


class GachaImportError(RuntimeError):
    """A bounded import failure with a stable, user-presentable code."""

    def __init__(self, message: str, *, code: str = "error", detail: str = ""):
        super().__init__(message)
        self.code = code
        self.detail = str(detail or "")


class _PageUnclear(GachaImportError):
    def __init__(self, message: str, *, code: str = "unclear", detail: str = ""):
        super().__init__(message, code=code, detail=detail)


@dataclass(frozen=True)
class OcrWord:
    """One OCR result mapped onto the 1280x720 reference frame."""

    text: str
    x: float
    y: float
    width: float
    height: float
    rarity: int = 0
    is_up: bool | None = None

    @property
    def cx(self) -> int:
        return round(self.x + self.width / 2)

    @property
    def cy(self) -> int:
        return round(self.y + self.height / 2)

    @property
    def point(self) -> tuple[int, int]:
        return self.cx, self.cy

    @property
    def clean(self) -> str:
        return _clean(self.text)


@dataclass(frozen=True)
class GachaRow:
    """One pull as read from the in-game record page."""

    name: str
    time: str
    rarity: int
    is_up: bool = False
    item_type: str = ""

    def to_record(self, pool_id: str) -> dict:
        return {
            "pool_id": pool_id,
            "name": self.name,
            "item_type": self.item_type or ("动机" if pool_id in MOTIVE_POOLS else "角色"),
            "time": self.time,
            "rarity": int(self.rarity),
            "is_up": bool(self.is_up) if pool_id in ("2001", "3001") else False,
        }


@dataclass
class GachaScreen:
    """Decoded state of one game frame; only positive readings enable input."""

    page: str = "unknown"  # world | menu | stage | record | unknown
    uid: str = ""
    pool_id: str = ""
    page_number: int = 0
    total_pages: int = 0
    rows: tuple[GachaRow, ...] = ()
    busy: bool = False
    unclear: str = ""
    options: dict[str, tuple[int, int]] = field(default_factory=dict)
    entry_point: tuple[int, int] | None = None
    record_icon_point: tuple[int, int] | None = None
    field_point: tuple[int, int] | None = None
    next_point: tuple[int, int] | None = None
    back_point: tuple[int, int] | None = None
    menu_first_point: tuple[int, int] | None = None

    @property
    def open_options(self) -> bool:
        return bool(self.options)

    def row_signature(self) -> tuple:
        return tuple((row.name, row.time, row.rarity, row.is_up) for row in self.rows)


@dataclass
class GachaImportResult:
    uid: str = ""
    read: dict[str, int] = field(default_factory=dict)
    added: dict[str, int] = field(default_factory=dict)
    partial: dict[str, dict] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    status: str = "complete"  # complete | partial | empty | stopped | focus_lost | failed
    message: str = ""

    @property
    def total_read(self) -> int:
        return sum(int(value) for value in self.read.values())

    @property
    def total_added(self) -> int:
        return sum(int(value) for value in self.added.values())

    @property
    def has_partial(self) -> bool:
        return bool(self.partial)


class GachaImportOrder:
    """Bridge between the Gacha page and the hidden GachaTask."""

    def __init__(self, store: GachaStore, progress: Callable[[str, int, int], None] | None = None):
        self.store = store
        self.progress = progress or (lambda _pool, _page, _count: None)
        self.result = GachaImportResult()
        self.begun = threading.Event()
        self.over = threading.Event()


def _clean(text: Any) -> str:
    value = unicodedata.normalize("NFKC", str(text or ""))
    return re.sub(r"\s+", "", value)


def _normalise_time_text(text: str) -> str | None:
    raw = unicodedata.normalize("NFKC", str(text or "")).strip()
    digits = re.sub(r"\D", "", raw)
    found = TIME14_RE.fullmatch(digits)
    if found:
        year, month, day, hour, minute, second = map(int, found.groups())
    else:
        match = PAGE_TIME_RE.search(raw)
        if not match:
            return None
        year, month, day, hour, minute = map(int, match.groups()[:5])
        second = int(match.group(6) or 0)
    try:
        parsed = gacha_analysis.normalise_time(
            f"{year:04d}-{month:02d}-{day:02d} {hour:02d}:{minute:02d}:{second:02d}"
        )
    except gacha_analysis.GachaFormatError:
        return None
    return parsed


def _normalise_time(value: str | None) -> str | None:
    if not value:
        return None
    return _normalise_time_text(value)


def _row_from_any(value: Any) -> GachaRow | None:
    if isinstance(value, GachaRow):
        return value
    if isinstance(value, dict):
        name = str(value.get("name") or "").strip()
        time_text = _normalise_time(value.get("time") or value.get("date"))
        try:
            rarity = int(value.get("rarity") or value.get("star") or 0)
        except (TypeError, ValueError):
            rarity = 0
        if not name or not time_text or rarity not in (3, 4, 5):
            return None
        return GachaRow(
            name=name, time=time_text, rarity=rarity,
            is_up=bool(value.get("is_up", value.get("up", False))),
            item_type=str(value.get("item_type") or "").strip(),
        )
    name = str(getattr(value, "name", "") or "").strip()
    time_text = _normalise_time(getattr(value, "time", None))
    rarity = int(getattr(value, "rarity", getattr(value, "star", 0)) or 0)
    if not name or not time_text or rarity not in (3, 4, 5):
        return None
    return GachaRow(
        name=name, time=time_text, rarity=rarity,
        is_up=bool(getattr(value, "is_up", getattr(value, "up", False))),
        item_type=str(getattr(value, "item_type", "") or "").strip(),
    )


def _pool_id(name: str) -> str:
    text = _clean(name)
    if text in POOL_BY_NAME:
        return POOL_BY_NAME[text]
    for pool_name, pool_id in POOL_BY_NAME.items():
        if len(pool_name) >= 4 and pool_name in text:
            return pool_id
    return ""


def _infer_rarity_from_pixels(frame, word: OcrWord) -> int:
    """Classify 3/4/5 star colour from a real BGR frame; 0 when unsure."""
    try:
        import numpy as np

        if frame is None or getattr(frame, "ndim", 0) != 3:
            return 0
        height, width = frame.shape[:2]
        if width < 320 or height < 180:
            return 0
        sx, sy = width / WIDTH, height / HEIGHT
        x0 = max(0, int(word.x * sx))
        y0 = max(0, int(word.y * sy))
        x1 = min(width, int((word.x + word.width) * sx))
        y1 = min(height, int((word.y + word.height) * sy))
        if x1 - x0 < 2 or y1 - y0 < 2:
            return 0
        cell = frame[y0:y1, x0:x1, :3]
        if cell.size == 0:
            return 0
        background = np.median(cell.reshape(-1, 3), axis=0)
        ink = np.abs(cell.astype(float) - background).max(axis=2) > 40
        if not ink.any():
            return 0
        blue, green, red = np.median(cell[ink], axis=0)
        if max(blue, green, red) - min(blue, green, red) < 40:
            return 3
        if blue > red > green:
            return 4
        if red > green > blue:
            return 5
        return 0
    except Exception:
        return 0


class GachaScreenReader:
    """Decode a normalized 1280x720 frame (or synthetic OCR words) into a screen.

    ``task`` must expose ok-script's common ``ocr(frame=..., threshold=...)``
    method.  Tests can pass synthetic frames carrying ``ocr_words`` or use a
    custom reader object with the same :meth:`read` method.
    """

    def __init__(self, task=None, *, threshold: float = 0.75):
        self.task = task
        self.threshold = float(threshold)

    def _frame_words(self, frame) -> list[OcrWord]:
        words = getattr(frame, "ocr_words", None)
        if words is None:
            if self.task is None or not callable(getattr(self.task, "ocr", None)):
                return []
            raw = self.task.ocr(frame=frame, threshold=self.threshold, log=False, screenshot=False) or ()
            words = []
            for box in raw:
                values = [getattr(box, key, None) for key in ("x", "y", "width", "height")]
                if any(not isinstance(value, (int, float)) for value in values):
                    continue
                words.append(OcrWord(
                    str(getattr(box, "name", "") or ""),
                    float(box.x), float(box.y), float(box.width), float(box.height),
                    rarity=int(getattr(box, "rarity", 0) or 0),
                    is_up=getattr(box, "is_up", None),
                ))
            sx = sy = 1.0
            if frame is not None and hasattr(frame, "shape") and len(frame.shape) >= 2:
                height, width = frame.shape[:2]
                if width > 0 and height > 0 and (width, height) != (WIDTH, HEIGHT):
                    sx, sy = WIDTH / width, HEIGHT / height
            return [
                OcrWord(w.text, w.x * sx, w.y * sy, w.width * sx, w.height * sy, w.rarity, w.is_up)
                for w in words
            ]
        result = []
        for item in words:
            if isinstance(item, OcrWord):
                result.append(item)
            elif isinstance(item, dict):
                result.append(OcrWord(
                    str(item.get("text", item.get("name", "")) or ""),
                    float(item.get("x", 0) or 0), float(item.get("y", 0) or 0),
                    float(item.get("width", 0) or 0), float(item.get("height", 0) or 0),
                    rarity=int(item.get("rarity", 0) or 0),
                    is_up=item.get("is_up"),
                ))
            else:
                result.append(OcrWord(
                    str(getattr(item, "text", getattr(item, "name", "")) or ""),
                    float(getattr(item, "x", 0) or 0), float(getattr(item, "y", 0) or 0),
                    float(getattr(item, "width", 0) or 0), float(getattr(item, "height", 0) or 0),
                    rarity=int(getattr(item, "rarity", 0) or 0),
                    is_up=getattr(item, "is_up", None),
                ))
        return result

    def read(self, frame) -> GachaScreen:
        attached = getattr(frame, "gacha_screen", None)
        if isinstance(attached, GachaScreen):
            return attached
        words = self._frame_words(frame)
        screen = self.parse_words(words, frame=frame)
        # Local calibrated templates certify world/menu when OCR found no page
        # label; a blank/unknown frame stays unknown and receives no input.
        if screen.page == "unknown" and self.task is not None and frame is not None:
            try:
                from src.daily_rewards_reader import RewardsReader, gray, normalize_frame

                normalized = normalize_frame(frame)
                if normalized is not None:
                    reader = RewardsReader(task=self.task)
                    g = gray(normalized)
                    if reader.world(g):
                        screen.page = "world"
                    elif reader.is_menu(g):
                        screen.page = "menu"
            except Exception:
                pass
        return screen

    def parse_words(self, words, *, frame=None) -> GachaScreen:
        items = [
            w if isinstance(w, OcrWord) else OcrWord(
                str(getattr(w, "text", "") or ""), float(getattr(w, "x", 0) or 0),
                float(getattr(w, "y", 0) or 0), float(getattr(w, "width", 0) or 0),
                float(getattr(w, "height", 0) or 0),
                rarity=int(getattr(w, "rarity", 0) or 0),
                is_up=getattr(w, "is_up", None),
            )
            for w in (words or ())
        ]
        cleaned = [(w, w.clean) for w in items if w.clean]
        joined = "".join(text for _word, text in cleaned)
        if not joined:
            return GachaScreen()
        record = "破幕记录" in joined or "破幕时间" in joined
        if record:
            return self._parse_record(items, cleaned, joined, frame)
        if "破幕1次" in joined or "破幕10次" in joined:
            # Only the fixed record icon is a safe click target; the text
            # label from OCR is not used as a coordinate.
            return GachaScreen(page="stage", record_icon_point=RECORD_ICON_POINT)
        entry = None
        for word, text in cleaned:
            if "破幕" in text:
                entry = word.point
                break
        if entry is not None:
            return GachaScreen(page="menu", entry_point=entry, menu_first_point=MENU_FIRST_POINT)
        return GachaScreen()

    def _parse_record(self, items, cleaned, joined, frame) -> GachaScreen:
        uid_match = UID_RE.search(joined)
        uid = uid_match.group(1) if uid_match else ""
        if not uid:
            for word, text in cleaned:
                if word.x <= UID_AREA[2] and word.y >= UID_AREA[1] - 12:
                    match = re.search(r"(\d{6,24})", text)
                    if match:
                        uid = match.group(1)
                        break
        busy = BUSY_TEXT in joined
        options: dict[str, tuple[int, int]] = {}
        for word, text in cleaned:
            if not (OPTION_AREA[0] - 20 <= word.cx <= OPTION_AREA[2] + 20
                    and OPTION_AREA[1] - 15 <= word.cy <= OPTION_AREA[3] + 15):
                continue
            pool_id = _pool_id(text)
            if pool_id and pool_id not in options:
                options[pool_id] = word.point
        # The page field is the selected pool name in the middle header.
        chosen_words = [
            word for word, text in cleaned
            if _pool_id(text)
            and FIELD_AREA[0] - 45 <= word.cx <= FIELD_AREA[2] + 45
            and FIELD_AREA[1] - 20 <= word.cy <= FIELD_AREA[3] + 20
        ]
        pool_id = _pool_id(chosen_words[0].clean) if chosen_words else ""
        if not pool_id:
            # Fall back to any known banner name outside the dropdown list.
            for word, text in cleaned:
                if options and word.cy >= OPTION_AREA[1] - 15:
                    continue
                candidate = _pool_id(text)
                if candidate:
                    pool_id = candidate
                    break
        number = total = 0
        number_words = [
            word for word, _text in cleaned
            if NUMBER_AREA[0] - 30 <= word.cx <= NUMBER_AREA[2] + 30
            and NUMBER_AREA[1] - 20 <= word.cy <= NUMBER_AREA[3] + 20
        ]
        for word in number_words:
            found = PAGE_RE.fullmatch(word.clean)
            if found:
                number, total = map(int, found.groups())
                break
        if not total:
            for word, text in cleaned:
                found = PAGE_RE.fullmatch(text)
                if found:
                    number, total = map(int, found.groups())
                    break
        rows: list[GachaRow] = []
        unclear = ""
        # Group OCR words into visual lines by y, then read time-bearing rows.
        lines: list[list[OcrWord]] = []
        for word, _text in sorted(cleaned, key=lambda pair: (pair[0].cy, pair[0].x)):
            for line in lines:
                if abs(line[0].cy - word.cy) <= 12:
                    line.append(word)
                    break
            else:
                lines.append([word])
        for line in lines:
            line.sort(key=lambda word: word.x)
            time_word = None
            time_text = None
            for word in line:
                text = word.clean
                candidate = _normalise_time(text)
                if candidate:
                    time_word, time_text = word, candidate
                    break
            if time_word is None or time_text is None:
                continue
            header = "破幕时间" in "".join(w.clean for w in line)
            if header:
                continue
            if not (TIME_X[0] - 60 <= time_word.cx <= TIME_X[1] + 60):
                continue
            name_candidates = [
                word for word in line
                if word is not time_word and word.x < time_word.x - 20
                and "破幕" not in word.clean
                and not _pool_id(word.clean)
                and word.clean not in ("UP", "↑", "⇈")
            ]
            up_flag = any(
                word.clean.upper().startswith("UP") or word.clean in ("↑", "⇈")
                or word.is_up is True for word in line
            )
            if not name_candidates:
                unclear = f"第 {len(rows) + 1} 行的名字"
                break
            name_word = max(name_candidates, key=lambda word: (word.width * word.height, len(word.clean)))
            name = name_word.clean
            rarity = 0
            for word in (name_word, *name_candidates):
                if word.rarity in (3, 4, 5):
                    rarity = word.rarity
                    break
            if not rarity:
                rarity = _infer_rarity_from_pixels(frame, name_word)
            if rarity not in (3, 4, 5):
                unclear = f"第 {len(rows) + 1} 行的星级"
                break
            if any(word.is_up is not None for word in line):
                up_flag = any(word.is_up is True for word in line)
            rows.append(GachaRow(name=name, time=time_text, rarity=rarity, is_up=up_flag))
        if not unclear:
            if not total:
                unclear = "页码"
            elif pool_id not in POOL_NAMES and rows:
                unclear = "卡池名"
            elif rows and len(rows) > MAX_PAGE_ROWS:
                unclear = "行数"
            elif not rows and number and total > 1 and page_number_is_first_only(number, total):
                unclear = "行数"
        return GachaScreen(
            page="record", uid=uid, pool_id=pool_id, page_number=number,
            total_pages=total, rows=tuple(rows), busy=busy, unclear=unclear,
            options=options, field_point=FIELD_POINT, next_point=NEXT_POINT,
            back_point=BACK_POINT,
        )


def page_number_is_first_only(number: int, total: int) -> bool:
    return number == 1 and total > 1


def validate_pool_reading(rows_newest_first) -> str:
    """Return an empty string when a full pool reading is self-consistent.

    The game lists pulls newest to oldest and writes a ten-pull as ten rows at
    one second or across two adjacent seconds.  Anything else is kept as
    staged data instead of being presented as a complete pool.
    """
    rows = list(rows_newest_first or ())
    if not rows:
        return ""
    prepared = []
    for row in rows:
        parsed = _row_from_any(row)
        if parsed is None:
            return "有一行记录不完整"
        prepared.append(parsed)
    if any(new.time < old.time for new, old in zip(prepared, prepared[1:])):
        return "时间没有从新到旧"
    groups: list[tuple[str, int]] = []
    for row in prepared:
        if groups and groups[-1][0] == row.time:
            groups[-1] = (groups[-1][0], groups[-1][1] + 1)
        else:
            groups.append((row.time, 1))
    index = 0
    while index < len(groups):
        when, count = groups[index]
        index += 1
        if count == 10:
            continue
        if index < len(groups):
            older_when, older_count = groups[index]
            try:
                from datetime import datetime

                first = datetime.fromisoformat(when)
                second = datetime.fromisoformat(older_when)
                adjacent = (first - second).total_seconds() == 1
            except ValueError:
                adjacent = False
            if adjacent and count + older_count == 10:
                index += 1
                continue
            if adjacent and count > 1 and count + older_count < 10:
                count += older_count
                index += 1
        if count != 1:
            return f"有一次十连只看到 {count} 条"
    return ""


class GachaImportSession:
    """Adapt ok-script's task surface to the runner's small session API.

    Clicking uses the project's standard hover -> recheck -> hold -> settle
    sequence through :class:`~src.daily_rewards.TaskRewardsSession`.
    """

    def __init__(self, task):
        from src.daily_rewards import TaskRewardsSession

        self._rewards = TaskRewardsSession(task)
        self.task = task

    def capture(self):
        return self.task.next_frame()

    def click(self, x, y):
        self._rewards.click(x, y)

    def press(self, key):
        self._rewards.press(key)

    def sleep(self, seconds):
        self.task.sleep(seconds)

    def stopped(self):
        return self._rewards.stopped()

    def foreground(self):
        # A focus loss ends import input immediately rather than waiting in the
        # daily task's pause loop.
        try:
            return bool(self.task._is_foreground())
        except Exception:
            return False

    def input_ready(self):
        return self._rewards.input_ready()

    def log(self, text):
        try:
            self.task.log_info(text)
        except Exception:
            pass


class GachaImportRunner:
    """Walk the record pages, validate rows and merge them into a GachaStore."""

    def __init__(
        self,
        session,
        store: GachaStore,
        reader=None,
        *,
        progress: Callable[[str, int, int], None] | None = None,
        navigation_timeout: float = 12.0,
        page_timeout: float = 6.0,
        poll: float = 0.15,
        page_interval: float = 0.0,
        page_retries: int = 2,
        max_pages: int = 200,
        stable_frames: int = 1,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
    ):
        self.session = session
        self.store = store
        self.reader = reader if reader is not None else GachaScreenReader(getattr(session, "task", None))
        self.progress = progress or (lambda _pool, _page, _count: None)
        self.navigation_timeout = float(navigation_timeout)
        self.page_timeout = float(page_timeout)
        self.poll = float(poll)
        self.page_interval = float(page_interval)
        self.page_retries = int(page_retries)
        self.max_pages = int(max_pages)
        self.stable_frames = max(1, int(stable_frames))
        self._clock = clock or time.monotonic
        self._sleep_impl = sleep or getattr(session, "sleep", None) or time.sleep

    # -- guarded session primitives -----------------------------------------
    def _sleep(self, seconds: float) -> None:
        if seconds > 0:
            self._sleep_impl(seconds)

    def _stopped(self) -> bool:
        try:
            return bool(self.session.stopped())
        except Exception:
            return True

    def _guard(self) -> None:
        if self._stopped():
            raise GachaImportError("已停止导入，已读到的内容会保留。", code="stopped")
        try:
            foreground = self.session.foreground()
        except Exception:
            foreground = False
        if not foreground:
            raise GachaImportError(
                "游戏窗口失去焦点或已暂停，已停止输入并保留已读到的内容。",
                code="focus_lost",
            )
        ready = getattr(self.session, "input_ready", None)
        if callable(ready):
            try:
                decision = ready()
            except Exception as error:
                if gacha_import_cancel(error):
                    raise
                raise GachaImportError("输入守卫拒绝输入。", code="input_refused", detail=str(error))
            if decision is False or (isinstance(decision, tuple) and decision and decision[0] is False):
                code = str(decision[1]) if isinstance(decision, tuple) and len(decision) > 1 else "input_refused"
                raise GachaImportError("输入守卫拒绝输入。", code=code or "input_refused")

    def _capture_screen(self) -> GachaScreen:
        self._guard()
        try:
            frame = self.session.capture()
        except Exception as error:
            if gacha_import_cancel(error):
                raise
            raise GachaImportError("读取游戏画面失败，已停止输入。", code="capture_error", detail=str(error))
        if frame is not None:
            try:
                from src.daily_rewards_reader import normalize_frame

                if hasattr(frame, "ndim") and getattr(frame, "ndim", 0) == 3:
                    normalized = normalize_frame(frame)
                    if normalized is not None:
                        frame = normalized
            except Exception:
                pass
        try:
            screen = self.reader.read(frame)
        except Exception as error:
            if gacha_import_cancel(error):
                raise
            raise GachaImportError("识别破幕记录画面失败，已停止输入。", code="read_error", detail=str(error))
        if not isinstance(screen, GachaScreen):
            raise GachaImportError("破幕记录画面读取结果无效。", code="read_error")
        return screen

    def _click(self, point: tuple[int, int], what: str) -> None:
        self._guard()
        try:
            self.session.click(int(point[0]), int(point[1]))
        except Exception as error:
            if gacha_import_cancel(error):
                raise
            code = str(getattr(error, "code", "") or "")
            if "stop" in code.lower():
                raise GachaImportError("已停止导入，已读到的内容会保留。", code="stopped")
            if "foreground" in code.lower() or "focus" in code.lower():
                raise GachaImportError(
                    "游戏窗口失去焦点，已停止输入并保留已读到的内容。", code="focus_lost"
                )
            raise GachaImportError(f"点击「{what}」失败，已停止输入。", code="input_refused", detail=str(error))

    def _press_back(self) -> None:
        self._guard()
        key = "esc"
        try:
            from src import keybindings

            key = keybindings.key_for("back") or "esc"
        except Exception:
            pass
        try:
            self.session.press(key)
        except Exception as error:
            if gacha_import_cancel(error):
                raise
            raise GachaImportError("返回操作失败，已停止输入。", code="input_refused", detail=str(error))

    def _wait(
        self,
        predicate: Callable[[GachaScreen], Any],
        timeout: float,
        what: str,
        *,
        stable: int | None = None,
        code: str = "timeout",
    ):
        stable = self.stable_frames if stable is None else max(1, int(stable))
        deadline = self._clock() + float(timeout)
        previous: Any = None
        seen = 0
        last_screen: GachaScreen | None = None
        while True:
            screen = self._capture_screen()
            last_screen = screen
            value = predicate(screen)
            if value:
                if value == previous:
                    seen += 1
                else:
                    previous, seen = value, 1
                if seen >= stable:
                    return value, screen
            else:
                previous, seen = None, 0
            if self._clock() >= deadline:
                detail = ""
                if last_screen is not None:
                    detail = last_screen.unclear or ""
                raise GachaImportError(
                    f"等待{what}超时，已停止输入。", code=code, detail=detail,
                )
            self._sleep(self.poll)

    # -- navigation -----------------------------------------------------------
    def _open_records(self) -> GachaScreen:
        """Reach the record page's first page from world/menu/stage/record."""
        deadline = self._clock() + self.navigation_timeout
        reopened = False
        for _step in range(12):
            if self._clock() > deadline:
                raise GachaImportError("打开游戏内「破幕记录」超时，已停止输入。", code="timeout")
            screen = self._capture_screen()
            if screen.page == "record":
                if not reopened:
                    # Close and reopen so the first page and first pool are
                    # guaranteed regardless of where the game was left.
                    self._press_back()
                    reopened = True
                    self._wait(
                        lambda s: s.page in ("stage", "menu"),
                        min(4.0, max(1.0, deadline - self._clock())),
                        "退出破幕记录", stable=1,
                    )
                    continue
                return screen
            if screen.page == "stage":
                if not screen.record_icon_point:
                    raise GachaImportError("破幕页上未找到「破幕记录」入口，已停止输入。", code="unrecognized_page")
                self._click(screen.record_icon_point, "破幕记录")
                try:
                    return self._wait(
                        lambda s: s if s.page == "record" else None,
                        min(5.0, max(1.0, deadline - self._clock())),
                        "打开破幕记录", stable=1,
                    )[1]
                except GachaImportError as error:
                    if error.code != "timeout":
                        raise
                    continue
            if screen.page == "menu":
                if screen.menu_first_point:
                    self._click(screen.menu_first_point, "主菜单翻页")
                    try:
                        self._wait(
                            lambda s: s.page == "menu" and s.entry_point,
                            min(2.0, max(0.5, deadline - self._clock())),
                            "主菜单第一页", stable=1,
                        )
                    except GachaImportError:
                        pass
                    screen = self._capture_screen()
                if not screen.entry_point:
                    raise GachaImportError("主菜单里未找到「破幕」入口，已停止输入。", code="unrecognized_page")
                self._click(screen.entry_point, "破幕")
                try:
                    self._wait(
                        lambda s: s if s.page == "stage" else None,
                        min(5.0, max(1.0, deadline - self._clock())),
                        "打开破幕页", stable=1,
                    )
                except GachaImportError as error:
                    if error.code != "timeout":
                        raise
                    continue
                continue
            if screen.page == "world":
                self._press_back()
                try:
                    self._wait(
                        lambda s: s if s.page in ("menu", "stage", "record") else None,
                        min(2.5, max(0.5, deadline - self._clock())),
                        "打开主菜单", stable=1,
                    )
                except GachaImportError as error:
                    if error.code != "timeout":
                        raise
                    continue
                continue
            raise GachaImportError("当前画面无法识别为游戏大世界、主菜单或破幕页，已停止输入。", code="unrecognized_page")
        raise GachaImportError("没有走到「破幕记录」第一页，已停止输入。", code="timeout")

    def _first_page(self, target_pool: str) -> GachaScreen:
        """Select ``target_pool`` and ensure its first page is showing."""
        screen = self._capture_screen()
        if screen.page != "record":
            screen = self._open_records()
        if screen.pool_id == target_pool and screen.page_number == 1 and not screen.busy:
            return screen
        # If the wanted pool is already selected on a later page, switch away
        # and back: re-selecting the same banner does not reset the page.
        if screen.pool_id == target_pool and screen.page_number != 1:
            other = next((pool for pool in POOL_ORDER if pool != target_pool), "")
            if other:
                self._select_pool(other)
                screen = self._capture_screen()
        return self._select_pool(target_pool)

    def _select_pool(self, target_pool: str) -> GachaScreen:
        self._guard()
        screen = self._capture_screen()
        if screen.pool_id == target_pool and screen.page_number == 1:
            return screen
        field = screen.field_point or FIELD_POINT
        for _attempt in range(3):
            self._click(field, "破幕类型")
            try:
                options, opened = self._wait(
                    lambda s: s.options if (s.page == "record" and s.options) else None,
                    timeout=2.0, what="卡池列表", stable=1,
                )
            except GachaImportError as error:
                if error.code != "timeout":
                    raise
                continue
            point = options.get(target_pool)
            if not point:
                # Wait once more in case the dropdown was still animating.
                options, opened = self._wait(
                    lambda s: s.options if (s.page == "record" and s.options) else None,
                    timeout=2.0, what="卡池列表", stable=1,
                )
                point = options.get(target_pool)
            if not point:
                raise GachaImportError("卡池列表里未找到目标卡池，已停止输入。", code="unrecognized_page")
            self._click(point, "卡池选项")
            try:
                _value, screen = self._wait(
                    lambda s: (s.pool_id, s.page_number, s.total_pages)
                    if s.page == "record" and s.pool_id == target_pool
                    and not s.options and s.page_number == 1 else None,
                    timeout=5.0, what="切换卡池", stable=1,
                )
                return screen
            except GachaImportError as error:
                if error.code != "timeout":
                    raise
        raise GachaImportError("切换卡池超时，已停止输入。", code="timeout")

    # -- reading one pool -----------------------------------------------------
    def _read_pool(
        self,
        uid: str,
        pool_id: str,
        result: GachaImportResult,
        existing_pool_records: list[dict],
        *,
        partial: bool,
    ) -> bool:
        """Read one banner completely. Returns True when the pool is complete."""
        screen = self._first_page(pool_id)
        if screen.uid and screen.uid != uid:
            raise GachaImportError(
                "破幕记录里的 UID 前后不一致，已停止导入且没有保存。", code="uid_changed",
            )
        rows_newest: list[GachaRow] = []
        last_page = 0
        total_pages = screen.total_pages
        current_number = 1
        attempted_page = 1
        previous_signature: tuple | None = None
        known_groups = {
            (record.get("time"), record.get("name"))
            for record in existing_pool_records
        }
        failure = ""
        try:
            for _page_index in range(self.max_pages):
                attempted_page = current_number
                screen = self._wait(
                    lambda s: s if (
                        s.page == "record" and s.pool_id == pool_id
                        and s.page_number == current_number and not s.options
                        and not s.busy and not s.unclear
                    ) else None,
                    self.page_timeout,
                    f"读取「{POOL_NAMES.get(pool_id, pool_id)}」第 {current_number} 页",
                    stable=1,
                    code="unclear_page",
                )[1]
                if screen.uid and screen.uid != uid:
                    raise GachaImportError(
                        "破幕记录里的 UID 前后不一致，已停止导入且没有保存。",
                        code="uid_changed",
                    )
                total_pages = screen.total_pages
                last_page = current_number
                if current_number > 1 and screen.row_signature() == previous_signature:
                    failure = "翻页没有变化"
                    raise _PageUnclear(f"第 {current_number} 页翻页没有变化", code="unclear_page")
                if not screen.rows and screen.page_number != screen.total_pages and screen.total_pages > 1:
                    raise _PageUnclear(f"第 {current_number} 页行数不足", code="unclear_page")
                rows_newest.extend(screen.rows)
                self.progress(pool_id, current_number, len(rows_newest))
                previous_signature = screen.row_signature()
                if current_number >= max(1, total_pages):
                    return self._finish_pool(
                        uid, pool_id, rows_newest, result,
                        page=current_number, total=total_pages, reason="", partial=partial,
                    )
                if (not partial and existing_pool_records
                        and screen.rows
                        and all((row.time, row.name) in known_groups for row in screen.rows)):
                    return self._finish_pool(
                        uid, pool_id, rows_newest, result,
                        page=current_number, total=total_pages, reason="", partial=partial,
                    )
                next_point = screen.next_point or NEXT_POINT
                attempted_page = current_number + 1
                advanced = False
                last_error: GachaImportError | None = None
                for _retry in range(max(1, self.page_retries + 1)):
                    if self._clock() < getattr(self, "_next_turn_at", 0):
                        self._sleep(max(0.0, self._next_turn_at - self._clock()))
                    self._click(next_point, "下一页")
                    self._next_turn_at = self._clock() + self.page_interval
                    try:
                        next_screen = self._wait(
                            lambda s: s if (
                                s.page == "record" and s.pool_id == pool_id
                                and s.page_number == current_number + 1 and not s.busy
                                and not s.unclear and not s.options
                            ) else None,
                            self.page_timeout,
                            f"翻到第 {current_number + 1} 页",
                            stable=1,
                            code="unclear_page",
                        )[1]
                    except GachaImportError as error:
                        last_error = error
                        observed = self._capture_screen()
                        if observed.busy:
                            self._sleep(min(2.0, self.poll * 4))
                        if observed.page_number == current_number + 1 and observed.rows == screen.rows:
                            last_error = _PageUnclear("翻页被拒绝或内容未更新", code="unclear_page")
                        continue
                    if next_screen.row_signature() == screen.row_signature():
                        last_error = _PageUnclear("翻到下一页但内容没有变化", code="unclear_page")
                        continue
                    current_number += 1
                    advanced = True
                    screen = next_screen
                    break
                if not advanced:
                    if last_error is not None and last_error.code != "unclear_page":
                        raise last_error
                    raise last_error or _PageUnclear(f"未能翻到第 {current_number + 1} 页", code="unclear_page")
            failure = f"超过单卡池 {self.max_pages} 页上限"
            raise _PageUnclear(failure, code="unclear_page")
        except GachaImportError as error:
            if error.code == "uid_changed":
                raise
            if error.code in ("stopped", "focus_lost", "input_refused", "capture_error"):
                self._store_partial(uid, pool_id, rows_newest, result, page=attempted_page,
                                    total=total_pages, reason=error.code or "stopped")
                raise
            if error.code == "read_error":
                self._store_partial(uid, pool_id, rows_newest, result, page=attempted_page,
                                    total=total_pages, reason=error.detail or error.code)
                raise
            reason = error.detail or str(error)
            self._store_partial(uid, pool_id, rows_newest, result, page=attempted_page,
                                total=total_pages, reason=reason or "unclear")
            result.problems.append(self._problem_text(pool_id, page=attempted_page,
                                                      total=total_pages, reason=reason or "unclear",
                                                      count=len(rows_newest)))
            return False

    def _finish_pool(
        self, uid: str, pool_id: str, rows_newest: list[GachaRow], result: GachaImportResult,
        *, page: int, total: int, reason: str, partial: bool,
    ) -> bool:
        reason = reason or validate_pool_reading(rows_newest)
        if reason:
            gap = self._store_partial(uid, pool_id, rows_newest, result, page=page, total=total, reason=reason)
            result.problems.append(self._problem_text(pool_id, page=page, total=total, reason=reason,
                                                      count=len(rows_newest), gap=gap))
            return False
        records = [row.to_record(pool_id) for row in rows_newest]
        if records:
            inserted, _total = self.store.merge(uid, records)
        else:
            inserted = 0
        try:
            self.store.clear_partial(uid, pool_id)
        except GachaStoreError:
            pass
        result.read[pool_id] = len(records)
        result.added[pool_id] = int(inserted)
        result.partial.pop(pool_id, None)
        return True

    def _store_partial(
        self, uid: str, pool_id: str, rows_newest: list[GachaRow], result: GachaImportResult,
        *, page: int, total: int, reason: str,
    ) -> dict:
        gap = self._gap(page, total, reason, len(rows_newest))
        records = [row.to_record(pool_id) for row in rows_newest]
        if records:
            try:
                _inserted, _count = self.store.set_partial(uid, pool_id, records, gap)
            except GachaStoreError as error:
                result.problems.append(str(error))
                raise
            result.read[pool_id] = len(records)
        result.added.setdefault(pool_id, 0)
        result.partial[pool_id] = gap
        return gap

    @staticmethod
    def _gap(page: int, total: int, reason: str, count: int) -> dict:
        total = max(0, int(total))
        page = max(1, int(page))
        remaining_pages = max(0, total - page)
        missing_max = remaining_pages * MAX_PAGE_ROWS + (MAX_PAGE_ROWS if total <= 0 else 0)
        missing_min = min(missing_max, max(1, missing_max - MAX_PAGE_ROWS + 1)) if total else 1
        if total and page >= total:
            missing_min = missing_max = 0
        return {
            "page": page, "total": total, "reason": str(reason or "未能读全"),
            "missing_min": missing_min, "missing_max": missing_max, "cut": True,
        }

    @staticmethod
    def _problem_text(
        pool_id: str, *, page: int, total: int, reason: str, count: int, gap: dict | None = None,
    ) -> str:
        name = POOL_NAMES.get(pool_id, pool_id)
        where = f"「{name}」（{pool_id}）第 {page}/{total} 页" if total else f"「{name}」（{pool_id}）"
        if count:
            return f"{where}没读全（{reason}），已保留读到的 {count} 条，下次导入会补全"
        return f"{where}没读全（{reason}），下次导入会重试"

    def _leave(self) -> None:
        """Best-effort return toward the world HUD without risking new input."""
        try:
            for _ in range(4):
                screen = self._capture_screen()
                if screen.page in ("world",):
                    return
                if screen.page in ("record", "stage", "menu"):
                    self._press_back()
                    self._sleep(0.2)
                    continue
                return
        except Exception:
            return

    def run(self) -> GachaImportResult:
        result = GachaImportResult()
        uid = ""
        try:
            screen = self._open_records()
            uid = screen.uid
            if not uid:
                # UID may appear after the table settles; try a stable re-read.
                try:
                    _value, screen = self._wait(
                        lambda s: s.uid if s.page == "record" and s.uid else None,
                        timeout=min(3.0, max(0.1, self.navigation_timeout)),
                        what="读取 UID", stable=2,
                    )
                    uid = screen.uid
                except GachaImportError:
                    uid = ""
            if not uid:
                raise GachaImportError(
                    "未从「破幕记录」读出 UID，已停止导入，没有保存记录。", code="no_uid"
                )
            result.uid = uid
            try:
                existing_records, partial = self.store.load_with_partial(uid)
            except GachaStoreError:
                raise
            by_pool: dict[str, list[dict]] = {}
            for record in existing_records:
                by_pool.setdefault(str(record.get("pool_id", "")), []).append(record)
            result.partial = {pool: dict(entry["gap"]) for pool, entry in partial.items()}
            # Keep the pre-existing partial markers visible while reading; they
            # are cleared pool by pool once that pool is complete.
            for pool_id in POOL_ORDER:
                if self._stopped():
                    raise GachaImportError("已停止导入，已读到的内容会保留。", code="stopped")
                try:
                    completed = self._read_pool(
                        uid, pool_id, result, by_pool.get(pool_id, []),
                        partial=pool_id in partial,
                    )
                    if completed:
                        result.partial.pop(pool_id, None)
                except GachaImportError as error:
                    if error.code in (
                        "stopped", "focus_lost", "input_refused", "capture_error",
                        "read_error", "uid_changed",
                    ):
                        raise
                    # A per-pool store failure is recorded and the remaining
                    # pools are attempted only for readable failures.
                    if error.code == "unrecognized_page":
                        result.problems.append(str(error))
                        break
                    result.problems.append(str(error))
            self._leave()
        except GachaImportError as error:
            code = error.code
            if code == "stopped":
                result.status = "stopped"
                result.message = "已停止导入，已读到的内容已保留。"
            elif code == "focus_lost":
                result.status = "focus_lost"
                result.message = "游戏窗口失去焦点，已停止导入并保留已读到的内容。"
            else:
                result.status = "failed"
                result.message = str(error) + ("；" + error.detail if error.detail and error.detail not in str(error) else "")
            if self._stopped():
                result.status = "stopped"
                result.message = "已停止导入，已读到的内容已保留。"
            return result
        except GachaStoreError as error:
            result.status = "failed"
            result.message = str(error)
            return result
        except Exception as error:
            result.status = "failed"
            result.message = f"导入出现异常：{type(error).__name__}"
            return result
        if result.has_partial or result.problems:
            result.status = "partial"
            result.message = "；".join(result.problems) if result.problems else "有卡池没读全"
        elif result.total_read == 0 and not result.added:
            result.status = "empty"
            result.message = "破幕记录里没有读到抽卡记录。"
        else:
            result.status = "complete"
            result.message = (
                f"游戏内导入完成：读取 {result.total_read} 条，新增 {result.total_added} 条。"
            )
        return result


def gacha_import_cancel(error) -> bool:
    try:
        from src.task_control import is_task_cancel

        return bool(is_task_cancel(error))
    except Exception:
        return False


def run_game_import(store: GachaStore, progress=None, stop: threading.Event | None = None) -> GachaImportResult:
    """Run the hidden GachaTask through ok-script's public start controller.

    Called from the Gacha page's background worker.  If another task is
    running or the game is not available, returns a bounded failure without
    sending input.
    """
    from ok import og

    result = GachaImportResult(status="failed")
    controller = getattr(getattr(og, "app", None), "start_controller", None)
    executor = getattr(og, "executor", None)
    task = None
    if executor is not None:
        try:
            task = executor.get_task_by_class_name("GachaTask")
        except Exception:
            task = None
    if controller is None or executor is None or task is None:
        result.message = "没有连上游戏任务，无法导入；请从应用主界面重试。"
        return result
    if getattr(controller, "starting", False):
        result.message = "有别的任务正在启动或运行，等它结束再试。"
        return result
    try:
        current = getattr(executor, "current_task", None)
        busy = bool(current is not None or getattr(task, "running", False)
                    or getattr(task, "enabled", False))
    except Exception:
        busy = False
    if busy:
        result.message = "有别的任务正在运行，等它结束再试。"
        return result
    order = GachaImportOrder(store, progress)
    task.order = order
    try:
        controller.start(task)
    except Exception as error:
        task.order = None
        result.message = f"无法启动游戏内导入：{type(error).__name__}"
        return result
    told = False
    try:
        while not order.over.wait(0.1):
            if stop is not None and stop.is_set() and not told:
                try:
                    cancel = getattr(controller, "cancel_task", None)
                    if callable(cancel):
                        cancel(task)
                    else:
                        task.disable()
                except Exception:
                    try:
                        task.disable()
                    except Exception:
                        pass
                told = True
            if not (order.begun.is_set() or getattr(controller, "starting", False)
                    or getattr(task, "enabled", False)):
                if not order.over.is_set():
                    result = GachaImportResult(
                        status="stopped" if told else "failed",
                        message="已取消导入。" if told else "游戏内导入没有开始。",
                    )
                break
    finally:
        task.order = None
    return order.result if order.over.is_set() else result
