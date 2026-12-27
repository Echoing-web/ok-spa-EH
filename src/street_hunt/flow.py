"""State flow for the real street werewolf hunt.

The flow drives the real-frame ``StreetVision`` decisions: recognised pages are
the only pages that receive input, navigation goes through the real map pages
in ``StreetNavigator``, targets are found by moving on foot until the minimap
shows a red ring and are then approached along that ring pointer, observed and
exposed with the shipped 1920x1080 glyph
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

ROAM_LEG_SECONDS = (1.2, 1.5, 1.0, 1.4, 1.1)
ROAM_WALK_SPEED = 4.2
ROAM_CIRCLE_RADIUS = 1.5
ROAM_TURN_DEGREES_PER_SECOND = math.degrees(ROAM_WALK_SPEED / ROAM_CIRCLE_RADIUS)
APPROACH_ARRIVE_METRES = 5.0
ROAM_ALARM_POLL_SECONDS = 0.08
CATCH_STEP_SECONDS = 0.5
CATCH_STEER_LIMIT = 180
CHASE_SECONDS = 45.0
AIM_DEAD_ANGLE = 1.5
EXPOSE_HOLD_SECONDS = 0.08
EXPOSE_RETRY_SECONDS = 2.0
OBSERVE_LOST_POLLS = 3
EXHAUSTED_REASON = "领奖次数已用完"

CLAIM_PENDING_MESSAGE = "领奖后未能确认到账（未见过账提示且余额不符合），已保留待核销记录并停止。"
CLAIM_UNREADABLE_MESSAGE = "未能从领奖窗口读到剩余空闲行程，未点击领奖。"
SETTLE_TIMEOUT_MESSAGE = "战斗结束后未确认结算窗口或返回大世界，已停止。"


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
        self._roam_leg = 0
        self._roam_alarm = None
        self._turn_checked = False
        self.balance: Optional[int] = None

    # -- small helpers --------------------------------------------------
    def _guard(self):
        self.session.check_input()

    def _sleep(self, seconds=None):
        self.session.sleep(self.settings.poll_seconds if seconds is None else seconds)

    def _now(self) -> float:
        return float(self.clock())

    def _prepare_turn(self):
        """Measure the camera step once per visit instead of trusting the built-in guess."""
        if self._turn_checked:
            return
        self._turn_checked = True
        picture = lambda: self.vision.reference(self.session.screen())
        self.session.calibrate_turn(picture, self._guard)

    def _chase_units(self, angle):
        """One bounded steering correction toward the red ring pointer."""
        rate = max(float(turn_rate.TURN.value), 0.0008)
        units = round(float(angle) * 0.75 / rate)
        return max(-CATCH_STEER_LIMIT, min(CATCH_STEER_LIMIT, units))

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
        self._turn_checked = False
        self._prepare_turn()
        deadline = self._now() + float(self.settings.search_seconds)
        approached = False
        while self._now() + 1e-6 < deadline:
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
                if not approached and self.vision.marker(frame) is not None:
                    approached = True
                    if self._approach_marker(deadline):
                        continue
                alarmed = self._roam_once(deadline)
                if alarmed is not None and self._catch(alarmed):
                    return "caught"
            else:
                # Unknown/menu/map pages receive no input; just wait.
                self._sleep()
        return "none"

    def _roam_once(self, deadline):
        """Walk one leg while steering in small steps and watching for RED.

        W stays held for the whole leg.  Every poll sends a right turn sized by
        the time since the previous poll so the character walks a circle of
        about ``ROAM_CIRCLE_RADIUS`` metres around the patrol point instead of
        drifting out of the patrol area.  The minimap is checked while both the
        key and camera input are active and RED stops the leg at once.
        """
        remaining = float(deadline) - self._now()
        if remaining <= 0:
            return None
        leg = ROAM_LEG_SECONDS[self._roam_leg % len(ROAM_LEG_SECONDS)]
        last_check = None
        last_steer = None

        def watch_and_steer():
            nonlocal last_check, last_steer
            now = self._now()
            if last_check is None or now - last_check >= ROAM_ALARM_POLL_SECONDS:
                last_check = now
                self._guard()
                frame = self.session.screen()
                if self.vision.alarmed(frame):
                    self._roam_alarm = frame
                    return True
                elapsed = ROAM_ALARM_POLL_SECONDS if last_steer is None else now - last_steer
                last_steer = now
                units = turn_rate.TURN.units(ROAM_TURN_DEGREES_PER_SECOND * max(elapsed, 0.0))
                if units:
                    # The shared camera wrapper accepts at most one full sweep.
                    units = max(-1800, min(1800, int(units)))
                    self.session.steer_turn(units, self._guard)
            return False

        self.session.activity_keys(
            ("w",), min(leg, remaining), self._guard, while_held=watch_and_steer,
        )
        if self._roam_alarm is not None:
            frame, self._roam_alarm = self._roam_alarm, None
            return frame
        if self._now() >= deadline:
            return None
        self._roam_leg += 1
        return None

    def _approach_marker(self, deadline) -> bool:
        """Walk toward the visible patrol marker.

        ``True`` once the target shows up (red ring, expose prompt, LOCK) or the
        marker is within ``APPROACH_ARRIVE_METRES``; ``False`` when the walk
        gave up (lost/stuck/out of window) so the caller falls back to roaming.
        """
        from .marker_vision import PATROL
        from .marker_walk import ARRIVED, Eyes, Limits, Walker, walk_to

        remaining = float(deadline) - self._now()
        if remaining <= 0:
            return False

        def capture():
            self._guard()
            return self.vision.reference(self.session.screen())

        def arrived(sight):
            picture = getattr(sight, "picture", None)
            if picture is None:
                return False
            ring = self.vision.ring(picture)
            if (
                self.vision.alarmed(picture)
                or self.vision.can_expose(picture)
                or self.vision.watching(picture) == street_vision.LOCK
                or (ring is not None and ring.reach == street_vision.BESIDE)
            ):
                return True
            metres = getattr(sight, "metres", None)
            return metres is not None and metres <= APPROACH_ARRIVE_METRES

        eyes = Eyes(capture, self.task, kind=PATROL, clock=self.clock)
        walker = Walker(Limits(total=remaining))
        return walk_to(self.session, eyes, self._guard, walker, arrived=arrived) == ARRIVED

    # -- approaching, observing, exposing -------------------------------
    def _catch(self, first_frame) -> bool:
        """Approach and expose the alarmed target; ``True`` when a fight was handed off."""
        self._prepare_turn()
        deadline = self._now() + CHASE_SECONDS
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
            ring = self.vision.ring(frame)
            if ring is None or ring.color != street_vision.RED:
                return False
            if ring.reach == street_vision.BESIDE or (
                ring.reach == street_vision.NEAR
                and (ring.angle is None or abs(ring.angle) <= AIM_DEAD_ANGLE)
            ):
                break
            seen = {"frame": frame}
            last_check = None

            def approach():
                nonlocal last_check
                now = self._now()
                if last_check is not None and now - last_check < ROAM_ALARM_POLL_SECONDS:
                    return False
                last_check = now
                self._guard()
                current = self.session.screen()
                seen["frame"] = current
                if self.vision.page(current) != PAGE_WORLD:
                    return True
                if (self.vision.can_expose(current)
                        or self.vision.watching(current) == street_vision.LOCK):
                    return True
                current_ring = self.vision.ring(current)
                if current_ring is None or current_ring.color != street_vision.RED:
                    return True
                if current_ring.reach == street_vision.BESIDE or (
                    current_ring.reach == street_vision.NEAR
                    and (current_ring.angle is None
                         or abs(current_ring.angle) <= AIM_DEAD_ANGLE)
                ):
                    return True
                if current_ring.angle is not None and abs(current_ring.angle) > AIM_DEAD_ANGLE:
                    units = self._chase_units(current_ring.angle)
                    if units:
                        self.session.steer_turn(units, self._guard)
                return False

            self.session.activity_keys(
                ("w",), CATCH_STEP_SECONDS, self._guard, while_held=approach,
            )
            frame = seen["frame"]
        if self._now() > deadline:
            return False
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

    def _observe_and_expose(self, first_frame) -> bool:
        """Hold observe while still walking after the target; True once 「揭发」 shows.

        Getting close no longer stops the chase: ``W`` stays held in short steps
        while the observe button is down, and every fresh frame steers toward the
        red ring tip.  While LOCK is on the minimap is hidden, so it just walks
        straight at the locked target.  A red ring that stays unreadable for a few
        polls (and no LOCK) means the target got away; the caller then stops.
        """
        self._guard()
        deadline = self._now() + float(self.settings.expose_seconds)
        frame = first_frame
        missing = 0
        with self.session.mouse_held(self.actions.observe, self._guard):
            while self._now() <= deadline:
                self._guard()
                if self.vision.page(frame) != PAGE_WORLD:
                    return False
                if self.vision.can_expose(frame):
                    self._guard()
                    self.session.click_mouse(self.actions.expose, self._guard, EXPOSE_HOLD_SECONDS)
                    self.session.sleep(0.12)
                    return self._await_provoke()
                remaining = deadline - self._now()
                if remaining <= 0:
                    break
                seen = {"frame": frame, "prompt": False, "lost": False}
                last_check = None

                def follow():
                    nonlocal last_check, missing
                    now = self._now()
                    if last_check is not None and now - last_check < ROAM_ALARM_POLL_SECONDS:
                        return False
                    last_check = now
                    self._guard()
                    current = self.session.screen()
                    seen["frame"] = current
                    if self.vision.page(current) != PAGE_WORLD:
                        return True
                    if self.vision.can_expose(current):
                        seen["prompt"] = True
                        return True
                    if self.vision.watching(current) == street_vision.LOCK:
                        missing = 0
                        return False
                    current_ring = self.vision.ring(current)
                    if current_ring is None or current_ring.color != street_vision.RED:
                        missing += 1
                        if missing >= OBSERVE_LOST_POLLS:
                            seen["lost"] = True
                            return True
                        return False
                    missing = 0
                    if (current_ring.angle is not None
                            and abs(current_ring.angle) > AIM_DEAD_ANGLE):
                        units = self._chase_units(current_ring.angle)
                        if units:
                            self.session.steer_turn(units, self._guard)
                    return False

                self.session.activity_keys(
                    ("w",), min(CATCH_STEP_SECONDS, remaining), self._guard,
                    while_held=follow,
                )
                frame = seen["frame"]
                if seen["prompt"]:
                    # Click 「揭发」 while observe is still held: releasing observe
                    # first can hide the prompt before the click lands.
                    self._guard()
                    self.session.click_mouse(self.actions.expose, self._guard, EXPOSE_HOLD_SECONDS)
                    self.session.sleep(0.12)
                    return self._await_provoke()
                if seen["lost"]:
                    return False
        return False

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


__all__ = ["StreetHuntFlow", "EXHAUSTED_REASON"]
