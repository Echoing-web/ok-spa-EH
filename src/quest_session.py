"""Guarded input adapter used by the follow-quest and prologue assist tasks.

All key presses, click timing, camera steering, stop/focus checks and the
combat-input guard are delegated to the project's existing public wrappers.
Long movement steps are split into short ``send_key`` chunks so every chunk
has a deterministic down/up release even if focus or task state changes while
it is in flight.
"""
from __future__ import annotations

import math
import time

from src.camera_control import turn_view
from src.click_timing import click_task_relative
from src.input_guard import GuardDecision


class QuestInputRefused(RuntimeError):
    """A guarded input could not be sent because a safety check failed."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(detail or code or "input refused")
        self.code = str(code or "blocked")
        self.detail = str(detail or "")


class GuardedInput:
    """Small input adapter over ``BaseTask`` public methods and shared helpers."""

    def __init__(self, task, *, feature: str = "跟随追踪任务", hold_chunk_seconds: float = 0.12):
        self.task = task
        self.feature = str(feature or "跟随追踪任务")
        self.hold_chunk_seconds = max(0.02, float(hold_chunk_seconds))

    def foreground(self) -> bool:
        """Require the real game window to be foreground, even on background backends."""
        try:
            task = self.task
            if not task._is_foreground():
                return False
            uses_background = getattr(task, "_uses_background_input", None)
            if callable(uses_background) and uses_background():
                executor = getattr(task, "executor", None)
                if getattr(executor, "paused", False):
                    return False
                window = getattr(task, "hwnd", None)
                return bool(window and window.is_foreground())
            return True
        except Exception:
            return False

    def guard(self, *, owned_controls=()) -> GuardDecision:
        if not self.foreground():
            return GuardDecision.deny(
                "not_foreground",
                "The game window is not in the foreground; no input was sent.",
            )
        check = getattr(self.task, "_input_guard_check", None)
        if not callable(check):
            return GuardDecision.allow()
        try:
            decision = check(owned_controls=owned_controls)
        except Exception as error:
            return GuardDecision.deny(
                "guard_error",
                f"The input guard check failed ({type(error).__name__}); no input was sent.",
            )
        if decision is None:
            return GuardDecision.allow()
        return decision

    def _require(self) -> GuardDecision:
        decision = self.guard()
        if not decision.ok:
            raise QuestInputRefused(decision.code, decision.detail)
        return decision

    def press_key(self, key: str, *, down_time: float = 0.06, after_sleep: float = 0.05) -> bool:
        decision = self.guard()
        if not decision.ok:
            return False
        try:
            sent = self.task.send_key(
                str(key), down_time=float(down_time), after_sleep=float(after_sleep),
            )
        except Exception:
            return False
        return sent is not False

    def hold_key(self, key: str, seconds: float, *, after_sleep: float = 0.0) -> bool:
        """Walk for a bounded duration using guarded short key-down/up chunks."""
        seconds = max(0.0, float(seconds))
        if seconds <= 0:
            return True
        chunks = max(1, int(math.ceil(seconds / self.hold_chunk_seconds)))
        remaining = seconds
        for index in range(chunks):
            decision = self.guard()
            if not decision.ok:
                return False
            chunk = min(self.hold_chunk_seconds, remaining)
            remaining = max(0.0, remaining - chunk)
            tail = float(after_sleep) if index == chunks - 1 else 0.0
            try:
                sent = self.task.send_key(
                    str(key), down_time=chunk, after_sleep=tail,
                )
            except Exception:
                return False
            if sent is False:
                return False
            if remaining <= 0:
                break
        return True

    def release_all(self, _reason: str = "") -> bool:
        # Every press is a bounded public send_key call that releases itself.
        return True

    def forget_after_external_release(self):
        return None

    def click_relative(self, x: float, y: float, *, recheck=None, after_sleep=None) -> bool:
        if not self.guard().ok:
            return False

        def combined_recheck():
            decision = self.guard()
            if not decision.ok:
                return decision
            if callable(recheck):
                return recheck()
            return True

        try:
            return bool(click_task_relative(
                self.task, float(x), float(y),
                recheck=combined_recheck, after_sleep=after_sleep,
            ))
        except Exception:
            return False

    def turn(self, direction: str, step: int):
        self._require()
        turn_view(
            self.task,
            self,
            self._require,
            str(direction),
            feature=self.feature,
            step=int(step),
        )


__all__ = ["GuardedInput", "QuestInputRefused"]
