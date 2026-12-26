"""Fail-closed state machine of the automatic street werewolf hunt."""
from __future__ import annotations

from typing import Any, Callable, Optional, Tuple

from .calibration import ActionBindings
from .claim import StreetClaim
from .model import (
    HuntExit,
    HuntResult,
    MAX_EXPOSE_PRESSES,
    Observation,
    REASON_CLAIM_LIMIT,
    REASON_HUNT_LIMIT,
    SCREEN_BATTLE,
    SCREEN_CLAIM_OFFER,
    SCREEN_CLAIM_RECEIPT,
    SCREEN_DEFEAT,
    SCREEN_RESULTS,
    SCREEN_WORLD,
    SETTLEMENT_SCREENS,
    TargetSignal,
)
from .settings import HuntSettings

# Re-press limits for leaving a settlement/claim dialog, to stay bounded when
# the close key is ignored or the wrong page is shown.
MAX_CLOSE_PRESSES = 3
CLOSE_COOLDOWN_SECONDS = 1.0


class StreetHuntFlow:
    """Patrol points -> target -> reveal -> combat handoff -> settlement -> claim.

    Any state that is not positively recognised leads to waiting or to a
    ``HuntExit``; the flow never clicks on an unknown frame.  All sleeping and
    timing go through the session and the injected clock.
    """

    def __init__(
        self,
        session,
        vision,
        navigator,
        combat,
        claim: Optional[StreetClaim],
        settings: HuntSettings,
        actions: ActionBindings,
        *,
        clock: Optional[Callable[[], float]] = None,
    ):
        self.session = session
        self.vision = vision
        self.navigator = navigator
        self.combat = combat
        self.claim = claim
        self.settings = settings
        self.actions = actions
        self.clock = clock or session.now
        self.points: Tuple[int, ...] = settings.resolved_patrol_points
        self._cursor = 0
        self.caught = 0

    # ---- helpers ----------------------------------------------------------
    @property
    def claims_confirmed(self) -> int:
        return self.claim.confirmed if self.claim is not None else 0

    def _guard(self):
        self.session.ensure_running()

    def _sleep(self):
        self.session.sleep(self.settings.poll_seconds)

    def _observe(self) -> Observation:
        self._guard()
        observation = self.vision.observe(self.session.screen())
        if not isinstance(observation, Observation):
            raise HuntExit("画面识别结果无效，未发送输入，已停止。")
        return observation

    # ---- main loop --------------------------------------------------------
    def run(self) -> HuntResult:
        if self.claim is not None:
            self.claim.preflight()
        claiming = "开启" if self.settings.claim_rewards else "关闭"
        self.session.log(
            f"开始自动刷狼人：最多揭发 {self.settings.hunt_limit} 个目标，"
            f"巡逻点 {list(self.points)}，领奖{claiming}。"
        )
        empty_streak = 0
        while True:
            if self.caught >= self.settings.hunt_limit:
                return HuntResult(self.caught, self.claims_confirmed, REASON_HUNT_LIMIT)
            if self.claim is not None and self.claim.remaining <= 0:
                return HuntResult(self.caught, self.claims_confirmed, REASON_CLAIM_LIMIT)
            point = self.points[self._cursor]
            self._cursor = (self._cursor + 1) % len(self.points)
            self.session.log(f"前往巡逻点 {point}。")
            self.navigator.travel_to(point)
            if self._search_and_engage():
                empty_streak = 0
                continue
            empty_streak += 1
            if empty_streak >= len(self.points):
                raise HuntExit("一轮巡逻结束，所选巡逻点均未发现可揭发的目标，已停止。")

    # ---- states -----------------------------------------------------------
    def _search_and_engage(self) -> bool:
        deadline = self.clock() + self.settings.search_seconds
        while self.clock() <= deadline:
            observation = self._observe()
            if observation.screen == SCREEN_WORLD and observation.target is not None:
                self.session.log(
                    f"发现伪装目标（{observation.target.kind}），准备揭发。"
                )
                self._approach_and_expose(observation.target)
                return True
            self._sleep()
        self.session.log("观察窗口内未发现可揭发的目标，前往下一个巡逻点。")
        return False

    def _approach_and_expose(self, target: TargetSignal) -> None:
        self.session.log(f"接近并瞄准目标（{target.x}, {target.y}）。")
        self.session.click(target.x, target.y)
        presses = 0
        deadline = self.clock() + self.settings.expose_seconds
        while self.clock() <= deadline:
            observation = self._observe()
            if observation.screen == SCREEN_BATTLE:
                self._combat_and_settle()
                return
            if observation.screen == SCREEN_WORLD and observation.expose_prompt:
                if presses >= MAX_EXPOSE_PRESSES:
                    raise HuntExit("多次揭发后仍未进入战斗，已停止。")
                presses += 1
                self.session.log("出现揭发提示，发送揭发输入。")
                self.session.press_key(self.actions.expose)
                deadline = self.clock() + self.settings.expose_seconds
                self._sleep()
                continue
            self._sleep()
        raise HuntExit("点击目标后未出现揭发提示或未进入战斗，已停止。")

    def _combat_and_settle(self) -> None:
        self.session.log("进入战斗，交接现有自动战斗输入。")
        self.combat.fight(self.settings.combat_timeout)
        self._guard()
        observation = self._wait_settlement()
        self.caught += 1
        self.session.log(f"已揭发 {self.caught} 个目标。")
        if observation.screen == SCREEN_CLAIM_OFFER and self.settings.claim_rewards:
            self._claim_and_wait_receipt(observation)
        self._leave_settlement()

    def _wait_settlement(self) -> Observation:
        deadline = self.clock() + self.settings.settle_seconds
        while self.clock() <= deadline:
            observation = self._observe()
            if observation.screen == SCREEN_DEFEAT:
                raise HuntExit("战斗失败，未领取奖励，已停止。")
            if observation.screen in SETTLEMENT_SCREENS:
                return observation
            self._sleep()
        raise HuntExit("战斗结束后未识别到结算或领奖界面，已停止。")

    def _claim_and_wait_receipt(self, offer: Observation) -> None:
        assert self.claim is not None
        decision = self.claim.evaluate(offer)
        if not decision.allowed:
            raise HuntExit(f"{decision.reason} 已停止。")
        button = offer.claim_button
        if button is None:
            raise HuntExit("领奖界面未识别到领取按钮，未点击领奖，已停止。")
        attempt = self.claim.limit - self.claim.remaining + 1
        self.session.log(
            f"领取第 {attempt} 次奖励：消耗 {offer.claim_cost} 空闲行程，"
            f"剩余 {offer.idle_remaining}。"
        )
        try:
            self.claim.dispatch(lambda: self.session.click(button.x, button.y))
        except Exception as exc:
            raise HuntExit(self.claim.with_pending(str(exc))) from exc

        deadline = self.clock() + self.settings.settle_seconds
        while self.clock() <= deadline:
            self._sleep()
            observation = self._observe()
            if observation.screen == SCREEN_CLAIM_RECEIPT:
                try:
                    self.claim.received()
                except HuntExit as exc:
                    raise HuntExit(self.claim.with_pending(str(exc))) from exc
                self.session.log(f"已确认第 {self.claim.confirmed} 次领奖到账。")
                return
            if observation.screen in (SCREEN_WORLD, SCREEN_RESULTS):
                break
        raise HuntExit(
            self.claim.with_pending("点击领取后未识别到领奖到账回执，无法确认到账，已停止。")
        )

    def _leave_settlement(self) -> None:
        deadline = self.clock() + self.settings.settle_seconds
        presses = 0
        last_press: Optional[float] = None
        while self.clock() <= deadline:
            observation = self._observe()
            if observation.screen == SCREEN_WORLD:
                return
            if observation.screen in SETTLEMENT_SCREENS:
                now = self.clock()
                if (presses < MAX_CLOSE_PRESSES and last_press is not None
                        and now - last_press < CLOSE_COOLDOWN_SECONDS):
                    self._sleep()
                    continue
                if presses < MAX_CLOSE_PRESSES:
                    presses += 1
                    last_press = now
                    self.session.log("关闭结算界面，返回街巷。")
                    self.session.press_key(self.actions.close_settlement)
            self._sleep()
        raise HuntExit("关闭结算界面后未回到街巷场景，已停止。")
