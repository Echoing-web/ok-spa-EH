"""Automatic, foreground-only Auto Training runner.

Unlike the old runner this one does not require the player to pre-open a
dungeon detail page.  It walks the game's own two-level training UI: main menu
→ 待办事项 → 漫游 → 历练 → category tab → dungeon card → travel → highest
unlocked difficulty → battle → reward multiplier → receipt.  Every transition
is confirmed on fresh frames by :mod:`src.training_flow`.

Each claim is verified by its receipt and :class:`TrainingBudget` decides
single/double rewards and when to stop.  Before a claim click is sent the
planned charge is written to a durable pending ledger (:mod:`src.pending_charges`);
a click whose receipt cannot be verified blocks later training until the
player checks the game and archives that single record. Daily refills additionally
require an unfinished daily stamina objective. Weekly bosses use the current party,
claim the single 60-stamina reward and stop once attempts are exhausted.
"""
from dataclasses import dataclass, field
import time

from src.daily_rewards import (STOPPED_MESSAGE, DailyRewardsRunner, RewardsError,
                               RewardsReport)
from src.daily_rewards_reader import normalize_frame as normalize_daily_frame
from src.daily_stabilizer import DailyStabilizer
from src.pending_charges import (PendingChargeError, PendingChargeLedger,
                                 default_ledger)
from src.task_control import is_task_cancel, task_is_disabled
from src.training_budget import TrainingBudget, TrainingBudgetError
from src.training_energy import STABILIZER_ENERGY, TrainingEnergy, TrainingEnergyError
from src.training_flow import (TrainingExhausted, TrainingFlow, TrainingSkip,
                               TrainingTargetUnavailable)
from src.training_options import DAILY_STABILIZER_MAX, GOAL_CHOOSE, GOAL_MATERIALS
from src.training_reader import (TRAINING_DUNGEON_OPTIONS, TrainingReader, TrainingReceipt,
                                 training_group)

# Distinguishes "follow-goal with no material category" (an explicit
# ``goal_material=None`` from the daily task) from a caller that forgot to
# choose anything before constructing the runner.
_UNSET_GOAL = object()


@dataclass
class TrainingReport(RewardsReport):
    mode: str = ""
    dungeon: str = ""
    requested_runs: int = 0
    confirmed_runs: int = 0
    confirmed_points: int = 0
    reserved_stamina: int = 0
    started_battles: int = 0
    stabilizers_used: int = 0
    elapsed_seconds: float | None = None
    notes: list[str] = field(default_factory=list)


def training_report_text(report):
    lines = [f"Auto Training: {report.outcome}."]
    if report.dungeon:
        lines.append(f"Dungeon: {report.dungeon}.")
    lines += [
        f"Mode: {report.mode}; rounds requested={report.requested_runs}, "
        f"verified={report.confirmed_runs}; stamina spent={report.confirmed_points}; "
        f"reserved stamina={report.reserved_stamina}.",
        f"Receipts verified: {'yes' if report.claim_confirmed else 'no'}; "
        f"returned to world HUD: {'yes' if report.returned_home else 'no'}.",
    ]
    if report.reason:
        lines.append("Stopped: " + report.reason)
    entries = getattr(report, "queue_items", None) or ()
    if entries:
        skipped = sum(1 for entry in entries if entry.get("outcome") == "skipped")
        lines.append(
            f"Queue entries run: {len(entries)}" + (f" ({skipped} skipped)." if skipped else "."))
        for index, entry in enumerate(entries, 1):
            lines.append(
                f"  {index}. {entry['label']}: {entry['outcome']}; verified "
                f"{entry['confirmed_runs']}/{entry['rounds']} run(s), "
                f"stamina spent {entry['confirmed_points']}.")
    policy = getattr(report, "policy", None) or {}
    if policy:
        lines.append(
            f"Queue policy: multiplier={policy.get('multiplier')}, "
            f"reserve={policy.get('reserve')}, "
            f"combat timeout={policy.get('combat_timeout')}s, "
            f"skip indirect={policy.get('skip_unavailable')}.")
    estimate = getattr(report, "estimate", None) or {}
    if estimate:
        low, high = estimate.get("min_stamina", 0), estimate.get("max_stamina", 0)
        span = f"{low}" if low == high else f"{low}–{high}"
        lines.append(
            f"Queue plan: {estimate.get('planned_runs', 0)} run(s), estimated stamina "
            f"{span} (planning range only; actual receipts decide).")
    return "\n".join(lines + list(report.notes))


def record_training_details(task, report):
    """Record confirmed training dungeon/material rows on the active run record.

    Material counts are not observed by the training receipt reader, so they
    are recorded as unknown instead of being estimated.  Failure or
    interruption keeps every confirmed entry gathered before the stop.
    """
    recorder = getattr(task, "record_detail", None)
    if not callable(recorder) or report is None:
        return
    try:
        entries = list(getattr(report, "queue_items", None) or ())
        if entries:
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                category = str(entry.get("category") or "").strip()
                dungeon = str(entry.get("dungeon") or "").strip()
                name = f"{category}/{dungeon}" if category and dungeon else dungeon
                if not name:
                    continue
                runs = entry.get("confirmed_runs")
                recorder(
                    "training_dungeon", name,
                    count=runs if type(runs) is int else None,
                    unit="runs",
                    seconds=entry.get("seconds"),
                )
                recorder("training_material", name, count=None, unit="items")
            return
        dungeon = str(getattr(report, "dungeon", "") or "").strip()
        if not dungeon:
            scope = getattr(task, "run_scope", None)
            if callable(scope):
                try:
                    dungeon = str(scope() or "").strip()
                except Exception:
                    dungeon = ""
        runs = getattr(report, "confirmed_runs", None)
        if not dungeon and not (type(runs) is int and runs > 0):
            return
        name = dungeon or "Training"
        recorder(
            "training_dungeon", name,
            count=runs if type(runs) is int else None,
            unit="runs",
            seconds=getattr(report, "elapsed_seconds", None),
        )
        recorder("training_material", name, count=None, unit="items")
    except Exception:
        pass


class TrainingRunner(DailyRewardsRunner):
    """Select and run the configured training dungeon automatically."""

    SECTIONS = ("training",)
    SECTION_LABELS = {"training": "auto_training"}

    def __init__(self, session, *, mode="until_empty", limit_runs=3, multiplier="auto",
                 unit=30, reserve=0, dungeon=None, combat_timeout=270.0, poll=.20,
                 stability_timeout=8.0, journal=None, skip_unavailable=False,
                 goal_material=_UNSET_GOAL, total_budget=480,
                 allow_energy_use=False, stabilizer_max=0, queue=False,
                 daily_stabilizer_limit=None, daily_authorized=None):
        task = getattr(session, "task", None)
        if task is None:
            raise ValueError("TrainingRunner needs a session with a task for input and OCR")
        if dungeon is None:
            # 跟随培养目标刷取：具体副本在运行时从培养目标总览读取。
            # 未指定材料分类（「请选择培养目标分类」或 None）时从头扫描整页。
            if goal_material is _UNSET_GOAL:
                raise ValueError("Choose a supported training dungeon or training goal category first")
            if goal_material == GOAL_CHOOSE:
                goal_material = None
            if goal_material is not None and goal_material not in GOAL_MATERIALS:
                raise ValueError("Choose a supported training dungeon or training goal category first")
        elif dungeon not in TRAINING_DUNGEON_OPTIONS:
            raise ValueError("Choose a supported training dungeon first")
        self.selected_dungeon = dungeon
        # 重案回顾每周有独立的可收取次数，单倍 60 精力，领奖页没有 x2 选项也没有
        # 结算页「再来一次」；预算固定按单倍/60 规划，结算后重新从列表进场。
        self.weekly = bool(dungeon) and training_group(dungeon) == "重案回顾"
        # 跟随培养目标模式（dungeon=None）即使未指定材料分类也可以运行。
        self.follow_goal = dungeon is None
        self.goal_material = goal_material if dungeon is None else None
        # Follow-goal mode may offer several stamina-consuming dungeons under
        # the chosen material; they are resolved on entering the panel and
        # rotated run by run.
        self.goal_dungeons = []
        # Kept for backwards-compatible constructor calls; the real bill is
        # always read from the reward page and checked against the budget.
        del unit
        super().__init__(session, reader=TrainingReader(task=task),
                         stability_timeout=stability_timeout, poll=.35,
                         sections=("training",))
        self.queue = bool(queue)
        self._daily_training = daily_stabilizer_limit is not None
        if self._daily_training:
            if type(daily_stabilizer_limit) is not int or not 0 <= daily_stabilizer_limit <= DAILY_STABILIZER_MAX:
                raise ValueError("Daily Stabilizer Limit must be an integer from 0 to 3.")
            allow_energy_use = bool(
                allow_energy_use is True and daily_stabilizer_limit > 0
                and not (self.weekly or self.follow_goal or skip_unavailable or self.queue)
            )
        self.energy = TrainingEnergy(
            mode=mode, limit_runs=limit_runs,
            multiplier="1x" if self.weekly else multiplier,
            unit=60 if self.weekly else 30, reserve=reserve,
            total_budget=total_budget, allow_energy_use=allow_energy_use,
            stabilizer_max=stabilizer_max, queue=self.queue,
        )
        # Backwards-compatible alias: the budget is the one inside the energy
        # policy, so settled battle receipts reduce the shared spend cap.
        self.budget = self.energy.budget
        self.journal = journal if journal is not None else default_ledger()
        self.combat_timeout = float(combat_timeout)
        self.poll = float(poll)
        self.skip_unavailable = bool(skip_unavailable)
        self._active_claim = None
        self._started_input = False
        self.flow = TrainingFlow(
            task, session, dungeon, self._check,
            combat_guard=self._combat_guard, clock=self._clock,
            goal_material=self.goal_material,
        )
        self.stabilizer = None
        if self._daily_training and self._energy_use_allowed():
            self.stabilizer = DailyStabilizer(
                session, self.journal, self.energy, daily_limit=daily_stabilizer_limit,
                authorized=daily_authorized, read_refill=self.flow.read_refill_dialog,
            )

    def _needs_stabilizer_check(self, available):
        if self.stabilizer is None:
            return False
        # For an opted-in daily, read the starting progress before even a
        # naturally affordable bill. A restart must not reuse a stale Roam row.
        if self.budget.can_afford_next(available):
            return True
        return (available < self.budget.unit
                and self.energy.stabilizers_used < self.energy.stabilizer_max
                and self.budget.can_afford_next(available + STABILIZER_ENERGY))

    def _combat_guard(self, *, owned_controls=()):
        """Keep all safety checks; exclude only buttons our own hold injected."""
        return self._check(owned_controls=owned_controls)

    def _note(self, text):
        self.report.notes.append(text)
        self.session.log(text)

    def _energy_use_allowed(self):
        return bool(
            self.energy.allow_energy_use and not self.energy.queue
            and self.energy.stabilizer_max > self.energy.stabilizers_used
        )

    def _authorize_stabilizer(self, plan):
        record = self.journal.begin(
            "training_energy",
            task="auto_training",
            detail={
                "mode": self.budget.mode,
                "dungeon": self.selected_dungeon,
                "bottles_before": plan.bottles_before,
                "energy_before": plan.energy_before,
                "expected_bottles_after": plan.expected_bottles_after,
                "expected_energy": plan.expected_energy,
            },
            expected={
                "bottles_after": plan.expected_bottles_after,
                "min_energy_after": plan.min_energy_after,
                "max_energy_after": plan.max_energy_after,
            },
        )
        self._active_claim = {
            "section": "training_energy",
            "label": f"1 stabilizer ({plan.energy_before}→{plan.expected_energy})",
            "record_id": record["id"],
        }

    def _settle_stabilizer(self, plan, receipt):
        active = self._active_claim
        record_id = active.get("record_id") if isinstance(active, dict) else None
        if record_id:
            try:
                self.journal.mark_dispatched(record_id)
            except PendingChargeError as exc:
                self._note(
                    "Training · stamina-item pending record dispatch state could not "
                    f"be updated ({exc}); receipt verification continues.")
        try:
            self.energy.confirm_stabilizer(receipt)
        except TrainingEnergyError as exc:
            raise RewardsError(
                f"Stabilizer receipt did not match the planned use ({exc}); "
                "no retry is allowed.", code="training_energy") from exc
        self.report.stabilizers_used = self.energy.stabilizers_used
        if record_id:
            try:
                if not self.journal.settle(record_id):
                    self._note(
                        f"Training · stamina-item receipt verified, but pending record "
                        f"{record_id} was no longer in the ledger.")
            except PendingChargeError as exc:
                self._note(
                    f"Training · stamina-item receipt verified, but pending record "
                    f"{record_id} could not be archived ({exc}); it still blocks later training.")
        self._active_claim = None
        self._note(
            f"Training · stabilizer verified: 1 bottle used, stamina "
            f"{plan.energy_before}→{receipt.energy_after}; "
            f"total {self.energy.stabilizers_used} bottle(s) this run")

    def _next_goal_target(self):
        """Dungeon for the next planned run, rotating in page order."""
        if not self.goal_dungeons:
            return None
        return self.goal_dungeons[self.budget.confirmed_runs % len(self.goal_dungeons)]

    def _switch_goal_target(self, dungeon):
        self.selected_dungeon = dungeon
        self.flow.target = dungeon
        self._note(
            f"跟随培养目标{self._goal_label()}：按顺序轮换到消耗体力的任务「{dungeon}」")

    def _goal_label(self):
        return f"「{self.goal_material}」" if self.goal_material else "（未指定材料分类）"

    def _release(self):
        try:
            self.flow._mouse_up()
        except Exception:
            pass

    def _pending_block_reason(self, snapshot):
        if snapshot.corrupt:
            backup = f"；损坏副本：{snapshot.backup}" if snapshot.backup else ""
            return (
                "待核记录文件无法安全读取，已停止历练领取，未发送任何点击。"
                f"{snapshot.error}{backup}。请先恢复或修复该文件；不要直接删除它。"
            )
        count = len(snapshot.pending)
        if not count:
            return ""
        return (
            f"存在 {count} 条待人工核对的扣费记录，已停止历练领取，未发送任何点击。"
            "请进入游戏核对实际精力与奖励，再在 任务设置 → 历练 → 待核记录 中逐条归档；"
            "归档不会补记或恢复预算。"
        )

    def _settle_receipt(self, charge, available_before_claim):
        receipt = TrainingReceipt(points=charge.points, runs=charge.runs, doubled=charge.doubled)
        try:
            self.report.claim_confirmed = True
            active_claim = self._active_claim
            self.budget.settle(receipt)
            self._active_claim = None
        except TrainingBudgetError as exc:
            self._uncertain("training receipt could not be recorded")
            raise RewardsError(
                f"Training receipt seen but the budget counter update failed ({type(exc).__name__}); "
                "no retry is allowed.", code="training_receipt_store") from exc
        self.report.confirmed_runs = self.budget.confirmed_runs
        self.report.confirmed_points = self.budget.confirmed_points
        record_id = active_claim.get("record_id") if isinstance(active_claim, dict) else None
        if record_id:
            try:
                if not self.journal.settle(record_id):
                    self._note(
                        f"Training · receipt verified, but pending record {record_id} "
                        "was no longer in the ledger.")
            except PendingChargeError as exc:
                # The receipt is real and the in-memory budget was advanced.
                # The on-disk record stays pending and will block the next run
                # until the player archives it; never hide this failure.
                self._note(
                    f"Training · receipt verified, but pending record {record_id} "
                    f"could not be archived ({exc}); it still blocks later training.")
        self._note(
            f"Training · receipt verified: {receipt.runs} run(s), {receipt.points} stamina"
            f"{' (2x)' if receipt.doubled else ''}; "
            f"total {self.budget.confirmed_runs} run(s)")
        return available_before_claim - charge.points

    def _claim_once(self, list_view, charge, baseline, *, retry_from=None, claim=None):
        if self.weekly:
            desired = "weekly_single"
        else:
            desired = "double" if charge.doubled else "single"
        if claim is None:
            if retry_from is None:
                claim, base = self.flow.enter_and_reach_claim(
                    list_view, limit=charge.points, baseline=baseline,
                    combat_timeout=self.combat_timeout)
            else:
                # The previous receipt is already settled.  Continue through the
                # game's own result-page button, not another list/fast-travel pass.
                claim, base = self.flow.retry_and_reach_claim(
                    retry_from, limit=charge.points, baseline=baseline,
                    combat_timeout=self.combat_timeout)
            self._started_input = True
            self.report.started_battles += 1
            if (claim.page in ("result", "single", "double", "weekly_single")
                    and claim.page != desired and base == baseline):
                # Reaching a settlement page without observing the claim prompt is
                # not a receipt for our planned charge.  Stop without recording a claim.
                if claim.page == "result":
                    raise RewardsError(
                        "历练在未确认领奖倍率页前直接出现结算页；未提交或记录领奖，请人工核对。",
                        code="training_claim")
        claim = self.flow.choose_rate(claim, desired, baseline=baseline)
        verified_energy = None
        try:
            def authorize(verified):
                nonlocal verified_energy
                # Recovery may have raised stamina since the menu read.  The
                # fresh pre-click reading is the balance the receipt is
                # settled against; using the old baseline would undercount
                # what remains and could stop the next affordable run.
                if verified.energy is None or not (baseline <= verified.energy <= 240):
                    raise RuntimeError("领奖前复核精力低于基线或超过上限")
                verified_energy = verified.energy
                # Write-ahead: this durable record must be on disk before the
                # click below.  If the write raises, confirm_claim never sends
                # the click and the budget is abandoned as unconfirmed.
                record = self.journal.begin(
                    "training",
                    task="auto_training",
                    detail={
                        "mode": self.budget.mode,
                        "dungeon": self.selected_dungeon,
                        "runs": charge.runs,
                        "points": charge.points,
                        "doubled": charge.doubled,
                        "energy_before": baseline,
                        "energy_verified": verified.energy,
                        **(self.stabilizer.battle_detail() if self.stabilizer else {}),
                    },
                    expected={
                        "runs": charge.runs,
                        "points": charge.points,
                        "doubled": charge.doubled,
                    },
                )
                self._active_claim = {
                    "section": "training",
                    "label": f"{charge.runs} run(s)" + (" (2x)" if charge.doubled else ""),
                    "record_id": record["id"],
                }

            self.flow.confirm_claim(claim, on_verified=authorize)
        except RewardsError as exc:
            if getattr(exc, "code", "") == "stopped":
                self.budget.abandon_unconfirmed()
            raise
        except Exception as exc:
            self.budget.abandon_unconfirmed()
            if isinstance(exc, PendingChargeError):
                raise RewardsError(
                    f"待核记录未能安全写入，未发送领取点击：{exc}",
                    code="pending_store") from exc
            if (is_task_cancel(exc)
                    or task_is_disabled(getattr(self.session, "task", None))):
                self._uncertain(f"training claim stopped during {type(exc).__name__}")
                raise RewardsError(STOPPED_MESSAGE, code="stopped") from exc
            if self._active_claim is None:
                # The fresh check failed before any click was attempted.
                raise RewardsError(
                    f"领奖前复核失败（{exc}）；未发送领取点击。",
                    code="training_claim_recheck") from exc
            self._uncertain(f"training claim click raised {type(exc).__name__}")
            raise RewardsError(
                f"Training claim click raised {type(exc).__name__}; "
                "no retry is allowed.", code="send_error") from exc
        active = self._active_claim
        if isinstance(active, dict) and active.get("record_id"):
            try:
                self.journal.mark_dispatched(active["record_id"])
            except PendingChargeError as exc:
                # The click was already sent; keep the pending record and let
                # receipt verification decide.  A stale "prepared" phase is
                # still fail-closed and asks the player to check the game.
                self._note(
                    "Training · pending record dispatch state could not be updated "
                    f"({exc}); receipt verification continues.")
        try:
            result = self.flow.wait(
                {"result"}, 14, reason="未确认历练结算页，不再重试。",
                reward=True, expected=None if self.weekly else desired)
        except RewardsError as exc:
            if getattr(exc, "code", "") == "stopped":
                self.budget.abandon_unconfirmed()
            raise
        except Exception as exc:
            self.budget.abandon_unconfirmed()
            self._uncertain("training settlement was not confirmed")
            if (is_task_cancel(exc)
                    or task_is_disabled(getattr(self.session, "task", None))):
                raise RewardsError(STOPPED_MESSAGE, code="stopped") from exc
            raise RewardsError(
                "Training settlement was not confirmed after the claim click; "
                "no retry is allowed.",
                code="training_receipt") from exc
        if verified_energy is None:
            raise RewardsError(
                "领奖前未完成精力复核，不记录领奖回执。", code="training_claim_recheck")
        available_after = self._settle_receipt(charge, verified_energy)
        return available_after, result

    def _exit_result(self, result):
        end_view = self.flow.exit_result(result)
        # A transient entrance view proves the result card was left, but it is
        # not the world HUD promised by the report and by the daily pipeline.
        self.report.returned_home = end_view.page == "world"
        if not self.report.returned_home:
            raise RewardsError(
                "领奖已核验，但退出结算后未确认回到世界主界面；停止继续操作。",
                code="training_exit")

    def _leave_panel(self):
        """Close the training panel after reading its balance."""
        end_view = self.flow.leave_panel_to_world()
        self.report.returned_home = end_view.page == "world"
        if not self.report.returned_home:
            raise RewardsError(
                "已核对历练余额，但退出历练面板后未确认回到世界主界面；停止继续操作。",
                code="training_exit")

    def _resume_claim(self):
        """从战后未领取的画面续接；返回领奖倍率页，不是续局画面返回 None。"""
        resume = getattr(self.flow, "resume_claim", None)
        if not callable(resume):
            return None
        claim = resume()
        if claim is None:
            return None
        self._note("Training · 识别到战后未领取的奖励，续接领奖流程")
        return claim

    def _diagnostic_details(self):
        details = {
            "mode": self.budget.mode,
            "limit_runs": self.budget.limit_runs,
            "reserve": self.budget.reserve,
            "confirmed_runs": self.report.confirmed_runs,
            "started_battles": self.report.started_battles,
            "goal_material": self.goal_material,
            "goal_dungeons": list(self.goal_dungeons),
        }
        context = getattr(self.flow, "diagnostic_context", None)
        if callable(context):
            try:
                details.update(context())
            except Exception as exc:
                details["context_error"] = f"{type(exc).__name__}: {exc}"
        return details

    def run(self):
        started_clock = time.monotonic()
        self.report = TrainingReport(
            mode=self.budget.mode,
            requested_runs=self.budget.limit_runs if self.budget.mode == "fixed" else 0,
            dungeon=self.selected_dungeon,
            reserved_stamina=self.budget.reserve,
            stabilizers_used=0)
        self._active_claim = None
        self._started_input = False
        error = None
        skip_exc = None
        skipped = False
        try:
            snapshot = self.journal.snapshot()
            block_reason = self._pending_block_reason(snapshot)
            if block_reason:
                raise RewardsError(block_reason, code="pending_review")
            self._check()
            pending_claim = self._resume_claim()
            list_view = None
            baseline = None
            if pending_claim is not None:
                # 战斗已经结束，只差领奖：不要再从列表/副本入口出发。
                # 预算仍按领奖页的精力读数规划，写前账本与确认点击照旧。
                if pending_claim.energy is None:
                    raise RewardsError(
                        "从战后画面续接时未确认领奖页精力读数；未发送领取点击。",
                        code="training_resume")
                baseline = pending_claim.energy
            else:
                list_view = self.flow.goto_list()
            if self.follow_goal:
                self.selected_dungeon = self.flow.target
                self.goal_dungeons = list(
                    getattr(self.flow, "goal_dungeons", None) or [self.selected_dungeon])
                self.report.dungeon = "、".join(self.goal_dungeons)
                self._note(
                    f"跟随培养目标{self._goal_label()}：只刷取消耗体力的任务"
                    f"「{self.report.dungeon}」(free/no-cost tasks are excluded)")
                if (self.goal_material
                        and getattr(self.flow, "goal_material_missing", False)):
                    self._note(
                        f"培养目标页未识别到「{self.goal_material}」分类，"
                        "已改用其他分类的消耗体力任务")
            if pending_claim is None:
                baseline = list_view.energy
            retry_from = None
            in_panel = pending_claim is None
            for _ in range(99):
                self._check()
                if in_panel and self._needs_stabilizer_check(baseline):
                    self.report.returned_home = False
                    list_view = self.stabilizer.prepare(self.flow, list_view)
                    self.report.stabilizers_used = self.energy.stabilizers_used
                    self.report.notes.extend(self.stabilizer.report.notes)
                    self.stabilizer.report.notes.clear()
                    if list_view is None:
                        self._leave_panel()
                        if self.budget.mode == "fixed" and not self.budget.finished(baseline):
                            raise RewardsError("日常历练已停止，未达到指定轮数。", code="training_budget")
                        if not self.report.confirmed_runs:
                            skipped = True
                            self.report.outcome = "skipped"
                            self.report.reason = "日常精力任务已结束或没有可用的稳定剂。"
                        break
                    baseline = list_view.energy
                if (not self._daily_training and retry_from is not None and self._energy_use_allowed()
                        and self.budget.preview(baseline) is None):
                    # The result page has no refill entry.  When the user has
                    # authorized stamina items and the next bill is not
                    # affordable, leave through the world and re-read the list
                    # before deciding whether a stabilizer is needed.
                    self._exit_result(retry_from)
                    retry_from = None
                    in_panel = False
                    list_view = self.flow.goto_list()
                    in_panel = True
                    baseline = list_view.energy
                entered = pending_claim is None and list_view is not None
                step = self.energy.next_step(baseline, 0, entered=entered)
                if (not self._daily_training and step.action == "stop"
                        and step.reason == "no_stabilizer_available"
                        and pending_claim is None and list_view is not None):
                    # The number of owned bottles is only known inside the
                    # refill dialog.  Opening it does not consume an item; the
                    # policy then plans from the actual owned count.
                    try:
                        owned, _observed_energy, list_view = self.flow.probe_stabilizers(
                            list_view)
                    except Exception as exc:
                        if is_task_cancel(exc) or task_is_disabled(
                                getattr(self.session, "task", None)):
                            raise RewardsError(STOPPED_MESSAGE, code="stopped") from exc
                        raise RewardsError(
                            f"未确认稳定剂数量或精力补充页面（{exc}）；未使用稳定剂，停止操作。",
                            code="training_energy") from exc
                    baseline = list_view.energy
                    step = self.energy.next_step(baseline, owned, entered=True)
                if step.action == "use_stabilizer" and self._daily_training:
                    raise RewardsError("日常稳定剂计划未核实，未继续操作。", code="training_energy")
                if step.action == "use_stabilizer":
                    plan = step.use
                    self._note(
                        f"Training · stamina {plan.energy_before}/240 below the next bill; "
                        f"using 1 stabilizer ({plan.bottles_before}→"
                        f"{plan.expected_bottles_after} bottles, expected stamina "
                        f"{plan.expected_energy})")
                    try:
                        receipt, list_view = self.flow.use_stabilizer(
                            list_view, plan, authorize=self._authorize_stabilizer)
                    except RewardsError as exc:
                        raise
                    except Exception as exc:
                        if isinstance(exc, PendingChargeError):
                            raise RewardsError(
                                f"待核记录未能安全写入，未确认稳定剂使用：{exc}",
                                code="pending_store") from exc
                        if (is_task_cancel(exc) or task_is_disabled(
                                getattr(self.session, "task", None))):
                            raise RewardsError(STOPPED_MESSAGE, code="stopped") from exc
                        raise RewardsError(
                            f"Stabilizer use was not confirmed ({exc}); no retry is allowed.",
                            code="training_energy") from exc
                    self._settle_stabilizer(plan, receipt)
                    baseline = list_view.energy
                    in_panel = True
                    retry_from = None
                    continue
                charge = step.charge if step.action == "battle" else None
                if charge is None:
                    stop_reason = step.reason
                    if pending_claim is not None:
                        raise RewardsError(
                            "从战后画面续接时，训练预算或精力不足以领取本次奖励；"
                            "未发送领取点击，请手动核对。", code="training_resume")
                    if retry_from is not None:
                        self._exit_result(retry_from)
                        retry_from = None
                        in_panel = False
                    if in_panel and (self.budget.reserve > 0 or self.weekly or self.stabilizer):
                        self._leave_panel()
                        in_panel = False
                    if step.action == "pending":
                        raise RewardsError(
                            f"A training charge or stamina-item use is still awaiting "
                            f"receipt verification ({stop_reason}); stopped without "
                            "another purchase.", code="training_budget")
                    if stop_reason in (
                            "authorization_required", "stabilizers_disabled",
                            "not_entered", "stabilizer_limit_reached",
                            "no_stabilizer_available", "stamina_full",
                            "bottle_does_not_unlock_a_battle",
                            "queue_never_uses_stabilizers", "budget_exhausted"):
                        self._note(
                            f"Training · stamina item policy stop: {stop_reason}")
                    if not self.budget.finished(baseline):
                        raise RewardsError(
                            f"Training target not reached: {self.budget.confirmed_runs} of "
                            f"{self.budget.limit_runs} run(s) verified; {baseline} stamina "
                            f"cannot pay the next selected bill with {self.budget.reserve} reserved; "
                            "stopped before another fight.",
                            code="training_budget")
                    if self.budget.confirmed_runs == 0:
                        self.report.returned_home = True
                        if self.budget.reserve > 0:
                            self.report.reason = (
                                f"Stamina {baseline} does not exceed the reserved "
                                f"{self.budget.reserve} by enough for the selected bill; "
                                "nothing was entered or claimed.")
                        else:
                            self.report.reason = (
                                "No affordable training run at the confirmed stamina reading; "
                                "nothing was entered or claimed.")
                    break
                self._note(
                    f"Training · stamina {baseline}/240; planned {charge.runs} run(s), "
                    f"cost {charge.points}" + (" (2x)" if charge.doubled else ""))
                try:
                    if pending_claim is not None:
                        claim, pending_claim = pending_claim, None
                        available_after, result = self._claim_once(
                            None, charge, baseline, claim=claim)
                    else:
                        available_after, result = self._claim_once(
                            list_view, charge, baseline, retry_from=retry_from)
                except TrainingTargetUnavailable as exc:
                    # No battle started and no claim click was sent.  Close the
                    # detail page after the main try so the queue can continue
                    # only when Esc is confirmed to return to the world HUD.
                    self.budget.abandon_unconfirmed()
                    skip_exc = exc
                    break
                except TrainingExhausted as exc:
                    # 本周可收取次数已用尽：没有进入也没有点击领取，安全回到世界。
                    self.budget.abandon_unconfirmed()
                    self._leave_panel()
                    in_panel = False
                    if self.report.confirmed_runs == 0:
                        skipped = True
                        self.report.outcome = "skipped"
                    self.report.reason = f"{exc}；已退回世界主界面。"
                    self._note(str(exc))
                    break
                except TrainingSkip as exc:
                    self.budget.abandon_unconfirmed()
                    raise RewardsError(str(exc), code="training_skip") from exc
                if self.weekly:
                    # 重案回顾没有「再来一次」按钮：结算确认后回到详情页并退出到世界，
                    # 再从列表重新进入，读取本周剩余次数与最新精力后继续下一场。
                    self._exit_result(result)
                    in_panel = False
                    retry_from = None
                    if self.budget.finished(available_after):
                        break
                    if not self.budget.can_afford_next(available_after):
                        raise RewardsError(
                            f"Training target not reached: {self.budget.confirmed_runs} of "
                            f"{self.budget.limit_runs} run(s) verified; {available_after} stamina "
                            f"cannot pay the next selected bill with {self.budget.reserve} reserved; "
                            "stopped before the next fight.",
                            code="training_budget")
                    next_dungeon = self._next_goal_target()
                    if next_dungeon is not None and next_dungeon != self.selected_dungeon:
                        self._switch_goal_target(next_dungeon)
                    list_view = self.flow.goto_list()
                    in_panel = True
                    baseline = list_view.energy
                    self._note(
                        "Training · 重案回顾没有再来一次按钮，已重新打开历练列表并确认精力")
                    continue
                if self.budget.reserve > 0 or self._needs_stabilizer_check(available_after):
                    # With a stamina reserve the result page's Retry button is
                    # never used.  Exit through the world HUD and re-read the
                    # actual balance from the training list before planning
                    # another battle; natural recovery may have raised it.
                    self._exit_result(result)
                    in_panel = False
                    retry_from = None
                    self._note(
                        "Training · reserve enabled; re-reading stamina from the training "
                        "list instead of using the Retry button" if self.budget.reserve
                        else "Training · re-reading the daily objective before another battle")
                    next_dungeon = self._next_goal_target()
                    if next_dungeon is not None and next_dungeon != self.selected_dungeon:
                        self._switch_goal_target(next_dungeon)
                    list_view = self.flow.goto_list()
                    in_panel = True
                    baseline = list_view.energy
                    self._note(
                        f"Training · stamina re-read after receipt: {baseline}/240; "
                        f"reserved {self.budget.reserve}/240")
                    continue
                if self.budget.finished(available_after):
                    self._exit_result(result)
                    in_panel = False
                    break
                if not self.budget.can_afford_next(available_after):
                    self._exit_result(result)
                    in_panel = False
                    raise RewardsError(
                        f"Training target not reached: {self.budget.confirmed_runs} of "
                        f"{self.budget.limit_runs} run(s) verified; {available_after} stamina "
                        f"cannot pay the next selected bill with {self.budget.reserve} reserved; "
                        "stopped before the next fight.",
                        code="training_budget")
                next_dungeon = self._next_goal_target()
                if next_dungeon is not None and next_dungeon != self.selected_dungeon:
                    # 同一材料分类下有多个消耗体力的副本：结算页的「再来一次」
                    # 只会重复当前副本，因此退出结算后按页面顺序换到下一个副本。
                    self._exit_result(result)
                    in_panel = False
                    retry_from = None
                    self._switch_goal_target(next_dungeon)
                    list_view = self.flow.goto_list()
                    in_panel = True
                    baseline = list_view.energy
                    continue
                self._note("Training · using the result page's retry button for the next planned run")
                retry_from = result
                baseline = available_after
        except RewardsError as exc:
            error = exc
        except TrainingSkip as exc:
            error = RewardsError(str(exc), code="training_skip")
        except Exception as exc:
            if (is_task_cancel(exc)
                    or task_is_disabled(getattr(self.session, "task", None))):
                error = RewardsError(STOPPED_MESSAGE, code="stopped")
            else:
                error = RewardsError(
                    f"Unexpected {type(exc).__name__}: {exc}", code="training_error")
        finally:
            self._release()
            if error is not None and self._active_claim is not None:
                self._uncertain(str(error))
        if error is None and skip_exc is not None:
            if (not self.skip_unavailable or self.report.confirmed_runs
                    or self.report.started_battles or self._active_claim is not None):
                error = RewardsError(str(skip_exc), code="training_skip")
            else:
                try:
                    end_view = self.flow.dismiss_indirect_to_world()
                except RewardsError as exc:
                    error = exc
                except TrainingSkip as exc:
                    error = RewardsError(
                        f"{skip_exc}；关闭副本详情页时未确认安全返回：{exc}",
                        code="training_skip")
                except Exception as exc:
                    error = RewardsError(
                        f"{skip_exc}；关闭副本详情页时出现 {type(exc).__name__}: {exc}",
                        code="training_skip")
                else:
                    self.report.returned_home = end_view.page == "world"
                    if self.report.returned_home:
                        skipped = True
                        self.report.outcome = "skipped"
                        self.report.reason = (
                            f"{skip_exc}；已退回世界主界面，跳过此项，未消耗精力。")
                    else:
                        error = RewardsError(
                            f"{skip_exc}；关闭详情页后未确认回到世界主界面，停止队列。",
                            code="training_skip")
        if error is None:
            if not skipped:
                self.report.outcome = "completed" if self.report.returned_home else "partial"
                if not self.report.returned_home:
                    self.report.reason = "Training claims ended but the world HUD was not confirmed."
        else:
            self.report.reason = str(error)
            code = getattr(error, "code", "")
            self.report.outcome = ("blocked" if code == "pending_review"
                                   else "stopped" if code == "stopped"
                                   else "partial" if self.report.confirmed_runs else "failed")
            if code != "stopped":
                # Training catches its own failure to keep the report and the
                # queue alive, so ok-script's task-exception screenshot hook
                # never runs here.  Preserve the page while it is still on
                # screen, with the last recognizer state in the sidecar.
                try:
                    last = getattr(self.flow, "last_frame", None)
                    try:
                        self._last_frame = normalize_daily_frame(last)
                    except Exception:
                        self._last_frame = last
                    self._save_failure_diagnostic(
                        "training", error, details=self._diagnostic_details())
                except Exception as exc:
                    self.report.notes.append(
                        f"Could not save the failure diagnostic for training: "
                        f"{type(exc).__name__}: {exc}")
        self.report.elapsed_seconds = round(max(0.0, time.monotonic() - started_clock), 3)
        return self.report
