"""Offline tests for the training stamina-item dialog flow (no real input)."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.pending_charges import PendingChargeError
from src.training_energy import StabilizerReceipt, StabilizerUse
from src.training_flow import RefillView, Scene, TrainingFlow


def make_flow():
    session = SimpleNamespace(
        sleep=lambda _seconds: None,
        press=lambda _key: None,
        click=lambda *_args: None,
        scroll=lambda *_args: None,
    )
    return TrainingFlow(object(), session, "实战锻炼", lambda: None,
                        sleep=lambda _seconds: None)


def plan():
    return StabilizerUse(
        bottles_before=3, energy_before=20, expected_bottles_after=2,
        expected_energy=80, min_energy_after=80, max_energy_after=81,
    )


class TestRefillDialogRecognition(unittest.TestCase):
    def test_choose_dialog_requires_exact_sentence_and_counts(self):
        flow = make_flow()
        boxes = {
            (470, 268, 640, 318): "精力补充",
            (838, 506, 940, 536): "3",
            (740, 568, 1180, 612): "消耗1稳定剂补充60精力",
            (1060, 738, 1204, 790): "确认",
        }
        with patch.object(flow, "_refill_text",
                          side_effect=lambda _frame, box: boxes.get(box, "")), \
                patch("src.training_flow._read", return_value=[]), \
                patch("src.training_flow._energy", return_value=20):
            view = flow.read_refill_dialog(object())
        self.assertEqual(view, RefillView("choose", 3, 20))

        boxes[(740, 568, 1180, 612)] = "消耗1金币补充60精力"
        with patch.object(flow, "_refill_text",
                          side_effect=lambda _frame, box: boxes.get(box, "")), \
                patch("src.training_flow._read", return_value=[]), \
                patch("src.training_flow._energy", return_value=20):
            self.assertEqual(flow.read_refill_dialog(object()), RefillView())

    def test_amount_and_obtained_pages_are_recognized(self):
        flow = make_flow()
        boxes = {
            (565, 312, 732, 362): "精力补充",
            (830, 486, 892, 518): "1/3",
            (790, 524, 890, 556): "稳定剂",
            (870, 574, 1050, 612): "兑换次数:1",
            (1060, 694, 1204, 746): "确认",
        }
        with patch.object(flow, "_refill_text",
                          side_effect=lambda _frame, box: boxes.get(box, "")), \
                patch("src.training_flow._read", return_value=[]), \
                patch("src.training_flow._energy", return_value=20):
            self.assertEqual(flow.read_refill_dialog(object()),
                             RefillView("amount", 3, 20))
        boxes[(870, 574, 1050, 612)] = "兑换次数:2"
        with patch.object(flow, "_refill_text",
                          side_effect=lambda _frame, box: boxes.get(box, "")), \
                patch("src.training_flow._read", return_value=[]):
            self.assertEqual(flow.read_refill_dialog(object()), RefillView())

        obtained = {
            (890, 208, 1030, 262): "已获得",
            (850, 970, 1070, 1012): "点击空白区域关闭",
        }
        with patch.object(flow, "_refill_text",
                          side_effect=lambda _frame, box: obtained.get(box, "")):
            self.assertEqual(flow.read_refill_dialog(object()), RefillView("obtained"))
        obtained[(850, 970, 1070, 1012)] = "其他提示"
        with patch.object(flow, "_refill_text",
                          side_effect=lambda _frame, box: obtained.get(box, "")):
            self.assertEqual(flow.read_refill_dialog(object()), RefillView())


class TestRefillFlow(unittest.TestCase):
    def test_probe_opens_reads_and_closes_without_using_an_item(self):
        flow = make_flow()
        list_view = Scene("list", (1240, 145), energy=20)
        refreshed = Scene("list", (1240, 145), energy=20)
        flow.sample = Mock(return_value=list_view)
        flow._click = Mock()
        flow._observe_refill = Mock(return_value=RefillView("choose", 3, 20))
        flow._wait_list_after_refill = Mock(return_value=refreshed)
        owned, energy, result = flow.probe_stabilizers(list_view)
        self.assertEqual((owned, energy), (3, 20))
        self.assertIs(result, refreshed)
        self.assertEqual([c.args[0] for c in flow._click.call_args_list],
                         [(1682, 61), (1449, 294)])
        flow._observe_refill.assert_called_once_with({"choose"})
        flow._wait_list_after_refill.assert_called_once_with(20)

    def test_use_stabilizer_authorizes_before_confirm_and_verifies_receipt(self):
        flow = make_flow()
        list_view = Scene("list", (1240, 145), energy=20)
        refreshed = Scene("list", (1240, 145), energy=80)
        flow.sample = Mock(return_value=list_view)
        flow._observe_refill = Mock(side_effect=[
            RefillView("choose", 3, 20), RefillView("amount", 3, 20)])
        flow._capture = Mock(return_value=object())
        # First post-confirm frame still shows the old values; the dialog then
        # updates to the receipt on two consecutive frames.
        flow.read_refill_dialog = Mock(side_effect=[
            RefillView("choose", 3, 20),
            RefillView("choose", 2, 80),
            RefillView("choose", 2, 80),
        ])
        flow._wait_list_after_refill = Mock(return_value=refreshed)
        events = []
        flow._click = Mock(side_effect=lambda point: events.append(("click", point)))

        def authorize(planned):
            events.append(("authorize", planned))

        receipt, result = flow.use_stabilizer(
            list_view, plan(), authorize=authorize)
        self.assertEqual(receipt, StabilizerReceipt(2, 80))
        self.assertIs(result, refreshed)
        self.assertEqual(events, [
            ("click", (1682, 61)),
            ("click", (1131, 763)),
            ("authorize", plan()),
            ("click", (1131, 719)),
            ("click", (1449, 294)),
        ])
        flow._wait_list_after_refill.assert_called_once_with(80)

    def test_dialog_mismatch_before_confirm_never_authorizes_or_clicks_confirm(self):
        flow = make_flow()
        list_view = Scene("list", (1240, 145), energy=20)
        flow.sample = Mock(return_value=list_view)
        flow._observe_refill = Mock(return_value=RefillView("choose", 2, 20))
        flow._click = Mock()
        authorize = Mock()
        with self.assertRaisesRegex(RuntimeError, "不符"):
            flow.use_stabilizer(list_view, plan(), authorize=authorize)
        authorize.assert_not_called()
        self.assertEqual([c.args[0] for c in flow._click.call_args_list],
                         [(1682, 61), (1449, 294)])

    def test_authorize_failure_stops_before_confirm_click(self):
        flow = make_flow()
        list_view = Scene("list", (1240, 145), energy=20)
        flow.sample = Mock(return_value=list_view)
        flow._observe_refill = Mock(side_effect=[
            RefillView("choose", 3, 20), RefillView("amount", 3, 20)])
        flow._click = Mock()
        authorize = Mock(side_effect=PendingChargeError("ledger failed"))
        with self.assertRaises(PendingChargeError):
            flow.use_stabilizer(list_view, plan(), authorize=authorize)
        self.assertEqual([c.args[0] for c in flow._click.call_args_list],
                         [(1682, 61), (1131, 763)])

    def test_mismatched_post_confirm_receipt_raises_without_retry(self):
        flow = make_flow()
        list_view = Scene("list", (1240, 145), energy=20)
        flow.sample = Mock(return_value=list_view)
        flow._observe_refill = Mock(side_effect=[
            RefillView("choose", 3, 20), RefillView("amount", 3, 20)])
        flow._capture = Mock(return_value=object())
        flow.read_refill_dialog = Mock(return_value=RefillView("choose", 2, 79))
        flow._click = Mock()
        authorize = Mock()
        with self.assertRaisesRegex(RuntimeError, "回执与计划不符"):
            flow.use_stabilizer(list_view, plan(), authorize=authorize)
        authorize.assert_called_once_with(plan())
        self.assertEqual([c.args[0] for c in flow._click.call_args_list],
                         [(1682, 61), (1131, 763), (1131, 719)])

    def test_list_energy_mismatch_after_closing_stops(self):
        flow = make_flow()
        flow._capture = Mock(return_value=object())
        flow.read_refill_dialog = Mock(return_value=RefillView())
        flow.sample = Mock(return_value=Scene("list", (1240, 145), energy=79))
        with self.assertRaisesRegex(RuntimeError, "不一致"):
            flow._wait_list_after_refill(80)

    def test_list_wait_dismisses_late_obtained_overlay_and_stabilizes(self):
        flow = make_flow()
        flow._sleep = Mock()
        frames = iter([
            RefillView("obtained"),
            RefillView(),
            RefillView(),
        ])
        flow._capture = Mock(return_value=object())
        flow.read_refill_dialog = Mock(side_effect=lambda _frame: next(frames))
        flow.sample = Mock(side_effect=[
            Scene("list", (1240, 145), energy=80),
            Scene("list", (1240, 145), energy=80),
        ])
        flow._click = Mock()
        result = flow._wait_list_after_refill(80)
        self.assertEqual(result.page, "list")
        self.assertEqual(result.energy, 80)
        self.assertEqual(flow._click.call_args_list[0].args[0], (960, 900))


if __name__ == "__main__":
    unittest.main()
