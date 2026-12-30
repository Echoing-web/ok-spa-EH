"""Coffee Workshop state machine, decoupled from window capture and input.

The session object is deliberately small and frozen:

``screen() -> BGR np.ndarray[1080, 1920, 3]`` (may raise :class:`CoffeeExit`),
``click(x, y)``, ``key_down(name)``, ``key_up(name)``, ``press(name)``,
``sleep(seconds)``, ``now() -> float``, ``log(*args)`` and optional
``save(frame, tag)``.

The engine never reads wall-clock time or sleeps directly; all timing goes
through the session so the loop can be driven by a fake clock in tests.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re

import numpy as np

from . import vision
from .options import IDLE_COST
from .bill import (
    PEAK_COST_PER_SHARE, PEAK_MAX_COST, PEAK_MIN_COST, PEAK_MINUS_POINT,
    PeakBill, verify_peak_receipt,
)
from .refill import verify_refill
from .reward import COSTS, verify_paid
from src import keybindings
from src.task_control import is_task_cancel

__all__ = ["CoffeeEngine", "CoffeeExit"]

_FAST_CUPS = 5
_FAST_LEVEL = 6
_POLL_INTERVAL = 0.04
_START_GRACE = 2.5
_MODE_SWITCH_TIMEOUT = 6.0
_SELECTION_CONFIRM_TIMEOUT = 1.2
_UID_RE = re.compile(r"(?i)UID\s*[:：]?\s*\d+")
_MODE_NAMES = {"daily": "日常营业", "fast": "日常速刷", "peak": "峰值营业"}
_CONTINUE = object()


class CoffeeExit(Exception):
    """A user-facing stop (the reference's SystemExit) or fatal condition."""


@dataclass
class _RunState:
    """Mutable per-run state shared by the focused screen handlers."""

    peak: bool
    fast: bool
    frame: np.ndarray | None = None
    cups: int = 0
    quitting: bool = False
    quits: int = 0
    quit_at: float = 0.0
    ending: bool = False
    fast_runs: int = 0
    target: int | None = None
    last: float = 0.0
    claimed: set[int] = field(default_factory=set)
    reset: int = 0
    stage: str = "menu"
    retries: int = 0
    clicks: int = 0
    planned: dict[int, list[int]] = field(default_factory=dict)
    rounds: int = 0
    claims: int = 0
    finished: int = 0
    fails: int = 0
    started: float = 0.0
    claim_at: float = 0.0
    ops: int = 0
    tile_step: int | None = None
    tile_index: int | None = None
    tile_until: float = 0.0
    reward_before: object | None = None
    started_runs: int = 0


class CoffeeEngine:
    """Faithful port of the reference Coffee Workshop automation loop."""

    def __init__(self, session, *, return_after_claim=False):
        self.session = session
        self.claim_budget = None
        # The manual task keeps its existing stop on the receipt page.  The
        # opt-in idle loop needs the already-calibrated exit from that receipt
        # to reach the workshop menu again before taking a fresh balance read.
        self.return_after_claim = return_after_claim
        # Optional settings are assigned as attributes by tasks so the
        # original ``CoffeeEngine(session)`` constructor stays compatible.
        self.level = None  # None = Auto, "highest", or 0-based fixed level
        self.max_runs = 0
        self.reserve = 0
        self.verify_cost = False
        self.expected_cost = None
        self.allow_refill = False
        self.total_timeout = 0
        # Daily-activity Peak top-up: target/cap idle-schedule cost (10-30,
        # even).  None keeps the original unchecked Peak flow for manual runs.
        self.peak_target_cost = None
        self.peak_budget = None
        self.peak_min_cost = PEAK_MIN_COST
        self.peak_max_cost = PEAK_MAX_COST
        self.idle_clear = False
        self._frame = None
        self._match_cache = {}

    # ------------------------------------------------------------------ IO
    def _screen(self):
        """Capture a fresh observation and discard recognizer results from the old one."""
        self._match_cache.clear()
        self._frame = self.session.screen()
        return self._frame

    def _match(self, frame, key):
        """Evaluate each template at most once per captured frame.

        The run loop checks many mutually exclusive controls on the same
        observation.  A miss is as reusable as a hit within that frame, but
        must never leak into the next capture: every ``screen`` starts a new
        cache, including the captures made inside the heat/foam mini-games.
        """
        if frame is not self._frame:
            return vision.match(frame, key)
        score = self._match_cache.get(key)
        if score is None:
            score = vision.match(frame, key)
            self._match_cache[key] = score
        return score

    def _log(self, *args):
        # Never let an account UID reach the host log, even when split across args.
        msg = _UID_RE.sub("UID:****", " ".join(map(str, args)))
        self.session.log(msg)

    def _save(self, frame, tag):
        """Optional best-effort debug save; a normal save failure is ignored."""
        saver = getattr(self.session, "save", None)
        if saver is None:
            return
        try:
            saver(frame, tag)
        except CoffeeExit:
            raise
        except Exception as exc:
            if is_task_cancel(exc):
                raise
            pass

    # ------------------------------------------------------------- mini-game
    def _heat(self, a):
        val, loc = vision.locate_mark(a)
        if val < 0.62:
            return
        goal = 289 + loc[1]
        start = self.session.now()
        dt = 0.0
        try:
            self.session.key_down("space")
            while self.session.now() - start < 2.8:
                a = self._screen()
                dt = self.session.now() - start
                if (a[goal + 18 : goal + 27, 1268:1288, 2] > 140).mean() > 0.55:
                    break
        finally:
            # Also runs when screen(), now(), or the host's stop check fails.
            self.session.key_up("space")
        self._log("控制火候", goal, round(dt, 2))
        self.session.sleep(0.25)
        b = self._screen()
        line = np.where((b[280:795, 1270:1286, 1] > 135).mean(axis=1) > 0.65)[0]
        if len(line):
            self._log("火候偏差", int(line[0]) + 280 - goal)
        self.session.sleep(1.53)

    def _foam(self, a):
        start = self.session.now()
        prev = None
        while self.session.now() - start < 4 and self._match(a, "foam") > 0.56:
            bar = a[280:790, 1280:1291]
            bright = (
                (bar[:, :, 2].mean(1) > 206)
                & (bar[:, :, 1].mean(1) > 155)
                & (bar[:, :, 0].mean(1) < 195)
            )
            pos = np.where(bright)[0]
            v, loc = vision.locate_arrow(a)
            if 20 < len(pos) < 100 and v > 0.51:
                y = loc[1] + 266
                goal = 280 + np.median(pos)
                speed = 0 if prev is None else np.clip(y - prev, -26, 26)
                prev = y
                if abs(y + speed * 0.8 - goal) < 18:
                    try:
                        self.session.key_down("space")
                        self.session.sleep(0.055)
                    finally:
                        self.session.key_up("space")
                    self._log("牛奶打发", y, goal)
                    self.session.sleep(0.82)
                    return
            a = self._screen()

    # ------------------------------------------------------------------ loop
    def run(self, mode: str):
        """Run until completion, a stop request, or a terminal condition.

        ``mode`` is one of ``Daily``, ``Fast`` and ``Peak`` (case-insensitive).
        Returns a short message for the reference's normal ``return log(...)``
        paths, otherwise ``None`` if a session stop is caught by the caller.
        User-facing aborts raise :class:`CoffeeExit`.
        """
        kind = mode.strip().lower() if isinstance(mode, str) else None
        if kind not in _MODE_NAMES:
            raise ValueError("mode must be 'Daily', 'Fast' or 'Peak'")
        s = self.session
        clock = s.now
        peak = kind == "peak"
        fast = kind == "fast"
        self._log("开始，模式：", _MODE_NAMES[kind])
        state = _RunState(peak=peak, fast=fast, last=clock())
        started_at = clock()

        while True:
            state.ops += 1
            if state.ops > 3500:  # 每局重新计数，峰值营业可以一直循环
                raise CoffeeExit("操作已达上限")
            s.sleep(_POLL_INTERVAL)
            state.frame = self._screen()
            t = clock()
            if self.total_timeout and t - started_at >= self.total_timeout:
                self._save(state.frame, "peak_state" if peak else "state")
                if peak:
                    detail = f"（峰值营业已完成 {state.finished} 局，领奖 {state.claims} 次）"
                elif self.idle_clear:
                    detail = f"（共领奖 {state.claims} 次）"
                else:
                    detail = f"（共领奖 {state.claims} 次）"
                raise CoffeeExit(
                    f"总超时（{self.total_timeout} 秒），已停止{detail}"
                )
            if t - state.last > 28:
                self._save(state.frame, "peak_state" if peak else "state")
                raise CoffeeExit(
                    f"等待界面超时，已停止（峰值营业已完成 {state.finished} 局，领奖 {state.claims} 次）"
                    if peak
                    else "等待界面超时，已停止"
                )

            # During an unsettled claim only the refill cancel and the
            # expected receipt handler may act. Never start another shift.
            if self.claim_budget and self.claim_budget.pending:
                if state.stage != "claim" or t - state.claim_at > 8:
                    self.claim_budget.check_complete()
                handlers = (self._handle_refill,
                            self._handle_reward if fast or peak else self._handle_daily_claim)
            else:
                handlers = (
                    self._handle_refill,
                    self._handle_peak,
                    self._handle_daily_tab,
                    self._handle_daily_list,
                    self._handle_daily_retry,
                    self._handle_reward,
                    self._handle_daily_claim,
                    self._handle_play,
                )
            for handler in handlers:
                outcome = handler(state, clock)
                if outcome is _CONTINUE:
                    break
                if outcome is not None:
                    return outcome

    def _stop_claim(self, reason):
        if self.claim_budget and self.claim_budget.pending:
            reason = f"{reason.rstrip('。')}。请核对待核记录 {self.claim_budget.pending}"
        raise CoffeeExit(reason)

    def _run_refill_hook(self, reason, energy_before=None):
        hook = getattr(self.session, "refill_travel_plan", None)
        if not callable(hook):
            return None, "尚未校准库存、数量与回执核对"
        try:
            result = hook(reason=reason, energy_before=energy_before)
        except CoffeeExit:
            raise
        except Exception as exc:
            if is_task_cancel(exc):
                raise
            return None, "补体适配器异常"
        ok, why = verify_refill(result)
        if not ok:
            return None, why
        self._log(
            "行程计划表补体已核验",
            result.count_before,
            "->",
            result.count_after,
            "空闲行程",
            result.energy_before,
            "->",
            result.energy_after,
        )
        return result, ""

    def _verification_required(self):
        return bool(self.reserve or self.verify_cost or self.allow_refill)

    def _read_reward_view(self, frame, two_buttons, expected_cost=None,
                          allow_peak_cost=False):
        reader = getattr(self.session, "read_reward", None)
        if not callable(reader):
            return None
        kwargs = {"two_buttons": two_buttons, "expected_cost": expected_cost}
        if allow_peak_cost:
            kwargs["allow_peak_cost"] = True
        try:
            return reader(frame, **kwargs)
        except CoffeeExit:
            raise
        except Exception as exc:
            if is_task_cancel(exc):
                raise
            return None

    def _peak_bill_required(self):
        return self.peak_target_cost is not None or self.peak_budget is not None

    def _read_peak_bill(self, frame):
        reader = getattr(self.session, "read_peak_bill", None)
        if not callable(reader):
            return None
        try:
            return reader(frame)
        except CoffeeExit:
            raise
        except Exception as exc:
            if is_task_cancel(exc):
                raise
            return None

    def _stable_peak_bill(self, frame=None, timeout=5.0):
        deadline = self.session.now() + timeout
        previous = None
        while True:
            current = self._read_peak_bill(frame if frame is not None else self._screen())
            frame = None
            if isinstance(current, PeakBill):
                if current == previous:
                    return current
                previous = current
            else:
                previous = None
            if self.session.now() >= deadline:
                return None
            self.session.sleep(0.085)

    def _wait_peak_bill_after_adjust(self, previous_bill, timeout=5.0):
        deadline = self.session.now() + timeout
        previous = None
        while True:
            current = self._read_peak_bill(self._screen())
            expected_change = (
                isinstance(current, PeakBill)
                and current.maximum == previous_bill.maximum
                and current.balance == previous_bill.balance
                and current.count == previous_bill.count - 1
                and current.cost == previous_bill.cost - PEAK_COST_PER_SHARE
                and current.coins == current.cost * 1000
            )
            if expected_change and current == previous:
                return current
            previous = current if expected_change else None
            if self.session.now() >= deadline:
                return None
            self.session.sleep(0.085)

    def _prepare_peak_bill(self, state, frame):
        """Verify and optionally lower the Peak share count before claiming."""
        bill = self._stable_peak_bill(frame)
        if not isinstance(bill, PeakBill):
            self._stop_claim(
                "无法核对峰值营业份数、银币与空闲行程消耗，已停止，未领取奖励")
        min_cost = self.peak_min_cost
        max_cost = self.peak_max_cost
        if type(min_cost) is not int or type(max_cost) is not int                 or min_cost < 2 or max_cost < min_cost or min_cost % 2 or max_cost % 2:
            self._stop_claim("峰值补活跃消耗范围配置无效，已停止，未领取奖励")
        allowed = self.peak_target_cost
        if allowed is None:
            allowed = self.peak_budget if self.peak_budget is not None else max_cost
        if type(allowed) is not int or allowed < min_cost or allowed > max_cost or allowed % 2:
            self._stop_claim(
                f"峰值补活跃目标消耗应为 {min_cost}–{max_cost} 的偶数，"
                "配置无效，已停止，未领取奖励")
        if self.peak_budget is not None:
            if (type(self.peak_budget) is not int or self.peak_budget < min_cost
                    or self.peak_budget > max_cost or self.peak_budget % 2):
                self._stop_claim("峰值补活跃预算配置无效，已停止，未领取奖励")
            allowed = min(allowed, self.peak_budget)
        if self.reserve:
            allowed = min(allowed, bill.balance - self.reserve)
        allowed = min(allowed, bill.balance)
        allowed -= allowed % PEAK_COST_PER_SHARE
        if allowed < min_cost or bill.balance < min_cost:
            self._stop_claim(
                f"峰值营业可用空闲行程不足 {min_cost} 点（余额 {bill.balance}，"
                f"目标 {allowed}），已停止，未领取奖励")
        if bill.maximum > 100:
            self._stop_claim("峰值营业份数上限超过 100，未确认，已停止，未领取奖励")
        adjustments = 0
        while bill.cost > allowed:
            if not bill.adjustable or bill.count < 2:
                self._stop_claim(
                    "峰值营业扣减按钮或份数未确认，无法下调到预算内，"
                    "已停止，未领取奖励")
            if bill.count - 1 < max(1, min_cost // PEAK_COST_PER_SHARE):
                self._stop_claim(
                    f"继续下调峰值营业份数将低于 {min_cost} 点，已停止，未领取奖励")
            adjustments += 1
            if adjustments > 20:
                self._stop_claim("峰值营业份数下调次数超限，已停止，未领取奖励")
            self._log(
                "峰值营业下调份数", bill.count, "->", bill.count - 1,
                "消耗", bill.cost, "->", bill.cost - PEAK_COST_PER_SHARE,
                "目标", allowed,
            )
            self.session.click(*PEAK_MINUS_POINT)
            self.session.sleep(0.22)
            next_bill = self._wait_peak_bill_after_adjust(bill)
            if not isinstance(next_bill, PeakBill):
                self._stop_claim(
                    "份数调整后账单与预期不符或未确认，已停止，未领取奖励")
            bill = next_bill
        if not (
            min_cost <= bill.cost <= allowed <= max_cost
            and bill.cost == bill.count * PEAK_COST_PER_SHARE
            and bill.coins == bill.cost * 1000
            and bill.balance - bill.cost >= self.reserve
        ):
            self._stop_claim(
                "补活跃份数、消耗与银币不符，已停止，未领取奖励")
        self._log(
            "峰值营业账单已核对", f"{bill.count} 份", f"消耗 {bill.cost}",
            f"银币 {bill.coins}", f"余额 {bill.balance}",
        )
        return bill

    def _verify_peak_receipt_reward(self, state):
        after = self._read_reward_view(
            state.frame, False, None, allow_peak_cost=True)
        if not verify_peak_receipt(state.reward_before, after):
            self._stop_claim(
                "领奖后余额、消耗与到账回执未通过核对，已停止，请核对待核记录"
            )
        state.reward_before = None

    def _refill_and_reread(self, state, reason, reading, two_buttons, expected):
        result, why = self._run_refill_hook(reason, reading.energy)
        if result is None:
            return None, why
        fresh = self._screen()
        state.frame = fresh
        after = self._read_reward_view(fresh, two_buttons, expected)
        if after is None or getattr(after, "state", None) != "ready":
            return None, "补体后无法重新核对领奖页"
        if after.cost not in COSTS or after.amount != after.cost * 1000:
            return None, "补体后领奖消耗与奖励数量不符"
        if expected is not None and after.cost != expected:
            return None, f"补体后领奖消耗应为 {expected}，当前显示 {after.cost}"
        return after, ""

    def _prepare_claim(self, state, frame, two_buttons):
        """Verify balance/cost and reserve before sending the claim click."""
        expected = self.expected_cost if self.verify_cost else None
        reading = self._read_reward_view(frame, two_buttons, expected)
        if reading is None or getattr(reading, "state", None) != "ready":
            self._stop_claim(
                "无法核对领奖页的空闲行程余额、消耗与奖励，已停止，未领取奖励"
            )
        if reading.cost not in COSTS or reading.amount != reading.cost * 1000:
            self._stop_claim(
                "领奖页的空闲行程消耗与奖励数量不符，已停止，未领取奖励"
            )
        if expected is not None and reading.cost != expected:
            if self.idle_clear:
                self._stop_claim(
                    f"速清只领取消耗 {expected} 的空闲行程奖励，当前显示 {reading.cost}，已停止"
                )
            self._stop_claim(
                f"领奖消耗应为 {expected}，当前显示 {reading.cost}，已停止"
            )
        if reading.energy < reading.cost:
            if self.idle_clear:
                message = (
                    f"空闲行程不足 {reading.cost}，速清已结束，共领奖 {state.claims} 次"
                )
                self._log(message)
                return reading, message
            if not self.allow_refill:
                self._stop_claim(
                    f"空闲行程不足 {reading.cost}（当前 {reading.energy}），已停止，未领取奖励"
                )
            after, why = self._refill_and_reread(
                state, "insufficient_balance", reading, two_buttons, expected
            )
            if after is None:
                self._stop_claim(
                    f"空闲行程不足 {reading.cost}（当前 {reading.energy}）；"
                    f"已启用行程计划表补体但未能核验（{why}），已停止，未领取奖励"
                )
            reading = after
            if reading.energy < reading.cost:
                self._stop_claim(
                    f"补体后空闲行程仍不足 {reading.cost}（当前 {reading.energy}），已停止，未领取奖励"
                )
        if self.reserve and reading.energy - reading.cost < self.reserve:
            if not self.allow_refill:
                self._stop_claim(
                    f"领取后空闲行程将低于保留值 {self.reserve}"
                    f"（当前 {reading.energy}，消耗 {reading.cost}），已停止，未领取奖励"
                )
            after, why = self._refill_and_reread(
                state, "reserve_shortfall", reading, two_buttons, expected
            )
            if after is None:
                self._stop_claim(
                    f"领取后空闲行程将低于保留值 {self.reserve}"
                    f"（当前 {reading.energy}，消耗 {reading.cost}）；"
                    f"已启用行程计划表补体但未能核验（{why}），已停止，未领取奖励"
                )
            reading = after
            if reading.energy < reading.cost:
                self._stop_claim(
                    f"补体后空闲行程仍不足 {reading.cost}（当前 {reading.energy}），已停止，未领取奖励"
                )
            if reading.energy - reading.cost < self.reserve:
                self._stop_claim(
                    f"补体后空闲行程仍低于保留值 {self.reserve}"
                    f"（当前 {reading.energy}，消耗 {reading.cost}），已停止，未领取奖励"
                )
        return reading, None

    def _verify_receipt_reward(self, state, two_buttons):
        expected = self.expected_cost if self.verify_cost else None
        after = self._read_reward_view(state.frame, two_buttons, expected)
        if not verify_paid(state.reward_before, after):
            self._stop_claim(
                "领奖后余额、消耗与到账回执未通过核对，已停止，请核对待核记录"
            )
        state.reward_before = None

    def _handle_refill(self, state: _RunState, clock):
        """Dismiss the stamina-refill dialog, or fall through when it is gone."""
        s = self.session
        a = state.frame
        if self._match(a, "refill") <= 0.8:
            return None
        # 「空闲行程补充」：体力不够了。只点取消，绝不补充
        s.sleep(0.4)
        a = self._screen()
        state.frame = a
        if self._match(a, "refill") <= 0.8:
            return None
        self._save(a, "peak_state" if state.peak else "state")
        if self.allow_refill:
            result, why = self._run_refill_hook("refill_dialog", None)
            if result is not None:
                state.last = clock()
                return _CONTINUE
            s.click(788, 763)
            self._stop_claim(
                f"体力不足，已启用行程计划表补体但未能核验（{why}），已点取消并停止，未消耗道具"
            )
        s.click(788, 763)
        if self.idle_clear:
            message = f"体力不足（弹出空闲行程补充，已点取消），速清已结束。共领奖 {state.claims} 次"
            self._log(message)
            return message
        summary = f"峰值营业完成 {state.finished} 局，" if state.peak else ""
        if state.fast or state.peak:
            summary += f"共领奖 {state.claims} 次"
        self._stop_claim("体力不足（弹出空闲行程补充，已点取消），已停止。" + summary)

    def _handle_peak(self, state: _RunState, clock):
        """Handle every Peak-mode screen that is not the shared refill dialog."""
        if not state.peak:
            return None
        s = self.session
        a = state.frame
        on_menu = self._match(a, "peak") > 0.85 and self._match(a, "peakstart") > 0.85
        if self._match(a, "done") > 0.8 and self._match(a, "rating") > 0.8:
            # 「营业完成」：显示经营评分，点击空白处继续
            s.sleep(0.6)
            a = self._screen()
            state.frame = a
            if self._match(a, "done") < 0.8:
                return _CONTINUE
            if state.stage != "after":
                state.finished += 1
                self._save(a, "peak_done")
                self._log("营业完成，第", state.rounds, "局")
            s.click(960, 860)
            state.stage = "after"
            state.planned.clear()
            state.last = clock()
            s.sleep(1.5)
            return _CONTINUE
        if state.stage == "switch":
            if on_menu:
                self._log("已回到峰值营业页面")
                state.stage = "menu"
                state.last = clock()
                return _CONTINUE
            if clock() - state.started > _MODE_SWITCH_TIMEOUT:
                self._save(a, "peak_state")
                raise CoffeeExit("切换峰值营业超时，请确认已解锁峰值营业")
            return _CONTINUE
        if state.stage == "after" and on_menu:
            self._log("已回到峰值营业页面")
            state.stage = "menu"
            return _CONTINUE
        if state.stage == "after" and self._match(a, "daily") > 0.79:
            # 结算后游戏回到「日常营业」标签，切回峰值营业
            self._log("切回峰值营业")
            s.click(422, 124)
            state.stage = "switch"
            state.started = state.last = clock()
            s.sleep(0.6)
            return _CONTINUE
        if state.stage == "menu":
            if not on_menu:
                if not state.rounds and (
                    self._match(a, "beans") > 0.78 or self._match(a, "mix") > 0.78
                ):
                    state.rounds, state.stage, state.target = 1, "play", 7  # 从对局中间接着跑
                    state.started_runs = 1
                    state.started = state.last = clock()
                    return _CONTINUE
                if not state.rounds and self._match(a, "claim3") > 0.75:
                    state.rounds, state.stage, state.target = 1, "after", 7  # 从领奖页接着跑
                    state.started_runs = 1
                    return _CONTINUE
                if not state.rounds and self._match(a, "daily") > 0.79:
                    # 从大世界进入后游戏默认停在「日常营业」。任务已明确选择
                    # Peak，所以只从已确认的营业页签切换一次，再等待开局页。
                    self._log("切换到峰值营业")
                    s.click(422, 124)
                    state.stage = "switch"
                    state.started = state.last = clock()
                    s.sleep(0.6)
                    return _CONTINUE
                if not state.rounds:
                    raise CoffeeExit("请打开峰值营业页面后再启动")
                return _CONTINUE  # 刚退出结算，等回到峰值营业页面
            s.sleep(0.6)
            a = self._screen()
            state.frame = a
            if not (
                self._match(a, "peak") > 0.85 and self._match(a, "peakstart") > 0.85
            ):
                return _CONTINUE
            # 仅核对开局页截图特征，不能据此推断领奖页的宝箱单价。
            if self._match(a, "two") < 0.9:
                self._save(a, "peak_state")
                raise CoffeeExit(
                    f"峰值营业开局界面与模板不符，已停止。共完成 {state.finished} 局，领奖 {state.claims} 次"
                )
            if self.max_runs and state.started_runs >= self.max_runs:
                message = f"已达到本次营业局数上限（{self.max_runs} 局），已停止"
                self._log(message)
                return message
            state.rounds += 1
            state.started_runs += 1
            self._log("峰值营业，第", state.rounds, "局")
            s.click(1645, 940)
            state.target = 7
            state.stage = "play"
            state.ops = 0
            state.started = state.last = clock()
            return _CONTINUE
        if on_menu and state.stage == "play":
            if clock() - state.started > 6:
                self._save(a, "peak_state")
                raise CoffeeExit(
                    f"点了开始仍停在峰值营业页面，可能资源不足，已停止，共完成 {state.finished} 局，领奖 {state.claims} 次"
                )
            return _CONTINUE
        if (
            state.stage in ("play", "after")
            and (self._match(a, "failed") > 0.84 or self._match(a, "again") > 0.78)
            and self._match(a, "claim3") <= 0.75
        ):
            # 结算页但没有领取按钮：失败就退出重开，否则说明奖励已领不了
            s.sleep(1.2)
            a = self._screen()
            state.frame = a
            if self._match(a, "claim3") > 0.75:
                return _CONTINUE
            self._save(a, "peak_state")
            if (
                self._match(a, "failed") > 0.84
                and self._match(a, "exit") > 0.8
                and state.fails < 2
            ):
                state.fails += 1
                self._log("峰值营业失败，退出后重开", state.fails)
                s.click(705, 990)
                state.stage = "menu"
                state.planned.clear()
                state.last = clock()
                s.sleep(0.8)
                return _CONTINUE
            raise CoffeeExit(
                f"结算页没有可领取的奖励，已停止，共完成 {state.finished} 局，领奖 {state.claims} 次"
            )
        return None

    def _handle_daily_tab(self, state: _RunState, clock):
        """Switch from the Peak tab to Daily Service when Daily/Fast is selected."""
        if state.peak:
            return None
        s = self.session
        a = state.frame
        if state.stage == "switch":
            if self._match(a, "daily") > 0.79:
                self._log("已回到日常营业页面")
                state.stage = "menu"
                state.last = clock()
                return _CONTINUE
            if clock() - state.started > _MODE_SWITCH_TIMEOUT:
                self._save(a, "state")
                raise CoffeeExit("切换日常营业超时，请确认已解锁日常营业")
            return _CONTINUE
        if (
            state.stage == "menu"
            and not state.rounds
            and self._match(a, "peak") > 0.85
            and self._match(a, "daily") <= 0.79
        ):
            # 从大世界进入后游戏会停在上次打开的营业页签。任务选择的是
            # 日常/速刷，所以从峰值营业页签切换一次，再等待日常关卡列表。
            self._log("切换到日常营业")
            s.click(178, 124)
            state.stage = "switch"
            state.started = state.last = clock()
            s.sleep(0.6)
            return _CONTINUE
        return None

    def _handle_daily_list(self, state: _RunState, clock):
        """Handle the Daily/Fast level list and its start/claim transitions."""
        if state.peak or self._match(state.frame, "daily") <= 0.79:
            return None
        s = self.session
        a = state.frame
        if state.stage == "play" and state.fast and state.quitting:
            raise CoffeeExit(f"退出后没有领奖页，已停止。共领奖 {state.claims} 次")
        if state.stage == "play":
            # The start/replay click often shows the old list for a
            # frame or two. Poll through that transition instead of
            # blindly sleeping; a genuinely stuck list still aborts.
            if state.started and clock() - state.started <= _START_GRACE:
                return _CONTINUE
            self._save(a, "state")
            if state.fast:
                raise CoffeeExit(
                    f"点了开始仍在关卡列表，可能体力不足，已停止，速刷共 {state.fast_runs} 局"
                )
            raise CoffeeExit("返回列表，未确认领奖")
        ls = vision.levels(a)
        if not ls:
            return _CONTINUE
        if state.target is None:
            s.sleep(0.65)
            a = self._screen()
            state.frame = a
            ls = vision.levels(a)
            if self._match(a, "daily") < 0.79 or not ls:
                return _CONTINUE
            self._log("关卡星数", ls)
            self._save(a, "state")
            if self.level is not None:
                target = len(ls) - 1 if self.level == "highest" else self.level
                if target >= len(ls):
                    raise CoffeeExit("所选关卡尚未解锁")
                state.target = target
                s.click(230, 248 + state.target * 106.67)
                s.sleep(0.85)
                return _CONTINUE
            if state.fast:
                if len(ls) <= _FAST_LEVEL:
                    raise CoffeeExit("「理论与实践」还没解锁")
                state.target = _FAST_LEVEL
                s.click(230, 248 + state.target * 106.67)
                s.sleep(0.85)
                return _CONTINUE
            if ls == [3] * 7:
                message = "全部七关满星"
                self._log(message)
                return message
            candidates = [i for i, v in enumerate(ls) if v == 0 and i not in state.claimed]
            if not candidates:
                message = "无可继续的未通关关卡，已停止"
                self._log(message)
                return message
            state.target = candidates[0]
            s.click(230, 248 + state.target * 106.67)
            s.sleep(0.85)
            return _CONTINUE
        if (
            self._match(a, "start") > 0.78
            and len(ls) > state.target
            and (state.fast or self.level is not None or ls[state.target] == 0)
        ):
            # 当前关卡外侧的亮边
            y = round(248 + 106.67 * state.target)
            if a[y - 20 : y + 20, 50:58, 1].max() < 230:
                return _CONTINUE
            if self.max_runs and state.started_runs >= self.max_runs:
                message = f"已达到本次营业局数上限（{self.max_runs} 局），已停止"
                self._log(message)
                return message
            state.started_runs += 1
            if state.fast:
                state.fast_runs += 1
                if state.target == _FAST_LEVEL:
                    self._log("速刷「理论与实践」，第", state.fast_runs, "局")
                else:
                    self._log(
                        "速刷第", state.target + 1, "关，第", state.fast_runs, "局"
                    )
            else:
                self._log("开始第", state.target + 1, "关")
            s.click(1666, 933)
            state.stage = "play"
            state.cups, state.quitting, state.quits, state.quit_at, state.ending = (
                0,
                False,
                0,
                0.0,
                False,
            )
            state.started = state.last = clock()
        return _CONTINUE

    def _handle_daily_retry(self, state: _RunState, clock):
        """Retry a failed Daily/Fast battle, keeping the original two-try cap."""
        if (
            state.peak
            or state.stage != "play"
            or self._match(state.frame, "failed") <= 0.84
            or (state.fast and self._match(state.frame, "claim3") > 0.75)
            or self._match(state.frame, "again") <= 0.84
        ):
            return None
        s = self.session
        if state.retries >= 2:
            raise CoffeeExit("重试次数达到上限")
        state.retries += 1
        state.planned.clear()
        state.last = clock()
        if state.fast:
            state.cups, state.quitting, state.quits, state.quit_at, state.ending = (
                0,
                False,
                0,
                0.0,
                False,
            )
            state.ops = 0
        self._log("重新挑战")
        s.click(1210, 990)
        s.sleep(2)
        return _CONTINUE

    def _send_claim(self, state, x, y):
        if self.claim_budget is None:
            self.session.click(x, y)
            return
        if not self.claim_budget.remaining:
            raise CoffeeExit("领奖上限为 0，已停在结算页，未领取奖励")
        mode = "peak" if state.peak else "fast" if state.fast else "daily"
        detail = {
            "kind": "coffee", "mode": mode,
            "level": None if state.peak or state.target is None else state.target + 1,
        }
        # Idle cleanup supplies its cumulative round explicitly.  A manual
        # session still records the engine's own peak/fast round.
        budget = getattr(self.claim_budget, "budget", self.claim_budget)
        if "round" not in budget.detail:
            detail["round"] = state.rounds if state.peak else state.fast_runs if state.fast else None
        self.claim_budget.dispatch(lambda: self.session.click(x, y), **detail)

    def _receipt(self, frame):
        return (self._match(frame, "exit") > 0.8 and self._match(frame, "again") > 0.78
                and self._match(frame, "claim") <= 0.75 and self._match(frame, "claim3") <= 0.75
                and self._match(frame, "refill") <= 0.8)

    def _finish_claim(self, state):
        self._save(state.frame, "received")
        state.claims += 1
        if self.claim_budget:
            self.claim_budget.received()
        if self.max_runs and state.started_runs >= self.max_runs:
            self._log("已达到本次营业局数上限")
            return True
        if self.claim_budget and not self.claim_budget.remaining:
            self._log("已达到本次领奖次数上限")
            if self.return_after_claim:
                self.session.click(705, 990)
                self.session.sleep(0.8)
                self._log("已领取，退出回执页以重新观察空闲行程")
            return True
        return False

    def _handle_reward(self, state: _RunState, clock):
        """Handle the Fast/Peak reward and received pages."""
        if not (state.fast or state.peak):
            return None
        s = self.session
        a = state.frame
        if state.stage in ("play", "after") and self._match(a, "claim3") > 0.75:
            # 领奖页：跳过并退出 / 重新挑战 / 领取奖励（速刷消耗 20；峰值营业按页面当前选择领取）
            s.sleep(0.6)
            a = self._screen()
            state.frame = a
            if self._match(a, "claim3") <= 0.75:
                return _CONTINUE
            self._save(a, "reward")
            if self._peak_bill_required():
                state.reward_before = self._prepare_peak_bill(state, a)
            r = a[925:952, 1332:1362].astype(int)
            if ((r[:, :, 2] > 150) & (r[:, :, 1] < 100)).sum() > 30:
                # 消耗数字变红 = 体力不够，点领取会弹补充窗口
                if self.idle_clear:
                    message = (
                        f"空闲行程不足 {self.expected_cost or IDLE_COST}，"
                        f"速清已结束，共领奖 {state.claims} 次"
                    )
                    self._log(message)
                    return message
                if self.allow_refill:
                    result, why = self._run_refill_hook("insufficient_balance", None)
                    if result is not None:
                        state.last = clock()
                        return _CONTINUE
                    self._stop_claim(
                        f"体力不足，已启用行程计划表补体但未能核验（{why}），已停止，未领取奖励"
                    )
                raise CoffeeExit(
                    f"体力不足，不再领取，已停止。共领奖 {state.claims} 次"
                    + (
                        f"，峰值营业完成 {state.finished} 局"
                        if state.peak
                        else ""
                    )
                )
            if self._verification_required():
                reading, message = self._prepare_claim(state, a, False)
                if message:
                    return message
                state.reward_before = reading
            self._log(
                "领取奖励，第", state.rounds if state.peak else state.fast_runs, "局"
            )
            self._send_claim(state, 1298, 988)
            state.stage = "claim"
            state.claim_at = state.last = clock()
            s.sleep(0.75)
            return _CONTINUE
        if state.stage in ("play", "after") and self._match(a, "claim") > 0.75:
            self._save(a, "reward")
            raise CoffeeExit("无法核对该领奖页的行程消耗，已停止，请手动确认")
        if state.stage == "claim" and self._match(a, "claim3") > 0.75:
            if clock() - state.claim_at > 5:
                self._save(a, "state")
                self._stop_claim(f"领取奖励没有反应，可能体力不足，已停止。共领奖 {state.claims} 次")
            return _CONTINUE
        if state.stage == "claim" and self._receipt(a):
            s.sleep(0.45)
            state.frame = self._screen()
            if not self._receipt(state.frame):
                return _CONTINUE
            if self._peak_bill_required() and isinstance(state.reward_before, PeakBill):
                self._verify_peak_receipt_reward(state)
            elif self._verification_required():
                self._verify_receipt_reward(state, False)
            if self._finish_claim(state):
                return True
            state.fails = state.retries = state.ops = 0
            self._log(f"已领取，累计 {state.claims} 次")
            if state.peak:
                state.target = 7
            elif self.level is None:
                state.target = _FAST_LEVEL
            if state.peak:
                state.rounds += 1
                state.started_runs += 1
                state.started = clock()
                self._log("重新挑战，峰值营业第", state.rounds, "局")
            else:
                state.fast_runs += 1
                state.started_runs += 1
                self._log("速刷：重新挑战，第", state.fast_runs, "局")
            s.click(1213, 988)
            state.stage = "play"
            state.cups, state.quitting, state.quits, state.quit_at, state.ending = (
                0,
                False,
                0,
                0.0,
                False,
            )
            state.planned.clear()
            state.last = clock()
            s.sleep(0.6)
            return _CONTINUE
        return None

    def _handle_daily_claim(self, state: _RunState, clock):
        """Handle the ordinary Daily reward claim and its received page."""
        if state.fast or state.peak:
            return None
        s = self.session
        a = state.frame
        if (
            state.stage == "play"
            and self._match(a, "claim") > 0.75
            and self._match(a, "cost") > 0.72
        ):
            s.sleep(0.85)
            a = self._screen()
            state.frame = a
            if self._match(a, "claim") < 0.75 or self._match(a, "cost") < 0.72:
                return _CONTINUE
            state.planned.clear()
            self._save(a, "reward")
            if self._verification_required():
                reading, message = self._prepare_claim(state, a, True)
                if message:
                    return message
                state.reward_before = reading
            self._log("领取第", state.target + 1, "关奖励")
            self._send_claim(state, 1205, 990)
            state.claim_at = clock()
            state.stage = "claim"
            s.sleep(0.6)
            state.last = clock()
            return _CONTINUE
        if state.stage == "claim" and self._receipt(a):
            s.sleep(0.45)
            state.frame = self._screen()
            if not self._receipt(state.frame):
                return _CONTINUE
            if self._verification_required():
                self._verify_receipt_reward(state, True)
            if self._finish_claim(state):
                return True
            state.claimed.add(state.target)
            self._log("已领取，退出结算")
            s.click(705, 990)
            state.target = None
            state.stage = "menu"
            s.sleep(0.7)
            state.last = clock()
            return _CONTINUE
        return None

    def _handle_play(self, state: _RunState, clock):
        """Handle the in-game reset/quit/order and heat/foam mini-games."""
        if state.stage != "play":
            return _CONTINUE
        s = self.session
        a = state.frame
        if self._match(a, "reset") > 0.84:
            s.click(1135, 640)
            state.planned.clear()
            s.sleep(0.3)
            return _CONTINUE
        if state.quitting:
            # 速刷：按 Esc 暂停，点「退出经营」，「结束经营」框点确认，结算后照常领奖
            now = clock()
            if self._match(a, "endrun") > 0.8:
                self._log("速刷：确认结束经营")
                s.click(1131, 640)
                state.ending = True
                state.last = now
                s.sleep(1.5)
                return _CONTINUE
            if state.ending:
                return _CONTINUE  # 结束动画，等结算页
            if self._match(a, "paused") > 0.75:
                self._save(a, "fast_quit")
                self._log("速刷：点击退出经营")
                s.click(191, 985)
                state.quit_at = state.last = now
                s.sleep(1.2)
                return _CONTINUE
            if now - state.quit_at > 2.5:
                if state.quits >= 4:
                    self._save(a, "state")
                    raise CoffeeExit("速刷：没找到「退出经营」，已停止")
                state.quits += 1
                self._log("速刷：已做", state.cups, "杯，按 Esc 暂停")
                s.press(keybindings.key_for("back"))
                state.quit_at = now
            return _CONTINUE
        step = (
            0
            if self._match(a, "beans") > 0.78
            else 1 if self._match(a, "mix") > 0.78 else -1
        )
        if step < 0:
            if self._match(a, "heat") > 0.75:
                self._heat(a)
            elif self._match(a, "foam") > 0.69:
                self._foam(a)
            return _CONTINUE
        if state.fast and state.cups >= _FAST_CUPS:
            # 第 6 杯的点单界面出现，说明前 5 杯（含火候/奶泡）都已做完
            state.quitting = True
            return _CONTINUE
        if step not in state.planned:
            v = vision.order(a, step)
            if v is not None:
                state.planned[step] = v
        items = state.planned.get(step)
        if items is None:
            return _CONTINUE
        if state.tile_step != step:
            state.tile_step = state.tile_index = None
            state.tile_until = 0.0
        got = vision.selected(a, step)
        if got is None:
            # Intermediate selection animation: wait for a stable frame.
            return _CONTINUE
        if state.tile_index is not None and state.tile_index in got:
            state.tile_step = state.tile_index = None
            state.tile_until = 0.0
        if any(j not in items for j in got):
            state.tile_step = state.tile_index = None
            state.tile_until = 0.0
            if state.reset >= 3:
                self._save(a, "state")
                raise CoffeeExit("连续重置，已停止")
            self._log("重置", step, got, items)
            s.click(
                (
                    611
                    if self._match(a, "redo4") > 0.68
                    else 479 if self._match(a, "redo") > 0.68 else 347
                ),
                967,
            )
            state.reset += 1
            s.sleep(0.36)
            return _CONTINUE
        missing = [j for j in items if j not in got]
        if missing:
            now = clock()
            if state.tile_index is not None and now < state.tile_until:
                # The click may still be travelling through the foreground /
                # agent path, or the game may not have started its animation.
                # Do not send a second press for the same recipe tile.
                return _CONTINUE
            state.clicks += 1
            if state.clicks > 9:
                self._save(a, "state")
                raise CoffeeExit("无法确认选择，已停止")
            self._log("选择", step, items, got)
            s.click(*vision.tile(missing[0]))
            # The reference parks the cursor at client (70%, 78%) after the
            # tile click to dismiss hover UI; hosts expose that as an
            # optional best-effort hook. Keep it immediately before the wait.
            park = getattr(s, "park_cursor", None)
            if callable(park):
                park()
            s.sleep(0.095)
            state.tile_step = step
            state.tile_index = missing[0]
            state.tile_until = clock() + _SELECTION_CONFIRM_TIMEOUT
            return _CONTINUE
        if (
            self._match(a, "next") > 0.68
            and a[976:1000, 1650:1720, 1].max() > 195
        ):
            state.clicks = 0
            self._log("下一步", step, items)
            s.click(1610, 988)
            if step == 1:
                state.cups += 1
            state.planned.clear()
            state.tile_step = state.tile_index = None
            state.tile_until = 0.0
            state.reset = 0
            state.last = clock()
            s.sleep(
                0.3
                if not step
                else (0.36 if state.target >= 4 else 1.5)
            )
        return _CONTINUE
