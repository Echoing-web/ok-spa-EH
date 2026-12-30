"""Estate assistance: claim finished helpers, re-send their team, then fill free estates.

The flow opens 城市地产 from the world/menu, claims via the top-right assist
icon only when the calibrated hint reads 协助完成, confirms the 协助报告, uses
its exact 一键协助 button once, then assigns two characters to each free estate
from 协助总览.  Every commit click (icon claim, 一键协助, 开始协助) goes through
the shared pending-charge ledger first and is settled only by seeing the
expected page/receipt.  Unknown wording, price-like extra text or an
unconfirmed result stops without retrying; 召回 is never clicked.

Coordinate constants below use the 1920x1080 calibration.  Tests use
an injected stub reader so no live game/OCR/input is required.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import re
from threading import Event

import cv2
import numpy as np

from src import keybindings
from src.blocking_dialogs import MODE_SWITCH, detect_blocking_dialog
from src.daily_extras_reader import button_state, words_1920
from src.daily_rewards import DailyRewardsRunner, RewardsError, TaskRewardsSession
from src.daily_rewards_reader import HEIGHT, WIDTH, RewardsReader, gray
from src.frame_geometry import geometry_of
from src.held_inputs import register_pause_listener
from src.pending_charges import PendingChargeError
from src.runtime_clock import timing_paused


OVERVIEW, PICK, REPORT = "overview", "pick", "report"
CLAIMABLE, FREE, RUNNING, FULL, UNKNOWN = "claimable", "free", "running", "full", "unknown"
DONE, UNKNOWN_ROW = "done", "unknown"

TITLE_AREA = (60, 38, 260, 94)
REPORT_AREA = (780, 200, 1130, 275)
BADGE_AREA = (1790, 190, 1885, 222)
HINT_AREA = (1480, 130, 1795, 205)
LIMIT_AREA = (1570, 128, 1850, 172)
NAMES_AREA = (335, 190, 800, 1000)
BUTTONS_AREA = (1570, 190, 1825, 1000)
START_AREA = (1410, 961, 1838, 1017)
PRICE_AREA = (1400, 560, 1880, 961)
DONE_AREA = (553, 285, 900, 850)
AGAIN_AREA = (1060, 961, 1368, 1017)
DONE_REWARD = (556, 69)
DONE_FACES = ((1089, 44), (1209, 44))
ICON = (1838, 160)
CLOSE = (706, 988)
TAB = (164, 151)
AGAIN_POINT = (1214, 989)
START_POINT = (1624, 989)
BUTTON_X, NAME_Y, TIME_Y, BUTTON_Y = 1697, 232, 256, 320
ROW_STEP, ROWS = 197.5, 4
ROW_REWARD, ROW_FACES = (344, 318), ((1245, 290), (1365, 290))
REWARD, SLOTS = (1751, 487), ((1570, 324), (1690, 324))
CARD_X, CARD_Y, CARD_DX, CARD_DY, CARD_ROWS, NOTE_Y = 380, 230, 424, 255, 3, 44
CITY_PANEL = (16, 32, 490, 251)
CITY_BUTTONS = (238, 385, 811, 660)
FORBIDDEN_NAMES = ("召回",)


def _scale(image, x, y):
    height, width = image.shape[:2]
    return (round(x * width / 1920), round(y * height / 1080))


def _cut(image, x1920, y1920, radius=18):
    height, width = image.shape[:2]
    cx = round(x1920 * width / 1920)
    cy = round(y1920 * height / 1080)
    rx = max(2, round(radius * width / 1920))
    ry = max(2, round(radius * height / 1080))
    return image[max(0, cy - ry):min(height, cy + ry),
                 max(0, cx - rx):min(width, cx + rx), :3].copy()


def alike(one, other):
    """True when two small crops match (allow 4px jitter; flat patches never match)."""
    if one is None or other is None:
        return False
    if isinstance(one, np.ndarray) and isinstance(other, np.ndarray):
        if (not one.size or not other.size or one.ndim < 2 or other.ndim < 2
                or one.shape[2:] != other.shape[2:]):
            return False
        if min(one.shape[:2] + other.shape[:2]) < 12:
            return False
        if float(other.std()) <= 10.0:
            return False
        inner = other[4:-4, 4:-4]
        if inner.size == 0 or inner.shape[0] > one.shape[0] or inner.shape[1] > one.shape[1]:
            return False
        # A border or different channel values can inflate std() even though
        # the cropped template is constant, giving every position a perfect score.
        if not np.any(inner != inner[0, 0]):
            return False
        if (inner.ndim == 3 and inner.shape[2] == 4
                and not (inner[..., 3].any() and one[..., 3].any())):
            return False
        result = cv2.matchTemplate(one, inner, cv2.TM_CCOEFF_NORMED)
        np.nan_to_num(result, copy=False, nan=0.0, posinf=0.0, neginf=0.0)
        return float(result.max()) > .9
    return one == other


def same_team(one, other):
    return len(one) == len(other) and all(alike(a, b) for a, b in zip(one, other))


@dataclass(frozen=True)
class AssistRow:
    name: str
    button: str
    timed: bool
    point: tuple[int, int]
    reward: object = field(default=None, compare=False, repr=False)
    faces: tuple = field(default=(), compare=False, repr=False)

    @property
    def state(self):
        if self.button == "召回" and self.timed:
            return RUNNING
        if self.button == "协助" and not self.timed:
            return FREE
        return UNKNOWN


@dataclass(frozen=True)
class AssistDone:
    name: str
    reward: object = field(default=None, compare=False, repr=False)
    faces: tuple = field(default=(), compare=False, repr=False)


@dataclass(frozen=True)
class AssistOverview:
    busy: int
    total: int
    rows: tuple[AssistRow, ...]

    @property
    def count(self):
        return self.busy, self.total


@dataclass(frozen=True)
class AssistReport:
    rows: tuple[AssistDone, ...]
    again_point: tuple[int, int] | None = None


def _same_report(expected, current):
    # AssistDone excludes image crops from dataclass equality. Compare them
    # explicitly and reject ambiguous names before resending the teams.
    if (current is None or current.again_point != expected.again_point
            or len(current.rows) != len(expected.rows)
            or len({row.name for row in expected.rows}) != len(expected.rows)):
        return False
    return all(a.name == b.name and alike(a.reward, b.reward) and same_team(a.faces, b.faces)
               for a, b in zip(current.rows, expected.rows))


@dataclass(frozen=True)
class AssistTeam:
    filled: int
    ready: bool
    reward: object = field(default=None, compare=False, repr=False)
    faces: tuple = field(default=(), compare=False, repr=False)
    start_point: tuple[int, int] | None = None
    free_of_charge: bool = False
    start_label_ok: bool = False
    price_clear: bool = True


class EstateAssistReader(RewardsReader):
    """Read 城市地产 assistance pages from one 1280x720 frame."""

    def _ocr(self, image, area, threshold=.75, scale=1.0):
        return words_1920(self, image, area, threshold=threshold, scale=scale)

    def assist_page(self, image):
        title = "".join(text for text, _, _ in self._ocr(image, TITLE_AREA))
        if "协助总览" in title:
            return OVERVIEW
        if "角色列表" in title:
            return PICK
        report = "".join(text for text, _, _ in self._ocr(image, REPORT_AREA))
        if "协助报告" in report:
            return REPORT
        return None

    def estate_page(self, image):
        """Return estate/city/menu/other (assist pages are handled separately)."""
        if self.is_menu(gray(image)):
            return "menu"
        title_rows = self._ocr(image, CITY_PANEL)
        title = {text for text, _, y in title_rows if y < 86}
        if "城中动向" in title:
            return "city"
        if "城市地产" in title:
            return "estate"
        buttons = {text for text, _, _ in self._ocr(image, CITY_BUTTONS)}
        if {"城中动向", "待办事项"} <= buttons:
            return "menu"
        return "other"

    def entry_button(self, image, page, label):
        rows = self._ocr(image, CITY_BUTTONS)
        hits = [(x, y) for text, x, y in rows if text == label]
        if len(hits) != 1:
            return None
        x, y = hits[0]
        if page == "menu" and label == "城中动向" and 238 < x < 811 and 385 < y < 660:
            return _scale(image, x, y)
        if page == "city" and label == "地产" and 238 < x < 811 and 385 < y < 660:
            return _scale(image, x, y)
        return None

    def _count(self, image, area, prefix):
        text = "".join(text for text, _, _ in self._ocr(image, area))
        match = re.search(prefix + r"(\d+)/(\d+)", text)
        if not match:
            return None
        return int(match.group(1)), int(match.group(2))

    def entrance(self, image):
        """Return (state, count) on the 城市地产 page, else (None, None)."""
        if self.estate_page(image) != "estate":
            return None, None
        hint = "".join(text for text, _, _ in self._ocr(image, HINT_AREA))
        if "协助完成" in hint:
            return CLAIMABLE, None
        count = self._count(image, BADGE_AREA, "")
        if count is None or count[0] > count[1]:
            return UNKNOWN, None
        return (FREE if count[0] < count[1] else FULL), count

    def icon_point(self, image):
        return _scale(image, *ICON)

    def report_close_point(self, image):
        return _scale(image, *CLOSE)

    def report(self, image):
        """Read visible 协助报告 rows plus the unique exact 一键协助 button."""
        if self.assist_page(image) != REPORT:
            return None
        rows = []
        for text, x, y in self._ocr(image, DONE_AREA):
            if not text or text.isdigit():
                continue
            faces = tuple(_cut(image, left, y + down) for left, down in DONE_FACES)
            name_patch = _cut(image, x, y)
            if all(patch.size and int(patch.max()) > 170 for patch in (name_patch, *faces)):
                rows.append(AssistDone(text, _cut(image, DONE_REWARD[0], y + DONE_REWARD[1]), faces))
        again_words = self._ocr(image, AGAIN_AREA)
        again = None
        if len(again_words) == 1 and again_words[0][0] == "一键协助":
            again = _scale(image, *AGAIN_POINT)
        return AssistReport(tuple(rows), again)

    def overview(self, image):
        if self.assist_page(image) != OVERVIEW:
            return None
        count = self._count(image, LIMIT_AREA, r"协助上限[：:]?")
        if count is None:
            return None
        names = self._ocr(image, NAMES_AREA)
        buttons = self._ocr(image, BUTTONS_AREA)
        rows = []
        for index in range(ROWS):
            down = round(ROW_STEP * index)
            name = "".join(
                text for text, _, y in names if abs(y - (NAME_Y + down)) < 12)
            if not name:
                continue
            button_text = "".join(
                text for text, _, y in buttons if abs(y - (BUTTON_Y + down)) < 14)
            time_text = "".join(
                text for text, _, y in buttons if abs(y - (TIME_Y + down)) < 12)
            rows.append(AssistRow(
                name, button_text, bool(re.fullmatch(r"\d+:\d\d:\d\d", time_text)),
                _scale(image, BUTTON_X, BUTTON_Y + down),
                _cut(image, ROW_REWARD[0], ROW_REWARD[1] + down),
                tuple(_cut(image, x, y + down) for x, y in ROW_FACES)))
        if not rows:
            return None
        return AssistOverview(count[0], count[1], tuple(rows))

    def _taken(self, image, x, y):
        height, width = image.shape[:2]
        cx = round(x * width / 1920)
        cy = round(y * height / 1080)
        best = 0.0
        for dx in (-30, 8):
            for dy in (-30, 8):
                x1 = max(0, cx + round(dx * width / 1920))
                y1 = max(0, cy + round(dy * height / 1080))
                x2 = min(width, x1 + max(2, round(22 * width / 1920)))
                y2 = min(height, y1 + max(2, round(22 * height / 1080)))
                patch = image[y1:y2, x1:x2, :3]
                if patch.size:
                    best = max(best, float(patch.std()))
        return best > 10.0

    def pick(self, image):
        """Read the 角色列表 team panel; None unless that page and 开始协助 exists."""
        if self.assist_page(image) != PICK:
            return None
        start_words = self._ocr(image, START_AREA)
        labels = [text for text, _, _ in start_words]
        if "开始协助" not in labels:
            return None
        price_words = self._ocr(image, PRICE_AREA)
        start_ok = labels == ["开始协助"]
        price_clear = not price_words
        height, width = image.shape[:2]
        ready_patch = image[round(966 * height / 1080):round(1012 * height / 1080),
                            round(1440 * width / 1920):round(1520 * width / 1920), 2]
        ready = bool(ready_patch.size and float(ready_patch.mean()) > 150)
        return AssistTeam(
            sum(self._taken(image, *slot) for slot in SLOTS), ready,
            _cut(image, *REWARD),
            tuple(_cut(image, *slot) for slot in SLOTS),
            _scale(image, *START_POINT) if start_ok else None,
            start_ok and price_clear, start_ok, price_clear,
        )

    def cards(self, image):
        """Return visible role-card points, bonus-income cards first."""
        if self.assist_page(image) != PICK:
            return ()
        bonus, plain = [], []
        for y in range(CARD_Y, CARD_Y + CARD_DY * CARD_ROWS, CARD_DY):
            rows = self._ocr(image, (235, y + NOTE_Y - 25, 1310, y + NOTE_Y + 25))
            for text, x, _ in sorted(rows, key=lambda item: item[1]):
                if "收益" in text:
                    round_x = CARD_X + CARD_DX * round((x - CARD_X) / CARD_DX)
                    if round_x < 0 or round_x >= 1920:
                        continue
                    target = plain if "没有" in text else bonus
                    point = _scale(image, round_x, y)
                    if point not in target:
                        target.append(point)
        return tuple(bonus + plain)

    def running(self, view, done):
        matches = [row for row in view.rows if row.name == done.name]
        return (len(matches) == 1 and matches[0].state == RUNNING
                and alike(matches[0].reward, done.reward)
                and same_team(matches[0].faces, done.faces))


class _AssistSession(TaskRewardsSession):
    """Use the shared move/hover/press sequence with a post-hover target check."""

    check_target = None
    authorize_press = None

    def _recheck_click(self):
        if self.authorize_press is None:
            self._validate_target()
        else:
            self.authorize_press(self._validate_target)

    def _validate_target(self):
        if self.check_target is None:
            raise RewardsError("Missing estate assistance target.", code="assist_changed")
        interrupted = Event()
        unregister = register_pause_listener(self.task, interrupted.set)
        try:
            # The foreground guard itself can wait for resume. Refresh the same
            # target once, without moving the cursor or attempting a second press.
            for _ in range(2):
                super()._recheck_click()
                interrupted.clear()
                self.check_target()
                paused = timing_paused(self.task)
                super()._recheck_click()
                if not (paused or interrupted.is_set() or timing_paused(self.task)):
                    return
        finally:
            unregister()
        raise RewardsError("Estate assistance interrupted again; stopped without pressing.",
                           code="assist_changed")


class DailyEstateAssistRunner(DailyRewardsRunner):
    SECTIONS = ("assist",)
    SECTION_LABELS = {"assist": "地产协助"}
    CLAIM_KINDS = {"assist": "daily_estate_assist"}
    CLAIM_EVIDENCE = {
        "assist": "地产协助：看到协助报告、原队在总览计时或新队伍开始计时且人数+1",
    }

    def __init__(self, session, reader=None, stability_timeout=12.0, poll=.35,
                 sections=None, report_unselected=False, clock=None, ledger=None,
                 navigation_timeout=45.0):
        if type(session) is TaskRewardsSession:
            session = _AssistSession(session.task)
        super().__init__(
            session, reader=reader if reader is not None else
            EstateAssistReader(task=getattr(session, "task", None)),
            stability_timeout=stability_timeout, poll=poll,
            sections=("assist",) if sections is None else sections,
            report_unselected=report_unselected, clock=clock, ledger=ledger,
        )
        self.navigation_timeout = float(navigation_timeout)
        self.claim_result = ""
        self.dispatch_result = ""
        self._again_done = False
        self._dispatch_names = []
        self._exit_attempts = set()
        self._input_failed = False

    @contextmanager
    def _target(self, page, matches=None, *, dialog=None):
        """Scope one predicate to one click. On failure even cleanup must not send input."""
        before = geometry_of(self._last_frame)

        def verify():
            image = self._capture()
            prompt = detect_blocking_dialog(getattr(self.session, "task", None), image)
            if (geometry_of(image) != before or prompt != dialog
                    or (page is not None and self._page(image) != page)
                    or (matches is not None and not matches(image))):
                raise RewardsError(
                    "Estate assistance target changed during hover; stopped without pressing.",
                    code="assist_changed")

        live = isinstance(self.session, _AssistSession)
        try:
            if live:
                self.session.check_target = verify
            else:
                # Synchronous test sessions have no hover phase.
                verify()
            yield
        except Exception:
            self._input_failed = True
            raise
        finally:
            if live:
                self.session.check_target = None

    # ---- frame helpers ----------------------------------------------
    def _page(self, image):
        assist = self.reader.assist_page(image)
        if assist in (OVERVIEW, PICK, REPORT):
            return assist
        if self._is_world(image):
            return "world"
        if self.reader.scene(image) == "got":
            return "got"
        return self.reader.estate_page(image)

    def _report_value(self, image):
        value = self.reader.report(image)
        if value is None:
            return None
        return value

    def _wait_report(self, timeout=None, *, expected=None):
        deadline = self._clock() + (self.timeout if timeout is None else timeout)
        previous = None
        while self._clock() < deadline:
            self._check()
            image = self._capture()
            if expected is None and self.reader.scene(image) == "got":
                self._leave_once("got", image)
                previous = None
                continue
            value = self._report_value(image)
            if expected is not None and not _same_report(expected, value):
                return None
            if value is not None and value.rows:
                key = (tuple(row.name for row in value.rows),
                       len(value.rows), value.again_point is not None)
                if key == previous:
                    return value
                previous = key
            else:
                previous = None
            self._wait(self.poll)
        return None

    def _wait_overview(self, timeout=None):
        deadline = self._clock() + (self.timeout if timeout is None else timeout)
        previous = None
        while self._clock() < deadline:
            self._check()
            image = self._capture()
            if self.reader.scene(image) == "got":
                self._leave_once("got", image)
                previous = None
                continue
            value = self.reader.overview(image)
            if value is not None:
                key = (value.busy, value.total,
                       tuple((row.name, row.state, row.button, row.timed)
                             for row in value.rows))
                if key == previous:
                    return value
                previous = key
            else:
                previous = None
            self._wait(self.poll)
        return None

    def _wait_pick(self, timeout=None, expected_reward=None):
        deadline = self._clock() + (self.timeout if timeout is None else timeout)
        previous = None
        while self._clock() < deadline:
            self._check()
            image = self._capture()
            if self.reader.scene(image) == "got":
                self._leave_once("got", image)
                previous = None
                continue
            value = self.reader.pick(image)
            if value is not None:
                if expected_reward is not None and not alike(value.reward, expected_reward):
                    previous = None
                    self._wait(self.poll)
                    continue
                key = (value.filled, value.ready, value.start_label_ok,
                       value.price_clear)
                if key == previous:
                    return value
                previous = key
            else:
                previous = None
            self._wait(self.poll)
        return None

    def _wait_page(self, expected, timeout=None):
        deadline = self._clock() + (self.timeout if timeout is None else timeout)
        previous = None
        while self._clock() < deadline:
            self._check()
            image = self._capture()
            if self.reader.scene(image) == "got":
                self._leave_once("got", image)
                previous = None
                continue
            if self._page(image) == expected:
                if previous == expected:
                    return image
                previous = expected
            else:
                previous = None
            self._wait(self.poll)
        return None

    # ---- navigation -------------------------------------------------
    def _leave_once(self, page, image):
        # Both section recovery and final cleanup can visit the same frame.
        if page in self._exit_attempts:
            self._wait(self.poll)
            return
        self._exit_attempts.add(page)
        if page == REPORT:
            point = self.reader.report_close_point(image)
            with self._target(REPORT, lambda frame: self.reader.report_close_point(frame) == point):
                self._click(*point)
        elif page == "got":
            with self._target("got"):
                self._dismiss_got()
            return
        else:
            self._press(keybindings.key_for("back"))
        self._wait(.6)

    def _cancel_mode_switch(self, image):
        # Do not use the generic dialog helper: it can claim an unrelated login reward.
        if MODE_SWITCH in self._exit_attempts:
            return False
        prompt = detect_blocking_dialog(getattr(self.session, "task", None), image)
        if prompt is None or prompt.kind != MODE_SWITCH:
            return False
        self._exit_attempts.add(MODE_SWITCH)
        with self._target(None, dialog=prompt):
            self._click(prompt.x * WIDTH, prompt.y * HEIGHT)
        self._wait(.45)
        return True

    def _open_estate(self):
        deadline = self._clock() + self.navigation_timeout
        clicked = set()
        while self._clock() < deadline:
            self._check()
            image = self._capture()
            if self.reader.scene(image) == "got":
                self._leave_once("got", image)
                continue
            page = self._page(image)
            if page == "estate":
                return
            if page in (REPORT, OVERVIEW, PICK, "world"):
                self._leave_once(page, image)
                continue
            if page in ("menu", "city"):
                if page in clicked:
                    self._wait(self.poll)
                    continue
                label = "城中动向" if page == "menu" else "地产"
                point = self.reader.entry_button(image, page, label)
                if point is None:
                    if page == "menu":
                        raise RewardsError(
                            "The 主菜单 opened but the 城中动向 entry was not unambiguous; stopped.",
                            code="assist_menu")
                    self._wait(self.poll)  # The city sub-panel may still be loading.
                    continue
                with self._target(page, lambda frame: self.reader.entry_button(
                        frame, page, label) == point):
                    self._click(*point)
                clicked.add(page)
                self._wait(.6)
                continue
            if self._cancel_mode_switch(image):
                continue
            # Observe unknown/loading pages without a blind Back action.
            self._wait(self.poll)
        raise RewardsError(
            "Could not open 城市地产 for estate assistance; stopped without claiming.",
            code="assist_navigation")

    def _open_overview_from_estate(self):
        """Click the assist icon from a confirmed free/full estate page."""
        for _ in range(3):
            self._check()
            image = self._capture()
            page = self._page(image)
            if page == OVERVIEW:
                view = self._wait_overview()
                if view is not None:
                    return view, None
                raise RewardsError("协助总览 rows/count were not confirmed twice; stopped.",
                                   code="assist_overview")
            if page == REPORT:
                return None, self._report_value(image)
            if page != "estate":
                raise RewardsError(
                    f"Expected 城市地产 before opening 协助总览, found {page}; stopped.",
                    code="assist_overview")
            state, count = self.reader.entrance(image)
            if state == CLAIMABLE:
                return None, None
            if state not in (FREE, FULL):
                raise RewardsError(
                    "The estate assistance badge was not confirmed; stopped without clicking.",
                    code="assist_badge")
            point = self.reader.icon_point(image)
            with self._target("estate", lambda frame: self.reader.entrance(frame) == (state, count)
                              and self.reader.icon_point(frame) == point):
                self._click(*point)
            self._wait(.6)
            deadline = self._clock() + max(self.timeout, 8.0)
            while self._clock() < deadline:
                self._check()
                image = self._capture()
                if self.reader.scene(image) == "got":
                    self._leave_once("got", image)
                    continue
                page = self._page(image)
                if page == OVERVIEW:
                    view = self._wait_overview()
                    if view is not None:
                        return view, None
                    raise RewardsError("协助总览 rows/count were not confirmed twice; stopped.",
                                       code="assist_overview")
                if page == REPORT:
                    return None, self._report_value(image)
                if page == "estate":
                    state, _ = self.reader.entrance(image)
                    if state == CLAIMABLE:
                        return None, None
                self._wait(self.poll)
            raise RewardsError(
                "The assist icon did not open 协助总览; stopped without repeating the click.",
                code="assist_overview")
        raise RewardsError("Could not confirm 协助总览; stopped.", code="assist_overview")

    # ---- flow -------------------------------------------------------
    def _assist(self):
        self._input_failed = False
        self._exit_attempts.clear()
        self._check_pending("assist")
        self._note("Estate assistance · 地产协助")
        self._open_estate()
        self._exit_attempts.clear()  # A new report may appear after the claim.
        state, count = self._read_entrance()
        self.report.sections.setdefault("assist", "nothing_ready")
        if state == CLAIMABLE:
            view = self._claim_and_again()
            if view is not None:
                self._dispatch(view)
        elif state == FREE:
            view, report = self._open_overview_from_estate()
            if report is not None:
                # A completion appeared while opening the overview; handle the
                # report without re-clicking the icon as a second claim.
                view = self._handle_report(report)
                if view is not None:
                    self._dispatch(view)
            elif view is not None:
                self._dispatch(view)
            else:
                # The estate page may have changed to 协助完成 before the
                # navigation click; claim it through the normal ledgered path.
                current, _ = self._read_entrance()
                if current == CLAIMABLE:
                    view = self._claim_and_again()
                    if view is not None:
                        self._dispatch(view)
                elif current == FREE:
                    raise RewardsError(
                        "The assist overview did not open; stopped without repeating the click.",
                        code="assist_overview")
        elif state == FULL:
            self.claim_result = "没有可领的"
            self.dispatch_result = "没有空着的协助位"
        else:
            raise RewardsError(
                "The 城市地产 assistance hint/badge was not confirmed; stopped without input.",
                code="assist_state")
        if self._again_done or self._dispatch_names:
            self.report.sections["assist"] = "claimed"
        self._ensure_home()

    def _read_entrance(self):
        deadline = self._clock() + self.timeout
        previous = None
        while self._clock() < deadline:
            self._check()
            image = self._capture()
            if self.reader.scene(image) == "got":
                self._leave_once("got", image)
                previous = None
                continue
            if self._page(image) != "estate":
                previous = None
                self._wait(self.poll)
                continue
            state, count = self.reader.entrance(image)
            if state in (CLAIMABLE, FREE, FULL):
                key = (state, count)
                if key == previous:
                    return state, count
                previous = key
            else:
                previous = None
            self._wait(self.poll)
        raise RewardsError(
            "The estate assistance hint/badge was not confirmed twice; stopped without input.",
            code="assist_state")

    def _commit_assist(self, label, point):
        # A new, guarded action can produce a new reward overlay.
        self._exit_attempts.discard("got")
        if not isinstance(self.session, _AssistSession):
            # Synchronous sessions have already verified the target in _target.
            return self._claim("assist", label, *point)

        self._check()
        kind = self._check_pending("assist")
        try:
            record = self.ledger.begin(
                kind, task="AutoDailyTask", group=kind,
                detail={"section": "assist", "label": label, "point": list(point)},
                expected={"evidence": self.CLAIM_EVIDENCE["assist"]})
        except (PendingChargeError, OSError) as exc:
            self._check_pending("assist")
            raise RewardsError(
                f"无法保存待核记录（{type(exc).__name__}）；未点击。", code="pending_store") from exc

        record_id = record["id"]
        self._active_claim = {"section": "assist", "label": label, "record_id": record_id}

        def authorize(validate):
            # Only this callback runs between hover and press. A click error or
            # missing receipt outside it must never withdraw a dispatched record.
            try:
                validate()
            except RewardsError:
                self._discard_prepared(record_id)
                raise
            try:
                marked = self.ledger.mark_dispatched(record_id)
            except (PendingChargeError, OSError) as exc:
                raise RewardsError(self._discard_prepared(record_id), code="pending_store") from exc
            if not marked:
                self._active_claim = None
                raise RewardsError(
                    f"待核记录 {record_id} 在发送前已不在待核列表；未点击。", code="pending_store")
            # A slow ledger write can outlive the frame. Keep the mark if this last check fails.
            validate()

        self.session.authorize_press = authorize
        try:
            self.session.click(*point)
        finally:
            self.session.authorize_press = None

    def _claim_and_again(self):
        image = self._capture()
        state, _ = self.reader.entrance(image)
        if state != CLAIMABLE:
            raise RewardsError("The 协助完成 hint changed before claiming; stopped.",
                               code="assist_state")
        point = self.reader.icon_point(image)
        with self._target("estate", lambda frame: self.reader.entrance(frame)[0] == CLAIMABLE
                          and self.reader.icon_point(frame) == point):
            self._commit_assist("领取协助奖励", point)
        report = self._wait_report(timeout=max(self.timeout, 12.0))
        if report is None:
            raise RewardsError(
                "点协助图标后未确认协助报告；待核记录保持待核，未重试、未再次点击。",
                code="assist_claim_receipt")
        self._verified("assist_report", "协助报告 shown after clicking the assist icon")
        return self._handle_report(report)

    def _handle_report(self, report):
        if not report.rows:
            raise RewardsError("协助报告 rows were not readable; stopped without input.",
                               code="assist_report")
        names = "、".join(row.name for row in report.rows)
        self.claim_result = f"已领取{names}"
        self._note(f"Estate assistance · 协助报告 rows: {names}")
        if report.again_point is None:
            raise RewardsError(
                "The 协助报告 did not show one exact 一键协助 button; stopped without clicking.",
                code="assist_again")
        self._check()
        fresh = self._wait_report(timeout=max(self.timeout, 6.0), expected=report)
        if fresh is None:
            self._input_failed = True
            raise RewardsError("The 协助报告 changed before 一键协助; stopped.",
                               code="assist_again")

        def same_report(frame):
            nonlocal fresh
            now = self.reader.report(frame)
            if not _same_report(report, now):
                return False
            fresh = now
            return True

        with self._target(REPORT, same_report):
            self._commit_assist("一键协助", fresh.again_point)
        view = self._verify_again(fresh)
        self._again_done = True
        self.claim_result += "，原来的人接着去了"
        return view

    def _verify_again(self, report):
        deadline = self._clock() + max(self.timeout + 8.0, 15.0)
        while self._clock() < deadline:
            self._check()
            image = self._capture()
            if self.reader.scene(image) == "got":
                self._leave_once("got", image)
                continue
            page = self._page(image)
            if page == "world":
                break  # The HUD alone cannot prove the original team is running.
            if page == "estate":
                state, _ = self.reader.entrance(image)
                if state == CLAIMABLE:
                    self._wait(self.poll)
                    continue
                view, extra_report = self._open_overview_from_estate()
                if extra_report is not None:
                    raise RewardsError(
                        "A new 协助报告 appeared while verifying 一键协助; stopped with the claim pending.",
                        code="assist_again_receipt")
                if view is not None:
                    return self._finish_again(view, report)
                continue
            if page == OVERVIEW:
                view = self._wait_overview()
                if view is not None:
                    return self._finish_again(view, report)
                continue
            if page == REPORT:
                self._wait(self.poll)
                continue
            self._wait(self.poll)
        raise RewardsError(
            "点了「一键协助」，没确认原队在协助总览中计时；待核记录保持待核，未重试。",
            code="assist_again_receipt")

    def _finish_again(self, view, report):
        if not all(self.reader.running(view, row) for row in report.rows):
            raise RewardsError(
                "协助总览未显示原队在对应地产计时；待核记录保持待核，未重试。",
                code="assist_again_receipt")
        self._verified("assist_overview_running",
                       "each reported team is timer-running in 协助总览")
        self._note("地产协助 · 一键协助 → 原队在总览计时")
        return view

    def _dispatch(self, view):
        self._note("Estate assistance · dispatch free estates")
        while view.busy < view.total:
            self._check()
            row = next((item for item in view.rows if item.state == FREE), None)
            unknown = [item.name for item in view.rows if item.state == UNKNOWN_ROW]
            if row is None:
                if unknown:
                    self._note("地产协助 · 状态未识别，未派遣：" + "、".join(unknown))
                self.dispatch_result = "没有空着的地产" if not unknown else "存在未识别地产，已停止派遣"
                return
            view = self._send(row, view)
        self.dispatch_result = "没有空着的协助位"
        return

    def _send(self, row, before):
        point = row.point

        def same_slot(frame):
            now = self.reader.overview(frame)
            if now is None or now.count != before.count:
                return False
            hits = [item for item in now.rows if item.point == point]
            return len(hits) == 1 and hits[0] == row and alike(hits[0].reward, row.reward)

        with self._target(OVERVIEW, same_slot):
            self._click(*point)
        team = self._wait_pick(timeout=max(self.timeout, 10.0), expected_reward=row.reward)
        if team is None:
            raise RewardsError(
                f"没有打开「{row.name}」的选人页或奖励对不上；未进行开始协助。",
                code="assist_pick")
        if team.start_point is None:
            raise RewardsError(
                f"「{row.name}」的选人页未确认唯一的开始协助按钮；未派出。",
                code="assist_start")
        if not team.price_clear:
            raise RewardsError(
                f"「{row.name}」的选人页出现额外文字/可能收费；未派出。",
                code="assist_price")
        team = self._fill_cards(team, row.name)
        if team.filled != len(SLOTS) or not team.ready:
            raise RewardsError(
                f"「{row.name}」的协助小队未站满两人或开始协助未亮；未派出。",
                code="assist_team")
        if not team.free_of_charge or team.start_point is None:
            raise RewardsError(
                f"「{row.name}」的选人页在点击前出现额外文字或按钮不明；未派出。",
                code="assist_price")
        self._check()
        # Re-read once right before dispatch; state must still match.
        image = self._capture()
        again = self.reader.pick(image)

        def same_start(current):
            return (current is not None and current.filled == team.filled and current.ready
                    and current.free_of_charge and current.price_clear and current.start_label_ok
                    and current.start_point == team.start_point and alike(current.reward, row.reward)
                    and same_team(current.faces, team.faces))

        if not same_start(again):
            raise RewardsError(
                f"「{row.name}」的选人页在点击前发生变化；未派出。",
                code="assist_changed")

        def verify_start(frame):
            nonlocal again
            again = self.reader.pick(frame)
            return same_start(again)

        with self._target(PICK, verify_start):
            self._commit_assist(f"开始协助 {row.name}", again.start_point)
        view = self._verify_start(row, before, again)
        self._dispatch_names.append(row.name)
        self._note(f"地产协助 · 开始协助「{row.name}」→ 总览中两人计时")
        return view

    def _fill_cards(self, team, name):
        deadline = self._clock() + max(self.timeout, 12.0)
        tried = set()
        while self._clock() < deadline and team.filled < len(SLOTS):
            self._check()
            image = self._capture()
            current = self.reader.pick(image)
            if current is None:
                raise RewardsError(f"「{name}」选人页状态丢失；未派出。", code="assist_pick")
            if not current.free_of_charge or not current.price_clear:
                raise RewardsError(
                    f"「{name}」选人页出现额外文字/可能收费；未派出。",
                    code="assist_price")
            if current.filled >= len(SLOTS):
                return current
            cards = self.reader.cards(image)
            choice = next((card for card in cards if card not in tried), None)
            if choice is None:
                raise RewardsError(
                    f"「{name}」没有可确认的候选角色卡；未站满，未派出。",
                    code="assist_cards")
            tried.add(choice)
            before_filled = current.filled

            def same_card(frame):
                now = self.reader.pick(frame)
                return (now is not None and now.filled == before_filled and now.free_of_charge
                        and now.price_clear and alike(now.reward, team.reward)
                        and choice in self.reader.cards(frame))

            with self._target(PICK, same_card):
                self._click(*choice)
            wait_until = self._clock() + 2.5
            changed = False
            while self._clock() < wait_until:
                self._check()
                now = self.reader.pick(self._capture())
                if now is not None and now.filled > before_filled:
                    team = now
                    changed = True
                    break
                self._wait(self.poll)
            if not changed:
                # Card did not enter the team; continue with next candidate.
                latest = self.reader.pick(self._capture())
                team = latest if latest is not None else current
                if team.filled > before_filled:
                    continue
                if team.filled >= len(SLOTS):
                    return team
                if len(tried) >= len(cards):
                    raise RewardsError(
                        f"「{name}」所有候选角色卡都未能进入协助小队；未派出。",
                        code="assist_cards")
                continue
            team = self._wait_pick(timeout=max(self.timeout, 6.0),
                                   expected_reward=team.reward) or team
            if team.filled <= before_filled:
                team = team
        if team.filled < len(SLOTS):
            raise RewardsError(
                f"「{name}」未能在时限内站满两人；未派出。", code="assist_cards")
        return team

    def _verify_start(self, row, before, team):
        deadline = self._clock() + max(self.timeout + 8.0, 15.0)
        while self._clock() < deadline:
            self._check()
            image = self._capture()
            if self.reader.scene(image) == "got":
                self._leave_once("got", image)
                continue
            page = self._page(image)
            if page == OVERVIEW:
                view = self._wait_overview()
                if view is not None:
                    return self._finish_start(view, row, before, team)
                continue
            if page == "estate":
                state, _ = self.reader.entrance(image)
                if state in (FREE, FULL):
                    view, report = self._open_overview_from_estate()
                    if report is not None:
                        raise RewardsError(
                            "A 协助报告 appeared while verifying 开始协助; stopped with the claim pending.",
                            code="assist_start_receipt")
                    if view is not None:
                        return self._finish_start(view, row, before, team)
                self._wait(self.poll)
                continue
            if page == PICK:
                self._wait(self.poll)
                continue
            self._wait(self.poll)
        raise RewardsError(
            f"点了「开始协助」，没看到「{row.name}」在总览中计时；待核记录保持待核，未重试。",
            code="assist_start_receipt")

    def _finish_start(self, view, row, before, team):
        expected = AssistDone(row.name, team.reward, team.faces)
        if not (self.reader.running(view, expected)
                and view.busy == before.busy + 1 and view.total == before.total):
            raise RewardsError(
                f"协助总览未确认「{row.name}」的两人计时或次数未正好+1；待核记录保持待核，未重试。",
                code="assist_start_receipt")
        self._verified("assist_overview_started",
                       f"「{row.name}」 shows the selected two faces running and count increased by one")
        return view

    # ---- return home ------------------------------------------------
    def _home(self):
        if (self._input_failed or "assist" not in self.enabled_sections or self.session.stopped()
                or self.report.sections.get("assist") in ("blocked", "stopped")
                or self.ledger.snapshot().blocked_for(self._claim_kind("assist"))):
            return False
        for _ in range(16):
            image = self._capture()
            if self._is_world(image):
                return True
            if self.reader.scene(image) == "got":
                self._leave_once("got", image)
                continue
            page = self._page(image)
            if page in (REPORT, OVERVIEW, PICK, "estate", "city", "menu"):
                self._leave_once(page, image)
                continue
            if self._cancel_mode_switch(image):
                continue
            self._wait(.25)
        return self._is_world(self._capture())
