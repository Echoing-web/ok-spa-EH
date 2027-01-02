"""Read-only inspection of sign-in, mailbox and daily reward status.

The inspection only reads screens: it never sends a claim, sign-in, confirm or
purchase click.  It walks known pages with the existing navigation helpers,
stops input immediately on any unrecognized page, focus loss or stop, and
keeps every status that was read before that point.  The report is
screen-reading evidence only; it does not verify that rewards have arrived.
"""

from __future__ import annotations

import time
import uuid
from datetime import datetime
from pathlib import Path

from src import keybindings
from src.daily import report_filename, write_report
from src.daily_extras_reader import DailyExtrasReader
from src.daily_navigation import (
    BACK,
    PageObservation,
    UNKNOWN as NAV_UNKNOWN,
    return_home,
)
from src.daily_rewards import RewardsError, TaskRewardsSession
from src.daily_rewards_reader import (
    HEIGHT,
    WIDTH,
    RewardsReader,
    gray,
    normalize_frame,
)
from src.estate import CITY, ESTATE, HOME, REPORT, MENU as ESTATE_MENU
from src.estate_reader import EstateReader
from src.frame_geometry import REF_HEIGHT, REF_WIDTH, geometry_of
from src.task_control import is_task_cancel

SCHEMA = 1
REPORT_DIR = Path("logs") / "inspect"

CLAIMED = "already-claimed"
CLAIMABLE = "claimable"
UNKNOWN = "unknown"

ITEM_LABELS = {
    "sign_in": "Sign-in rewards",
    "mail": "Mailbox",
    "daily_reward": "Daily rewards (City Roam)",
    "pass_tasks": "Detective Pass: Chronicle",
    "pass_track": "Detective Pass: Track",
    "stage_plan": "Stage Plan",
    "estate_income": "City Estate income",
}
ITEM_KEYS = tuple(ITEM_LABELS)
PASS_KEYS = ("pass_tasks", "pass_track")

NOTES = [
    "Read-only inspection from screen captures; no claim, sign-in, confirm or purchase click was sent.",
    "Unknown is never treated as claimed or claimable.",
    "Screen readings only: this report does not confirm that rewards arrived.",
]

PAGE_WORLD = "world"
PAGE_MENU = "menu"
PAGE_ACTIVITY = "activity"
PAGE_MAIL = "mail"
PAGE_ROAM = "roam"
PAGE_TODO = "todo"
PAGE_PLAN = "plan"
PAGE_PASS_TASKS = "pass_tasks"
PAGE_PASS_TRACK = "pass_track"
PAGE_PASS_UP = "pass_up"
PAGE_GOT = "got"
PAGE_ESTATE_MENU = "estate_menu"
PAGE_ESTATE_CITY = "estate_city"
PAGE_ESTATE = "estate"
PAGE_ESTATE_REPORT = "estate_report"
PAGE_UNKNOWN = ""

UNKNOWN_REASON = (
    "Required page or status indicator was not clearly visible; "
    "screen reading only, nothing was claimed."
)

REST_PAGES = (PAGE_WORLD, PAGE_MENU)
PASS_TABS = (PAGE_PASS_TASKS, PAGE_PASS_TRACK)
# Tab head centres in the reader's 1280x720 reference frame.
PASS_TAB_POINTS = {PAGE_PASS_TASKS: (593, 43), PAGE_PASS_TRACK: (532, 43)}
# First tab (城中漫游) inside 待办事项; matches src/daily_rewards.py:_open_roam
# and live 1280x720 tab bounds (ui.npz roam box 171..327 x 143..173).
ROAM_TAB_POINT = (244, 160)
REST_ACTIONS = {
    PAGE_ACTIVITY: BACK,
    PAGE_MAIL: BACK,
    PAGE_ESTATE: BACK,
    PAGE_ESTATE_CITY: BACK,
    PAGE_ESTATE_MENU: BACK,
}
PASS_TAB_NAMES = {PAGE_PASS_TASKS: "Chronicle", PAGE_PASS_TRACK: "Track"}

ITEM_LEVEL_CODES = ("menu_entry_missing", "key_missing")


class InspectError(Exception):
    """Terminal inspection failure; input must stop immediately."""

    def __init__(self, message, code="error", detail=""):
        super().__init__(message)
        self.code = code
        self.detail = str(detail)


class InspectSession(TaskRewardsSession):
    """Task session whose foreground check never waits for a paused task.

    A focus loss must end inspection input immediately instead of waiting in
    the daily task's pause loop for the user to come back.
    """

    def foreground(self):
        try:
            return bool(self.task._is_foreground())
        except Exception:
            return False


def _map_estate_point(point):
    """Map a 1920x1080 estate reference point to the 1280x720 click frame."""
    x, y = point
    return round(float(x) * WIDTH / REF_WIDTH), round(float(y) * HEIGHT / REF_HEIGHT)


class InspectRunner:
    """One read-only inspection pass over a session and a set of readers."""

    def __init__(
        self,
        session,
        *,
        rewards=None,
        extras=None,
        estate=None,
        directory=REPORT_DIR,
        navigation_timeout=12.0,
        step_timeout=8.0,
        read_timeout=4.0,
        unknown_grace=1.0,
        poll=0.25,
        settle_timeout=2.5,
        clock=None,
        wall_clock=None,
        run_id=None,
        keep=30,
    ):
        self.session = session
        task = getattr(session, "task", None)
        self.rewards = rewards if rewards is not None else RewardsReader(task=task)
        self.extras = extras if extras is not None else DailyExtrasReader(task=task)
        self.estate = estate if estate is not None else EstateReader(task=task)
        self.directory = Path(directory) if directory is not None else None
        self.navigation_timeout = float(navigation_timeout)
        self.step_timeout = float(step_timeout)
        self.read_timeout = float(read_timeout)
        self.unknown_grace = float(unknown_grace)
        self.poll = float(poll)
        self.settle_timeout = float(settle_timeout)
        self._now = clock or time.monotonic
        self._wall_now = wall_clock or datetime.now
        self.run_id = run_id or uuid.uuid4().hex[:8]
        self.keep = keep
        self._last_frame = None
        self._evidence_frame = None
        self._last_page = PAGE_UNKNOWN

    # -- low-level guarded input and capture -------------------------------

    def _guard(self):
        if self.session.stopped():
            raise InspectError("The task was stopped; no further input was sent.", "stopped")
        if not self.session.foreground():
            raise InspectError(
                "The game window lost focus or was paused; no further input was sent.",
                "focus_lost",
            )
        ready = getattr(self.session, "input_ready", None)
        if callable(ready):
            try:
                decision = ready()
            except Exception as error:
                if is_task_cancel(error):
                    raise
                raise InspectError(
                    "The input guard failed; no further input was sent.",
                    "input_refused",
                    type(error).__name__,
                )
            try:
                ok, code, detail = decision
            except (TypeError, ValueError):
                raise InspectError(
                    "The input guard returned an unexpected decision; no further input was sent.",
                    "input_refused",
                )
            if not ok:
                code_text = str(code or "")
                if "stop" in code_text:
                    mapped = "stopped"
                    message = "The task was stopped; no further input was sent."
                elif "foreground" in code_text or "focus" in code_text:
                    mapped = "focus_lost"
                    message = "The game window lost focus; no further input was sent."
                else:
                    mapped = "input_refused"
                    message = "Input was refused by the guard; no further input was sent."
                raise InspectError(message, mapped, f"{code_text}: {detail}".strip(": "))

    def _guard_decision(self):
        try:
            self._guard()
        except InspectError as error:
            return False, error.code, error.detail or str(error)
        return True, "", ""

    def _input_error(self, error):
        code = str(getattr(error, "code", "") or "")
        lowered = code.lower()
        if "stop" in lowered:
            return InspectError(
                "The task was stopped; no further input was sent.", "stopped", str(error),
            )
        if "foreground" in lowered or "focus" in lowered or "paused" in lowered:
            return InspectError(
                "The game window lost focus or was paused; no further input was sent.",
                "focus_lost", str(error),
            )
        return InspectError(
            "Input was refused or failed; no further input was sent.", "input_refused", str(error),
        )

    def _click(self, x, y):
        self._guard()
        try:
            self.session.click(x, y)
        except Exception as error:
            if is_task_cancel(error):
                raise
            raise self._input_error(error)
        self._guard()

    def _press(self, key):
        self._guard()
        try:
            self.session.press(key)
        except Exception as error:
            if is_task_cancel(error):
                raise
            raise self._input_error(error)
        self._guard()

    def _sleep(self, seconds):
        try:
            self.session.sleep(seconds)
        except Exception as error:
            if is_task_cancel(error):
                raise
            raise InspectError(
                "Waiting was interrupted; no further input was sent.", "error", str(error),
            )

    def _capture(self):
        try:
            raw = self.session.capture()
        except Exception as error:
            if is_task_cancel(error):
                raise
            raise InspectError(
                "Frame capture failed; no further input was sent.",
                "capture_error", type(error).__name__,
            )
        setter = getattr(self.session, "set_frame_geometry", None)
        if raw is not None and callable(setter):
            try:
                setter(geometry_of(raw))
            except Exception:
                pass
        try:
            image = normalize_frame(raw)
        except Exception as error:
            if is_task_cancel(error):
                raise
            raise InspectError(
                "The captured frame is not a supported 16:9 game client; no further input was sent.",
                "capture_error", str(error),
            )
        if image is None:
            raise InspectError(
                "The captured frame is not a supported 16:9 game client; no further input was sent.",
                "capture_error",
            )
        if callable(setter):
            try:
                setter(geometry_of(image))
            except Exception:
                pass
        self._last_frame = image
        return image

    # -- page recognition ---------------------------------------------------

    def _classify(self, image):
        """Return the page id for a normalized frame; never raises for OCR."""
        # Remember the last frame the classifier saw so a failure during
        # navigation can still attach the screen it stopped on as evidence.
        self._last_frame = image
        try:
            scene = self.rewards.scene(image)
            if scene:
                return scene
            g = gray(image)
            if self.rewards.world(g):
                return PAGE_WORLD
            if self.rewards.is_menu(g):
                return PAGE_MENU
            if self.extras.activity(image) is not None:
                return PAGE_ACTIVITY
            if self.extras.mail(image) is not None:
                return PAGE_MAIL
            reading = self.estate.read(frame=image)
            page = getattr(getattr(reading, "view", None), "page", None)
            return {
                ESTATE: PAGE_ESTATE,
                CITY: PAGE_ESTATE_CITY,
                ESTATE_MENU: PAGE_ESTATE_MENU,
                HOME: PAGE_WORLD,
                REPORT: PAGE_ESTATE_REPORT,
            }.get(page, PAGE_UNKNOWN)
        except Exception as error:
            if is_task_cancel(error):
                raise
            return PAGE_UNKNOWN

    def _nav_page(self, image):
        page = self._classify(image)
        if page == PAGE_GOT:
            # A confirmation overlay must never be dismissed by inspection.
            page = PAGE_UNKNOWN
        return PageObservation(page or NAV_UNKNOWN)

    def _snapshot(self):
        self._guard()
        image = self._capture()
        page = self._classify(image)
        self._last_page = page
        return page, image

    def _nav_failure(self, result):
        reason = str(getattr(result, "reason", "") or "navigation_failed")
        detail = str(getattr(result, "detail", "") or "")
        end_page = str(getattr(result, "end_page", "") or PAGE_UNKNOWN) or "unknown"
        if reason == "foreground":
            reason = "focus_lost"
        messages = {
            "stopped": "The task was stopped; no further input was sent.",
            "focus_lost": "The game window lost focus or was paused; no further input was sent.",
            "unrecognized_page": (
                f"Stopped on an unrecognized page during navigation (last page: {end_page}); "
                "no further input was sent."
            ),
            "unsupported_page": (
                f"Stopped on a page without a safe back action ({end_page}); "
                "no further input was sent."
            ),
            "no_progress": (
                f"Navigation made no progress on page '{end_page}'; no further input was sent."
            ),
            "timeout": f"Navigation timed out on page '{end_page}'; no further input was sent.",
            "capture_error": "Frame capture failed during navigation; no further input was sent.",
            "classifier_error": "Page recognition failed during navigation; no further input was sent.",
        }
        message = messages.get(
            reason, f"Navigation failed ({reason}: {detail}); no further input was sent.",
        )
        return InspectError(message, reason, detail or end_page)

    def _rest_state(self):
        """Return to the main screen and return the current resting page and frame."""
        result = return_home(
            session=self.session,
            classify=self._nav_page,
            actions=REST_ACTIONS,
            guard=self._guard_decision,
            clock=self._now,
            sleep=self._sleep,
            timeout=self.navigation_timeout,
            poll=self.poll,
            unrecognized_grace=self.unknown_grace,
        )
        if not result.returned_home:
            raise self._nav_failure(result)
        page, image = self._snapshot()
        if page not in REST_PAGES:
            raise InspectError(
                f"The screen changed after returning to the main screen (page: {page or 'unknown'}); "
                "no further input was sent.",
                "unexpected_page",
            )
        return page, image

    def _await_page(self, pages, timeout, what, tolerate=(), grace=None):
        """Wait for one of ``pages``; tolerate the old page while a transition settles."""
        pages = set(pages)
        tolerate = set(tolerate)
        grace = self.unknown_grace if grace is None else float(grace)
        deadline = self._now() + float(timeout)
        unknown_since = None
        last = PAGE_UNKNOWN
        while True:
            self._guard()
            image = self._capture()
            page = self._classify(image)
            self._last_page = page
            last = page
            if page in pages:
                return page, image
            if page == PAGE_GOT:
                raise InspectError(
                    "A confirmation or reward overlay appeared; it was left untouched and no "
                    "further input was sent.",
                    "confirmation_overlay",
                )
            if page == PAGE_UNKNOWN:
                if unknown_since is None:
                    unknown_since = self._now()
                if self._now() - unknown_since >= grace:
                    raise InspectError(
                        f"Stopped on an unrecognized page while trying to {what}; "
                        "no further input was sent.",
                        "unrecognized_page",
                    )
            else:
                unknown_since = None
                if page not in tolerate:
                    raise InspectError(
                        f"Unexpected page '{page}' while trying to {what}; "
                        "no further input was sent.",
                        "unexpected_page",
                        page,
                    )
            if self._now() >= deadline:
                raise InspectError(
                    f"Timed out waiting to {what} (last page: {last or 'unknown'}); "
                    "no further input was sent.",
                    "timeout",
                    last,
                )
            self._sleep(self.poll)

    def _read_stable(self, read_fn):
        """Read a status from consecutive frames until it stops changing.

        Returns ``(True, value, "")`` when stable, or ``(False, None, reason)``
        when the page is not visible, the reading is rejected, or the reading
        never becomes stable.  Callers never send input inside this helper.
        """
        failed = 0
        last = ""
        deadline = self._now() + self.read_timeout
        while True:
            self._guard()
            image = self._capture()
            self._last_frame = image
            try:
                value = read_fn(image)
            except Exception as error:
                if is_task_cancel(error):
                    raise
                return False, None, f"Screen reading failed ({type(error).__name__}: {error})"
            if value is None:
                return False, None, UNKNOWN_REASON
            if value == last:
                return True, value, ""
            last = value
            if self._now() >= deadline:
                return False, None, (
                    "Status did not stabilize between consecutive frames; "
                    "screen reading only, nothing was claimed."
                )
            self._sleep(self.poll)

    # -- item status readers (never send input) -----------------------------

    def _activity_status(self, image):
        snapshot = self.extras.activity(image)
        if snapshot is None:
            return None
        kind = getattr(snapshot, "kind", "")
        if kind == "ready":
            return CLAIMABLE
        if kind == "done":
            return CLAIMED
        return UNKNOWN

    def _mail_status(self, image):
        snapshot = self.extras.mail(image)
        if snapshot is None:
            return None
        kind = getattr(snapshot, "kind", "")
        if kind == "ready":
            return CLAIMABLE
        if kind == "done":
            return CLAIMED
        if kind == "unknown":
            return UNKNOWN
        return None

    def _pass_status(self, image, tab):
        dot = self.rewards.pass_reward(image, tab)
        if dot is None:
            return None
        if not dot:
            return CLAIMED
        return CLAIMABLE

    def _plan_status(self, image):
        marks = self.rewards.stage_rewards(image)
        if marks is None:
            return None
        return CLAIMABLE if marks else CLAIMED

    def _estate_status(self, image):
        reading = self.estate.read(frame=image)
        view = getattr(reading, "view", None)
        if getattr(view, "page", None) != ESTATE:
            return None
        if getattr(view, "conflict", False):
            return UNKNOWN
        if getattr(view, "ready", False):
            return CLAIMABLE
        if not getattr(view, "available", False) and getattr(view, "cooldown", None) is not None:
            return CLAIMED
        return UNKNOWN

    # -- navigation to each item -------------------------------------------

    def _open_menu(self):
        page, image = self._rest_state()
        if page == PAGE_MENU:
            return image
        key = keybindings.key_for("back")
        if not key:
            raise InspectError("The back key is not configured.", "key_missing")
        for _ in range(2):
            self._press(key)
            self._sleep(0.55)
            try:
                page, image = self._await_page(
                    {PAGE_MENU}, min(self.step_timeout, self.settle_timeout),
                    "open the main menu", tolerate={PAGE_WORLD},
                )
                return image
            except InspectError as error:
                if error.code != "timeout":
                    raise
        raise InspectError(
            "The main menu did not open after pressing the back key; no further input was sent.",
            "menu_not_opened",
        )

    def _open_from_menu(self, image, entry, target_page, what):
        point = self.extras.menu_entry(image, entry)
        if point is None:
            raise InspectError(
                f"The main menu is open but the '{entry}' entry was not found unambiguously.",
                "menu_entry_missing",
            )
        self._click(*point)
        self._sleep(0.45)
        return self._await_page(
            {target_page}, self.step_timeout, what, tolerate={PAGE_MENU},
        )

    def _open_activity(self):
        page, image = self._rest_state()
        if page == PAGE_WORLD:
            key = keybindings.key_for("activity")
            if not key:
                raise InspectError("The activity shortcut key is not configured.", "key_missing")
            self._press(key)
            self._sleep(0.6)
            return self._await_page(
                {PAGE_ACTIVITY}, self.step_timeout, "open the sign-in/events hub",
                tolerate={PAGE_WORLD},
            )
        return self._open_from_menu(
            image, "activity", PAGE_ACTIVITY, "open the sign-in/events hub",
        )

    def _visit_activity(self, items):
        _, image = self._open_activity()
        ok, value, reason = self._read_stable(self._activity_status)
        self._record(items, "sign_in", self._item_status(ok, value, reason), reason)
        self._rest_state()

    def _visit_mail(self, items):
        page, image = self._rest_state()
        if page == PAGE_WORLD:
            image = self._open_menu()
        page, image = self._open_from_menu(
            image, "mail", PAGE_MAIL, "open the mailbox",
        )
        ok, value, reason = self._read_stable(self._mail_status)
        self._record(items, "mail", self._item_status(ok, value, reason), reason)
        self._rest_state()

    def _open_roam(self):
        page, image = self._rest_state()
        if page == PAGE_ROAM:
            return PAGE_ROAM, image
        if page == PAGE_MENU:
            back = keybindings.key_for("back")
            if not back:
                raise InspectError("The back key is not configured.", "key_missing")
            self._press(back)
            self._sleep(0.55)
            page, image = self._await_page(
                {PAGE_WORLD, PAGE_TODO, PAGE_ROAM}, self.settle_timeout,
                "close the main menu", tolerate={PAGE_MENU},
            )
            if page == PAGE_ROAM:
                return PAGE_ROAM, image
        key = keybindings.key_for("training_panel")
        if not key:
            raise InspectError("The training shortcut key is not configured.", "key_missing")
        for _ in range(2):
            if page == PAGE_WORLD:
                self._press(key)
                self._sleep(0.6)
                page, image = self._await_page(
                    {PAGE_TODO, PAGE_ROAM}, self.step_timeout, "open the training panel",
                    tolerate={PAGE_WORLD},
                )
            elif page == PAGE_TODO:
                # Pressing training_panel opens 待办事项 -> 历练; switch to the
                # left-most 城中漫游 tab by clicking it instead of re-pressing.
                self._click(*ROAM_TAB_POINT)
                self._sleep(0.45)
                page, image = self._await_page(
                    {PAGE_ROAM}, self.step_timeout, "switch to City Roam",
                    tolerate={PAGE_TODO},
                )
            else:
                raise InspectError(
                    f"Unexpected page '{page}' before opening City Roam; "
                    "no further input was sent.",
                    "unexpected_page", page,
                )
            if page == PAGE_ROAM:
                return PAGE_ROAM, image
        raise InspectError(
            "City Roam did not open from the training panel; no further input was sent.",
            "unexpected_page", page,
        )

    def _visit_daily_reward(self, items):
        self._open_roam()
        ok, value, reason = self._read_stable(self._activity_step_status)
        self._record(items, "daily_reward", self._item_status(ok, value, reason), reason)
        self._rest_state()

    def _activity_step_status(self, image):
        marks = self.rewards.milestone(image)
        if marks is None:
            return None
        return CLAIMABLE if marks else CLAIMED

    def _visit_pass(self, items):
        page, image = self._rest_state()
        if page == PAGE_WORLD:
            image = self._open_menu()
        point = self.rewards.menu_point(gray(image), "pass")
        if point is None:
            raise InspectError(
                "The main menu is open but the 'pass' entry was not found unambiguously.",
                "menu_entry_missing",
            )
        self._click(*point)
        self._sleep(0.45)
        page, image = self._await_page(
            {PAGE_PASS_TASKS, PAGE_PASS_TRACK, PAGE_PASS_UP}, self.step_timeout,
            "open the Detective Pass", tolerate={PAGE_MENU},
        )
        if page == PAGE_PASS_UP:
            key = keybindings.key_for("back")
            if not key:
                raise InspectError("The back key is not configured.", "key_missing")
            self._press(key)
            self._sleep(0.5)
            page, image = self._await_page(
                set(PASS_TABS), self.step_timeout, "show the Detective Pass tabs",
                tolerate={PAGE_PASS_UP},
            )
        for tab in PASS_TABS:
            if page != tab:
                previous_tab = page
                # Like daily_rewards._pass_page, the pass artwork can render
                # before tab switching responds; retry once while still safely
                # on the previous tab (abort immediately on any other error).
                for attempt in range(2):
                    self._click(*PASS_TAB_POINTS[tab])
                    self._sleep(0.45)
                    wait_seconds = (
                        min(self.step_timeout, 2.0)
                        if attempt == 0
                        else self.step_timeout
                    )
                    try:
                        page, image = self._await_page(
                            {tab}, wait_seconds, f"open the {PASS_TAB_NAMES[tab]} pass tab",
                            tolerate={previous_tab, tab},
                        )
                        break
                    except InspectError as error:
                        if error.code != "timeout" or attempt == 1:
                            raise
                        page = previous_tab
            ok, value, reason = self._read_stable(lambda frame, t=tab: self._pass_status(frame, t))
            self._record(items, tab, self._item_status(ok, value, reason), reason)
        self._rest_state()

    def _visit_stage_plan(self, items):
        page, image = self._rest_state()
        if page == PAGE_WORLD:
            image = self._open_menu()
        point = self.rewards.menu_point(gray(image), "plan")
        if point is None:
            raise InspectError(
                "The main menu is open but the 'plan' entry was not found unambiguously.",
                "menu_entry_missing",
            )
        self._click(*point)
        self._sleep(0.45)
        page, image = self._await_page(
            {PAGE_PLAN}, self.step_timeout, "open the Stage Plan", tolerate={PAGE_MENU},
        )
        ok, value, reason = self._read_stable(self._plan_status)
        self._record(items, "stage_plan", self._item_status(ok, value, reason), reason)
        self._rest_state()

    def _visit_estate(self, items):
        image = self._open_menu()
        reading = self.estate.read(frame=image)
        view = getattr(reading, "view", None)
        page = getattr(view, "page", None)
        if page == ESTATE:
            pass
        elif page in (CITY, ESTATE_MENU):
            entry = "地产" if page == CITY else "城中动向"
            point = (getattr(reading, "buttons", None) or {}).get(entry)
            if point is None:
                raise InspectError(
                    f"The City Trends page is open but the '{entry}' entry was not found.",
                    "menu_entry_missing",
                )
            self._click(*_map_estate_point(point))
            self._sleep(0.45)
            if page == ESTATE_MENU:
                page, image = self._await_page(
                    {PAGE_ESTATE_CITY}, self.step_timeout, "open City Trends",
                    tolerate={PAGE_MENU, PAGE_ESTATE_MENU},
                )
                reading = self.estate.read(frame=image)
                point = (getattr(reading, "buttons", None) or {}).get("地产")
                if point is None:
                    raise InspectError(
                        "The City Trends page is open but the '地产' entry was not found.",
                        "menu_entry_missing",
                    )
                self._click(*_map_estate_point(point))
                self._sleep(0.45)
            page, image = self._await_page(
                {PAGE_ESTATE}, self.step_timeout, "open City Estate",
                tolerate={PAGE_ESTATE_CITY, PAGE_ESTATE_MENU},
            )
        else:
            raise InspectError(
                "The main menu is open but the City Trends / City Estate entry was not found "
                "unambiguously; it could not be recognized from the main menu and no further "
                "input was sent to that entry.",
                "menu_entry_missing",
            )
        ok, value, reason = self._read_stable(self._estate_status)
        self._record(items, "estate_income", self._item_status(ok, value, reason), reason)
        self._rest_state()

    # -- report assembly -----------------------------------------------------

    def _item_status(self, ok, value, reason):
        if not ok or value not in (CLAIMED, CLAIMABLE, UNKNOWN):
            return UNKNOWN
        return value

    def _record(self, items, key, status, reason):
        if status not in (CLAIMED, CLAIMABLE, UNKNOWN):
            status = UNKNOWN
        if status != UNKNOWN:
            reason = ""
        elif not reason:
            reason = UNKNOWN_REASON
        if status == UNKNOWN and self._evidence_frame is None:
            # Keep the exact frame that produced the first unknown reading.
            self._evidence_frame = self._last_frame
        items.append({
            "key": key,
            "label": ITEM_LABELS[key],
            "status": status,
            "reason": reason,
        })

    def _visit(self, items, notes, fn, keys):
        """Run one item visit; a missing entry/key only marks its items unknown."""
        before = len(items)
        try:
            fn(items)
        except InspectError as error:
            if error.code not in ITEM_LEVEL_CODES:
                raise
            for key in keys:
                if not any(item["key"] == key for item in items[before:]):
                    self._record(items, key, UNKNOWN, str(error))
            notes.append(f"{', '.join(keys)}: {error}")

    def _build_report(self, items, notes, outcome, message, detail):
        checked = {item["key"] for item in items}
        unknown_reasons = [
            {"key": item["key"], "reason": item["reason"]}
            for item in items if item["status"] == UNKNOWN
        ]
        not_checked = [
            {"key": key, "label": ITEM_LABELS[key]} for key in ITEM_KEYS if key not in checked
        ]
        return {
            "schema": SCHEMA,
            "task": "AutoInspectTask",
            "run_id": self.run_id,
            "started_at": self._started_at.isoformat(timespec="seconds"),
            "finished_at": self._finished_at.isoformat(timespec="seconds"),
            "duration_seconds": round(self._finished_mono - self._started_mono, 2),
            "outcome": outcome,
            "message": message,
            "detail": detail,
            "items": list(items),
            "unknown_reasons": unknown_reasons,
            "not_checked": not_checked,
            "evidence_file": "",
            "report_file": "",
            "notes": list(NOTES) + list(notes),
        }

    def _save_evidence(self, report, notes):
        outcome = report["outcome"]
        if outcome == "completed":
            frame = self._evidence_frame if self._evidence_frame is not None else self._last_frame
        else:
            # For an aborted run the frame the run stopped on is the evidence.
            frame = self._last_frame if self._last_frame is not None else self._evidence_frame
        if self.directory is None or frame is None:
            return
        has_unknown = any(item["status"] == UNKNOWN for item in report["items"])
        if outcome == "completed" and not has_unknown:
            return
        name = f"inspect-{self.run_id}-evidence.png"
        try:
            from src.image_io import safe_imwrite

            self.directory.mkdir(parents=True, exist_ok=True)
            target = self.directory / name
            if safe_imwrite(target, frame):
                report["evidence_file"] = name
            else:
                notes.append("The evidence screenshot could not be written.")
        except Exception as error:
            notes.append(f"The evidence screenshot could not be saved ({type(error).__name__}).")

    def run(self):
        """Inspect all items, always returning a report; never re-raise task stops."""
        self._started_mono = self._now()
        self._started_at = self._wall_now()
        self._last_frame = None
        self._evidence_frame = None
        self._last_page = PAGE_UNKNOWN
        items = []
        notes = []
        outcome = "completed"
        message = ""
        detail = ""
        visits = (
            (self._visit_activity, ("sign_in",)),
            (self._visit_mail, ("mail",)),
            (self._visit_daily_reward, ("daily_reward",)),
            (self._visit_pass, PASS_KEYS),
            (self._visit_stage_plan, ("stage_plan",)),
            (self._visit_estate, ("estate_income",)),
        )
        try:
            for fn, keys in visits:
                self._visit(items, notes, fn, keys)
        except InspectError as error:
            outcome = error.code or "error"
            message = str(error)
            detail = error.detail or ""
        except Exception as error:
            if is_task_cancel(error):
                outcome = "stopped"
                message = "The task was stopped; no further input was sent."
                detail = type(error).__name__
            else:
                outcome = "error"
                message = f"The inspection stopped after an unexpected error ({type(error).__name__})."
                detail = str(error)
        self._finished_mono = self._now()
        self._finished_at = self._wall_now()
        report = self._build_report(items, notes, outcome, message, detail)
        self._save_evidence(report, report["notes"])
        if self.directory is not None:
            try:
                filename = report_filename(self._started_at, self.run_id)
                report["report_file"] = filename
                target = write_report(report, self.directory, filename=filename, keep=self.keep)
                report["report_path"] = str(target)
            except Exception as error:
                report["report_file"] = ""
                report["notes"].append(f"The report could not be saved ({type(error).__name__}: {error}).")
        return report
