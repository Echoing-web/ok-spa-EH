"""Activity top-up steps: one Peak coffee shift or one green consumable.

Both steps are opt-in and only run when the 城中漫游 activity score is below
100, today's energy-spent task is below 150 and the relevant task progress is
known and incomplete.  Unknown readings stop without consuming anything.
The consumable step uses one visible green-quality item and verifies that its
stack decreased by one.  The coffee step uses the existing Coffee Workshop
engine with ``return_after_claim=True`` and a one-claim ClaimBudget, so it can
never replay a claim after an uncertain result.  Neither step buys or refills
anything; the coffee step never switches to Daily Service.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import re

import cv2
import numpy as np

from src import keybindings
from src.claim_budget import ClaimBudget
from src.coffee.adapter import CoffeeSession
from src.coffee.engine import CoffeeEngine, CoffeeExit
from src.coffee.navigation import leave_workshop
from src.activity_nav import NavigationError, ensure_ready
from src.daily_rewards import DailyRewardsRunner, RewardsError
from src.daily_rewards_reader import RewardsReader, gray
from src.daily_topup_strategy import (
    ACTIVITY_GOAL, DEFAULT_PATH_PRIORITY, PEAK_MAX_COST, PEAK_MIN_COST,
    plan_activity_topup,
)


SCORE_AREA = (204, 511, 307, 572)
SCORE_FALLBACK = (105, 131, 338, 612)
TASK_ROWS = (350, 191, 628, 577)
TASK_BUTTONS = (964, 193, 1090, 577)
USE_POINT = (1108, 659)
TARGETS = {
    "累计消耗150点精力": ("energy", 150),
    "累计消耗10点空闲行程": ("leisure", 10),
    "使用任意1个消耗品": ("item", 1),
}
FORBIDDEN_EFFECT = re.compile("数量|购买|支付|兑换|出售|丢弃|分解|消耗金币|全部使用")


def _norm(text):
    token = re.sub(r"\s+", "", str(text or ""))
    return token[:-1] if token.endswith(".") else token


@dataclass(frozen=True)
class TopupTasks:
    score: int | None
    energy: int | None
    leisure: int | None
    item: int | None
    go_point: tuple[int, int] | None = None
    target_cost: int | None = None


@dataclass(frozen=True)
class FoodChoice:
    kind: str                      # ready | none | unknown
    x: int = 0
    y: int = 0
    count: int = 0
    marked: bool = False
    slots: int = 0

    @property
    def point(self):
        return (self.x, self.y)


class DailyTopupReader(RewardsReader):
    """Read 城中漫游 score/tasks and the consumable bag from 1280 frames."""

    def _w(self, image, area, threshold=.82, scale=2.0):
        return self.words(image, *area, threshold=threshold, scale=scale)

    def _score(self, image):
        rows = self.words(image, *SCORE_AREA, threshold=.85, scale=2.4)
        if rows:
            if len(rows) != 1 or not re.fullmatch(r"[0-9]{1,3}", rows[0][0]):
                return None
            value = int(rows[0][0])
            return value if 0 <= value <= 100 else None
        # The narrow crop can miss a single zero.  Validate the complete tier
        # column before accepting its bottom row; never infer zero.
        column = sorted(self.words(image, *SCORE_FALLBACK, threshold=.90, scale=1.5),
                        key=lambda row: row[2])
        if len(column) != 7:
            return None
        title, x, y = column[0]
        if _norm(title) != "城中漫游" or abs(x - 262) > 15 or abs(y - 159) > 8:
            return None
        tiers = ((100, 227), (80, 285), (60, 343), (40, 401), (20, 458))
        for (text, cx, cy), (tier, centre) in zip(column[1:-1], tiers):
            if text != str(tier) or abs(cx - 269) > 11 or abs(cy - centre) > 8:
                return None
        text, cx, cy = column[-1]
        if (abs(cx - 249) > 15 or abs(cy - 543) > 9
                or not re.fullmatch(r"0|[1-9][0-9]?|100", text)):
            return None
        return int(text)

    def tasks(self, image):
        """Return TopupTasks or None when this is not a readable roam page."""
        if self.scene(image) != "roam":
            return None
        score = self._score(image)
        if score is None:
            return None
        rows = self._w(image, TASK_ROWS, .81, 2)
        if not any(_norm(text) in TARGETS for text, _, _ in rows):
            if self.collected(image, 100):
                return TopupTasks(100, None, None, None, None)
            return None
        buttons = (self._w(image, TASK_BUTTONS, .83, 1.8)
                   if any(_norm(text) == "使用任意1个消耗品" for text, _, _ in rows) else [])
        found = {}
        go = None
        for text, _, y in rows:
            target = TARGETS.get(_norm(text))
            if target is None:
                continue
            key, total = target
            amounts = []
            for ptxt, _, py in rows:
                match = re.fullmatch(r"(?:进度|progress)(\d{1,3})/(\d{1,3})",
                                     _norm(ptxt), re.IGNORECASE)
                if (match and 39 <= py - y <= 55
                        and int(match.group(2)) == total
                        and int(match.group(1)) <= total):
                    amounts.append(int(match.group(1)))
            if len(amounts) != 1:
                continue
            if key in found:
                return None
            found[key] = amounts[0]
            if key == "item" and amounts[0] == 0:
                points = []
                for btxt, bx, by in buttons:
                    if _norm(btxt) in ("前往", "go") and 1008 <= bx <= 1048 and 14 <= by - y <= 28:
                        points.append((1028, round(by / 4) * 4))
                if len(points) == 1:
                    go = points[0]
        return TopupTasks(score, found.get("energy"), found.get("leisure"),
                          found.get("item"), go)

    # ---- consumable bag --------------------------------------------
    def in_bag(self, image):
        top = "".join(text for text, _, _ in self._w(image, (0, 0, 158, 74)))
        bottom = [text for text, _, _ in self._w(image, (1044, 627, 1174, 689))]
        return "消耗品" in top and bottom == ["使用"]

    def marked(self, image, x, y):
        if not (x - 47 >= 0 and x + 47 < image.shape[1]
                and y - 42 >= 0 and y + 45 < image.shape[0]):
            return False
        return all(
            float((image[y - 42:y + 45, left:left + 6].min(axis=2) > 175).mean()) > .16
            for left in (x - 47, x + 41)
        )

    def green_food(self, image):
        height, width = image.shape[:2]
        hsv = cv2.cvtColor(image[:, :, :3], cv2.COLOR_BGR2HSV)
        found = []
        for y in range(135, 630, 110):
            for x in range(76, 890, 96):
                if y + 46 >= height or x + 27 >= width or x - 35 < 0:
                    continue
                band = hsv[y + 24:y + 33, x - 35:x + 27]
                strip = hsv[y + 37:y + 46, x - 34:x - 15, 2]
                if (cv2.countNonZero(cv2.inRange(band, (57, 55, 46), (86, 180, 172))) > 285
                        and float(np.median(strip)) < 76):
                    found.append((x, y))
        return found

    def stack_size(self, image, x, y):
        for scale in (3, 4):
            rows = self.words(image, x - 33, y + 35, x + 33, y + 52,
                              threshold=.85, scale=scale)
            values = [text for text, cx, _ in rows
                      if abs(cx - x) < 10 and re.fullmatch(r"[1-9]\d{0,3}", text)]
            if len(values) == 1:
                return int(values[0])
        return None

    def choose_food(self, image, _state=None):
        if not self.in_bag(image):
            return FoodChoice("unknown")
        candidates = []
        for x, y in self.green_food(image):
            count = self.stack_size(image, x, y)
            if count is None:
                return FoodChoice("unknown")
            candidates.append((x, y, count))
        if not candidates:
            return FoodChoice("none")
        x, y, count = max(candidates, key=lambda item: item[2])
        return FoodChoice("ready", x, y, count, self.marked(image, x, y), len(candidates))

    def food_details(self, image, choice):
        if choice.kind != "ready" or not self.in_bag(image):
            return None
        if not self.marked(image, choice.x, choice.y):
            return None
        if (choice.x, choice.y) not in self.green_food(image):
            return None
        height, width = image.shape[:2]
        if height < 233 or width < 1144:
            return None
        line = cv2.cvtColor(image[226:233, 952:1144], cv2.COLOR_BGR2HSV)
        if cv2.countNonZero(cv2.inRange(line, (38, 66, 94), (83, 225, 255))) < 150:
            return None
        title = [text for text, _, _ in self._w(image, (929, 91, 1145, 151))]
        amount = [text for text, _, _ in self._w(image, (929, 180, 1026, 226))]
        if (len(title) == 2 and title[1] == "消耗品" and len(amount) == 1
                and re.fullmatch(r"[xX×]" + str(choice.count), amount[0])
                and self.stack_size(image, choice.x, choice.y) == choice.count):
            return title[0]
        return None

    def food_dialog(self, image, food):
        if food not in [text for text, _, _ in self._w(image, (232, 122, 590, 264))]:
            return None
        effect = "".join(text for text, _, _ in self._w(image, (410, 356, 870, 437)))
        if not effect or FORBIDDEN_EFFECT.search(effect):
            return None
        buttons = self.words(image, 380, 434, 884, 585, threshold=.82, scale=2)
        if len(buttons) != 2:
            return None
        (left, lx, ly), (right, rx, ry) = sorted(buttons, key=lambda row: row[1])
        if ((left, right) == ("取消", "确认") and 492 <= lx <= 554 and 725 <= rx <= 792
                and abs(ly - ry) < 6 and 446 <= ly <= 562):
            return ((round(lx / 4) * 4, round(ly / 4) * 4),
                    (round(rx / 4) * 4, round(ry / 4) * 4))
        return None

    def spent_one(self, image, choice):
        if not self.in_bag(image):
            return False
        greens = self.green_food(image)
        if choice.count == 1:
            return len(greens) == choice.slots - 1
        return ((choice.x, choice.y) in greens
                and self.stack_size(image, choice.x, choice.y) == choice.count - 1)


class DailyTopupRunner(DailyRewardsRunner):
    SECTIONS = ("coffee_topup", "consumable_topup")
    SECTION_LABELS = {"coffee_topup": "补活跃·峰值咖啡", "consumable_topup": "补活跃·绿色消耗品"}
    CLAIM_KINDS = {
        "coffee_topup": "daily_topup_coffee",
        "consumable_topup": "daily_topup_item",
    }
    CLAIM_EVIDENCE = {
        "coffee_topup": "峰值营业：领取一次并看到结算回执，ClaimBudget 确认 1/1",
        "consumable_topup": "绿色消耗品：确认后背包内该叠数量减少 1，或 1 个叠格消失",
    }

    def __init__(self, session, reader=None, stability_timeout=8.0, poll=.3,
                 sections=None, report_unselected=False, clock=None, ledger=None,
                 navigation_timeout=45.0, coffee_hook=None,
                 activity_goal=ACTIVITY_GOAL, peak_budget=PEAK_MAX_COST,
                 path_priority=DEFAULT_PATH_PRIORITY, path_limits=None,
                 path_gains=None, training_hook=None):
        super().__init__(
            session, reader=reader if reader is not None else
            DailyTopupReader(task=getattr(session, "task", None)),
            stability_timeout=stability_timeout, poll=poll, sections=sections,
            report_unselected=report_unselected, clock=clock, ledger=ledger,
        )
        self.navigation_timeout = float(navigation_timeout)
        self.coffee_hook = coffee_hook
        self.activity_goal = activity_goal
        self.peak_budget = peak_budget
        self.path_priority = tuple(path_priority)
        self.path_limits = dict(path_limits) if path_limits else {}
        self.path_gains = dict(path_gains) if path_gains else {}
        self.training_hook = training_hook
        self._topup_tasks = None

    # ---- shared state ----------------------------------------------
    def _wait_tasks(self):
        deadline = self._clock() + self.timeout
        previous = None
        while self._clock() < deadline:
            self._check()
            image = self._capture()
            if self.reader.scene(image) == "got":
                self._dismiss_got()
                previous = None
                continue
            value = self.reader.tasks(image)
            if value is not None and value == previous:
                return value
            previous = value
            self._wait(self.poll)
        raise RewardsError(
            "城中漫游活跃度或任务进度未连续确认；未消耗任何物品/行程。",
            code="topup_state")

    def _open_roam_and_read(self):
        self._open_roam()
        value = self._wait_tasks()
        self._topup_tasks = value
        return value

    def _gate(self, state, *, need_leisure=False, need_item=False):
        if state.score is None or state.energy is None:
            raise RewardsError(
                "活跃度或今日精力消耗读数未知；不补活跃，未消耗任何物品/行程。",
                code="topup_state")
        if not (0 <= state.score < 100) or not (0 <= state.energy < 150):
            return False
        if need_leisure:
            if state.leisure is None:
                raise RewardsError(
                    "空闲行程进度未知；不跑咖啡，未消耗空闲行程。", code="topup_state")
            if state.leisure >= 10:
                return False
        if need_item:
            if state.item is None:
                raise RewardsError(
                    "消耗品任务进度未知；不使用物品。", code="topup_state")
            if state.item >= 1:
                return False
        return True

    def _authorized_paths(self):
        mapping = {"coffee_topup": "coffee", "consumable_topup": "consumable"}
        paths = [mapping[name] for name in self.enabled_sections if name in mapping]
        if callable(self.training_hook):
            paths.append("training")
        return tuple(paths)

    def plan_fill(self, state):
        """Return the pure fill plan for one confirmed TopupTasks reading."""
        return plan_activity_topup(
            score=state.score,
            energy=state.energy,
            leisure=state.leisure,
            item=state.item,
            goal=self.activity_goal,
            budget=self.peak_budget,
            path_priority=self.path_priority,
            path_limits=self.path_limits,
            path_gains=self.path_gains,
            authorized=self._authorized_paths(),
            training_available=callable(self.training_hook),
        )

    def _require_action(self, state, section, path):
        plan = self.plan_fill(state)
        action = plan.action_for(path)
        if action is not None:
            return plan, action
        if plan.outcome == "complete":
            return plan, None
        if plan.outcome == "unknown":
            raise RewardsError(
                "补活跃策略状态未知（" + "、".join(plan.reasons) + "）；不消费并停止。",
                code="topup_state")
        if path == "coffee" and any(
                reason.startswith("coffee_budget") for reason in plan.reasons):
            raise RewardsError(
                "峰值咖啡预算或余额不足（剩余活跃 "
                f"{plan.remaining}，路线：{'、'.join(plan.reasons)}）；不消费并停止。",
                code="topup_budget")
        if plan.reasons and all(reason.endswith("_limit_zero") for reason in plan.reasons):
            raise RewardsError("补活跃路径上限为 0；不消费。", code="topup_limit")
        raise RewardsError(
            "没有可确认的补活跃路径（" + "、".join(plan.reasons) + "）；不消费并停止。",
            code="topup_unavailable")

    # ---- coffee ----------------------------------------------------
    def _coffee_topup(self):
        self._check_pending("coffee_topup")
        self._note("Daily top-up · 峰值咖啡")
        state = self._open_roam_and_read()
        if not self._gate(state, need_leisure=True):
            self.report.sections["coffee_topup"] = "not_needed"
            self._note(
                f"补活跃·咖啡跳过：活跃 {state.score}/100，精力 {state.energy}/150，"
                f"空闲行程 {state.leisure}/10。")
            return
        plan, action = self._require_action(state, "coffee_topup", "coffee")
        if action is None:
            self.report.sections["coffee_topup"] = "not_needed"
            self._note("补活跃·咖啡跳过：活跃已达到目标。")
            return
        self._ensure_home()
        self._check()
        hook = self.coffee_hook or self._launch_peak_coffee
        planned = replace(state, target_cost=action.target_cost)
        self._note(
            f"补活跃·峰值咖啡计划：剩余活跃 {plan.remaining}，"
            f"目标消耗 {action.target_cost} 空闲行程（10–30，按预算下调）。")
        try:
            result = hook(planned)
        except RewardsError:
            raise
        except CoffeeExit as exc:
            snapshot = self.ledger.snapshot()
            code = ("pending_review"
                    if snapshot.corrupt or snapshot.blocking_for("daily_topup_coffee")
                    else "coffee")
            raise RewardsError(str(exc), code=code) from exc
        except NavigationError as exc:
            raise RewardsError(f"无法进入咖啡工坊：{exc}", code="coffee_nav") from exc
        if result is False:
            raise RewardsError(
                "峰值营业未确认领奖回执；待核记录（如有）保持待核，未重试。",
                code="coffee_receipt")
        self.report.sections["coffee_topup"] = "claimed"
        self.report.claim_confirmed = True
        self._note(
            f"补活跃·峰值咖啡：活跃 {state.score}/100，精力 {state.energy}/150，"
            f"空闲行程 {state.leisure}/10，目标消耗 {planned.target_cost}；峰值营业领奖已确认。")
        self._ensure_home()

    def _launch_peak_coffee(self, state):
        task = getattr(self.session, "task", None)
        budget = ClaimBudget(
            task, 1, CoffeeExit, ledger=self.ledger, group="daily_topup_coffee",
            detail={
                "source": "daily_topup", "mode": "peak",
                "activity": state.score, "energy": state.energy,
                "leisure": state.leisure,
                "target_cost": getattr(state, "target_cost", None),
            },
        )
        # Re-check after navigation: another run may have created a pending record.
        self._check_pending("coffee_topup")
        if budget.blocked:
            raise RewardsError(
                "存在待核的补活跃咖啡记录；未启动峰值营业，未点击。",
                code="pending_review")
        session = CoffeeSession(task)
        try:
            try:
                budget.preflight()
                ensure_ready("coffee", session)
                engine = CoffeeEngine(session, return_after_claim=True)
                engine.claim_budget = budget
                engine.peak_target_cost = getattr(state, "target_cost", None)
                engine.peak_budget = getattr(state, "target_cost", None)
                engine.peak_min_cost = PEAK_MIN_COST
                engine.peak_max_cost = PEAK_MAX_COST
                engine.run("Peak")
                budget.check_complete()
            finally:
                close = getattr(session, "close", None)
                if callable(close):
                    close()
            if budget.confirmed != 1:
                raise RewardsError(
                    "峰值营业结束后未确认 1/1 次领奖；不重试、不再次进入。",
                    code="coffee_receipt")
            left = leave_workshop(task)
            if not getattr(left, "returned_home", False):
                reason = getattr(left, "reason", "") or "未确认返回大世界"
                raise RewardsError(
                    f"峰值营业领奖已确认，但未确认返回大世界：{reason}",
                    code="coffee_leave")
            return True
        finally:
            settled = getattr(task, "record_settled", None)
            if callable(settled) and budget.confirmed:
                try:
                    settled(budget.confirmed, "activity_reward")
                except Exception:
                    pass

    # ---- consumable ------------------------------------------------
    def _consumable_topup(self):
        self._check_pending("consumable_topup")
        self._note("Daily top-up · 绿色消耗品")
        state = self._open_roam_and_read()
        if not self._gate(state, need_item=True):
            self.report.sections["consumable_topup"] = "not_needed"
            self._note(
                f"补活跃·消耗品跳过：活跃 {state.score}/100，精力 {state.energy}/150，"
                f"消耗品任务 {state.item}/1。")
            return
        plan, action = self._require_action(state, "consumable_topup", "consumable")
        if action is None:
            self.report.sections["consumable_topup"] = "not_needed"
            self._note("补活跃·消耗品跳过：活跃已达到目标。")
            return
        if state.go_point is None:
            raise RewardsError(
                "消耗品任务为 0/1，但未确认唯一的「前往」按钮；未点击。",
                code="topup_go")
        go = state.go_point
        self._click(*go)
        if not self._wait_bag():
            raise RewardsError(
                "点击前往后未确认消耗品背包页面；未使用任何物品。", code="topup_bag")
        choice = self._wait_choice()
        if choice.kind == "none":
            self.report.sections["consumable_topup"] = "no_green_items"
            self._note("补活跃·消耗品：背包没有可确认的绿底物品，未使用。")
            self._ensure_home()
            return
        if choice.kind != "ready":
            raise RewardsError(
                "消耗品背包中的绿底物品库存未知；未使用任何物品。", code="topup_bag")
        if not choice.marked:
            self._click(*choice.point)
        food = self._wait_food(food_choice=choice)
        # Verify the choice, selection and details on one fresh frame immediately
        # before the ledgered use click.
        image = self._capture()
        if not self.reader.in_bag(image):
            raise RewardsError("点击前背包页面已变化；未使用物品。", code="topup_bag")
        fresh_choice = self.reader.choose_food(image)
        if (fresh_choice.kind != "ready" or fresh_choice.count != choice.count
                or fresh_choice.point != choice.point):
            raise RewardsError("点击前消耗品库存发生变化；未使用物品。", code="topup_changed")
        if not fresh_choice.marked:
            self._click(*fresh_choice.point)
            self._wait_food(food_choice=fresh_choice)
            image = self._capture()
        if self.reader.food_details(image, fresh_choice) != food:
            raise RewardsError("点击前消耗品详情或数量未确认；未使用物品。", code="topup_changed")
        self._note(
            f"补活跃·消耗品计划：剩余活跃 {plan.remaining}，上限 {action.limit}，"
            f"使用 1 个 {food} ×{fresh_choice.count}")
        self._claim("consumable_topup", f"使用 {food} ×1", *USE_POINT)
        self._settle_consumable(fresh_choice, food)
        self.report.sections["consumable_topup"] = "claimed"
        self._note(f"补活跃·消耗品：{food} {fresh_choice.count} → {fresh_choice.count - 1}")
        self._ensure_home()

    def _wait_bag(self):
        deadline = self._clock() + max(self.timeout, 8.0)
        previous = False
        while self._clock() < deadline:
            self._check()
            image = self._capture()
            if self.reader.scene(image) == "got":
                self._dismiss_got()
                previous = False
                continue
            here = self.reader.in_bag(image)
            if here and previous:
                return True
            previous = here
            self._wait(self.poll)
        return False

    def _wait_choice(self):
        deadline = self._clock() + self.timeout
        previous = None
        while self._clock() < deadline:
            self._check()
            value = self.reader.choose_food(self._capture())
            if value.kind != "unknown" and value == previous:
                return value
            previous = value if value.kind != "unknown" else None
            self._wait(self.poll)
        raise RewardsError(
            "消耗品背包状态未连续确认；未使用物品。", code="topup_bag")

    def _wait_food(self, food_choice):
        deadline = self._clock() + self.timeout
        previous = None
        while self._clock() < deadline:
            self._check()
            image = self._capture()
            now_choice = self.reader.choose_food(image)
            if (now_choice.kind == "ready" and now_choice.count == food_choice.count
                    and now_choice.point == food_choice.point and now_choice.marked):
                value = self.reader.food_details(image, now_choice)
                if value is not None and value == previous:
                    return value
                previous = value
            else:
                previous = None
            self._wait(self.poll)
        raise RewardsError(
            "未确认绿色品质、物品数量和选中状态；未使用物品。", code="topup_details")

    def _settle_consumable(self, choice, food):
        """Accept immediate stock decrease or one verified 取消/确认 dialog."""
        deadline = self._clock() + max(self.timeout, 10.0)
        dialog_seen = None
        dialog_clicks = 0
        spent_confirm = 0
        while self._clock() < deadline:
            self._check()
            image = self._capture()
            if self.reader.scene(image) == "got":
                self._dismiss_got()
                spent_confirm = 0
                continue
            if self.reader.spent_one(image, choice):
                spent_confirm += 1
                if spent_confirm >= 2:
                    self._verified(
                        "inventory_decreased",
                        f"inventory changed from {choice.count} to {choice.count - 1} after using {food}")
                    return
                self._wait(self.poll)
                continue
            spent_confirm = 0
            buttons = self.reader.food_dialog(image, food)
            if buttons is not None:
                if buttons == dialog_seen and dialog_clicks == 0:
                    self._check()
                    self._click(*buttons[1])
                    dialog_clicks += 1
                    self._note(f"补活跃·消耗品：确认使用 {food}（仅点击一次）")
                else:
                    dialog_seen = buttons if dialog_clicks == 0 else dialog_seen
                self._wait(self.poll)
                continue
            self._wait(self.poll)
        raise RewardsError(
            "点了使用后未确认库存减少 1，也未看到可确认的取消/确认弹窗；待核记录保持待核，未重试。",
            code="topup_receipt")

    # ---- home ------------------------------------------------------
    def _home(self):
        for _ in range(14):
            image = self._capture()
            if self._is_world(image):
                return True
            state = self.reader.scene(image)
            if state == "got":
                self._dismiss_got()
                continue
            if self._dismiss_blocking_dialog(image) is not None:
                continue
            self._press(keybindings.key_for("back"))
            self._wait(.55)
        return self._is_world(self._capture())
