"""State flow for the real street werewolf hunt.

The flow drives the real-frame ``StreetVision`` decisions: recognised pages are
the only pages that receive input, navigation goes through the real map pages
in ``StreetNavigator``, targets are approached along the red minimap-ring
pointer / patrol marker, observed and exposed with the shipped 1920x1080 glyph
detectors, and the fight is handed to the repository's existing automatic
combat coordinator (``StreetCombat``).  Rewards are never claimed unless the
user enabled claims; when enabled, every claim goes through ``StreetClaim``'s
bounded pending-charge ledger and must show a 10/20 idle-stamina offer plus a
readable balance.
"""
from __future__ import annotations

import math
from typing import Optional, Tuple

from . import street_ui, street_vision, turn_rate
from .claim import ClaimDecision, StreetClaim
from .model import (
    CLAIM_COST_CHOICES,
    HuntExit,
    HuntResult,
    IDLE_STAMINA_MAX,
    PAGE_UNKNOWN,
    PAGE_WORLD,
    WORTH,
)

SCAN_UNITS = 3000
SCAN_SPAN_UNITS = 29000
SCAN_PAUSE = 0.3
SWEEP_DEGREES = 12.0
AIM_DEAD_ANGLE = 1.5
EXPOSE_HOLD_SECONDS = 0.08
EXPOSE_RETRY_SECONDS = 2.0
EXHAUSTED_REASON = "领奖次数已用完"

CLAIM_PENDING_MESSAGE = "领奖后未能确认到账（未见过账提示且余额不符合），已保留待核销记录并停止。"
CLAIM_UNREADABLE_MESSAGE = "未能从领奖窗口读到剩余空闲行程，未点击领奖。"
SETTLE_TIMEOUT_MESSAGE = "战斗结束后未确认结算窗口或返回大世界，已停止。"
WALK_FAILED_MESSAGE = "跟随巡逻点标记未能到达目标附近，已停止。"


class StreetHuntFlow:
    """One foreground hunt run, from the open world back to the open world."""

    def __init__(
        self,
        session,
        vision,
        navigator,
        combat,
        claim: Optional[StreetClaim],
        settings,
        actions,
        *,
        clock=None,
        task=None,
    ):
        self.session = session
        self.vision = vision
        self.navigator = navigator
        self.combat = combat
        self.claim = claim
        self.settings = settings
        self.actions = actions
        self.clock = clock or session.now
        self.task = task if task is not None else getattr(vision, "task", None)
        self._paused = getattr(session, "sleep", None)
        self._scan_dir = 1
        self._scan_units = 0
        self.balance: Optional[int] = None

    # -- small helpers --------------------------------------------------
    def _guard(self):
        self.session.check_input()

    def _sleep(self, seconds=None):
        self.session.sleep(self.settings.poll_seconds if seconds is None else seconds)

    def _now(self) -> float:
        return float(self.clock())

    @property
    def _claims_enabled(self) -> bool:
        return (
            self.claim is not None
            and bool(self.settings.claim_rewards)
            and self.settings.effective_claim_limit > 0
        )

    # -- public entry ---------------------------------------------------
    def run(self) -> HuntResult:
        self._guard()
        spots = self.settings.resolved_spots
        if not spots:
            raise HuntExit("没有可前往的巡逻点，未发送任何输入。")
        limit = self.settings.hunt_limit
        if self._claims_enabled:
            self.claim.preflight()
            self.balance = self.navigator.ensure_balance()
            if not isinstance(self.balance, int) or self.balance < min(CLAIM_COST_CHOICES):
                raise HuntExit(
                    f"空闲行程余额（{self.balance!r}）不足以支付任何一次领奖（10/20），"
                    "未开始抓取，也未发送任何领奖点击。"
                )
        caught = 0
        claims = 0
        visited = 0
        skipped = 0
        walked = False
        reason = "完成"
        for spot in spots:
            if caught >= limit:
                reason = f"已抓够 {limit} 次"
                break
            if self._claims_enabled and self.claim.remaining <= 0:
                reason = EXHAUSTED_REASON
                break
            here, _ = self.navigator.open_map()
            visited += 1
            self.navigator.select(here, spot)
            self.navigator.depart(spot)
            outcome = self._visit(spot)
            if outcome == "caught":
                caught += 1
                claims += self._rewards()
            elif outcome == "walked":
                walked = True
            elif outcome == "none":
                skipped += 1
            if caught >= limit:
                reason = f"已抓够 {limit} 次"
                break
            if self._claims_enabled and self.claim.remaining <= 0:
                reason = EXHAUSTED_REASON
                break
        try:
            self.navigator.home()
        except HuntExit:
            raise
        return HuntResult(
            reason=reason, caught=caught, claims=claims, visited=visited,
            skipped=skipped, walked=walked,
        )

    # -- searching at a patrol spot -------------------------------------
    def _visit(self, spot) -> str:
        deadline = self._now() + float(self.settings.search_seconds)
        while self._now() <= deadline:
            self._guard()
            frame = self.session.screen()
            page = self.vision.page(frame)
            if page == PAGE_WORLD:
                if self.vision.fight_visible(frame):
                    # Leftover combat HUD: hand it to the existing combat loop.
                    self.combat.fight(self.settings.combat_timeout)
                    return "walked"
                if self.vision.alarmed(frame):
                    if self._catch(frame):
                        return "caught"
                    continue
                if (self.vision.can_expose(frame)
                        or self.vision.watching(frame) == street_vision.LOCK):
                    if self._catch(frame):
                        return "caught"
                    continue
                # A visible patrol marker is a route toward the target, not
                # something to look at only after the red ring appears.  Walk
                # it down first; the alarm/red ring means hand over to _catch.
                if self.vision.marker(frame) is not None:
                    if self._approach_marker(deadline):
                        continue
                self._sweep()
            else:
                # Unknown/menu/map pages receive no input; just wait.
                self._sleep()
        return "none"

    def _sweep(self):
        step = round(SCAN_UNITS * self._scan_dir)
        self.session.view_turn(step, self._guard, observing=False)
        self._scan_units += SCAN_UNITS
        if self._scan_units >= SCAN_SPAN_UNITS:
            self._scan_units = 0
            self._scan_dir = -self._scan_dir
        self.session.sleep(SCAN_PAUSE)

    # -- approaching, observing, exposing -------------------------------
    def _catch(self, first_frame) -> bool:
        """Approach and expose the alarmed target; ``True`` when a fight was handed off."""
        deadline = self._now() + float(self.settings.expose_seconds)
        frame = first_frame
        while self._now() <= deadline:
            self._guard()
            page = self.vision.page(frame)
            if page != PAGE_WORLD:
                return False
            if self.vision.can_expose(frame):
                break
            if self.vision.watching(frame) == street_vision.LOCK:
                break
            marker = self.vision.marker(frame)
            if marker is not None:
                self._walk_marker()
                frame = self.session.screen()
                continue
            ring = self.vision.ring(frame)
            if ring is None or ring.color != street_vision.RED:
                return False
            if ring.reach == street_vision.BESIDE:
                break
            if ring.angle is not None and abs(ring.angle) > AIM_DEAD_ANGLE:
                units = turn_rate.TURN.units(ring.angle)
                if units:
                    self.session.view_turn(units, self._guard, observing=False)
                self.session.sleep(0.1)
            else:
                self._guard()
                self.session.activity_keys(("w",), 0.25, self._guard)
            frame = self.session.screen()
        self._guard()
        frame = self.session.screen()
        if self.vision.page(frame) != PAGE_WORLD or not self.vision.can_expose(frame):
            if not self._observe_and_expose(frame):
                return False
            frame = self.session.screen()
            if not (self.vision.can_expose(frame) or self.vision.targeted(frame)
                    or self.vision.fight_visible(frame)):
                return False
        if not self.vision.targeted(frame) and not self.vision.fight_visible(frame):
            self._guard()
            self.session.click_mouse(self.actions.expose, self._guard, EXPOSE_HOLD_SECONDS)
            self.session.sleep(0.12)
            if not self._await_provoke():
                return False
        return self._fight()

    def _walk_marker(self):
        from .marker_walk import ARRIVED

        result = self._follow_marker(float(self.settings.expose_seconds))
        if result != ARRIVED:
            raise HuntExit(WALK_FAILED_MESSAGE)

    def _approach_marker(self, deadline) -> bool:
        """Walk toward the visible patrol marker within the search window.

        The red ring is the cue to switch to the close-range chase; a walking
        stop (blocked, lost or timeout) simply returns to normal searching so
        the task still reports a skipped patrol instead of failing the run.
        """
        from .marker_walk import ARRIVED

        remaining = float(deadline) - self._now()
        if remaining <= 0:
            return False
        return self._follow_marker(remaining, stop_on_alarm=True) == ARRIVED

    def _follow_marker(self, total, *, stop_on_alarm=False):
        from .marker_vision import PATROL
        from .marker_walk import ARRIVED, Eyes, Limits, Walker, walk_to

        def capture():
            self._guard()
            return self.vision.reference(self.session.screen())

        def arrived(sight):
            picture = getattr(sight, "picture", None)
            if picture is None:
                return False
            ring = self.vision.ring(picture)
            return bool(
                (stop_on_alarm and self.vision.alarmed(picture))
                or self.vision.can_expose(picture)
                or self.vision.watching(picture) == street_vision.LOCK
                or (ring is not None and ring.reach == street_vision.BESIDE)
            )

        eyes = Eyes(capture, self.task, kind=PATROL, clock=self.clock)
        walker = Walker(Limits(total=float(total)))
        return walk_to(self.session, eyes, self._guard, walker, arrived=arrived)

    def _observe_and_expose(self, first_frame) -> bool:
        """Hold the observe button while aiming; return True when the expose prompt is seen."""
        self._guard()
        with self.session.mouse_held(self.actions.observe, self._guard):
            begin = self._now()
            deadline = begin + float(self.settings.expose_seconds)
            first_angle = None
            while self._now() <= deadline:
                self._guard()
                frame = self.session.screen()
                if self.vision.page(frame) != PAGE_WORLD:
                    break
                if self.vision.can_expose(frame):
                    return True
                ring = self.vision.ring(frame)
                state = self.vision.watching(frame)
                if ring is not None and ring.angle is not None and first_angle is None:
                    first_angle = ring.angle
                if state == street_vision.LOCK:
                    if ring is not None and ring.angle is not None and abs(ring.angle) > AIM_DEAD_ANGLE:
                        units = turn_rate.TURN.units(ring.angle)
                        if units:
                            self.session.view_turn(units, self._guard, observing=True)
                else:
                    sweep = SWEEP_DEGREES * math.sin((self._now() - begin) * 1.2)
                    target = sweep - float(first_angle or 0.0)
                    if abs(target) > 1.0:
                        units = turn_rate.TURN.units(target)
                        if units:
                            self.session.view_turn(units, self._guard, observing=True)
                self._sleep(0.08)
        self._guard()
        return self.vision.can_expose(self.session.screen())

    def _await_provoke(self) -> bool:
        deadline = self._now() + EXPOSE_RETRY_SECONDS
        while self._now() <= deadline:
            self._guard()
            frame = self.session.screen()
            if self.vision.targeted(frame) or self.vision.fight_visible(frame):
                return True
            if not self.vision.can_expose(frame):
                return False
            self.session.sleep(0.1)
        return False

    def _fight(self) -> bool:
        self.combat.fight(self.settings.combat_timeout)
        return True

    # -- rewards and claims ---------------------------------------------
    def _rewards(self) -> int:
        claims_this = 0
        deadline = self._now() + float(self.settings.settle_seconds)
        while self._now() <= deadline:
            self._guard()
            frame = self.session.screen()
            if self.vision.page(frame) == PAGE_WORLD:
                return claims_this
            offer = self.vision.offer(frame)
            if offer is not None:
                if self._claims_enabled and self.claim.remaining > 0:
                    if self._claim(frame, offer):
                        claims_this += 1
                    continue
                # Default: never claim.  Decline with the window's own 放弃 button.
                if self._decline(frame):
                    continue
            self._sleep()
        raise HuntExit(SETTLE_TIMEOUT_MESSAGE)

    def _decline(self, frame) -> bool:
        point = self.vision.give_up(frame)
        if point is None:
            return False
        self._guard()
        self.session.click(point[0], point[1])
        self.session.sleep(0.2)
        return True

    def _claim(self, frame, offer) -> bool:
        price, point = offer
        purse = self.vision.balance(frame, street_ui.PURSE_AREA)
        decision = self.claim.can_claim(price, purse)
        if not decision.allowed:
            if self.claim.remaining <= 0:
                return False
            raise HuntExit(decision.reason)
        if price not in CLAIM_COST_CHOICES or not isinstance(purse, int):
            raise HuntExit(CLAIM_UNREADABLE_MESSAGE)

        # Re-read once right before the press so a changed window or balance is not paid for.
        self._guard()
        latest = self.session.screen()
        latest_offer = self.vision.offer(latest)
        latest_purse = self.vision.balance(latest, street_ui.PURSE_AREA)
        if latest_offer is None or latest_offer != offer:
            return False
        if latest_purse != purse:
            raise HuntExit("领奖窗口的空闲行程余额在点击前发生变化，未点击领奖。")

        def press():
            self.session.click(point[0], point[1])

        self.claim.dispatch(press)
        if self._confirm_receipt(price, purse):
            self.claim.received()
            return True
        raise HuntExit(self.claim.with_pending(CLAIM_PENDING_MESSAGE))

    def _confirm_receipt(self, price: int, before: int) -> bool:
        deadline = self._now() + float(self.settings.settle_seconds)
        coins = int(price) * WORTH
        while self._now() <= deadline:
            self._guard()
            frame = self.session.screen()
            if self.vision.receipt(frame, coins):
                return True
            after = self.vision.balance(frame, street_ui.PURSE_AREA)
            if isinstance(after, int) and after == before - price:
                return True
            if self.vision.page(frame) == PAGE_WORLD:
                return False
            self._sleep()
        return False


__all__ = ["StreetHuntFlow", "EXHAUSTED_REASON", "SCAN_UNITS"]
