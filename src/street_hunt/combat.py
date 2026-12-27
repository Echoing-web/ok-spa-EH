"""Hand a street hunt fight to the repository's existing combat session.

There is no second combat loop here.  ``StreetCombat`` adapts the street-hunt
foreground session (16:9 normalisation, input ownership, foreground/stop
checks and unconditional release) to :class:`src.bounty.combat.BountyCombatSession`,
which already owns the local shared combat behaviour: the middle-click target
lock, holding the basic attack, answering ``space`` (化解) and ``shift`` (闪避)
with the shared ``src.combat_input`` coordinator, and ending once the combat
HUD disappears.  The only street-specific decisions left here are the fight
deadline and failing closed when the HUD never appears.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Callable, Optional

from src import battle_vision
from src.bounty.combat import BountyCombatSession
from src.frame_geometry import resize_reference

from .model import HuntExit

logger = logging.getLogger(__name__)

HUD_LOST_SECONDS = 8.0
FAILED_START_MESSAGE = "进入战斗后未确认战斗界面，已停止并松开鼠标。"
TIMEOUT_MESSAGE = "战斗超过时限，已停止并松开鼠标。"


class _StreetCombatTask:
    """Task-shaped bridge feeding the foreground session to BountyCombatSession."""

    def __init__(self, session):
        self.session = session

    def next_frame(self):
        # The session raises HuntExit on stop, pause, focus loss or user
        # takeover before a frame is handed to the combat loop.
        self.session.check_input()
        return resize_reference(self.session.screen())

    def sleep(self, seconds):
        self.session.sleep(seconds)

    def is_task_stopped(self):
        # Stop/focus/user-takeover are enforced by next_frame() so that the
        # shared session's ``except Exception`` stop probe cannot swallow them.
        return False

    def mouse_down(self, key="left"):
        self.session.mouse_down(key)

    def mouse_up(self, key="left"):
        try:
            self.session.mouse_up(key)
        except Exception:
            # Releasing must never mask the original fight outcome; the task
            # still calls release_held() in its outer finally as a second try.
            logger.exception("failed to release street hunt combat mouse button")

    def send_key(self, key, *, down_time=0.045, after_sleep=0.05):
        self.session.press_key(key, after_sleep=after_sleep, down_time=down_time)


class StreetCombat:
    """Run one bounded fight through the shared bounty combat session."""

    def __init__(
        self,
        session,
        *,
        clock: Optional[Callable[[], float]] = None,
        coordinator: Any = None,
        lost_after: float = HUD_LOST_SECONDS,
    ):
        self.session = session
        self.clock = clock or time.monotonic
        self.coordinator = coordinator
        self.lost_after = float(lost_after)
        self.last_result = None

    def fight(self, timeout: float):
        bridge = _StreetCombatTask(self.session)
        runner = BountyCombatSession(
            bridge,
            vision_module=battle_vision,
            coordinator=self.coordinator,
            clock=self.clock,
            lock_click=lambda **_kwargs: self.session.lock_target(),
            frame_source=bridge.next_frame,
        )
        deadline = self.clock() + float(timeout)
        try:
            result = runner.run(deadline=deadline, lost_after=self.lost_after)
        except TimeoutError as exc:
            raise HuntExit(TIMEOUT_MESSAGE) from exc
        self.last_result = result
        if not result.seen_hud:
            raise HuntExit(FAILED_START_MESSAGE)
        return result