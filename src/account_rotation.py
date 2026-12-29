"""Run the optional account rotation on the real login screen.

The decision logic lives in :mod:`src.account_switch`; this module is the thin
"eyes and hands" layer between it and a live ok-script task.  It reads the
login screen through the task's own OCR, matches an account by the masked phone
number the game already shows (``138****5678``), and clicks only a box whose
text it actually recognised.  Anything it cannot read is reported as
:data:`~src.account_switch.UNKNOWN`, which stops the rotation.

Anchors are format based on purpose: the module never guesses a layout.  It
looks for a phone mask anywhere on the login screen, for a confirmation button
inside one relative region, and for the UID inside the calibrated bottom-left
region that the screenshot masker already uses.  Missing text therefore means
"stop", never "probably this other account".
"""

from __future__ import annotations

from pathlib import Path
import re
import time

from ok import Logger

from src.account_schedule import epoch_seconds, rotation_due
from src.account_storage import (
    PROGRESS_FILENAME,
    RotationProgressStore,
    default_account_root,
    set_active_account,
    storage_key,
)
from src.click_timing import click_task_relative
from src.account_switch import (
    AGREEMENT,
    CAPTCHA,
    CLICK_ACCOUNT,
    CONFIRM_DIALOG,
    CONFIRM_SWITCH,
    DONE,
    ROTATION_ACTIVE,
    ROTATION_HALT,
    ROTATION_IDLE,
    SAVED_LIST,
    UNKNOWN,
    WORLD,
    RotationDriver,
    RotationSession,
    ScreenObservation,
    UnavailableLedger,
)
from src.accounts import AccountBook, AccountEntry, AccountError, AccountState, apply_account
from src.pending_charges import default_ledger

logger = Logger.get_logger(__name__)

#: Confirmation button region, relative to the frame.  Wide on purpose: the
#: dialog is centred, so a wide band covers every resolution we support.
CONFIRM_REGION = (0.20, 0.35, 0.80, 0.95)

#: UID region, identical to ``screenshot_diagnostic.MASK_PRESETS["uid"]``.
UID_REGION = (0.020, 0.969, 0.110, 0.998)

OCR_THRESHOLD = 0.80

#: A masked phone number as the saved-login list prints it.
PHONE_MASK_RE = re.compile(r"(\d{3})\s*[*＊·•]{2,8}\s*(\d{4})")
#: The masked or plain UID the open world prints in the bottom-left corner.
UID_RE = re.compile(r"(?i)uid\s*[:\uff1a]?\s*(\d[\d*＊]{3,})")

AGREEMENT_WORDS = (
    "同意", "用户协议", "隐私政策", "服务协议", "agree", "terms of service", "privacy",
)
CAPTCHA_WORDS = ("验证码", "滑块", "拖动", "captcha", "verification code", "slide to verify")
CONFIRM_WORDS = ("确认", "确定", "切换", "继续", "confirm", "switch", "continue", "ok")


def _texts(task, region, *, threshold=OCR_THRESHOLD):
    """OCR one relative region and return ``[(text, box), ...]``."""
    x1, y1, x2, y2 = region
    try:
        boxes = task.ocr(x=x1, y=y1, to_x=x2, to_y=y2, threshold=threshold) or ()
    except Exception as error:  # noqa: BLE001 - a failed read is an unknown screen
        logger.warning(f"account rotation: OCR failed: {error}")
        return []
    found = []
    for box in boxes:
        text = str(getattr(box, "name", "") or "").strip()
        if text:
            found.append((text, box))
    return found


def _lower_join(texts):
    return " ".join(text.lower() for text, _ in texts)


def _phone_pair(text):
    """Return ``(prefix, suffix)`` for the first phone mask in ``text``."""
    match = PHONE_MASK_RE.search(text)
    if match is None:
        return None
    return match.group(1), match.group(2)


def mask_of(entry: AccountEntry) -> str:
    """The masked phone form of one entry, as the login list prints it."""
    return f"{entry.phone_prefix}****{entry.phone_suffix}"


def find_account_box(texts, entry: AccountEntry):
    """Return the box printing ``entry``'s masked phone, or ``None``."""
    wanted = (entry.phone_prefix, entry.phone_suffix)
    for text, box in texts:
        if _phone_pair(text) == wanted:
            return box
    return None


def find_confirm_box(texts):
    """Return the first box that reads like a confirmation button."""
    for text, box in texts:
        lowered = text.lower()
        if any(word in lowered for word in CONFIRM_WORDS):
            return box
    return None


def read_uid_text(texts) -> str:
    """Return the masked UID printed in the UID region, or ``""``."""
    for text, _ in texts:
        match = UID_RE.search(text)
        if match is not None:
            return match.group(1)
    return ""


def observe(task) -> ScreenObservation:
    """Read one frame of the login screen into a :class:`ScreenObservation`."""
    # The open world is checked first: it is the only screen that proves which
    # account the game actually entered.
    uid_texts = _texts(task, UID_REGION)
    uid = read_uid_text(uid_texts)
    if uid:
        return ScreenObservation(WORLD, (), uid)

    # The confirmation dialog and the saved-login list share the frame, so scan
    # the whole frame once for the agreement/captcha markers that must stop us.
    screen = _texts(task, (0.0, 0.0, 1.0, 1.0))
    lowered = _lower_join(screen)
    if any(word in lowered for word in CAPTCHA_WORDS):
        # A captcha can appear above the dialog; prefer the explicit stop.
        return ScreenObservation(CAPTCHA)
    if any(word in lowered for word in AGREEMENT_WORDS):
        return ScreenObservation(AGREEMENT)

    confirm_boxes = [
        box
        for text, box in _texts(task, CONFIRM_REGION)
        if any(word in text.lower() for word in CONFIRM_WORDS)
    ]
    if len(confirm_boxes) > 1:
        # Two buttons read like a confirmation; guessing would click the wrong
        # one, so the frame stays unknown and the rotation stops.
        return ScreenObservation(UNKNOWN, note="multiple confirm candidates")
    if confirm_boxes:
        return ScreenObservation(CONFIRM_DIALOG)

    phones = tuple(pair for pair in (_phone_pair(text) for text, _ in screen) if pair)
    if phones:
        return ScreenObservation(SAVED_LIST, phones)
    return ScreenObservation(UNKNOWN)


def _click_box(task, box, *, what):
    """Click the centre of one recognised box; report whether input was sent."""
    try:
        x = box.x + max(1, box.width) / 2
        y = box.y + max(1, box.height) / 2
        check = getattr(task, "_input_guard_check", None)
        sent = click_task_relative(
            task,
            x / max(1, task.width),
            y / max(1, task.height),
            recheck=check if callable(check) else None,
        )
    except Exception as error:  # noqa: BLE001 - a refused input stops the rotation
        logger.warning(f"account rotation: could not click {what}: {error}")
        return False
    if not sent:
        logger.warning(f"account rotation: input guard refused click on {what}")
        return False
    logger.info(f"account rotation: clicked {what}")
    return True


def make_driver(task, session, *, observe_fn=observe):
    """Build a :class:`RotationDriver` bound to one live task."""

    def click_account(entry):
        texts = _texts(task, (0.0, 0.0, 1.0, 1.0))
        matches = [
            box for text, box in texts if _phone_pair(text) == (entry.phone_prefix, entry.phone_suffix)
        ]
        if len(matches) != 1:
            if len(matches) > 1:
                logger.warning(
                    f"account rotation: {entry.phone} appears on {len(matches)} rows; not clicking"
                )
            return False
        return _click_box(task, matches[0], what=f"登录列表里的 {entry.phone}")

    def confirm(entry):
        box = find_confirm_box(_texts(task, CONFIRM_REGION))
        if box is None:
            return False
        return _click_box(task, box, what="切换确认")

    return RotationDriver(
        session,
        observe=lambda: observe_fn(task),
        click_account=click_account,
        confirm=confirm,
    )


def apply_to_tasks(executor, entry: AccountEntry):
    """Write the account metadata into every task config that declares it.

    Only tasks that already carry the account keys are touched, so this never
    invents a setting and never fails on a version without the profile or goal
    features.
    """
    written = []
    get_tasks = getattr(executor, "get_all_tasks", None)
    if not callable(get_tasks):
        return written
    for task in get_tasks() or ():
        config = getattr(task, "config", None)
        if not isinstance(config, dict):
            continue
        try:
            keys = apply_account(config, entry)
        except Exception as error:  # noqa: BLE001 - reported to the caller
            raise AccountError(f"写入任务 {getattr(task, 'name', task)} 的账号配置失败：{error}") from error
        if not keys:
            continue
        written.append(task)
    logger.info(f"account rotation: applied {entry.label} to {len(written)} task(s)")
    return written


class LoginRotation:
    """One rotation attempt spread across successive login-screen frames.

    A saved-login switch spans several screens, so each call advances the state
    machine by exactly one frame.  ``done`` means the switch was verified and
    the account metadata was written; after that the caller returns to the
    normal login click.  A stop is remembered so the same login screen is not
    retried in a loop.
    """

    def __init__(self, state: AccountState, *, ledger=None, book=None,
                 start_key: str = "", progress_store=None, active_root=None,
                 clock=None):
        self.state = state
        self.session = RotationSession(state, ledger=ledger, start_key=start_key)
        self.book = book
        self.driver = None
        self.decision = None
        self.done = False
        self.last_stop = ""
        self.progress_store = progress_store
        self.active_root = active_root
        self._clock = clock or time.time
        self._schedule_enabled = bool(state.schedule.enabled)
        self._started_at = time.monotonic()

    @classmethod
    def from_disk(cls, *, book=None, now=None, progress_store=None, active_root=None):
        """Load the rotation state from ``accounts.json``; ``None`` when disabled.

        With a timed schedule this returns ``None`` until a slot is due and,
        on first observation without prior history, only records the schedule
        baseline.  The target account is the one after the previously rotated
        account key, wrapping around the configured order.
        """
        book = book or AccountBook()
        state = book.load()
        if not state.enabled or not state.entries:
            return None
        allowed, reason = state.server.rotation_policy()
        if not allowed:
            logger.info(f"account rotation paused: {reason}")
            return None
        if active_root is None:
            book_path = getattr(book, "path", None)
            root = Path(book_path).parent / "account_data" if book_path else default_account_root()
        else:
            root = Path(active_root)
        store = progress_store or RotationProgressStore(root / PROGRESS_FILENAME)
        if now is not None:
            now_ts = float(epoch_seconds(now))
            clock = lambda: now_ts
        else:
            clock = time.time
        start_key = ""
        if state.schedule.enabled:
            progress = store.load()
            now_ts = float(epoch_seconds(now))
            if not progress.has_anchor:
                try:
                    store.save(progress.with_armed(now_ts))
                except Exception as error:  # noqa: BLE001 - without a baseline no schedule can run
                    logger.warning(f"account rotation: could not arm schedule: {error}")
                    return None
                return None
            if not rotation_due(state.schedule, state.server, now_ts,
                                progress.last_triggered_ts, progress.armed_ts):
                return None
            start_key = progress.last_key
        try:
            ledger = default_ledger()
        except Exception as error:  # noqa: BLE001 - an unreadable ledger blocks every switch
            logger.warning(f"account rotation: ledger unavailable: {error}")
            ledger = UnavailableLedger()
        return cls(state, ledger=ledger, book=book, start_key=start_key,
                   progress_store=store, active_root=root, clock=clock)

    def advance(self, task) -> str:
        """Advance one frame and report what the caller may do with it.

        Returns :data:`ROTATION_ACTIVE` while the switch owns the frame,
        :data:`ROTATION_IDLE` once it has finished (or when there is nothing to
        do), and :data:`ROTATION_HALT` after a stop — a halted rotation must not
        be followed by the normal login click, because the review contract is
        that a failed switch sends no further input.
        """
        if self.last_stop:
            return ROTATION_HALT
        if self.done:
            return ROTATION_IDLE
        if self.driver is None:
            self.driver = make_driver(task, self.session)
        self.decision = self.driver.advance()
        if self.decision.stopped:
            self.last_stop = self.decision.reason
            logger.warning(f"account rotation stopped: {self.decision.reason}")
            return ROTATION_HALT
        if self.decision.action != DONE:
            return ROTATION_ACTIVE
        # Verified switch: write the owner metadata before any task starts.
        entry = self.decision.entry
        try:
            applied = apply_to_tasks(getattr(task, "executor", None), entry)
        except Exception as error:  # noqa: BLE001 - never continue with stale metadata
            self.last_stop = f"账号配置写入失败，已停止轮换：{error}"
            logger.warning(f"account rotation stopped: {self.last_stop}")
            return ROTATION_HALT
        if self.progress_store is not None:
            try:
                if self.active_root is not None:
                    set_active_account(entry, root=self.active_root)
                else:
                    set_active_account(entry)
                progress = self.progress_store.load()
                key = storage_key(entry)
                if self._schedule_enabled:
                    progress = progress.with_triggered(key, float(self._clock()))
                else:
                    progress = progress.with_result(key, "ok")
                self.progress_store.save(progress)
            except Exception as error:  # noqa: BLE001 - never continue without isolated data
                self.last_stop = f"账号状态写入失败，已停止轮换：{error}"
                logger.warning(f"account rotation stopped: {self.last_stop}")
                return ROTATION_HALT
        self.done = True
        logger.info(
            f"account rotation done: {self.decision.entry.label} (applied to {len(applied)})"
        )
        return ROTATION_IDLE
