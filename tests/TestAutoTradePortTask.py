"""Offline tests for the opt-in Trade Port Silver exchange task."""
from __future__ import annotations

from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np
from ok.core.translation import get_translations

from src.pending_charges import PendingChargeLedger
from src.tasks.AutoTradePortTask import AutoTradePortTask
from src.tradeport import TradePortReader, TradePortRunner
from src.tradeport_rules import (
    MODAL_CANCEL, MODAL_CONFIRM, MODAL_BUTTON_ROI, MODAL_ITEM_NAME_ROI,
    MODAL_PRICE_ROI, MODAL_STOCK_ROI, MODAL_TITLE_ROI, PAID_GUARD_ROI,
    PAGE_TITLE_ROI, SILVER_BALANCE_MODAL_ROI, SILVER_BALANCE_ROI, TAB_GIFTS,
    TAB_MATERIALS, TradePortModal, TradePortReading, WHITELIST,
    can_afford_within_reserve, categories_for, evaluate_offer, grid_targets,
    match_category, min_reserve_value, normalize_preset, paid_redline_hit,
    parse_non_negative_int, parse_stock_remaining, whitelist_keywords,
)


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += float(seconds)


class FakeSession:
    def __init__(self, driver):
        self.driver = driver
        self.task = driver
        self.notes = []
        self.geometry = None
        self.stopped_flag = False
        self.foreground_flag = True

    def capture(self):
        return self.driver.frame

    def click(self, x, y):
        point = (int(x), int(y))
        self.driver.clicks.append(point)
        self.driver.events.append(("click", point))
        self.driver.on_click(point)

    def press(self, key):
        self.driver.keys.append(key)
        self.driver.events.append(("press", key))
        self.driver.on_press(key)

    def sleep(self, seconds):
        self.driver.clock.sleep(seconds)

    def stopped(self):
        return self.stopped_flag

    def foreground(self):
        return self.foreground_flag

    def input_ready(self, **kwargs):
        return True, "", ""

    def log(self, text):
        self.notes.append(text)

    def set_frame_geometry(self, geometry):
        self.geometry = geometry


class TradeDriver:
    """Scripted Trade Port page/modal state machine implementing reader + task."""

    def __init__(self, *, initial="world", balance=512376,
                 rows_by_tab=None, offers=None, confirm_mode="success",
                 paid_hit=""):
        self.state = initial
        self.frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        self.clock = FakeClock()
        self.clicks = []
        self.keys = []
        self.events = []
        self.balance = balance
        self.rows_by_tab = rows_by_tab or {}
        self.tab = "materials"
        self.offers = offers or {}
        self.confirm_mode = confirm_mode
        self.paid_hit = paid_hit
        self.modal = None
        self._pending_balance = None

    def rows(self):
        return tuple(self.rows_by_tab.get(self.tab, ()))

    def read(self, image):
        if self.state == "world":
            return TradePortReading("world")
        if self.state == "menu":
            return TradePortReading("menu")
        if self.state == "menu_entry":
            return TradePortReading("menu_entry", entry_point=(979, 382))
        if self.state == "page":
            return TradePortReading(
                "page", rows=self.rows(), balance=self.balance)
        if self.state == "reward_overlay":
            return TradePortReading("reward_overlay")
        if self.state == "paid_redline":
            return TradePortReading("paid_redline", paid_hit=self.paid_hit or "礼包中心")
        if self.state == "modal":
            modal = self.modal
            return TradePortReading(
                "modal", rows=self.rows(), modal=modal, balance=self.balance)
        return TradePortReading("unknown")

    def _offer(self, text):
        spec = self.offers.get(text)
        if not spec:
            return None
        item = spec.get("item", text)
        return TradePortModal(
            title=spec.get("title", "道具详情"),
            item=item,
            price_text=spec.get("price_text", "4000"),
            stock_text=spec.get("stock_text", "限购:18/20"),
            balance_text=spec.get("balance_text", f"{self.balance:,}"),
            confirm_point=spec.get("confirm_point", (754, 503)),
            cancel_point=spec.get("cancel_point", (524, 503)),
            texts=("道具详情", item, spec.get("price_text", "4000")),
        )

    def on_click(self, point):
        if self.state == "menu_entry" and point == (979, 382):
            self.state = "page"
        elif self.state == "page" and point == TAB_MATERIALS:
            self.tab = "materials"
        elif self.state == "page" and point == TAB_GIFTS:
            self.tab = "gifts"
        elif self.state == "page":
            for text, x, y in self.rows():
                if (int(x), int(y)) == point:
                    modal = self._offer(text)
                    if modal is not None:
                        self.modal = modal
                        self.state = "modal"
                    break
        elif self.state == "modal" and point == MODAL_CANCEL:
            self.state = "page"
            self.modal = None
        elif self.state == "modal" and point == MODAL_CONFIRM:
            if self.confirm_mode == "success":
                self._pending_balance = self.balance - parse_non_negative_int(
                    self.modal.price_text)
                self.state = "reward_overlay"
            elif self.confirm_mode == "same_balance":
                self.state = "page"
                self.modal = None
            elif self.confirm_mode == "paid_redline":
                self.paid_hit = "哲人石"
                self.state = "paid_redline"
            else:
                self.state = "modal"
        elif self.state == "reward_overlay" and point == (640, 620):
            if self._pending_balance is not None:
                self.balance = self._pending_balance
                self._pending_balance = None
            self.state = "page"
            self.modal = None

    def on_press(self, key):
        if key != "esc":
            return
        if self.state == "modal":
            self.state = "page"
            self.modal = None
        elif self.state in ("page", "paid_redline"):
            self.state = "menu"
        elif self.state in ("menu", "menu_entry"):
            self.state = "world"
        elif self.state == "world":
            self.state = "menu_entry"

    def swipe_relative(self, *args, **kwargs):
        self.events.append(("swipe", args, kwargs))


def page_rows(*names, y=260):
    return tuple((name, 230 + 130 * index, y) for index, name in enumerate(names))


class TestTradePortRules(unittest.TestCase):
    def test_number_stock_and_reserve_parsing(self):
        self.assertEqual(parse_non_negative_int("512,376"), 512376)
        self.assertEqual(parse_non_negative_int(" 4 000 "), 4000)
        self.assertEqual(parse_non_negative_int("银币:190,434"), 190434)
        self.assertIsNone(parse_non_negative_int(""))
        self.assertIsNone(parse_non_negative_int("无数值"))
        self.assertEqual(parse_stock_remaining("限购:18/20"), 18)
        self.assertEqual(parse_stock_remaining("限购：0／20"), 0)
        self.assertIsNone(parse_stock_remaining("无限量"))
        self.assertEqual(min_reserve_value("0"), 0)
        self.assertEqual(min_reserve_value("100000"), 100000)
        self.assertEqual(min_reserve_value(250000), 250000)
        self.assertIsNone(min_reserve_value("123"))
        self.assertIsNone(min_reserve_value(True))
        self.assertTrue(can_afford_within_reserve(512376, 4000, 100000))
        self.assertFalse(can_afford_within_reserve(102000, 4000, 100000))
        self.assertFalse(can_afford_within_reserve(100000, 0, 0))
        self.assertFalse(can_afford_within_reserve(100000, 1000, 100000))
        self.assertTrue(can_afford_within_reserve(100000, 1000, 0))
        self.assertTrue(can_afford_within_reserve(101000, 1000, 100000))

    def test_whitelist_presets_and_keywords(self):
        self.assertEqual(categories_for("recommended"), ("reactor_crystals", "keys"))
        self.assertEqual(categories_for("all_mats"),
                         ("reactor_crystals", "keys", "exp_books"))
        self.assertEqual(categories_for("all_with_gifts"),
                         ("reactor_crystals", "keys", "exp_books", "gifts"))
        self.assertEqual(categories_for("gifts_only"), ("gifts",))
        self.assertIsNone(normalize_preset("everything"))
        self.assertIsNone(categories_for(None))
        self.assertEqual(len(WHITELIST["gifts"]["keywords"]), 19)  # 18 gifts + gift
        self.assertIn("永生花束", WHITELIST["gifts"]["keywords"])
        self.assertIn("柔蜜金酒", WHITELIST["gifts"]["keywords"])
        self.assertIn("袖珍液银卡尺", WHITELIST["gifts"]["keywords"])
        self.assertIn("永生花束", whitelist_keywords(("gifts",)))
        self.assertEqual(match_category("反应釜晶体", ("reactor_crystals",)),
                         ("reactor_crystals", "反应釜晶体"))
        self.assertEqual(match_category("《万物研究》进阶篇", ("exp_books",)),
                         ("exp_books", "《万物研究》进阶篇"))
        self.assertEqual(match_category("启迪的金钥匙", ("keys",)),
                         ("keys", "启迪的金钥匙"))
        self.assertEqual(match_category("永生花束", ("gifts",)),
                         ("gifts", "永生花束"))
        self.assertIsNone(match_category("哲人石礼包", ("reactor_crystals", "gifts")))
        self.assertIsNone(match_category("", ("gifts",)))

    def test_paid_redline_keywords_block_paid_currency_and_topups(self):
        for text in ("哲人石", "哲石炼取", "礼包中心", "当期特选",
                     "思绪兑换", "破幕", "¥", "￥", "充值", "抽卡"):
            with self.subTest(text=text):
                self.assertTrue(paid_redline_hit([text]))
        self.assertEqual(paid_redline_hit(["反应釜晶体", "支付"]), "支付")
        self.assertEqual(paid_redline_hit(["反应釜晶体", "4000"]), "")
        self.assertEqual(paid_redline_hit([]), "")

    def test_grid_targets_skip_attempted_and_sold_out_in_reading_order(self):
        rows = [
            ("启迪的金钥匙", 360, 260),
            ("反应釜晶体", 230, 260),
            ("已售罄", 500, 260),
            ("永生花束", 630, 260),
        ]
        targets = grid_targets(rows, ("reactor_crystals", "keys", "gifts"))
        self.assertEqual([(t.name, t.category) for t in targets], [
            ("反应釜晶体", "reactor_crystals"),
            ("启迪的金钥匙", "keys"),
            ("永生花束", "gifts"),
        ])
        self.assertEqual(grid_targets(rows, ("reactor_crystals",), ("反应釜晶体",)), ())

    def test_evaluate_offer_enforces_all_four_guards(self):
        base = dict(
            title="道具详情", item="反应釜晶体", price_text="4000",
            stock_text="限购:18/20", balance_text="512,376",
            confirm_point=(754, 503), cancel_point=(524, 503),
            texts=("道具详情", "反应釜晶体", "4000"),
        )
        decision = evaluate_offer(
            TradePortModal(**base), ("reactor_crystals", "keys"), 100000)
        self.assertTrue(decision.allowed)
        self.assertEqual((decision.price, decision.balance, decision.remaining_stock),
                         (4000, 512376, 18))

        cases = {
            "reserve_guard": dict(balance_text="102,000"),
            "insufficient_balance": dict(balance_text="3,000"),
            "sold_out": dict(stock_text="已售罄"),
            "stock_exhausted": dict(stock_text="限购:0/20"),
            "item_not_whitelisted": dict(item="随机道具"),
            "modal_not_confirmed": dict(title="购买确认"),
            "paid_redline": dict(price_text="￥4000"),
            "price_unreadable": dict(price_text="免费"),
            "balance_unreadable": dict(balance_text=""),
        }
        for expected, changes in cases.items():
            values = dict(base)
            values.update(changes)
            with self.subTest(expected=expected):
                result = evaluate_offer(
                    TradePortModal(**values), ("reactor_crystals", "keys"), 100000)
                self.assertFalse(result.allowed)
                self.assertEqual(result.reason, expected)
        zero_price = dict(base, price_text="0")
        self.assertFalse(evaluate_offer(
            TradePortModal(**zero_price), ("reactor_crystals",), 0).allowed)
        exclusive = evaluate_offer(
            TradePortModal(**base), ("gifts_only",), 100000)
        self.assertEqual(exclusive.reason, "item_not_whitelisted")

    def test_reader_reads_page_modal_and_redline_from_roi_rows(self):
        reader = TradePortReader(task=Mock())
        modal = TradePortModal(
            title="道具详情", item="反应釜晶体", price_text="4000",
            stock_text="限购:18/20", balance_text="512376",
        )
        by_roi = {
            PAID_GUARD_ROI: [
                ("反应釜晶体", 230, 260), ("乐", 100, 100),
            ],
            MODAL_TITLE_ROI: [],
            PAGE_TITLE_ROI: [("银河商港", 100, 40)],
            SILVER_BALANCE_ROI: [("512,376", 1090, 40)],
            MODAL_ITEM_NAME_ROI: [("反应釜晶体", 700, 230)],
            MODAL_PRICE_ROI: [("4000", 900, 392)],
            MODAL_STOCK_ROI: [("限购:18/20", 640, 460)],
            MODAL_BUTTON_ROI: [("确认", 754, 503), ("取消", 524, 503)],
            SILVER_BALANCE_MODAL_ROI: [("555,555", 1200, 40)],
        }
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        with patch.object(reader, "_rows", side_effect=lambda image, roi, threshold=None: by_roi.get(roi, [])):
            page = reader.read(frame)
            self.assertEqual(page.state, "page")
            self.assertEqual(page.balance, 512376)
            self.assertIn(("反应釜晶体", 230, 260), page.rows)

            by_roi[PAID_GUARD_ROI] = [("哲人石", 500, 300)]
            blocked = reader.read(frame)
            self.assertEqual(blocked.state, "paid_redline")
            self.assertEqual(blocked.paid_hit, "哲人石")

            by_roi[PAID_GUARD_ROI] = [("永生花束", 230, 260)]
            by_roi[MODAL_TITLE_ROI] = [("道具详情", 350, 195)]
            modal_reading = reader.read(frame)
            self.assertEqual(modal_reading.state, "modal")
            self.assertEqual(modal_reading.balance, 555555)
            self.assertEqual(modal_reading.modal.item, "反应釜晶体")
            self.assertEqual(modal_reading.modal.price_text, "4000")
            self.assertEqual(modal_reading.modal.stock_text, "限购:18/20")
            self.assertEqual(modal_reading.modal.confirm_point, (754, 503))
            self.assertEqual(modal_reading.modal.cancel_point, (524, 503))
            self.assertTrue(modal)


class TestAutoTradePortTask(unittest.TestCase):
    def test_defaults_validation_and_chinese_translation(self):
        task = AutoTradePortTask(Mock(), None)
        self.assertIs(task.default_config["Allow Silver Purchases"], False)
        self.assertEqual(task.default_config["Trade Port Items"], "recommended")
        self.assertEqual(task.default_config["Minimum Silver Reserve"], "100000")
        self.assertEqual(task.default_config["Max Purchases Per Run"], 12)
        self.assertIsNone(task.validate_config("Allow Silver Purchases", True))
        self.assertIsNotNone(task.validate_config("Allow Silver Purchases", 1))
        for preset in ("recommended", "all_mats", "all_with_gifts", "gifts_only"):
            self.assertIsNone(task.validate_config("Trade Port Items", preset))
        self.assertIsNotNone(task.validate_config("Trade Port Items", "bad"))
        for reserve in ("0", "100000", "250000"):
            self.assertIsNone(task.validate_config("Minimum Silver Reserve", reserve))
        self.assertIsNotNone(task.validate_config("Minimum Silver Reserve", "50000"))
        self.assertIsNone(task.validate_config("Max Purchases Per Run", 1))
        self.assertIsNone(task.validate_config("Max Purchases Per Run", 12))
        for bad in (0, 13, True, "12", None):
            self.assertIsNotNone(task.validate_config("Max Purchases Per Run", bad))

        tr = get_translations("zh_CN").gettext
        self.assertEqual(tr(task.name), "银河商港银币兑换")
        self.assertNotEqual(tr(task.description), task.description)
        for text in (
            *task.config_description.keys(),
            *task.config_description.values(),
            *task.config_type["Trade Port Items"]["options"],
            *task.config_type["Minimum Silver Reserve"]["options"],
            "Allow Silver Purchases must be true or false.",
            "Unknown Trade Port item preset. Choose recommended, all_mats, all_with_gifts or gifts_only.",
            "Minimum Silver Reserve must be 0, 100000 or 250000.",
            "Max Purchases Per Run must be an integer from 1 to 12.",
        ):
            self.assertNotEqual(tr(text), text)
            self.assertRegex(tr(text), r"[\u4e00-\u9fff]")

    def test_read_only_preview_defaults_to_no_purchase_and_no_ledger(self):
        driver = TradeDriver(
            rows_by_tab={"materials": page_rows("反应釜晶体", "启迪的金钥匙")},
            offers={
                "反应釜晶体": {"price_text": "4000", "stock_text": "限购:18/20"},
                "启迪的金钥匙": {"price_text": "8,000", "stock_text": "限购:4/5"},
            },
        )
        session = FakeSession(driver)
        ledger = PendingChargeLedger()
        runner = TradePortRunner(
            session, reader=driver, ledger=ledger, allow_purchases=False,
            items="recommended", min_reserve="100000",
            max_purchases=12, clock=driver.clock,
            navigation_timeout=4.0, transition_timeout=2.0, modal_timeout=2.0,
            buy_timeout=1.0, poll=0.1,
        )
        result = runner.run()
        self.assertEqual(result["outcome"], "preview")
        self.assertTrue(result["returned_home"])
        self.assertEqual(len(result["previewed"]), 2)
        self.assertEqual(result["purchased"], [])
        self.assertNotIn(MODAL_CONFIRM, driver.clicks)
        self.assertEqual(driver.clicks.count(MODAL_CANCEL), 2)
        self.assertIn(TAB_MATERIALS, driver.clicks)
        self.assertNotIn(TAB_GIFTS, driver.clicks)
        self.assertFalse(ledger.snapshot().pending)
        self.assertFalse(ledger.snapshot().archives)
        # Cleanup returns from page -> menu -> world with Esc only.
        self.assertEqual(driver.state, "world")

    def test_gifts_only_purchase_records_ledger_and_verifies_balance_drop(self):
        driver = TradeDriver(
            balance=512376,
            rows_by_tab={"gifts": page_rows("永生花束", "柔蜜金酒")},
            offers={
                "永生花束": {"price_text": "2,000", "stock_text": "限购:5/5"},
                "柔蜜金酒": {"price_text": "3,000", "stock_text": "限购:5/5"},
            },
            confirm_mode="success",
        )
        session = FakeSession(driver)
        ledger = PendingChargeLedger()
        runner = TradePortRunner(
            session, reader=driver, ledger=ledger, allow_purchases=True,
            items="gifts_only", min_reserve="100000", max_purchases=1,
            clock=driver.clock, navigation_timeout=4.0, transition_timeout=2.0,
            modal_timeout=2.0, buy_timeout=2.0, poll=0.1,
        )
        result = runner.run()
        self.assertEqual(result["outcome"], "completed")
        self.assertTrue(result["returned_home"])
        self.assertEqual(len(result["purchased"]), 1)
        self.assertEqual(result["purchased"][0]["item"], "永生花束")
        self.assertEqual(result["spent"], 2000)
        self.assertEqual(driver.balance, 510376)
        self.assertEqual(driver.clicks.count(MODAL_CONFIRM), 1)
        self.assertIn(TAB_GIFTS, driver.clicks)
        self.assertNotIn(TAB_MATERIALS, driver.clicks)
        snapshot = ledger.snapshot()
        self.assertFalse(snapshot.pending)
        self.assertEqual(len(snapshot.archives), 1)
        self.assertEqual(snapshot.archives[0]["kind"], "tradeport_purchase")
        self.assertEqual(snapshot.archives[0]["resolution"], "confirmed")

    def test_reserve_guard_skips_without_confirming(self):
        driver = TradeDriver(
            balance=102000,
            rows_by_tab={"materials": page_rows("反应釜晶体")},
            offers={"反应釜晶体": {"price_text": "4000", "stock_text": "限购:18/20"}},
        )
        session = FakeSession(driver)
        ledger = PendingChargeLedger()
        runner = TradePortRunner(
            session, reader=driver, ledger=ledger, allow_purchases=True,
            items="recommended", min_reserve="100000", max_purchases=12,
            clock=driver.clock, navigation_timeout=4.0, transition_timeout=2.0,
            modal_timeout=2.0, buy_timeout=1.0, poll=0.1,
        )
        result = runner.run()
        self.assertEqual(result["outcome"], "completed")
        self.assertTrue(result["returned_home"])
        self.assertEqual(result["purchased"], [])
        self.assertEqual(result["skipped"], [
            {"item": "反应釜晶体", "reason": "reserve_guard"},
        ])
        self.assertNotIn(MODAL_CONFIRM, driver.clicks)
        self.assertEqual(driver.clicks.count(MODAL_CANCEL), 1)
        self.assertFalse(ledger.snapshot().pending)
        self.assertFalse(ledger.snapshot().archives)

    def test_paid_redline_aborts_before_any_purchase(self):
        driver = TradeDriver(initial="paid_redline", paid_hit="礼包中心")
        session = FakeSession(driver)
        runner = TradePortRunner(
            session, reader=driver, ledger=PendingChargeLedger(),
            allow_purchases=True, items="all_mats", min_reserve="100000",
            max_purchases=12, clock=driver.clock,
            navigation_timeout=2.0, transition_timeout=1.0, modal_timeout=1.0,
            buy_timeout=1.0, poll=0.1,
        )
        result = runner.run()
        self.assertEqual(result["outcome"], "blocked_paid")
        self.assertTrue(result["returned_home"])
        self.assertEqual(driver.clicks, [])
        self.assertEqual(driver.state, "world")
        self.assertIn("礼包中心", result["reason"])

    def test_unconfirmed_purchase_keeps_pending_and_blocks_next_run(self):
        driver = TradeDriver(
            rows_by_tab={"materials": page_rows("反应釜晶体")},
            offers={"反应釜晶体": {"price_text": "4000", "stock_text": "限购:18/20"}},
            confirm_mode="same_balance",
        )
        session = FakeSession(driver)
        ledger = PendingChargeLedger()
        runner = TradePortRunner(
            session, reader=driver, ledger=ledger, allow_purchases=True,
            items="recommended", min_reserve="100000", max_purchases=12,
            clock=driver.clock, navigation_timeout=4.0, transition_timeout=2.0,
            modal_timeout=2.0, buy_timeout=0.8, poll=0.1,
        )
        result = runner.run()
        self.assertEqual(result["outcome"], "unconfirmed")
        self.assertTrue(result["returned_home"])
        self.assertEqual(driver.clicks.count(MODAL_CONFIRM), 1)
        snapshot = ledger.snapshot()
        self.assertEqual(len(snapshot.pending), 1)
        self.assertTrue(snapshot.blocked_for("tradeport_purchase"))

        second = TradeDriver(
            rows_by_tab={"materials": page_rows("反应釜晶体")},
            offers={"反应釜晶体": {"price_text": "4000"}},
        )
        second_session = FakeSession(second)
        second_runner = TradePortRunner(
            second_session, reader=second, ledger=ledger, allow_purchases=True,
            items="recommended", min_reserve="100000", max_purchases=12,
            clock=second.clock, navigation_timeout=2.0, transition_timeout=1.0,
            modal_timeout=1.0, buy_timeout=1.0, poll=0.1,
        )
        second_result = second_runner.run()
        self.assertEqual(second_result["outcome"], "blocked")
        self.assertEqual(second.clicks, [])
        self.assertEqual(second.keys, [])

    def test_task_run_reports_preview_and_blocks_failure(self):
        task = AutoTradePortTask(Mock(), None)
        task.config = dict(task.default_config)
        task.info_set = Mock()
        task.log_info = Mock()
        task.log_warning = Mock()
        task.capture_failure = Mock()
        report = {
            "outcome": "preview", "reason": "preview", "returned_home": True,
            "purchased": [], "previewed": [], "skipped": [], "spent": 0,
            "allow_purchases": False, "notes": [],
        }
        with patch("src.tasks.AutoTradePortTask.TradePortRunner") as runner_cls, \
                patch("src.tasks.AutoTradePortTask.TaskRewardsSession"):
            runner_cls.return_value.run.return_value = report
            self.assertTrue(task.run())
        self.assertIs(task.last_report, report)
        task.capture_failure.assert_not_called()

        blocked = dict(report, outcome="blocked_paid", reason="礼包中心", returned_home=True)
        with patch("src.tasks.AutoTradePortTask.TradePortRunner") as runner_cls, \
                patch("src.tasks.AutoTradePortTask.TaskRewardsSession"):
            runner_cls.return_value.run.return_value = blocked
            self.assertFalse(task.run())
        task.capture_failure.assert_called_once()
        summary = task.info_set.call_args.args[1]
        self.assertIn("paid-currency", summary)


if __name__ == "__main__":
    unittest.main()
