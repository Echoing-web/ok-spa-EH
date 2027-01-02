"""Abort chain, blind sweep/turn search, recovery, and combat retry flows for HotelEngine."""
from __future__ import annotations

from math import isfinite
from src.camera_control import (
    TURN_STEPS,
    turn_view,
)
from src.hotel import vision
from src.hotel.sweep import SweepTracker
from src.hotel.vision import (
    HotelAction,
    room_evidence,
)
from src.hotel.config import (
    HotelResult,
    cfg,
    engine_attr,
)


class HotelRecoveryMixin:
    def _abort_complete_message(self) -> str:
        pages = []
        if self._abort_saw_confirm:
            pages.append("客房寻珍确认页")
        if self._abort_saw_settlement:
            pages.append(f"结算页「{self._abort_settlement_title or '住宿中止'}」")
        where = "、".join(pages) or "住宿中止/客房寻珍"
        clicks = []
        if self._abort_confirm_clicks:
            clicks.append("确认")
        if self._abort_exit_clicks:
            clicks.append("退出")
        clicked = "、".join(clicks) or "无"
        return (
            f"识别到旅馆收尾页面（{where}）：仅按白名单点击「{clicked}」，"
            "已确认返回大世界/旅馆大厅，未点击「重新挑战」；"
            "本局以收尾页结束，已停止。"
        )

    def _complete_abort_chain(self, view, now: float) -> HotelAction | None:
        """Hand a finished whitelist chain back to retry/quota or stop."""
        if self._retry_pending:
            self._log(
                "旅馆收尾页已按白名单处理并返回可继续状态，继续执行战斗失败后的自动重试"
            )
            self._reset_abort_state()
            return None
        if self._quota_exit_active:
            self._log(
                "旅馆收尾页已按白名单处理并返回可继续状态，继续确认达到最大房间数后的保存退出"
            )
            self._reset_abort_state()
            return None
        message = self._abort_complete_message()
        if self._recovery_active:
            message += "寻路恢复因收尾页面中断，已停止并保留当前画面。"
        return HotelAction("stop", message)

    def _abort_recovery_action(
        self, view, frame, now: float,
    ) -> HotelAction | None:
        """Bounded H3 whitelist chain for 客房寻珍 / settlement pages.

        Only OCR-confirmed 「确认」 (客房寻珍) and 「退出」 (settlement) buttons
        may be clicked.  「重新挑战」 is never read or clicked, and any missing
        or ambiguous button leads to a zero-input diagnostic stop after a
        bounded timeout.
        """
        confirm_page = vision.abort_confirm_page(view)
        if confirm_page:
            self._abort_pending_at = None
            self._abort_saw_confirm = True
            if self._abort_stage != "confirm":
                self._abort_stage = "confirm"
                self._abort_stage_at = now
                self._log(
                    "识别到「客房寻珍」确认页：仅允许白名单「确认」按钮（不点重新挑战）"
                )
            action = vision.abort_confirm_action(view)
            if action is None:
                self._known_wait = True
                stage_at = (
                    self._abort_stage_at if self._abort_stage_at is not None else now
                )
                if now - stage_at >= cfg('ABORT_CONFIRM_TIMEOUT_SECONDS'):
                    return HotelAction(
                        "stop",
                        "识别到「客房寻珍」确认页，但未识别到白名单「确认」按钮，"
                        "已停止并保留当前画面（未点击任何按钮，未点重新挑战）。",
                    )
                return None
            if self._abort_confirm_clicks >= cfg('MAX_ABORT_CONFIRM_CLICKS'):
                return HotelAction(
                    "stop",
                    f"「客房寻珍」确认页点击「确认」{cfg('MAX_ABORT_CONFIRM_CLICKS')} 次后仍未离开，"
                    "已停止并保留当前画面（未点击其他按钮）。",
                )
            if (
                self._abort_confirm_at is not None
                and now - self._abort_confirm_at < cfg('RETRY_SECONDS')
            ):
                self._known_wait = True
                return None
            return action
        settlement_title = vision.abort_settlement_title(view)
        if settlement_title is not None:
            self._abort_pending_at = None
            self._abort_saw_settlement = True
            self._abort_settlement_title = settlement_title
            if self._abort_stage != "settlement":
                self._abort_stage = "settlement"
                self._abort_stage_at = now
                self._log(
                    f"识别到旅馆结算页「{settlement_title}」：仅允许白名单「退出」按钮（不点重新挑战）"
                )
            action = vision.abort_settlement_action(view)
            if action is None:
                self._known_wait = True
                stage_at = (
                    self._abort_stage_at if self._abort_stage_at is not None else now
                )
                if now - stage_at >= cfg('ABORT_SETTLEMENT_TIMEOUT_SECONDS'):
                    return HotelAction(
                        "stop",
                        f"识别到结算页「{settlement_title}」，但未识别到白名单「退出」按钮，"
                        "已停止并保留当前画面（未点击「重新挑战」或其他按钮）。",
                    )
                return None
            if self._abort_exit_clicks >= cfg('MAX_ABORT_EXIT_CLICKS'):
                return HotelAction(
                    "stop",
                    f"结算页「{settlement_title}」点击「退出」{cfg('MAX_ABORT_EXIT_CLICKS')} 次后仍未离开，"
                    "已停止并保留当前画面（未点击「重新挑战」）。",
                )
            if (
                self._abort_exit_at is not None
                and now - self._abort_exit_at < cfg('RETRY_SECONDS')
            ):
                self._known_wait = True
                return None
            return action
        if self._abort_stage == "confirm":
            if vision.returned_home(view) or vision.registration_level(view) is not None:
                return self._complete_abort_chain(view, now)
            if self._abort_confirm_at is None:
                # 页面在未点击任何按钮时离开：按误识别处理，回到普通流程。
                self._reset_abort_state()
                return None
            self._known_wait = True
            clicked_at = (
                self._abort_confirm_at if self._abort_confirm_at is not None else now
            )
            stage_at = (
                self._abort_stage_at if self._abort_stage_at is not None else now
            )
            if now - max(stage_at, clicked_at) >= cfg('ABORT_RETURN_TIMEOUT_SECONDS'):
                return HotelAction(
                    "stop",
                    "识别到「客房寻珍」确认页并点击「确认」后未能确认进入结算页或返回大世界，"
                    "已停止并保留当前画面（未点击「重新挑战」或其他按钮）。",
                )
            return None
        if self._abort_stage == "settlement":
            if vision.returned_home(view) or vision.registration_level(view) is not None:
                return self._complete_abort_chain(view, now)
            if vision.settlement_exit_action(view) is not None:
                # 收尾页已切到正常的「退房离店」结算页，交回普通结算退出流程。
                self._log("旅馆收尾页已切换到正常结算页，交回结算退出流程")
                self._reset_abort_state()
                return None
            self._known_wait = True
            stage_at = (
                self._abort_stage_at if self._abort_stage_at is not None else now
            )
            anchor = max(
                stage_at,
                self._abort_exit_at if self._abort_exit_at is not None else float("-inf"),
            )
            if now - anchor >= cfg('ABORT_RETURN_TIMEOUT_SECONDS'):
                return HotelAction(
                    "stop",
                    f"识别到结算页「{self._abort_settlement_title or '住宿中止'}」后未能确认返回大世界或旅馆大厅，"
                    "已停止并保留当前画面（未点击「重新挑战」）。",
                )
            return None
        if self._abort_pending_at is not None:
            self._known_wait = True
            if now - self._abort_pending_at >= cfg('ABORT_START_TIMEOUT_SECONDS'):
                return HotelAction(
                    "stop",
                    "战斗已中止，但未识别到「客房寻珍」确认页的白名单「确认」按钮或结算页的白名单「退出」按钮，"
                    "已停止并保留当前画面（未点击任何按钮，未点重新挑战）。",
                )
            return None
        return None

    def _search_turn_action(
        self, room: tuple[int, int], label: str, now: float,
    ) -> HotelAction:
        """Blind turn-sweep; recover the run when it finds nothing for too long."""
        self._timing_start_door(now)
        if self._search_since is None or self._search_room != room:
            self._search_since = now
            self._search_room = room
            self._sweep = None
        if (
            self._sweep is not None
            and self._sweep.complete
            and self._search_room == room
        ):
            return self._begin_recovery(
                now,
                f"在房间 {room[0]}/{room[1]} 已转满一圈仍未找到可寻路目标",
            )
        timeout = cfg('SEARCH_RECOVERY_TIMEOUT_SECONDS')
        if (
            self._sweep is not None
            and self._sweep.readable
            and self._sweep.tracking
            and not self._sweep.complete
        ):
            timeout = max(timeout, cfg('SEARCH_TRACKED_TIMEOUT_SECONDS'))
        if now - self._search_since >= timeout:
            return self._begin_recovery(
                now,
                f"在房间 {room[0]}/{room[1]} 转圈寻找可寻路目标超过 "
                f"{timeout:g} 秒，仍无法确认转满一圈",
            )
        return HotelAction("turn", label, key=cfg('SEEK_TURN'))

    def _blind_sweep_steps(self, action: HotelAction) -> tuple[int | None, ...]:
        """Mouse steps for one blind turn action.

        A steered turn carries its own proportional count.  A blind sweep
        aims for ``cfg('BLIND_SWEEP_TARGET_PIXELS')`` of camera travel split into
        full-width mouse steps, so a low-sensitivity camera still covers a
        full circle within the bounded search window instead of creeping a
        few degrees per OCR pass.
        """
        if action.step is not None:
            return (action.step,)
        default = TURN_STEPS.get(action.key)
        if action.key not in ("left", "right"):
            return (None,)
        gain = self._door_gain
        if gain is None or not isfinite(gain) or gain <= 0:
            return (None,)
        total = int(round(cfg('BLIND_SWEEP_TARGET_PIXELS') / gain))
        total = max(1, min(cfg('BLIND_SWEEP_MAX_COUNTS'), total))
        full = abs(int(default))
        sign = 1 if action.key == "right" else -1
        steps: list[int | None] = []
        while total > 0:
            chunk = min(full, total)
            step = sign * chunk
            if len(steps) == 0 and chunk == full:
                # Keep the default full-width step argument-free.
                steps.append(None)
            else:
                steps.append(step)
            total -= chunk
        return tuple(steps)

    def _sweep_turn(self, direction: str) -> bool:
        """Turn to the next view worth reading, following it in the picture.

        Returns False when the capture cannot be measured; the caller then
        falls back to the count-based blind sweep and its safety timeout.
        """
        if direction not in ("left", "right"):
            return False
        if self._sweep is None:
            self._sweep = SweepTracker()
        sweep = self._sweep
        sweep.observe(self.session.screen())
        if not sweep.readable:
            return False
        if not sweep.complete:
            start = sweep.travel
            for _ in range(cfg('SWEEP_MAX_TURNS_PER_LOOK')):
                step = sweep.step
                signed = -step if direction == "left" else step
                engine_attr("turn_view", turn_view)(
                    self.task, self.session, self.guard, direction,
                    feature="旅馆", step=signed,
                )
                self.session.sleep(cfg('TURN_POLL_SECONDS'))
                linked = sweep.observe(
                    self.session.screen(), turned=step, final=False)
                if not linked:
                    self.session.sleep(cfg('SWEEP_RETRY_SECONDS'))
                    linked = sweep.observe(
                        self.session.screen(), turned=step)
                if (
                    not linked
                    or sweep.complete
                    or abs(sweep.travel - start) >= cfg('SWEEP_LOOK_PIXELS')
                ):
                    break
        self.session.sleep(cfg('SWEEP_SETTLE_SECONDS'))
        return True

    def _begin_recovery(self, now: float, reason: str) -> HotelAction:
        if self._search_recoveries >= cfg('MAX_SEARCH_RECOVERIES'):
            return HotelAction(
                "stop",
                f"{reason}；已连续恢复 {cfg('MAX_SEARCH_RECOVERIES')} 次仍未找到可寻路目标，"
                "已停止并保留当前画面。",
            )
        self._search_recoveries += 1
        self._recovery_active = True
        self._recovery_started_at = now
        self._timing_start_renew(now)
        self._recovery_reason = reason
        self._recovery_esc_at = None
        self._recovery_esc_presses = 0
        self._keep_progress_at = None
        self._keep_progress_clicks = 0
        self._keep_progress_clicked = False
        self._rebook_at = None
        self._rebook_clicks = 0
        self._search_since = None
        self._search_room = None
        self._sweep = None
        self._pending = None
        self._log(f"{reason}，按 Esc 选择「保留进度」并「续订客房」重新进入")
        return HotelAction("press", cfg('RECOVERY_ESC_LABEL'), key="esc")

    def _recovery_action(self, view, frame, now: float) -> HotelAction | None:
        pause = vision.pause_menu_action(view)
        if pause is not None:
            if self._keep_progress_clicks >= cfg('MAX_KEEP_PROGRESS_CLICKS'):
                return HotelAction(
                    "stop",
                    "点击「保留进度」后仍未返回难度选择界面，已停止并保留当前画面。",
                )
            if (
                self._keep_progress_at is None
                or now - self._keep_progress_at >= cfg('RETRY_SECONDS')
            ):
                return pause
            self._known_wait = True
            return None
        if self._keep_progress_clicked:
            rebook = vision.rebook_run_action(view)
            if rebook is not None:
                if self._rebook_clicks >= cfg('MAX_REBOOK_CLICKS'):
                    return HotelAction(
                        "stop",
                        "点击「续订客房」后仍未进入房间，已停止并保留当前画面。",
                    )
                if (
                    self._rebook_at is None
                    or now - self._rebook_at >= cfg('RETRY_SECONDS')
                ):
                    return rebook
                self._known_wait = True
                return None
            room, _tier = room_evidence(
                view, expected=self.expected_tier, include_tier=False,
            )
            if room is not None:
                if self.last_progress is not None and room != self.last_progress:
                    return HotelAction(
                        "stop",
                        f"续订客房后进入的房间 {room[0]}/{room[1]} 与原进度不符，"
                        "已停止并保留当前画面。",
                    )
                self._finish_recovery(now, room)
                return None
        elif (
            self._recovery_esc_at is None
            or (
                now - self._recovery_esc_at >= cfg('RECOVERY_ESC_RETRY_SECONDS')
                and self._recovery_esc_presses < cfg('MAX_RECOVERY_ESC_PRESSES')
            )
        ):
            return HotelAction("press", cfg('RECOVERY_ESC_LABEL'), key="esc")
        if (
            self._recovery_started_at is not None
            and now - self._recovery_started_at >= cfg('RECOVERY_TIMEOUT_SECONDS')
        ):
            return HotelAction(
                "stop",
                "按 Esc 保留进度并续订客房后未能重新进入房间，已停止并保留当前画面。",
            )
        self._known_wait = True
        return None

    def _finish_recovery(self, now: float, room: tuple[int, int]):
        self._timing_pause_renew(now)
        self._recovery_active = False
        self._recovery_started_at = None
        self._recovery_reason = ""
        self._recovery_esc_at = None
        self._recovery_esc_presses = 0
        self._keep_progress_at = None
        self._keep_progress_clicks = 0
        self._keep_progress_clicked = False
        self._rebook_at = None
        self._rebook_clicks = 0
        self._search_since = None
        self._search_room = None
        self._sweep = None
        self._pending = None
        final_cleared_room = self._final_cleared_room
        final_stage = self._final_stage
        self._reset_approach()
        if final_cleared_room == room:
            # 最终房已击败首领后寻找结算点也会触发恢复；重进同一房间时
            # 必须保留领奖/退房阶段，避免重新寻找已经消失的「住宿激励」。
            self._final_cleared_room = final_cleared_room
            self._final_stage = final_stage
            self._final_walks_without_prompt = 0
            self._final_side_steps = 0
        if self._shop_visited_room == room:
            # 重新进入同一房间后给它一个新的战斗门搜索窗口；商店仍记为
            # 已离开，避免再次走进商店形成循环。
            self._shop_visited_at = now
        self._log(
            f"已通过「保留进度」→「续订客房」重新进入房间 "
            f"{room[0]}/{room[1]}，继续寻找目标"
        )

    def _begin_retry(self, outcome) -> HotelResult | None:
        if self.run_mode != "full":
            return self._stop(
                "速刷模式战斗失败，已停止并保留当前画面（不自动重试、不重新登记）。",
                outcome.frame,
            )
        if self._combat_retries >= cfg('MAX_COMBAT_RETRIES'):
            return self._stop(
                f"旅馆战斗失败后已自动重试 {cfg('MAX_COMBAT_RETRIES')} 次仍未通过，"
                "已停止并保留当前画面。",
                outcome.frame,
            )
        self._combat_retries += 1
        self._retry_pending = True
        self._retry_started_at = self.clock()
        self._abandon_clicked_at = None
        self._search_since = None
        self._search_room = None
        self._sweep = None
        self._pending = None
        self._reset_approach()
        self._log(
            f"战斗失败，准备点击「终止并结算」后自动重试"
            f"（第 {self._combat_retries} 次）"
        )
        return None

    def _retry_action(self, view, frame, now: float) -> HotelAction | None:
        if self._abandon_clicked_at is None:
            abandon = vision.abandon_run_action(view)
            if abandon is not None:
                return abandon
            if now - self._retry_started_at >= cfg('RETRY_CONFIRM_TIMEOUT_SECONDS'):
                return HotelAction(
                    "stop",
                    "战斗失败后未识别到「终止并结算」按钮，已停止并保留当前画面。",
                )
            self._known_wait = True
            return None
        if (
            vision.abandon_run_action(view) is not None
            or vision.rebook_run_action(view) is not None
        ):
            if now - self._abandon_clicked_at >= cfg('RECOVERY_TIMEOUT_SECONDS'):
                return HotelAction(
                    "stop",
                    "点击「终止并结算」后仍停留在当前对局页面，已停止并保留当前画面。",
                )
            self._known_wait = True
            return None
        if vision.settlement_exit_action(view) is not None:
            # 终止后若先出现结算摘要页，由正常的「退出」流程离开；离开大厅后
            # 这里再清空本轮状态并重新登记，不会把失败结算当成通关。
            return None
        if (
            vision.registration_level(view) is not None
            or vision.returned_home(view)
        ):
            self._finish_retry()
            return None
        if now - self._abandon_clicked_at >= cfg('RECOVERY_TIMEOUT_SECONDS'):
            return HotelAction(
                "stop",
                "点击「终止并结算」后未能返回旅馆大厅，已停止并保留当前画面。",
            )
        self._known_wait = True
        return None

    def _finish_retry(self):
        self._retry_pending = False
        self._retry_started_at = None
        self._abandon_clicked_at = None
        self._search_recoveries = 0
        self._reset_run_state()
        self._log("已终止失败的住宿，重新登记入住")
