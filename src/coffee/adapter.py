"""ok-script adapter for the Coffee Workshop state machine.

The original desktop script (Gloaming02/silverpalace-auto, MIT) drove Win32
capture and input directly.  This adapter supplies the same foreground-only
behaviour through ok-script's task frame/OCR/input APIs; the state machine and
the calibrated 1920x1080 vision code live in ``engine.py`` and ``vision.py``.
"""
from __future__ import annotations

import threading
import time

import cv2
import numpy as np

from .bill import read_peak_bill
from .engine import CoffeeExit
from .refill import (
    DEFAULT_REFILL_LAYOUT, decide_refill_modal, parse_modal_words,
    parse_refill_receipt,
)
from .reward import normalize_text, read_reward
from src.foreground_session import ForegroundSession, redact_uid
from src.frame_geometry import (
    FrameGeometryError,
    REF_HEIGHT,
    REF_WIDTH,
    client_area,
    resize_reference,
)
from src.compat.ok_script.forced_release import force_release_input
from src.held_inputs import mark_released, register_pause_listener
from src.task_control import is_task_cancel


def reference_frame(frame):
    """Return a BGR 1920x1080 frame, or raise CoffeeExit for unusable input."""
    try:
        client = client_area(frame)
    except FrameGeometryError as error:
        if error.reason == "missing":
            raise CoffeeExit("未捕获到游戏画面，已停止") from None
        if error.reason == "invalid":
            raise CoffeeExit("游戏画面格式无效，已停止") from None
        raise CoffeeExit(
            "请将游戏客户区设为 16:9（咖啡工坊按 1920×1080 标定），已停止"
        ) from None
    return resize_reference(client, interpolation=cv2.INTER_LINEAR)


class CoffeeSession(ForegroundSession):
    """Foreground-only session backed by a running ``BaseTask``."""

    EXIT_ERROR = CoffeeExit
    NOT_FOREGROUND_MESSAGE = "游戏失去焦点或任务已暂停，已停止"
    SCREENSHOT_PREFIX = "coffee"
    _normalize_frame = staticmethod(reference_frame)

    def __init__(self, task):
        super().__init__(task)
        # Logical holds survive a focus/manual pause.  The pause controller
        # releases the real key at once; after resuming we press it again
        # before the engine's next frame, because the engine still believes
        # its long-lived key (for example the heat control) is down.
        self._hold_lock = threading.RLock()
        self._down_keys = {}
        self._physical_down = set()
        self._pause_unregister = register_pause_listener(task, self._on_pause_release)
        # The engine's original session interface uses no-argument methods.
        # Keep the class's static helpers for callers outside a running task,
        # while a real instance uses task timing that freezes on focus pause.
        self.sleep = self._active_sleep
        self.now = self._active_now
        self.refill_layout = DEFAULT_REFILL_LAYOUT

    def _on_pause_release(self):
        """The controller has just released our physical keys via its backend."""
        with self._hold_lock:
            interaction = getattr(getattr(self.task, "executor", None), "interaction", None)
            for name in list(self._physical_down):
                # Also covers a key_down that raced the controller's snapshot.
                try:
                    force_release_input(interaction, "key", self._down_keys.get(name, name))
                except Exception:
                    pass
                mark_released(self.task, "key", self._down_keys.get(name, name))
            self._physical_down.clear()

    def _read_words(self, frame, region):
        x, y, right, bottom = region
        x, y = max(0, int(x)), max(0, int(y))
        right = min(frame.shape[1], int(right))
        bottom = min(frame.shape[0], int(bottom))
        if right <= x or bottom <= y:
            return ()
        crop = cv2.resize(
            frame[y:bottom, x:right, :3], None, fx=2, fy=2,
            interpolation=cv2.INTER_CUBIC,
        )
        crop = np.ascontiguousarray(crop)
        try:
            boxes = self.task.ocr(
                frame=crop, threshold=0.75, log=False, screenshot=False
            ) or ()
        except TypeError:
            boxes = self.task.ocr(frame=crop, threshold=0.75) or ()
        words = []
        for box in boxes:
            raw = getattr(box, "name", None) or getattr(box, "text", "") or ""
            text = normalize_text(raw)
            if text:
                words.append(text)
        return tuple(words)

    def read_reward(self, frame, *, two_buttons=False, expected_cost=None,
                    allow_peak_cost=False):
        """OCR one reward or receipt frame; incomplete reads return ``None``."""
        self._ensure_running()
        if frame is None or getattr(frame, "shape", None) is None:
            return None
        return read_reward(
            frame, lambda region: self._read_words(frame, region),
            two_buttons=two_buttons, expected_cost=expected_cost,
            allow_peak_cost=allow_peak_cost,
        )

    def read_peak_bill(self, frame):
        """OCR one Peak claim bill; unknown or ambiguous fields return ``None``."""
        self._ensure_running()
        if frame is None or getattr(frame, "shape", None) is None:
            return None
        return read_peak_bill(
            frame, lambda region: self._read_words(frame, region)
        )

    def _read_refill_modal(self, frame, layout):
        return parse_modal_words(
            title_words=self._read_words(frame, layout.title_region),
            desc_words=self._read_words(frame, layout.description_region),
            cancel_words=self._read_words(frame, layout.cancel_region),
            confirm_words=self._read_words(frame, layout.confirm_region),
            count_words=self._read_words(frame, layout.inventory_region),
            energy_words=self._read_words(frame, layout.energy_region),
            count_patterns=layout.count_patterns,
        )

    def _abort_refill(self, layout, reason):
        """Cancel an unsafe refill modal, then stop without consuming an item."""
        self.click(*layout.cancel_point)
        self.sleep(0.35)
        try:
            if self._read_refill_modal(self.screen(), layout).screen != "unknown":
                self.press("esc")
                self.sleep(0.35)
        except CoffeeExit:
            raise
        raise CoffeeExit(reason)

    def refill_travel_plan(self, *, reason="", energy_before=None):
        """Drive the 空闲行程补充 modal strictly with 行程计划表 items.

        Every click goes through :meth:`ForegroundSession.click` (standard
        hover/recheck/hold/settle timing).  Unknown text, forbidden items,
        missing stock/energy counts, disabled buttons, ambiguous exchange
        count or missing receipt cancel the modal and stop; no stamina is
        bought and no item other than 行程计划表 is ever confirmed.  The
        layout's OCR regions/points are configurable and require live
        calibration before real-device use.
        """
        self._ensure_running()
        layout = self.refill_layout or DEFAULT_REFILL_LAYOUT
        frame = self.screen()
        view = self._read_refill_modal(frame, layout)
        if view.screen == "unknown":
            raise CoffeeExit(
                f"补体弹窗未确认（{view.reason or '页面未知'}），"
                "未消耗道具并停止"
            )
        action, why = decide_refill_modal(view, energy_before=energy_before)
        if action != "confirm":
            self._abort_refill(
                layout,
                f"补体条件未确认（{why}），已取消并停止，未消耗道具",
            )
        if view.screen == "select":
            self.click(*layout.card_point)
            self.sleep(0.25)
            selected = self._read_refill_modal(self.screen(), layout)
            action, why = decide_refill_modal(
                selected, energy_before=energy_before)
            if action != "confirm" or selected.screen != "select":
                self._abort_refill(
                    layout,
                    f"选中行程计划表后未确认说明或数量"
                    f"（{why or selected.screen}），已取消并停止，未消耗道具",
                )
            if selected.count_before != view.count_before:
                self._abort_refill(
                    layout,
                    "选中行程计划表后库存数量发生变化，已取消并停止，未消耗道具",
                )
            view = selected
        before_count = view.count_before
        before_energy = (
            view.energy_before if view.energy_before is not None
            else energy_before
        )
        self.click(*layout.confirm_point)
        self.sleep(0.45)
        second_confirmed = view.screen == "exchange"
        frame = None
        for attempt in range(max(1, int(layout.poll_attempts))):
            self._ensure_running()
            frame = self.screen()
            receipt = parse_refill_receipt(
                count_before=before_count,
                energy_before=before_energy,
                receipt_words=self._read_words(frame, layout.receipt_region),
                count_words=self._read_words(frame, layout.after_inventory),
                energy_words=self._read_words(frame, layout.after_energy),
                count_patterns=layout.count_patterns,
            )
            if receipt is not None:
                self.log(
                    "行程计划表补体已确认",
                    before_count, "->", receipt.count_after,
                    "空闲行程", before_energy, "->", receipt.energy_after,
                    receipt.receipt,
                )
                return receipt
            mid = self._read_refill_modal(frame, layout)
            if mid.screen == "exchange" and not second_confirmed:
                action, why = decide_refill_modal(
                    mid, energy_before=before_energy)
                if action != "confirm":
                    self._abort_refill(
                        layout,
                        f"兑换次数确认页未通过核对（{why}），已取消并停止",
                    )
                if (mid.count_before is not None
                        and mid.count_before != before_count):
                    self._abort_refill(
                        layout,
                        "兑换次数确认页库存数量与选择页不一致，已取消并停止",
                    )
                self.click(*layout.confirm_point)
                second_confirmed = True
                self.sleep(0.5)
                continue
            if attempt >= max(1, int(layout.poll_attempts)) - 1:
                break
            self.sleep(layout.poll_interval)
        self.save(frame, "refill_unconfirmed")
        try:
            if self._read_refill_modal(self.screen(), layout).screen != "unknown":
                self.click(*layout.cancel_point)
                self.sleep(0.35)
        except CoffeeExit:
            raise
        raise CoffeeExit(
            "补体后未确认到账回执、库存扣减或空闲行程增加，"
            "已停止，请人工核对"
        )

    def close(self):
        """Stop listening once this run's session is no longer used."""
        unregister = getattr(self, "_pause_unregister", None)
        if unregister is not None:
            unregister()
            self._pause_unregister = None

    def _restore_physical(self):
        """Re-press logical holds which a pause released on our behalf."""
        with self._hold_lock:
            for normalized, name in list(self._down_keys.items()):
                if normalized not in self._physical_down:
                    self.task.send_key_down(name)
                    self._physical_down.add(normalized)

    def _on_foreground_ready(self):
        self._restore_physical()

    def park_cursor(self):
        """Best-effort move to the reference's neutral (70%, 78%) position."""
        try:
            self._ensure_running()
            from src.frame_geometry import REF_HEIGHT, REF_WIDTH, map_reference_point
            relative_x, relative_y = map_reference_point(
                0.70 * REF_WIDTH, 0.78 * REF_HEIGHT, (REF_WIDTH, REF_HEIGHT),
                self._frame_geometry)
            self.task.move_relative(relative_x, relative_y)
        except CoffeeExit:
            raise
        except Exception as exc:
            if is_task_cancel(exc):
                raise
            # Parking the cursor is cosmetic for tile selection; the click has
            # already happened and the engine still performs the 0.115 s wait.
            pass

    def key_down(self, name):
        self._ensure_running()
        with self._hold_lock:
            self.task.send_key_down(name)
            normalized = str(name).strip().lower()
            self._down_keys[normalized] = name
            self._physical_down.add(normalized)

    def key_up(self, name):
        with self._hold_lock:
            normalized = str(name).strip().lower()
            try:
                self.task.send_key_up(name)
            finally:
                self._down_keys.pop(normalized, None)
                self._physical_down.discard(normalized)

    @staticmethod
    def sleep(seconds):
        time.sleep(max(0.0, float(seconds)))

    @staticmethod
    def now():
        return time.monotonic()

    def on_exit(self, message):
        """Called by the engine once with its final user-facing reason."""
        self.task.info_set("Coffee Reason", message)
