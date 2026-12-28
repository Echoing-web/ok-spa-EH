"""Shared guarded input helpers for standalone manual UI tasks.

These runners reuse the daily rewards session adapter (standard click timing,
stop/foreground/input-guard checks and pause handling) and add only the pieces
the two manual tasks need: normalized reference-frame geometry, a guarded
drag gesture for ok-script's public ``swipe_relative`` API, and a durable
pending-charge claim helper with the task's own ledger kind.
"""
from __future__ import annotations

from src.click_timing import CLICK_AFTER_SLEEP
from src.compat.ok_script.navigation import (
    ensure_navigation_foreground, uses_foreground_navigation,
)
from src.daily_rewards import DailyRewardsRunner, RewardsError, STOPPED_MESSAGE, _is_stopped_error
from src.daily_rewards_reader import HEIGHT, WIDTH, normalize_frame
from src.frame_geometry import geometry_of, map_reference_point
from src.pending_charges import PendingChargeError


class ManualFlowRunner(DailyRewardsRunner):
    """Daily-rewards session plumbing plus a guarded reference-frame drag."""

    def __init__(self, session, *, reader, ledger=None, clock=None,
                 stability_timeout=7.0, poll=0.25):
        super().__init__(
            session, reader=reader, stability_timeout=stability_timeout,
            poll=poll, clock=clock, ledger=ledger,
        )
        self._geometry = None

    def _capture(self):
        image = normalize_frame(self.session.capture())
        if image is None:
            raise RewardsError(
                "No usable 16:9 game frame; stopped without input.", code="capture")
        self._geometry = geometry_of(image)
        setter = getattr(self.session, "set_frame_geometry", None)
        if callable(setter):
            setter(self._geometry)
        self._last_frame = image
        return image

    def _press_key(self, key):
        self._check()
        self.session.press(key)

    def _drag(self, from_x, from_y, to_x, to_y, *, duration, settle_time):
        """Send one foreground drag through ok-script's public swipe API.

        Dragging is a continuous gesture, not a UI click, so the standard
        hover/press/settle click sequence does not apply.  For the
        CursorSyncBackground backend the game window is brought back to the
        real foreground first (like camera turns and map swipes), because the
        game ignores posted drag messages.  The shared input guard still runs
        immediately before mapping and again after the focus switch and before
        the gesture; the framework interaction releases a held button if the
        gesture raises.
        """
        self._check()
        task = getattr(self.session, "task", None)
        swipe = getattr(task, "swipe_relative", None)
        if not callable(swipe):
            raise RewardsError(
                "The task cannot send a drag gesture through ok-script.", code="send_error")
        if uses_foreground_navigation(task):
            try:
                ensure_navigation_foreground(task, "未能将游戏切回前台，未执行拖拽。")
            except RuntimeError as exc:
                raise RewardsError(str(exc), code="foreground") from exc
            self._check()
        geometry = self._geometry
        sx, sy = map_reference_point(
            float(from_x), float(from_y), (WIDTH, HEIGHT), geometry)
        ex, ey = map_reference_point(
            float(to_x), float(to_y), (WIDTH, HEIGHT), geometry)
        self._check()
        try:
            result = swipe(sx, sy, ex, ey, duration=float(duration), settle_time=float(settle_time))
        except Exception as exc:
            if _is_stopped_error(exc, self.session):
                raise RewardsError(STOPPED_MESSAGE, code="stopped") from exc
            raise RewardsError(
                f"The drag gesture raised {type(exc).__name__}; stopped without retrying.",
                code="send_error") from exc
        if result is False:
            raise RewardsError(
                "拖拽未能发送（窗口不可用、失焦或输入守卫拒绝）；停止后续拖放，未重试。",
                code="drag_refused")
        self._check()
        self._wait(CLICK_AFTER_SLEEP)

    def _start_claim(self, *, kind, task_name, label, point, detail=None, expected=None):
        """Persist ledger record and dispatch one click exactly like daily claims."""
        self._check()
        self._raise_if_blocked(kind)
        px, py = int(point[0]), int(point[1])
        payload = {"label": str(label), "point": [px, py]}
        if detail:
            payload.update(detail)
        try:
            record = self.ledger.begin(
                kind, task=task_name, detail=payload,
                expected=expected or {}, group=kind)
        except (PendingChargeError, OSError) as exc:
            snapshot = self.ledger.snapshot()
            if snapshot.corrupt or snapshot.blocking_for(kind):
                self._raise_if_blocked(kind)
            raise RewardsError(
                f"无法保存待核记录（{type(exc).__name__}）；未点击。",
                code="pending_store") from exc
        record_id = record["id"]
        self._active_claim = {
            "section": kind, "label": str(label), "record_id": record_id}
        try:
            marked = self.ledger.mark_dispatched(record_id)
        except (PendingChargeError, OSError) as exc:
            raise RewardsError(self._discard_prepared(record_id),
                               code="pending_store") from exc
        if not marked:
            self._active_claim = None
            raise RewardsError(
                f"待核记录 {record_id} 在发送前已不在待核列表；未点击。",
                code="pending_store")
        try:
            self.session.click(px, py)
        except Exception as exc:
            self._uncertain(f"click raised {type(exc).__name__}")
            if _is_stopped_error(exc, self.session):
                raise RewardsError(STOPPED_MESSAGE, code="stopped") from exc
            raise RewardsError(
                f"The guarded click raised {type(exc).__name__}; stopped without retrying.",
                code="send_error") from exc
