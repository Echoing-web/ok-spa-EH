"""Card team observation, card selection, and reshape confirmation flows for HotelEngine."""
from __future__ import annotations

from src.hotel import vision
from src.hotel.vision import (
    FrameView,
    HotelAction,
)
from src.hotel.config import cfg


class HotelCardMixin:
    def _reset_card(self, *, verified_change: bool = False):
        self._card_page = None
        self._card_select_at = None
        self._card_select_started_at = None
        self._card_read_started_at = None
        self._card_pick_unreadable = False
        self._card_confirm_at = None
        self._pending_card_title = None
        self._card_tooltip_at = None
        self._card_tooltip_clicks = 0
        self._card_policy_last_note = None
        if getattr(self, "_card_policy", None) is not None:
            # 确认键之后必须先看到另一张已识别页面，才把这次选择记为本局词条。
            # 空标题的过渡帧只清页面状态，保留待验证的选择，不把按键当到账。
            self._card_policy.leave_selection_page(verified_change=verified_change)

    def _card_policy_or_none(self):
        if self._card_policy_error is not None:
            return None
        if self._card_policy is None:
            try:
                from .card_policy import CardPolicy
                self._card_policy = CardPolicy()
            except Exception as exc:
                self._card_policy_error = f"{type(exc).__name__}: {exc}"
                self._log(f"礼宾卡/催化剂自动评分不可用，沿用原默认按键：{self._card_policy_error}")
                return None
        return self._card_policy

    def _observe_card_team(self, frame, now: float):
        policy = self._card_policy_or_none()
        if policy is None or policy.team_signature is not None:
            return
        had_team = policy.team_signature is not None
        try:
            policy.observe_party_frame(frame, now)
        except Exception as exc:
            self._log(f"礼宾卡评分队伍读取异常，忽略本帧：{type(exc).__name__}: {exc}")
            return
        if not had_team and policy.team_signature is not None:
            self._log(f"礼宾卡评分：轮盘队伍已连续两帧确认 {policy.team_signature}")

    def _card_pick_action(self, title: str, view: FrameView, now: float) -> HotelAction | None:
        """用数据驱动评分决定 1/2/3；读不全或没有正分时沿用中间键。

        原始点击时序、输入所有权与确认键仍全部由既有选卡状态机处理。
        """
        from .card_policy import CARD_STAGE_BY_TITLE, offers_for_view

        stage = CARD_STAGE_BY_TITLE.get(title)
        policy = self._card_policy_or_none()
        self._card_pick_unreadable = False
        if stage is None or policy is None:
            return None
        note = None
        choice = None
        retry_wait = False
        try:
            offers = offers_for_view(stage, view, policy.data)
            if offers is None:
                self._card_pick_unreadable = True
                if self._card_read_started_at is None:
                    self._card_read_started_at = now
                retry_wait = now - self._card_read_started_at < cfg('CARD_READ_GRACE_SECONDS')
                note = f"{title}：三张牌的名称/等级/徽章未全部可靠识别，沿用中间卡，不记录词条"
            else:
                choice = policy.choose(stage, offers)
                if choice is None:
                    note = f"{title}：三张牌均未达到正分阈值，沿用中间卡，不记录词条"
        except Exception as exc:
            note = f"{title}：自动评分异常，沿用中间卡：{type(exc).__name__}: {exc}"
        if note is not None and not retry_wait and note != self._card_policy_last_note:
            self._log(note)
            self._card_policy_last_note = note
        if choice is None:
            return None
        return HotelAction(
            "press",
            f"{title}：按 {choice.index + 1} 选择 {choice.offer.name}（{choice.reason}）",
            key=str(choice.index + 1),
        )

    def _reshape_step(self, view: FrameView, now: float) -> HotelAction | None:
        action = vision.reshape_action(view)
        if action is None:
            return None
        if (self._reshape_pressed_at is not None
                and now - self._reshape_pressed_at < cfg('RESHAPE_CONFIRM_RETRY_SECONDS')):
            self._known_wait = True
            return None
        if self._reshape_presses >= cfg('MAX_RESHAPE_CONFIRMS'):
            return HotelAction(
                "stop", "催化剂重塑：按F确认后页面仍未切换，已停止。",
            )
        return action

    def _card_step(self, view: FrameView, now: float) -> HotelAction | None:
        action = vision.card_action(view)
        title = view.text(vision.ROOM_TITLE, scale=view.text_scale)
        if action is None:
            if title not in vision._CARD_TITLES and self._card_page is not None:
                # 房间/结算等页面有可读标题才算换页；瞬时空帧不能确认选卡到账。
                self._reset_card(verified_change=bool(title.strip()))
            return None
        if title != self._card_page:
            if self._card_confirm_at is not None and self._card_policy is not None:
                # 两张不同类型的选卡页直接相接时，标题变化就是上一张已离开的证据。
                self._card_policy.leave_selection_page(verified_change=True)
                self._card_policy_last_note = None
            self._card_page = title
            self._card_select_at = None
            self._card_select_started_at = None
            self._card_read_started_at = None
            self._card_pick_unreadable = False
            self._card_confirm_at = None
            self._card_tooltip_at = None
            self._card_tooltip_clicks = 0
        if action.label == vision.CARD_TOOLTIP_CLOSE_LABEL:
            if self._card_tooltip_clicks >= cfg('MAX_CARD_TOOLTIP_CLICKS'):
                return HotelAction(
                    "stop", f"{title}：关闭词条提示后仍未回到选卡页，已停止。",
                )
            if (self._card_tooltip_at is not None
                    and now - self._card_tooltip_at < cfg('CARD_TOOLTIP_RETRY_SECONDS')):
                self._known_wait = True
                return None
            return action
        if action.key != "f":
            new_page_after_confirm = self._card_confirm_at is not None
            if self._card_confirm_at is not None:
                # Confirming a card can reveal another card with the same title
                # (for example a talent that grants several picks).  The new
                # page starts unlit again, so it needs its own selection
                # timers instead of inheriting the previous card's deadlines.
                self._card_confirm_at = None
                self._card_select_at = None
                self._card_select_started_at = None
                self._card_read_started_at = None
                self._card_pick_unreadable = False
                self._card_tooltip_at = None
                self._card_tooltip_clicks = 0
                # 同一个标题可能连续出现（一张天赋给多次选牌）。确认键
                # 生效后新页的棋子初始均未点亮，不能沿用上一页的评分。
                policy = self._card_policy
                if policy is not None:
                    self._card_policy_last_note = None
                    policy.leave_selection_page(verified_change=new_page_after_confirm)
            if self._card_select_started_at is not None:
                if now - self._card_select_started_at >= cfg('CARD_SELECT_TIMEOUT_SECONDS'):
                    return HotelAction(
                        "stop", f"{title}：按数字键选卡后确认按钮未点亮，已停止。",
                    )
                if (self._card_select_at is not None
                        and now - self._card_select_at < cfg('CARD_SELECT_RETRY_SECONDS')):
                    self._known_wait = True
                    return None
            self._pending_card_title = title
            pick = self._card_pick_action(title, view, now)
            if pick is not None:
                return pick
            if (self._card_pick_unreadable
                    and self._card_read_started_at is not None
                    and now - self._card_read_started_at < cfg('CARD_READ_GRACE_SECONDS')):
                # 选卡页刚入场时卡牌仍在滑入/淡入，先等画面稳定再读；
                # 不在第一两帧读不全时立刻退回中间键。
                self._known_wait = True
                return None
            return action
        if self._card_confirm_at is not None:
            if now - self._card_confirm_at >= cfg('CARD_CONFIRM_TIMEOUT_SECONDS'):
                return HotelAction(
                    "stop", f"{title}：确认后选卡页面未切换，已停止。",
                )
            self._known_wait = True
            return None
        self._pending_card_title = title
        return action
