"""Quota gating, early-exit, mid-chest, and speedrun completion flows for HotelEngine."""
from __future__ import annotations

from src.battle_vision import find_combat_hud
from src.hotel import vision
from src.hotel.vision import (
    FrameView,
    HotelAction,
    room_prompt,
)
from src.hotel.config import (
    HotelResult,
    cfg,
    engine_attr,
)


class HotelQuotaMixin:
    def _quota_reset_wait(self):
        self._quota_wait_room = None
        self._quota_wait_since = None
        self._quota_safe_frames = 0

    def _quota_blocks_combat(self) -> bool:
        """Quota reached in a non-final room: never take over a new fight."""
        return (
            self.max_rooms > 0
            and self._rooms_cleared >= self.max_rooms
            and self.last_progress is not None
            and self.last_progress[0] < self.last_progress[1]
        )

    def _quota_early(self, view, frame, now: float):
        """Pages before room evidence: finish an active save-exit, or hold
        instead of taking over another fight once the quota is reached."""
        if self.max_rooms <= 0:
            return None, False
        if self._quota_exit_active:
            action = self._quota_exit_action(view, frame, now)
            return action, action is None
        progress = self.last_progress
        if (
            progress is not None
            and progress[0] == progress[1]
            and self._final_cleared_room == progress
        ):
            # Final boss already defeated: keep the original reward/checkout flow.
            return None, False
        if (
            self._rooms_cleared >= self.max_rooms
            and engine_attr("find_combat_hud", find_combat_hud)(frame) is not None
        ):
            if (
                progress is None
                and not self.register_sent
                and self.resume
                and self._rooms_cleared == 0
            ):
                # Resuming inside a fight that was already running before the
                # task started: finish that one fight via the normal takeover.
                return None, False
            self._known_wait = True
            if self._quota_wait_since is None:
                self._quota_wait_since = now
            if now - self._quota_wait_since >= cfg('QUOTA_SAFE_TIMEOUT_SECONDS'):
                return HotelAction(
                    "stop",
                    f"已达最大房间数（{self.max_rooms} 间），但画面仍显示战斗状态，"
                    f"{cfg('QUOTA_SAFE_TIMEOUT_SECONDS'):g} 秒内未确认脱战安全室内状态，"
                    "已停止并保留当前画面（未按 Esc 保存，也未开始新的战斗）。",
                ), False
            return None, True
        return None, False

    def _quota_room(self, view, frame, now: float, room: tuple[int, int]):
        """Quota gate inside a confirmed room.  Returns (action, hold)."""
        if self.max_rooms <= 0:
            return None, False
        if room[0] == room[1] and self._final_cleared_room == room:
            # Final boss already defeated: keep the original reward/checkout flow.
            return None, False
        if self._quota_exit_active:
            action = self._quota_exit_action(view, frame, now)
            return action, action is None
        if self._rooms_cleared < self.max_rooms:
            self._quota_reset_wait()
            return None, False
        # Quota reached: never start another battle, never choose another door.
        self._known_wait = True
        if self._quota_wait_room != room or self._quota_wait_since is None:
            self._quota_wait_room = room
            self._quota_wait_since = now
            self._quota_safe_frames = 0
        if self._quota_safe(view, frame, room):
            self._quota_safe_frames += 1
            if self._quota_safe_frames >= cfg('QUOTA_SAFE_FRAMES'):
                return self._begin_quota_exit(now, room), False
            return None, True
        self._quota_safe_frames = 0
        if now - self._quota_wait_since >= cfg('QUOTA_SAFE_TIMEOUT_SECONDS'):
            return HotelAction(
                "stop",
                f"已达最大房间数（{self.max_rooms} 间），但战后选卡结束后 "
                f"{cfg('QUOTA_SAFE_TIMEOUT_SECONDS'):g} 秒内未能确认脱战安全室内状态，"
                "已停止并保留当前画面（未按 Esc 保存，也未继续战斗）。",
            ), False
        return None, True

    def _quota_safe(self, view, frame, room: tuple[int, int]) -> bool:
        """Positive evidence of a post-battle, card-completed safe indoor room:
        the same non-final room HUD, a readable next-room door prompt, no
        combat HUD or battle-result banner, no card page/title and no start
        prompt.  Anything else is treated as unknown and never saved from."""
        if self.last_progress != room or room[0] >= room[1]:
            return False
        if self._card_page is not None or self._pending_card_title is not None:
            return False
        if view.text(vision.ROOM_TITLE, scale=view.text_scale) in vision._CARD_TITLES:
            return False
        if vision.battle_result(view) is not None:
            return False
        if engine_attr("find_combat_hud", find_combat_hud)(frame) is not None:
            return False
        if not room_prompt(view, room):
            return False
        hint = vision.room_start_hint(view)
        if self._room_start(view) or (
            "开启战斗" in hint and "选择一扇门" not in hint
        ):
            return False
        return True

    def _begin_quota_exit(self, now: float, room: tuple[int, int]) -> HotelAction:
        self._quota_exit_active = True
        self._quota_started_at = now
        self._quota_esc_at = None
        self._quota_esc_presses = 0
        self._quota_keep_at = None
        self._quota_keep_clicks = 0
        self._quota_keep_clicked = False
        self._quota_done_frames = 0
        self._quota_reset_wait()
        self._log(
            f"已达最大房间数 {self.max_rooms} 间（本轮已清 {self._rooms_cleared} 间），"
            f"战后选卡已完成并确认房间 {room[0]}/{room[1]} 为脱战安全室内状态，"
            "按 Esc 选择「保留进度」保存并退出"
        )
        return HotelAction("press", cfg('QUOTA_ESC_LABEL'), key="esc")

    def _quota_exit_action(self, view, frame, now: float) -> HotelAction | None:
        pause = vision.pause_menu_action(view)
        if pause is not None:
            if self._quota_keep_clicks >= cfg('MAX_QUOTA_KEEP_CLICKS'):
                return HotelAction(
                    "stop",
                    "已达最大房间数：点击「保留进度」后仍未返回难度选择界面，"
                    "已停止并保留当前画面。",
                )
            if (
                self._quota_keep_at is None
                or now - self._quota_keep_at >= cfg('RETRY_SECONDS')
            ):
                return pause
            self._known_wait = True
            return None
        if self._quota_keep_clicked:
            if (
                vision.abandon_run_action(view) is not None
                or vision.rebook_run_action(view) is not None
                or vision.returned_home(view)
            ):
                self._quota_done_frames += 1
                if self._quota_done_frames >= cfg('HOME_CONFIRM_FRAMES'):
                    return HotelAction("quota_done", "达到最大房间数并保存退出")
                self._known_wait = True
                return None
            self._quota_done_frames = 0
            if (
                self._quota_started_at is not None
                and now - self._quota_started_at >= cfg('QUOTA_TIMEOUT_SECONDS')
            ):
                return HotelAction(
                    "stop",
                    "已达最大房间数：点击「保留进度」后未能确认已回到难度选择界面，"
                    "已停止并保留当前画面。",
                )
            self._known_wait = True
            return None
        if self._quota_esc_at is None or (
            now - self._quota_esc_at >= cfg('QUOTA_ESC_RETRY_SECONDS')
            and self._quota_esc_presses < cfg('MAX_QUOTA_ESC_PRESSES')
        ):
            return HotelAction("press", cfg('QUOTA_ESC_LABEL'), key="esc")
        if (
            self._quota_started_at is not None
            and now - self._quota_started_at >= cfg('QUOTA_TIMEOUT_SECONDS')
        ):
            return HotelAction(
                "stop",
                "已达最大房间数：按 Esc 后未识别到暂停菜单的「保留进度」按钮，"
                "已停止并保留当前画面（未继续战斗）。",
            )
        self._known_wait = True
        return None

    def _quota_complete_message(self) -> str:
        progress = (
            f"{self.last_progress[0]}/{self.last_progress[1]}"
            if self.last_progress else "未知"
        )
        return (
            f"已达最大房间数（{self.max_rooms} 间，本轮已清 {self._rooms_cleared} 间）："
            f"已通过暂停菜单「保留进度」保存进度并退出对局（当前停留 {progress}）。"
        )

    def _begin_lobby_cleanup(self, message: str) -> None:
        self._base_completion_message = message
        saved_rooms = list(self.rooms)
        self._reset_run_state()
        self.rooms = saved_rooms
        self._exit_clicked_at = None
        self._early_exit_clicked = False
        self._home_frames = 0
        self._known_wait = False
        self._lobby.start(self.clock())
        self._log("本轮完成，开始处理每周报酬/会员特权大厅收尾")
        self.session.sleep(cfg('ACTION_POLL_SECONDS'))

    def _finish_result(self, message: str, *, next_run_allowed: bool = True) -> HotelResult:
        self._info("旅馆完成", message)
        self._log(message)
        return HotelResult(
            True, message, tuple(self.rooms), self.actions,
            stamina_spent=self._budget.spent,
            next_run_allowed=next_run_allowed,
            room_details=self._timing_details(),
            unattributed_stamina=self._timing_unattributed_stamina,
        )

    def _completion_message(self) -> str:
        progress = (
            f"{self.last_progress[0]}/{self.last_progress[1]}"
            if self.last_progress else "未知"
        )
        spent = self._budget.spent
        if self.reward == "decline":
            return f"已完成希尔伯特旅馆免费流程并退出（本轮 {progress}）。"
        if self._paid_reward_fallback_note is not None:
            if spent:
                return (
                    f"已完成希尔伯特旅馆流程并退出（本轮 {progress}，"
                    f"{self._paid_reward_fallback_note}，最终奖励已放弃，"
                    f"本轮已消耗精力 {spent}）。"
                )
            return (
                f"已完成希尔伯特旅馆流程并退出（本轮 {progress}，"
                f"{self._paid_reward_fallback_note}，已改为放弃并离店，"
                "未消耗精力）。"
            )
        choice = self._reward_choice_used
        if choice not in ("single", "double"):
            choice = self.reward if self.reward in ("single", "double") else "single"
        reward_name = "单倍" if choice == "single" else "双倍"
        spent_part = f"，本轮消耗精力 {spent}" if spent else ""
        return (
            f"已完成希尔伯特旅馆流程并退出（本轮 {progress}，"
            f"结算奖励：{reward_name}领取{spent_part}）。"
        )

    def _early_completion_message(self) -> str:
        room = self._early_room or self.last_progress
        progress = f"{room[0]}/{room[1]}" if room else "未知"
        mode_name = (
            "四层速刷" if self.run_mode == "four_floor" else "首房周常"
        )
        return (
            f"速刷完成（{mode_name}）：本轮 {progress}，已通过暂停菜单退出战斗、"
            "确认退出并退出住宿中止结算页。"
        )

    def _finish_mid_chest(self, now: float) -> None:
        room = self._mid_chest_room
        if room is not None:
            self._chest_done_rooms.add(room)
        note = self._paid_reward_fallback_note
        if note:
            self._log(f"房间 {room} 住宿激励已放弃：{note}")
        self._mid_chest_active = False
        self._mid_chest_room = None
        self._mid_chest_clicked = False
        self._final_cleared_room = None
        self._final_stage = None
        self._prompt_missing_since = None
        self._settlement_search_since = None
        self._settlement_pressed_at = None
        self._settlement_presses = 0
        self._door_x = None
        self._door_seen_at = None
        self._door_turn_sample = None
        self._door_turn_sample_source = None
        self._bonus_waypoint_x = None
        self._bonus_waypoint_seen_at = None
        self._chest_search_since = None
        self._chest_presses = 0
        self._chest_pressed_at = None
        self._bonus_clicks = 0
        self._bonus_clicked_at = None
        self._paid_quote_started_at = None
        self._paid_quote_value = None
        self._paid_quote_polls = 0
        self._paid_reward_fallback_note = None
        self._reward_choice_used = None

    def _mid_chest_safe(self, view: FrameView, frame) -> bool:
        if view.text(vision.ROOM_TITLE, scale=view.text_scale) in vision._CARD_TITLES:
            return False
        if self._card_page is not None or self._pending_card_title is not None:
            return False
        if vision.battle_result(view) is not None:
            return False
        if engine_attr("find_combat_hud", find_combat_hud)(frame) is not None:
            return False
        if self._room_start(view):
            return False
        return True

    def _begin_mid_chest(self, room: tuple[int, int]) -> None:
        self._mid_chest_active = True
        self._mid_chest_room = room
        self._mid_chest_clicked = False
        self._final_cleared_room = room
        self._set_final_stage("reward")
        self._chest_search_since = None
        self._chest_presses = 0
        self._chest_pressed_at = None
        self._log(
            f"房间 {room[0]}/{room[1]} 战斗胜利：开始寻找「住宿激励」宝箱，"
            f"本轮预算剩余 {self._budget.remaining if not self._budget.unlimited else '不限'}"
        )

    def _mid_chest_step(
        self, view: FrameView, frame, now: float, room: tuple[int, int],
    ) -> tuple[HotelAction | None, bool]:
        if not self._mid_chest_active or self._mid_chest_room != room:
            return None, False
        if self._mid_chest_clicked or not self._mid_chest_safe(view, frame):
            return None, True
        prompt = vision.chest_interact_action(view)
        if prompt is not None:
            if self._chest_presses >= cfg('CHEST_GET_MAX_PRESSES'):
                return HotelAction(
                    "stop",
                    f"5/12 住宿激励宝箱已按 F {cfg('CHEST_GET_MAX_PRESSES')} 次仍未打开弹窗，"
                    "已停止并保留当前画面。",
                ), False
            if (
                self._chest_pressed_at is None
                or now - self._chest_pressed_at >= cfg('CHEST_INTERACT_COOLDOWN_SECONDS')
            ):
                self._chest_search_since = None
                return prompt, False
            return None, True
        target = vision.final_room_target(view, "reward")
        if target is not None:
            self._settlement_search_since = None
            self._chest_search_since = None
            x = target[0]
            self._learn_door_gain(x, now)
            self._door_x = x
            self._door_seen_at = now
            return self._final_target_action(x, "reward"), False
        recent = (
            self._door_x is not None
            and self._door_seen_at is not None
            and now - self._door_seen_at <= cfg('DOOR_MEMORY_SECONDS')
        )
        if recent:
            self._chest_search_since = None
            if self._door_turn_sample is None:
                return self._final_target_action(self._door_x, "reward"), False
            return None, True
        if self._chest_search_since is None:
            self._chest_search_since = now
        if now - self._chest_search_since >= cfg('CHEST_SEARCH_TIMEOUT_SECONDS'):
            self._log(
                f"房间 {room[0]}/{room[1]} 在 {cfg('CHEST_SEARCH_TIMEOUT_SECONDS'):g} 秒内"
                "未找到住宿激励宝箱，跳过并继续前进"
            )
            self._finish_mid_chest(now)
            return None, False
        return HotelAction(
            "turn", "寻找住宿激励宝箱", key=cfg('SEEK_TURN'),
        ), False

    def _speedrun_step(
        self, view: FrameView, frame, now: float, room: tuple[int, int],
    ) -> tuple[HotelAction | None, bool]:
        if self.run_mode == "full" or not self._new_run_registered:
            return None, False
        if self.run_mode == "four_floor":
            if room[1] != 12:
                return HotelAction(
                    "stop",
                    f"四层速刷仅适用于 12 间路线，当前为 {room[0]}/{room[1]}，"
                    "已停止并保留当前画面。",
                ), False
            if room[0] > 5:
                return HotelAction(
                    "stop",
                    f"四层速刷已超过目标房间 5/12（当前 {room[0]}/{room[1]}），"
                    "已停止并保留当前画面。",
                ), False
            target = (5, 12)
        else:
            target = (1, room[1])
        if room != target or room not in self._won_rooms:
            return None, False
        if not self._quota_safe(view, frame, room):
            if self._speedrun_wait_room != room or self._speedrun_wait_since is None:
                self._speedrun_wait_room = room
                self._speedrun_wait_since = now
            if now - self._speedrun_wait_since >= cfg('QUOTA_SAFE_TIMEOUT_SECONDS'):
                return HotelAction(
                    "stop",
                    f"速刷目标房间 {room[0]}/{room[1]} 战斗已结束，但 "
                    f"{cfg('QUOTA_SAFE_TIMEOUT_SECONDS'):g} 秒内未确认选卡完成、脱战且"
                    "选门提示稳定的安全状态，已停止并保留当前画面。",
                ), False
            return None, True
        self._speedrun_wait_room = None
        self._speedrun_wait_since = None
        return self._begin_early_exit(now, room), False

    def _begin_early_exit(self, now: float, room: tuple[int, int]) -> HotelAction:
        self._early_exit_active = True
        self._early_room = room
        self._early_started_at = now
        self._early_esc_at = None
        self._early_esc_presses = 0
        self._early_quit_at = None
        self._early_quit_clicks = 0
        self._early_confirm_at = None
        self._early_confirm_clicks = 0
        self._early_exit_at = None
        self._early_exit_clicks = 0
        self._early_exit_clicked = False
        mode_name = "四层速刷" if self.run_mode == "four_floor" else "首房周常"
        self._log(
            f"{mode_name}：目标房间 {room[0]}/{room[1]} 战斗胜利、选卡完成并确认"
            "选门提示，按 Esc 提前结算"
        )
        return HotelAction("press", cfg('EARLY_EXIT_ESC_LABEL'), key="esc")

    def _early_exit_step(self, view: FrameView, frame, now: float) -> HotelAction | None:
        quit_action = vision.pause_quit_action(view)
        if quit_action is not None:
            if self._early_quit_clicks >= cfg('MAX_EARLY_QUIT_CLICKS'):
                return HotelAction(
                    "stop",
                    "速刷提前结算：点击暂停菜单「退出战斗」后页面未切换，"
                    "已停止并保留当前画面。",
                )
            if (
                self._early_quit_at is None
                or now - self._early_quit_at >= cfg('EARLY_EXIT_RETRY_SECONDS')
            ):
                return quit_action
            return None
        confirm = vision.early_settle_confirm_action(view)
        if confirm is not None:
            if self._early_confirm_clicks >= cfg('MAX_EARLY_CONFIRM_CLICKS'):
                return HotelAction(
                    "stop",
                    "速刷提前结算：点击退出战斗确认按钮后页面未切换，"
                    "已停止并保留当前画面。",
                )
            if (
                self._early_confirm_at is None
                or now - self._early_confirm_at >= cfg('EARLY_EXIT_RETRY_SECONDS')
            ):
                return confirm
            return None
        summary = vision.early_settlement_exit_action(view)
        if summary is not None:
            if self._early_exit_clicks >= cfg('MAX_EARLY_EXIT_CLICKS'):
                return HotelAction(
                    "stop",
                    "速刷提前结算：点击「住宿中止」结算页「退出」后页面未关闭，"
                    "已停止并保留当前画面（未点击重新挑战）。",
                )
            if (
                self._early_exit_at is None
                or now - self._early_exit_at >= cfg('EARLY_EXIT_RETRY_SECONDS')
            ):
                return summary
            return None
        if vision.returned_home(view):
            return None
        if (
            self._early_quit_clicks == 0
            and self._early_confirm_clicks == 0
            and self._early_exit_clicks == 0
            and (
                self._early_esc_at is None
                or (
                    now - self._early_esc_at >= cfg('EARLY_EXIT_ESC_RETRY_SECONDS')
                    and self._early_esc_presses < cfg('MAX_EARLY_EXIT_ESC_PRESSES')
                )
            )
        ):
            return HotelAction("press", cfg('EARLY_EXIT_ESC_LABEL'), key="esc")
        if (
            self._early_started_at is not None
            and now - self._early_started_at >= cfg('EARLY_EXIT_TIMEOUT_SECONDS')
        ):
            return HotelAction(
                "stop",
                "速刷提前结算：等待暂停菜单「退出战斗」、退出确认或"
                "「住宿中止」结算页超时，已停止并保留当前画面。",
            )
        return None
