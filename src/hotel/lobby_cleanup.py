"""Post-run lobby cleanup: weekly free rewards and membership perks.

The cleanup only runs after a completed hotel run.  Every click is returned to
the engine as a regular HotelAction so it goes through the shared foreground
adapter and the standard hover/recheck/hold/settle click sequence.  Any
uncertain receipt stops without clicking the same control again.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

from src.hotel import vision
from src.hotel.vision import HotelAction

CLEANUP_NAV_TIMEOUT_SECONDS = 120.0
WEEKLY_OPEN_RETRY_SECONDS = 2.0
WEEKLY_OPEN_TIMEOUT_SECONDS = 15.0
MAX_WEEKLY_OPEN_CLICKS = 3
WEEKLY_VERIFY_SECONDS = 10.0
WEEKLY_CLOSE_RETRY_SECONDS = 2.0
WEEKLY_CLOSE_TIMEOUT_SECONDS = 15.0
MAX_WEEKLY_CLOSE_CLICKS = 3
PERKS_OPEN_RETRY_SECONDS = 2.0
PERKS_OPEN_TIMEOUT_SECONDS = 15.0
MAX_PERKS_OPEN_CLICKS = 3
PERKS_VERIFY_SECONDS = 10.0
PERKS_UNREADABLE_SECONDS = 5.0
PERKS_NO_NODE_SECONDS = 6.0
PERKS_SELECT_SECONDS = 6.0
PERKS_CLOSE_RETRY_SECONDS = 2.0
PERKS_CLOSE_TIMEOUT_SECONDS = 15.0
MAX_PERKS_CLOSE_CLICKS = 3

_WEEKLY_CLAIM = re.compile(r"^每周报酬：领取第([1-6])档$")


@dataclass(frozen=True)
class LobbyStep:
    status: str  # action | wait | done | not_ours | stop
    action: HotelAction | None = None
    message: str = ""


def _action(action: HotelAction) -> LobbyStep:
    return LobbyStep("action", action)


def _wait() -> LobbyStep:
    return LobbyStep("wait")


def _stop(message: str) -> LobbyStep:
    return LobbyStep("stop", HotelAction("stop", message))


class LobbyCleanup:
    def __init__(self, engine, *, weekly: bool = False, perks: bool = False):
        self.engine = engine
        self.weekly_enabled = bool(weekly)
        self.perks_enabled = bool(perks)
        self.active = False
        self.started_at: float | None = None
        self.notes: list[str] = []
        # weekly state
        self.week_done = not self.weekly_enabled
        self.week_opened = False
        self.week_open_at: float | None = None
        self.week_open_clicks = 0
        self.week_page_since: float | None = None
        self.week_attempted: set[int] = set()
        self.week_confirmed: set[int] = set()
        self.week_awaiting: int | None = None
        self.week_awaiting_at: float | None = None
        self.week_ledger_id: str | None = None
        self.week_stuck_since: float | None = None
        self.week_closing = False
        self.week_close_at: float | None = None
        self.week_close_clicks = 0
        self.week_done_seen = 0
        # perks state
        self.perks_done = not self.perks_enabled
        self.perks_opened = False
        self.perks_open_at: float | None = None
        self.perks_open_clicks = 0
        self.perks_page_since: float | None = None
        self.perks_ring_clicked = False
        self.perks_ring_at: float | None = None
        self.perks_clicked_item: vision.PerkState | None = None
        self.perks_clicked_at: float | None = None
        self.perks_ledger_id: str | None = None
        self.perks_note_recorded = False
        self.perks_closing = False
        self.perks_close_at: float | None = None
        self.perks_close_clicks = 0
        self._proposed_perk_item: vision.PerkState | None = None
        self._executing_perk_item: vision.PerkState | None = None

    # ---- lifecycle -------------------------------------------------------
    def start(self, now: float) -> bool:
        if not (self.weekly_enabled or self.perks_enabled):
            return False
        self.active = True
        self.started_at = now
        return True

    def summary(self) -> str:
        return "；".join(self.notes)

    def _info(self, message: str) -> None:
        info = getattr(self.engine, "_info", None)
        if callable(info):
            info("旅馆收尾", message)

    def _log(self, message: str) -> None:
        log = getattr(self.engine, "_log", None)
        if callable(log):
            log(message)

    def _ledger_blocked(self, group: str) -> str | None:
        check = getattr(self.engine, "_ledger_blocked", None)
        if not callable(check):
            return None
        if check(group):
            return (
                f"{group} 存在待核验的扣费记录或记录文件损坏，"
                "未执行新的领取/激活，请先手动核对。"
            )
        return None

    def _ledger_prepare(self, group: str, kind: str, detail: dict) -> tuple[str | None, str | None]:
        prepare = getattr(self.engine, "_ledger_prepare", None)
        if not callable(prepare):
            return None, None
        return prepare(group, kind, detail)

    def _ledger_settle(self, record_id: str | None) -> str | None:
        if not record_id:
            return None
        settle = getattr(self.engine, "_ledger_settle", None)
        if not callable(settle):
            return None
        ok, error = settle(record_id)
        if not ok:
            return error or "无法保存已核验的领取结果，请核对待核记录。"
        return None

    # ---- input hooks -----------------------------------------------------
    def handles(self, action: HotelAction) -> bool:
        if not self.active or action.kind != "click":
            return False
        label = action.label
        return (
            label.startswith("大厅：打开每周报酬")
            or label.startswith("每周报酬：领取第")
            or label == "关闭每周报酬"
            or label.startswith("大厅：打开会员特权")
            or label == "会员特权：选择节点"
            or label.startswith("会员特权：激活")
            or label == "关闭会员特权"
        )

    def before_execute(self, action: HotelAction, now: float) -> str | None:
        if not self.handles(action):
            return None
        label = action.label
        if label == "大厅：打开每周报酬":
            return self._ledger_blocked("hotel_weekly")
        if _WEEKLY_CLAIM.match(label):
            blocked = self._ledger_blocked("hotel_weekly")
            if blocked:
                return blocked
            index = int(_WEEKLY_CLAIM.match(label).group(1))
            token, error = self._ledger_prepare(
                "hotel_weekly", "hotel_weekly_claim",
                {"tier": index, "max_tiers": vision.WEEKLY_TIER_COUNT,
                 "max_points": vision.WEEKLY_MAX_POINTS},
            )
            if error:
                return error
            self.week_ledger_id = token
            return None
        if label.startswith("大厅：打开会员特权"):
            return self._ledger_blocked("hotel_perk")
        if label.startswith("会员特权：激活"):
            blocked = self._ledger_blocked("hotel_perk")
            if blocked:
                return blocked
            item = self._proposed_perk_item
            if item is None:
                return "会员特权：未核对待激活节点，未点击激活。"
            token, error = self._ledger_prepare(
                "hotel_perk", "hotel_perk_activation",
                {"name": item.name, "effect": item.effect,
                 "stamps": item.balance, "price": item.price},
            )
            if error:
                return error
            self.perks_ledger_id = token
            self._executing_perk_item = item
            return None
        return None

    def after_execute(self, action: HotelAction, now: float) -> None:
        if not self.handles(action):
            return
        label = action.label
        if label == "大厅：打开每周报酬":
            self.week_opened = True
            self.week_open_at = now
            self.week_open_clicks += 1
            return
        claim = _WEEKLY_CLAIM.match(label)
        if claim:
            index = int(claim.group(1))
            self.week_attempted.add(index)
            self.week_awaiting = index
            self.week_awaiting_at = now
            self.week_stuck_since = None
            return
        if label == "关闭每周报酬":
            self.week_closing = True
            self.week_close_at = now
            self.week_close_clicks += 1
            return
        if label == "大厅：打开会员特权":
            self.perks_opened = True
            self.perks_open_at = now
            self.perks_open_clicks += 1
            return
        if label == "会员特权：选择节点":
            self.perks_ring_clicked = True
            self.perks_ring_at = now
            return
        if label.startswith("会员特权：激活"):
            item = self._executing_perk_item or self._proposed_perk_item
            self._executing_perk_item = None
            self.perks_clicked_item = item
            self.perks_clicked_at = now
            return
        if label == "关闭会员特权":
            self.perks_closing = True
            self.perks_close_at = now
            self.perks_close_clicks += 1

    # ---- proposal --------------------------------------------------------
    def propose(self, view, frame, now: float) -> LobbyStep:
        if not self.active:
            return LobbyStep("not_ours")
        if self.started_at is not None and now - self.started_at >= CLEANUP_NAV_TIMEOUT_SECONDS:
            return _stop("旅馆收尾：返回旅馆大厅并处理周常/会员特权超时，已停止。")

        if self.weekly_enabled and not self.week_done and vision.weekly_page(view):
            return self._weekly_page_step(view, now)
        if self.perks_enabled and not self.perks_done and vision.perks_page(view):
            return self._perks_page_step(view, now)

        if vision.lobby_ready(view):
            return self._lobby_step(view, now)

        if self.weekly_enabled and not self.week_done:
            if self.week_closing:
                if now - (self.week_close_at or now) >= WEEKLY_CLOSE_TIMEOUT_SECONDS:
                    return _stop(
                        "旅馆收尾：关闭每周报酬页面后未能确认返回大厅，已停止。",
                    )
                return _wait()
            if self.week_opened:
                if now - (self.week_open_at or now) >= WEEKLY_OPEN_TIMEOUT_SECONDS:
                    return _stop(
                        "旅馆收尾：打开每周报酬后未能确认奖励页面，已停止。",
                    )
                return _wait()
        if self.perks_enabled and not self.perks_done:
            if self.perks_closing:
                if now - (self.perks_close_at or now) >= PERKS_CLOSE_TIMEOUT_SECONDS:
                    return _stop(
                        "旅馆收尾：关闭会员特权页面后未能确认返回大厅，已停止。",
                    )
                return _wait()
            if self.perks_opened:
                if now - (self.perks_open_at or now) >= PERKS_OPEN_TIMEOUT_SECONDS:
                    return _stop(
                        "旅馆收尾：打开会员特权后未能确认特权页面，已停止。",
                    )
                return _wait()

        # Any other page is left to the normal entry flow so the engine walks
        # from the world/training panel/lobby entrance back to the lobby.
        return LobbyStep("not_ours")

    def _lobby_step(self, view, now: float) -> LobbyStep:
        if self.weekly_enabled and not self.week_done:
            if self.week_closing:
                self.week_done = True
                self._add_weekly_summary()
            elif self.week_opened:
                elapsed = now - (self.week_open_at or now)
                if elapsed >= WEEKLY_OPEN_TIMEOUT_SECONDS:
                    return _stop(
                        "旅馆收尾：打开每周报酬后未能确认奖励页面，已停止。",
                    )
                if (
                    elapsed >= WEEKLY_OPEN_RETRY_SECONDS
                    and self.week_open_clicks < MAX_WEEKLY_OPEN_CLICKS
                ):
                    action = vision.lobby_weekly_action(view)
                    if action is not None:
                        return _action(action)
                return _wait()
            else:
                action = vision.lobby_weekly_action(view)
                if action is not None:
                    return _action(action)
                return _wait()
        if self.perks_enabled and not self.perks_done:
            if self.perks_closing:
                self.perks_done = True
            elif self.perks_opened:
                elapsed = now - (self.perks_open_at or now)
                if elapsed >= PERKS_OPEN_TIMEOUT_SECONDS:
                    return _stop(
                        "旅馆收尾：打开会员特权后未能确认特权页面，已停止。",
                    )
                if (
                    elapsed >= PERKS_OPEN_RETRY_SECONDS
                    and self.perks_open_clicks < MAX_PERKS_OPEN_CLICKS
                ):
                    action = vision.lobby_perks_action(view)
                    if action is not None:
                        return _action(action)
                return _wait()
            else:
                action = vision.lobby_perks_action(view)
                if action is not None:
                    return _action(action)
                if not self.perks_note_recorded:
                    self.perks_note_recorded = True
                    self.notes.append("会员特权：未识别到大厅入口，已跳过")
                self.perks_done = True
        if self.week_done and self.perks_done:
            return LobbyStep("done", message=self.summary())
        return _wait()

    def _add_weekly_summary(self) -> None:
        if self.week_confirmed:
            self.notes.append(
                f"每周报酬：已领取 {len(self.week_confirmed)} 档（共 "
                f"{vision.WEEKLY_TIER_COUNT} 档 / {vision.WEEKLY_MAX_POINTS} 功绩）"
            )
        else:
            self.notes.append("每周报酬：没有新的可领取档位")

    def _weekly_page_step(self, view, now: float) -> LobbyStep:
        if self.week_page_since is None:
            self.week_page_since = now
        if self.week_closing:
            elapsed = now - (self.week_close_at or now)
            if elapsed < WEEKLY_CLOSE_RETRY_SECONDS:
                return _wait()
            if (
                elapsed >= WEEKLY_CLOSE_TIMEOUT_SECONDS
                or self.week_close_clicks >= MAX_WEEKLY_CLOSE_CLICKS
            ):
                return _stop(
                    "旅馆收尾：关闭每周报酬页面后仍未返回大厅，已停止。",
                )
            action = vision.weekly_close_action(view)
            return _action(action) if action is not None else _wait()

        slots = vision.weekly_slots(view)
        self.week_done_seen = max(self.week_done_seen, len(slots.done))
        if self.week_awaiting is not None:
            index = self.week_awaiting
            if index in slots.done:
                error = self._ledger_settle(self.week_ledger_id)
                self.week_ledger_id = None
                if error:
                    return _stop(error)
                self.week_confirmed.add(index)
                self.week_awaiting = None
                self.week_awaiting_at = None
                self.week_stuck_since = None
                self._log(f"每周报酬第 {index} 档已确认绿勾")
            else:
                waited = now - (self.week_awaiting_at or now)
                if waited >= WEEKLY_VERIFY_SECONDS:
                    return _stop(
                        f"旅馆收尾：每周报酬第 {index} 档点击后 {WEEKLY_VERIFY_SECONDS:g} 秒内"
                        "未确认绿勾，结果未知，已停止且不会重复点击。",
                    )
                return _wait()

        missing = [index for index in self.week_confirmed if index not in slots.done]
        if missing:
            if self.week_stuck_since is None:
                self.week_stuck_since = now
            if now - self.week_stuck_since >= WEEKLY_VERIFY_SECONDS:
                return _stop(
                    "旅馆收尾：已领取档位的绿勾状态未能连续确认，已停止且不会重复领取。",
                )
            return _wait()
        self.week_stuck_since = None

        ready_by_index = {index: point for index, point in slots.ready}
        conflict = sorted(
            index for index in ready_by_index
            if index in self.week_attempted or index in self.week_confirmed
        )
        if conflict:
            if self.week_stuck_since is None:
                self.week_stuck_since = now
            if now - self.week_stuck_since >= WEEKLY_VERIFY_SECONDS:
                return _stop(
                    "旅馆收尾：已尝试领取的每周报酬档位仍显示可领取，未重复点击，已停止。",
                )
            return _wait()

        candidates = sorted(
            (index, point) for index, point in slots.ready
            if index not in self.week_attempted
            and index not in self.week_confirmed
        )
        if candidates:
            index, point = candidates[0]
            return _action(HotelAction(
                "click", f"每周报酬：领取第{index}档", point,
            ))

        action = vision.weekly_close_action(view)
        return _action(action) if action is not None else _wait()

    def _finish_perks_note(self, text: str) -> None:
        if not self.perks_note_recorded:
            self.perks_note_recorded = True
            self.notes.append(text)

    def _perks_propose_close(self, view, now: float) -> LobbyStep:
        if self.perks_closing:
            elapsed = now - (self.perks_close_at or now)
            if elapsed < PERKS_CLOSE_RETRY_SECONDS:
                return _wait()
            if (
                elapsed >= PERKS_CLOSE_TIMEOUT_SECONDS
                or self.perks_close_clicks >= MAX_PERKS_CLOSE_CLICKS
            ):
                return _stop(
                    "旅馆收尾：关闭会员特权页面后仍未返回大厅，已停止。",
                )
        action = vision.perks_close_action(view)
        return _action(action) if action is not None else _wait()

    def _perks_page_step(self, view, now: float) -> LobbyStep:
        if self.perks_page_since is None:
            self.perks_page_since = now
        self.perks_opened = True
        if self.perks_closing:
            return self._perks_propose_close(view, now)

        if self.perks_clicked_item is not None:
            item = self.perks_clicked_item
            if vision.perk_activated(view, item):
                error = self._ledger_settle(self.perks_ledger_id)
                self.perks_ledger_id = None
                if error:
                    return _stop(error)
                self._finish_perks_note(
                    f"会员特权：已激活 {item.name}（消耗 {item.price} 印章，"
                    f"剩余 {item.balance - item.price}）"
                )
                self._log(
                    f"已确认会员特权「{item.name}」激活，印章 "
                    f"{item.balance} → {item.balance - item.price}"
                )
                self.perks_clicked_item = None
                return self._perks_propose_close(view, now)
            if now - (self.perks_clicked_at or now) >= PERKS_VERIFY_SECONDS:
                return _stop(
                    f"旅馆收尾：会员特权「{item.name}」点击激活后 "
                    f"{PERKS_VERIFY_SECONDS:g} 秒内未确认已激活与印章扣减，"
                    "结果未知，已停止且不会重复点击。",
                )
            if not vision.perks_page(view):
                return _stop(
                    f"旅馆收尾：会员特权「{item.name}」点击激活后离开页面，"
                    "未确认已激活与印章扣减，已停止且不会重复点击。",
                )
            return _wait()

        state = vision.perks_state(view)
        if state is not None and state.tag == "可激活":
            if state.balance is not None and state.price is not None and state.price > 0:
                if state.balance < state.price:
                    self._finish_perks_note(
                        f"会员特权：会员印章不足（{state.balance}/{state.price}），未激活"
                    )
                    return self._perks_propose_close(view, now)
                action = vision.perk_offer_action(view)
                if action is not None:
                    self._proposed_perk_item = state
                    return _action(action)
            if now - self.perks_page_since >= PERKS_UNREADABLE_SECONDS:
                self._finish_perks_note(
                    "会员特权：特权名称、效果、印章或激活按钮未核对完整，未激活"
                )
                return self._perks_propose_close(view, now)
            return _wait()
        if state is not None and state.tag == "已激活":
            self._finish_perks_note("会员特权：当前节点已激活，未重复操作")
            return self._perks_propose_close(view, now)

        if not self.perks_ring_clicked:
            target = vision.perks_ring_target(view)
            if target is not None:
                return _action(HotelAction(
                    "click", "会员特权：选择节点", target,
                ))
            if now - self.perks_page_since >= PERKS_NO_NODE_SECONDS:
                self._finish_perks_note(
                    "会员特权：未识别到可选择的会员特权节点，未激活"
                )
                return self._perks_propose_close(view, now)
            return _wait()
        if now - (self.perks_ring_at or now) >= PERKS_SELECT_SECONDS:
            self._finish_perks_note(
                "会员特权：选择节点后未识别到可激活特权信息，未激活"
            )
            return self._perks_propose_close(view, now)
        return _wait()
