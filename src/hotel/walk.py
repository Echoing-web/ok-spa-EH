"""Movement, approach, supply-bypass, hourglass, and back-walk primitives for HotelEngine."""
from __future__ import annotations

from src.hotel import vision
from src.hotel.vision import (
    FrameView,
    HotelAction,
    door_direction,
    door_target,
    room_evidence,
    room_prompt,
    special_stop,
)
from src.hotel.config import (
    HotelResult,
    cfg,
)


class HotelWalkMixin:
    def _hold_walk(
        self, seconds: float, *, final: bool = False, bonus: bool = False,
        hourglass: bool = False,
        back: bool = False, back_side: str | None = None, bypass: bool = False,
        strafe: str | None = None,
    ):
        """Hold W (optionally with D), S, a strafe key, or A/D alone while polling frames."""
        session = self.session
        if strafe in cfg('FINAL_SIDESTEP_SIDES'):
            keys = [strafe]
        elif back:
            side = back_side if back_side in cfg('APPROACH_BACK_SIDES') else None
            keys = ["s", side] if side is not None else ["s"]
        else:
            keys = ["w", "d"] if bypass else ["w"]
        for key in keys:
            session.key_down(key)
        try:
            end = self.clock() + float(seconds)
            while True:
                self.guard()
                remaining = end - self.clock()
                if remaining <= 0:
                    return None
                session.sleep(min(cfg('WALK_POLL_SECONDS'), remaining))
                self.guard()
                frame = session.screen()
                view = self.reader(frame)
                if (
                    not final and not bonus and not hourglass and not bypass
                    and not back and strafe is None and self._approach_supply
                ):
                    # Merchant approach: only the interaction prompt and room
                    # change matter here.  Running the door/tile and reshape
                    # scans on every poll kept W held ~1.7s instead of the
                    # intended 0.46s step and carried the character past the
                    # merchant into the wall.
                    entry = vision.shop_entry_prompt(view)
                    if entry is not None:
                        self._walk_stop_frame = frame
                        return ("shop_prompt", entry)
                    target = vision.supply_walk_target(view)
                    if (
                        target is not None
                        and vision.door_direction(target[0])[0] != "w"
                    ):
                        return ("lost", None)
                    room, _tier = room_evidence(view, include_tier=False)
                    if room is None:
                        self._walk_stop_frame = frame
                        return ("lost", None)
                    if self.last_progress and room != self.last_progress:
                        return ("room", room)
                    if self.clock() >= end:
                        return None
                    continue
                if hourglass and self._room_start(view):
                    # The hourglass F prompt only stays while the character is
                    # inside the interaction range.  Notice it on this frame,
                    # before the popup/HUD OCR runs, so W is released before
                    # momentum carries the character past the glass.
                    self._walk_stop_frame = frame
                    return ("start", None)
                stop = special_stop(view)
                if stop:
                    self._walk_stop_frame = frame
                    return ("stop", stop)
                if vision.reshape_page(view):
                    if bypass:
                        self._walk_stop_frame = frame
                    return ("lost", None)
                # In the cleared final room the central F prompt can appear
                # while W is still held.  Check it before HUD OCR and stop
                # immediately: waiting for another stable main-loop frame
                # lets the player's momentum carry them past the reward or
                # checkout point before F is pressed.
                if (
                    final
                    and self._final_cleared_room is not None
                    and self._final_cleared_room == self.last_progress
                ):
                    if self._mid_chest_active:
                        prompt = vision.chest_interact_action(view)
                    else:
                        prompt = vision.settlement_action(
                            view, self._final_stage or "reward",
                        )
                    if prompt is not None:
                        self._walk_stop_frame = frame
                        return ("settlement", prompt)
                room, _tier = room_evidence(view, include_tier=False)
                if room is None:
                    if bypass:
                        self._walk_stop_frame = frame
                    return ("lost", None)
                if self.last_progress and room != self.last_progress:
                    return ("room", room)
                final_cleared = (
                    final and self._final_cleared_room == room
                )
                if self._room_start(view) or (
                    final
                    and not final_cleared
                    and vision.final_boss_action(view) is not None
                ):
                    self._walk_stop_frame = frame
                    return ("start", None)
                if bypass:
                    # Any heal or shop F within the bypass must not swallow W+D.
                    if (
                        self._supply_room_heal(view)
                        or vision.shop_exit_action(view) is not None
                    ):
                        self._walk_stop_frame = frame
                        return ("bypass", None)
                if back:
                    # Stop reversing as soon as the chosen battle door's badge
                    # or icon is back in view; the next action resumes walking.
                    if self._visible_battle_target(
                        view, room, self.clock(),
                    ) is not None:
                        return ("lost", None)
                elif hourglass:
                    # Reaching the hourglass returns to the normal door-choice
                    # prompt.  Stop moving as soon as that prompt is back so
                    # the next action can pick a door without overshooting.
                    if room_prompt(view, room):
                        return ("lost", None)
                    # The hourglass badge can drift off the centre line while
                    # walking.  Stop early and let the main loop steer again
                    # instead of holding W past the hourglass for the whole
                    # hold window.
                    target = vision.hourglass_target(view)
                    if (
                        target is not None
                        and abs(target[0] - vision.HOURGLASS_AIM_X)
                        > vision.HOURGLASS_ALIGN_PX
                    ):
                        return ("lost", None)
                elif bonus:
                    # A battle door may become readable again while walking to
                    # the temporary 住宿激励 waypoint.  Release W at once so the
                    # next action steers onto the door instead.
                    if self._visible_battle_target(
                        view, room, self.clock(),
                    ) is not None:
                        return ("lost", None)
                elif (
                    not final
                    and self._approach_started_at is not None
                    and not self._approach_supply
                ):
                    # The chosen battle door can drift left of the aim point
                    # while walking.  Stop holding W as soon as that happens so
                    # the next action can turn back onto it.  A target to the
                    # right of the aim point may be another battle door left
                    # over after the chosen badge faded; never chase it.
                    target = self._visible_battle_target(
                        view, room, self.clock(),
                    )
                    if (
                        target is not None
                        and target[0]
                        < vision.DOOR_AIM_X - vision.DOOR_ALIGN_PX
                    ):
                        return ("lost", None)
                elif not final and (
                    self._approach_started_at is None or self._approach_supply
                ):
                    if self._approach_supply:
                        # Once a shop label has been chosen, only that shop
                        # steers the walk.  A battle door visible on the same
                        # frames must not release W or pull the camera away.
                        _battle, target = vision.door_choices(view)
                    else:
                        target = door_target(view, allow_supply=False)
                    # Near the door the floating label disappears before the
                    # interaction prompt does.  That is expected: keep holding
                    # W until the room changes or the walk timeout expires.
                    if target is not None and door_direction(target[0])[0] != "w":
                        return ("lost", None)
                if self.clock() >= end:
                    return None
        finally:
            for key in reversed(keys):
                session.key_up(key)

    @staticmethod
    def _room_start(view: FrameView) -> bool:
        hint = vision.room_start_hint(view)
        return (
            view.text(vision.INTERACTION, scale=view.text_scale) == "开启战斗"
            and view.text(vision.INTERACTION_KEY, scale=view.text_scale) == "F"
            and "开启战斗" in hint
            and "选择一扇门" not in hint
        )

    @staticmethod
    def _supply_room_heal(view: FrameView) -> bool:
        return (
            view.text(vision.INTERACTION, scale=view.text_scale) == "恢复生命值"
            and view.text(vision.INTERACTION_KEY, scale=view.text_scale) == "F"
        )

    def _perform_supply_bypass(self) -> HotelResult | None:
        """Go forward-right around the heal point/NPC, then resume normal targeting."""
        self.actions += 1
        self._pending = None
        self._walk_stop_frame = None
        self._info("旅馆阶段", "右前绕行补给点")
        self._log("补给点：按住 W+D 右前绕开回血点和商店 NPC，不按 F")
        outcome = self._hold_walk(
            cfg('SUPPLY_BYPASS_WALK_SECONDS'), bypass=True,
        )
        if outcome is not None:
            kind, value = outcome
            if kind == "stop":
                return self._stop(value, self._walk_stop_frame)
            if kind == "start":
                self.session.sleep(cfg('ACTION_POLL_SECONDS'))
                return None
            if kind == "corridor":
                return self._stop("右前绕行后未确认当前房间，已停止并保留当前画面。",
                                  self._walk_stop_frame)
            if kind == "bypass":
                self._log("右前绕行途中出现交互提示，松开 W+D 后回到补给的绕行步骤")
            if kind == "lost":
                return self._stop(
                    "右前绕行后未确认当前房间，已停止并保留当前画面。",
                    self._walk_stop_frame,
                )
            if kind == "room":
                self._observe_room(value)
        self._supply_bypass_frame = self.session.screen()
        self.session.sleep(cfg('ACTION_POLL_SECONDS'))
        return None

    def _perform_hourglass_walk(self) -> HotelResult | None:
        self.actions += 1
        self._pending = None
        self._walk_stop_frame = None
        self._info("旅馆阶段", "靠近沙漏")
        self._log("按住前进靠近沙漏并监听开战提示")
        outcome = self._hold_walk(cfg('HOURGLASS_WALK_SECONDS'), hourglass=True)
        if outcome is not None:
            kind, value = outcome
            if kind == "stop":
                return self._stop(value, self._walk_stop_frame)
            if kind == "start":
                # _hold_walk already confirmed the same three-field F prompt
                # the main loop checks.  Press F right away instead of waiting
                # for a second stable main-loop frame: W has just been
                # released and the extra OCR round-trip can carry the
                # character out of interaction range.
                final_room = (
                    self.last_progress is not None
                    and self.last_progress[0] == self.last_progress[1]
                )
                return self._execute(HotelAction(
                    "battle",
                    "开始旅馆首领战斗" if final_room else "开始旅馆简化战斗",
                    key="f",
                ))
            if kind == "room":
                self._observe_room(value)
        self.session.sleep(cfg('ACTION_POLL_SECONDS'))
        return None

    def _perform_walk(
        self, *, final: bool = False, bonus: bool = False,
        hourglass: bool = False,
        back: bool = False, back_key: str | None = None, bypass: bool = False,
        strafe: str | None = None,
    ) -> HotelResult | None:
        if hourglass:
            return self._perform_hourglass_walk()
        if bypass:
            return self._perform_supply_bypass()
        if back:
            return self._perform_back_walk(back_key)
        strafe = strafe if strafe in cfg('FINAL_SIDESTEP_SIDES') else None
        if not final and not bonus and self._approach_started_at is None:
            self._approach_started_at = self.clock()
            self._approach_room = self.last_progress
            self._timing_start_door(self._approach_started_at)
        if not final and not bonus and self._approach_walk_blind:
            self._approach_blind_walks += 1
            self._approach_walk_blind = False
        if strafe is not None:
            self._final_walks_without_prompt = 0
            self._final_side_steps += 1
        self.actions += 1
        self._pending = None
        self._walk_stop_frame = None
        side_name = "左" if strafe == "a" else "右"
        phase = (
            f"最终房卡门：向{side_name}平移纠正路线" if strafe
            else "靠近最终房交互点" if final
            else "靠近住宿激励路标" if bonus
            else "靠近补给商店" if self._approach_supply
            else "靠近战斗门"
        )
        self._info("旅馆阶段", phase)
        self._log(
            f"最终房卡门：按住 {strafe.upper()} 向{side_name}平移纠正路线"
            if strafe
            else "按住前进前往最终房交互点并监听中央交互提示"
            if final
            else "按住前进前往住宿激励临时路标，发现门牌后切换"
            if bonus else "按住前进并监听新帧"
        )
        if strafe is not None:
            seconds = cfg('FINAL_SIDESTEP_SECONDS')
        elif final:
            seconds = cfg('FINAL_TARGET_WALK_SECONDS')
        elif bonus:
            seconds = cfg('BONUS_WAYPOINT_WALK_SECONDS')
        else:
            if self._approach_supply:
                seen = (
                    self._door_seen_at is not None
                    and self.clock() - self._door_seen_at
                    <= cfg('DOOR_MEMORY_SECONDS')
                )
                seconds = (
                    cfg('SHOP_DOOR_WALK_SECONDS')
                    if seen else cfg('SHOP_APPROACH_WALK_SECONDS')
                )
            else:
                seconds = cfg('ROOM_WALK_SECONDS')
        outcome = self._hold_walk(
            seconds, final=final, bonus=bonus, strafe=strafe,
        )
        if final and strafe is None:
            self._final_walks_without_prompt += 1
        if outcome is not None:
            kind, value = outcome
            if kind == "stop":
                return self._stop(value, self._walk_stop_frame)
            if kind == "start":
                self.session.sleep(cfg('ACTION_POLL_SECONDS'))
                return None
            if kind == "settlement":
                self._final_walks_without_prompt = 0
                self._final_side_steps = 0
                return self._press_settlement_from_walk(value)
            if kind == "shop_prompt":
                return self._press_shop_entry_from_walk(value)
            if kind == "room":
                self._observe_room(value)
        self.session.sleep(cfg('ACTION_POLL_SECONDS'))
        return None

    def _press_settlement_from_walk(
        self, action: HotelAction,
    ) -> HotelResult | None:
        """Press F immediately after spotting a final-room prompt mid-walk."""
        stage = self._final_stage or "reward"
        if self._mid_chest_active:
            if self._chest_presses >= cfg('CHEST_GET_MAX_PRESSES'):
                return self._stop(
                    f"5/12 住宿激励宝箱已按 F {cfg('CHEST_GET_MAX_PRESSES')} 次仍未打开弹窗，"
                    "已停止并保留当前画面。",
                    self._walk_stop_frame,
                )
            now = self.clock()
            if (
                self._chest_pressed_at is not None
                and now - self._chest_pressed_at < cfg('CHEST_INTERACT_COOLDOWN_SECONDS')
            ):
                self._known_wait = True
                self.session.sleep(cfg('ACTION_POLL_SECONDS'))
                return None
            self._log(
                "奔跑途中识别到「5/12 住宿激励宝箱」F 交互提示，"
                "立即松开前进并按 F"
            )
            return self._execute(action)
        if self._settlement_presses >= cfg('MAX_SETTLEMENT_PRESSES'):
            return self._stop(
                self._final_press_failure_message(stage),
                self._walk_stop_frame,
            )
        now = self.clock()
        if (
            self._settlement_pressed_at is not None
            and now - self._settlement_pressed_at < cfg('RETRY_SECONDS')
        ):
            self._known_wait = True
            self.session.sleep(cfg('ACTION_POLL_SECONDS'))
            return None
        self._log(
            f"奔跑途中识别到「{self._final_target_name(stage)}」交互提示，"
            "立即松开前进并按 F"
        )
        return self._execute(action)

    def _press_shop_entry_from_walk(self, action: HotelAction) -> HotelResult | None:
        """Press F once the in-world merchant prompt is seen during approach."""
        now = self.clock()
        if self._shop_entry_at is not None and now - self._shop_entry_at < cfg('RETRY_SECONDS'):
            self._known_wait = True
            self.session.sleep(cfg('ACTION_POLL_SECONDS'))
            return None
        if self._shop_entry_presses >= cfg('MAX_SHOP_ENTRY_PRESSES'):
            return self._stop(
                f"补给商店 NPC 的 F 交互提示已按 {cfg('MAX_SHOP_ENTRY_PRESSES')} 次仍未打开商店，"
                "已停止并保留当前画面。",
                self._walk_stop_frame,
            )
        self._log("靠近补给商店途中读到 NPC「F 交互提示」，已松开前进并立即按 F 打开商店")
        return self._execute(action)

    def _perform_back_walk(self, back_key: str | None = None) -> HotelResult | None:
        side = (
            back_key[-1]
            if back_key and back_key[-1] in cfg('APPROACH_BACK_SIDES')
            else self._approach_back_side
        )
        self._approach_back_side = "d" if side == "a" else "a"
        self.actions += 1
        self._pending = None
        self._walk_stop_frame = None
        self._timing_start_door(self._timing_now())
        self._info("旅馆阶段", "斜向后撤寻找战斗门图标")
        self._log(f"按住 S+{side.upper()} 斜向后撤寻找战斗门图标")
        outcome = self._hold_walk(
            cfg('APPROACH_BACK_WALK_SECONDS'), back=True, back_side=side,
        )
        if outcome is not None:
            kind, value = outcome
            if kind == "stop":
                return self._stop(value, self._walk_stop_frame)
            if kind == "start":
                self.session.sleep(cfg('ACTION_POLL_SECONDS'))
                return None
            if kind == "bypass":
                self._walk_stop_frame = None
            if kind == "room":
                self._observe_room(value)
        self.session.sleep(cfg('ACTION_POLL_SECONDS'))
        return None
