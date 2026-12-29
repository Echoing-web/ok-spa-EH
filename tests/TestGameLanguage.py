"""Offline tests for English game-screen OCR language support."""
from __future__ import annotations

from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from src import config as app_config
from src import config_options as options
from src.app_ui_i18n import _APP_ZH
from src.blocking_dialogs import LOGIN_REWARD, MODE_SWITCH, parse_blocking_dialog
from src.daily_rewards_reader import RewardsReader, gray
from src.game_language import (
    canonical_ocr_rows,
    canonicalize_joined_text,
    canonicalize_text,
    canonicalize_text_for_task,
    english_ocr_fallback_enabled,
    english_template_block,
    executor_language_mode,
    executor_ocr_texts,
    extra_overrides,
    find_executor_login_box,
    language_mode,
    normalize_mode,
    parse_extra_terms,
    template_ready,
    translate_ocr_boxes,
)
from src.launch_login import LOGIN_CLICKED, handle_launch_login
from src.map_travel import CONFIRM, GOTO, TRAVEL, MapTravelTracker
from src.tasks.AutoLoginTask import AutoLoginTask, LOGIN_CLICK_POINT
from src.tasks.AutoMapTravelTask import AutoMapTravelTask
from src.tasks.AutoSkipStoryTask import AutoSkipStoryTask
from src.training_flow import (
    _english_list_target,
    _english_navigation_scene,
    _english_weekly_list_target,
    _read,
    navigation_scene,
    Scene,
)
from tests.TestBlockingDialogs import box as dialog_box, H as DIALOG_H, W as DIALOG_W
from tests.TestMapTravel import DIALOG, map_frame, make_task as make_map_task


def language_config(mode=options.GAME_LANGUAGE_EN, extra=""):
    return {
        options.GAME_LANGUAGE_KEY: mode,
        options.EXTRA_ENGLISH_OCR_TERMS_KEY: extra,
    }


def fake_task(mode=options.GAME_LANGUAGE_EN, extra=""):
    task = SimpleNamespace()
    task.get_global_config = Mock(return_value=language_config(mode, extra))
    return task


def ocr_box(name, x=10, y=10, width=100, height=30, confidence=0.95):
    return SimpleNamespace(name=name, x=x, y=y, width=width, height=height,
                           confidence=confidence)


class TestGameLanguageConfig(unittest.TestCase):
    def test_global_option_defaults_and_choices(self):
        option = options.game_language_option
        self.assertEqual(option.name, options.GAME_LANGUAGE_OPTION_NAME)
        self.assertEqual(option.default_config[options.GAME_LANGUAGE_KEY], "Auto")
        self.assertEqual(option.default_config[options.EXTRA_ENGLISH_OCR_TERMS_KEY], "")
        self.assertEqual(
            option.config_type[options.GAME_LANGUAGE_KEY]["options"],
            ["Auto", "Simplified Chinese", "English"],
        )
        self.assertIn(option, app_config.config["global_configs"])

    def test_new_ui_copy_has_simplified_chinese_translations(self):
        option = options.game_language_option
        self.assertEqual(_APP_ZH[option.name], "游戏语言")
        for key in option.default_config:
            self.assertIn(key, _APP_ZH)
        for value in option.config_description.values():
            self.assertIn(value, _APP_ZH)
            self.assertNotEqual(_APP_ZH[value], value)

    def test_mode_normalization_and_fallback(self):
        for value in ("Auto", "auto", "自动", None, "unknown"):
            self.assertEqual(normalize_mode(value), "auto")
        for value in ("Simplified Chinese", "简中", "简体中文", "zh"):
            self.assertEqual(normalize_mode(value), "zh")
        for value in ("English", "英文", "en"):
            self.assertEqual(normalize_mode(value), "en")
        self.assertEqual(language_mode(None), "auto")
        self.assertEqual(language_mode(fake_task()), "en")
        self.assertEqual(language_mode(fake_task(options.GAME_LANGUAGE_ZH)), "zh")
        self.assertFalse(english_ocr_fallback_enabled(fake_task("Auto")))
        self.assertTrue(english_ocr_fallback_enabled(fake_task()))

    def test_extra_terms_parse_and_override_builtin_vocabulary(self):
        task = fake_task(extra="Fast Travel = 传送\n# comment\nCustom Prompt => 自定义提示\n")
        self.assertEqual(parse_extra_terms("A = B\n\nX -> Y"), {"a": "B", "x": "Y"})
        self.assertEqual(extra_overrides(task), {"fasttravel": "传送", "customprompt": "自定义提示"})
        self.assertEqual(
            canonicalize_text_for_task("Fast Travel", task), "传送")
        self.assertEqual(
            canonicalize_text_for_task("Custom Prompt", task), "自定义提示")
        # Simplified Chinese mode disables English OCR translation entirely.
        zh_task = fake_task(options.GAME_LANGUAGE_ZH, "Custom Prompt = 自定义提示")
        self.assertEqual(canonicalize_text_for_task("Fast Travel", zh_task), "Fast Travel")
        self.assertEqual(canonicalize_text_for_task("待办事项", zh_task), "待办事项")


class TestGameLanguageVocabulary(unittest.TestCase):
    def test_high_frequency_menu_and_control_vocabulary(self):
        cases = {
            "Agenda": "待办事项",
            "Detective's Gauntlets": "历练",
            "City Roaming": "城中漫游",
            "Stage Plan": "阶段计划",
            "Major Case Review": "重案回顾",
            "Daily Prep": "日常筹备",
            "Spend a total of 150 Vitality.": "累计消耗150点精力",
            "Claim Stocks 1 times.": "领取1次房产证券",
            "CLICK TO START": "点击开始",
            "Clicked to Start": "Clicked to Start",
            "Skip Story": "跳过剧情",
            "Skip Story?": "跳过剧情",
            "Story Summary": "剧情梗概",
            "Continue Watching": "继续观看",
            "Fast Travel": "快速移动",
            "Go": "前往",
            "Confirm": "确认",
            "Cancel": "取消",
            "Items Obtained": "获得物品",
            "Click to Claim": "点击领取",
        }
        for english, chinese in cases.items():
            with self.subTest(english=english):
                self.assertEqual(canonicalize_text(english, mode="en"), chinese)
        self.assertEqual(canonicalize_text("待办事项", mode="en"), "待办事项")
        self.assertEqual(canonicalize_text("Unknown OCR", mode="en"), "Unknown OCR")
        self.assertEqual(canonicalize_text("Agenda", mode="zh"), "Agenda")

    def test_training_dungeon_names_and_details(self):
        cases = {
            "Combat Training": "实战锻炼",
            "Experimentum Ignis": "燃烧实验",
            "Experimentum Albi": "纯化实验",
            "Experimentum Albi IV": "纯化实验·四阶",
            "Wolf King's Hunt": "狼王的狩猎",
            "The Eternal and the Ephemeral": "永恒与瞬息",
            "Farewells and Cinders": "告别与焚毁",
            "Weekly Reward Chances Left: 2/3": "本周可收取奖励次数:2/3",
            "Progress 3/5": "进度3/5",
            "Defeat all enemies: 4/10": "击败所有敌人:4/10",
            "Stamina 120/240": "精力120/240",
            "Consume 1 Stabilizer to restore 60 Stamina": "消耗1稳定剂补充60精力",
            "Remaining Days: 5": "剩余天数:5",
        }
        for english, chinese in cases.items():
            with self.subTest(english=english):
                self.assertEqual(canonicalize_text(english, mode="en"), chinese)

    def test_reward_option_variants_and_joined_boxes(self):
        self.assertEqual(canonicalize_text("Claim Reward (x60)", mode="en"), "x60获取奖励")
        self.assertEqual(canonicalize_text("x60 Claim Reward", mode="en"), "x60获取奖励")
        self.assertEqual(canonicalize_text("Claim 2x Reward x60", mode="en"), "x60获取2倍奖励")
        self.assertEqual(canonicalize_joined_text("Claim Reward x60"), "x60获取奖励")
        self.assertEqual(canonicalize_joined_text("x60 2x Claim Reward"), "x60获取2倍奖励")
        self.assertEqual(canonicalize_joined_text("领取奖励x60"), "x60获取奖励")
        self.assertEqual(canonicalize_joined_text("领取奖励x60 双倍"), "x60获取2倍奖励")

    def test_translate_boxes_preserves_geometry_and_original(self):
        original = ocr_box("Confirm", x=100, y=200, width=120, height=30, confidence=0.88)
        boxes = [original, ocr_box("Unknown", x=1, y=2, width=3, height=4)]
        out = translate_ocr_boxes(boxes, fake_task())
        self.assertIsInstance(out, list)
        self.assertEqual(out[0].name, "确认")
        self.assertEqual((out[0].x, out[0].y, out[0].width, out[0].height), (100, 200, 120, 30))
        self.assertEqual(out[0].confidence, 0.88)
        self.assertEqual(out[0].original_name, "Confirm")
        self.assertEqual(original.name, "Confirm")
        self.assertIs(out[1], boxes[1])
        self.assertEqual([r[0] for r in canonical_ocr_rows(boxes, fake_task())],
                         ["确认", "Unknown"])
        self.assertIsInstance(translate_ocr_boxes(tuple(boxes), fake_task()), tuple)
        self.assertEqual(translate_ocr_boxes(boxes, fake_task("zh"))[0].name, "Confirm")


class TestGameLanguageIntegration(unittest.TestCase):
    def test_task_diagnostics_mixin_translates_ocr_result(self):
        from src.task_diagnostics import TaskDiagnosticsMixin

        class Base:
            def ocr(self, *args, **kwargs):
                return [ocr_box("Go", x=10, y=20, width=30, height=40)]

            def get_global_config(self, option):
                return language_config()

        class Task(TaskDiagnosticsMixin, Base):
            pass

        task = Task()
        result = task.ocr(frame=np.zeros((10, 10, 3), dtype=np.uint8))
        self.assertEqual(result[0].name, "前往")
        self.assertEqual(result[0].original_name, "Go")
        self.assertEqual(task.ocr(frame=np.zeros((10, 10, 3), dtype=np.uint8),
                                  threshold=0.9)[0].name, "前往")

    def test_blocking_dialog_accepts_english_labels(self):
        task = fake_task()
        boxes = [
            dialog_box("Mode Switch", 640, 250),
            dialog_box("Cancel", 480, 400),
            dialog_box("Confirm", 800, 400),
        ]
        prompt = parse_blocking_dialog(boxes, DIALOG_W, DIALOG_H, task=task)
        self.assertEqual(prompt.kind, MODE_SWITCH)
        self.assertEqual(prompt.label, "取消")
        claim = parse_blocking_dialog([
            dialog_box("Remaining Days: 21", 640, 200),
            dialog_box("Click to Claim", 640, 360),
        ], DIALOG_W, DIALOG_H, task=task)
        self.assertEqual(claim.kind, LOGIN_REWARD)
        self.assertEqual(claim.label, "点击领取")
        # An ordinary English confirm dialog without the anchors stays untouched.
        self.assertIsNone(parse_blocking_dialog([
            dialog_box("Are you sure you want to exit?", 640, 250),
            dialog_box("Cancel", 480, 400),
            dialog_box("Confirm", 800, 400),
        ], DIALOG_W, DIALOG_H, task=task))

    def test_story_reader_canonicalizes_english_skip_and_synopsis(self):
        task = AutoSkipStoryTask(Mock(), None)
        task.config = dict(task.default_config)
        task.ocr = Mock(return_value=[
            ocr_box("Skip Story", x=10, y=10, width=80, height=30, confidence=0.96)
        ])
        normalized = np.zeros((1440, 2560, 3), dtype=np.uint8)
        words = task._read_story_texts(normalized, (0, 0, 100, 100, 1.0))
        self.assertEqual([w.text for w in words], ["跳过剧情"])

    def test_auto_login_task_explicit_english_ocr_fallback_uses_standard_click(self):
        task = AutoLoginTask(Mock(), None)
        task.config = dict(task.default_config)
        task.get_global_config = Mock(return_value=language_config())
        task.find_one = Mock(return_value=None)
        task.executor.frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        task.ocr = Mock(return_value=[ocr_box("CLICK TO START")])
        task.move_relative = Mock()
        task.sleep = Mock()
        task.click_relative = Mock()
        task.info_set = Mock()
        task.log_info = Mock()
        task._is_foreground = lambda: True
        task._input_guard_check = Mock(return_value=SimpleNamespace(ok=True, code="", detail=""))
        with patch("src.tasks.AutoLoginTask.time.monotonic", return_value=100.0):
            self.assertTrue(task.run())
        task.move_relative.assert_called_once_with(*LOGIN_CLICK_POINT)
        task.sleep.assert_called_once_with(0.03)
        task.click_relative.assert_called_once_with(
            *LOGIN_CLICK_POINT, down_time=0.08, after_sleep=0.06)

        # Automatic (default) does not run the English OCR fallback.
        auto_task = AutoLoginTask(Mock(), None)
        auto_task.config = dict(auto_task.default_config)
        auto_task.get_global_config = Mock(return_value=language_config("Auto"))
        auto_task.find_one = Mock(return_value=None)
        auto_task.ocr = Mock()
        auto_task.executor.frame = task.executor.frame
        auto_task._is_foreground = lambda: True
        with patch("src.tasks.AutoLoginTask.time.monotonic", return_value=100.0):
            self.assertFalse(auto_task.run())
        auto_task.ocr.assert_not_called()

    def test_launch_login_uses_executor_ocr_only_in_explicit_english_mode(self):
        class Engine:
            def __init__(self):
                self.calls = 0

            def ocr(self, frame):
                self.calls += 1
                if frame == "login":
                    return [[[[0, 0], [1, 1], [1, 0], [0, 1]], ("CLICK TO START", 0.95)]]
                return []

        class FakeExecutor:
            def __init__(self, frames, mode="English"):
                self.frames = list(frames)
                self.mode = mode
                self.engine = Engine()
                self.click = Mock()
                self.current = None
                self.method = SimpleNamespace(width=1920, height=1080, get_frame=self._frame)
                self.feature_set = SimpleNamespace(find_feature=Mock(return_value=[]))
                self.interaction = SimpleNamespace(click=self.click)
                self.device_manager = SimpleNamespace(
                    hwnd_window=SimpleNamespace(is_foreground=lambda: True)
                )
                self.global_config = SimpleNamespace(
                    get_config=lambda option: language_config(self.mode)
                )

            def get_global_config(self, option):
                return language_config(self.mode)

            def _frame(self, busy_wait=0):
                if not self.frames:
                    return self.current
                self.current = self.frames.pop(0) if len(self.frames) > 1 else self.frames[0]
                return self.current

            def ocr_lib(self, name):
                return self.engine

        clock_time = [0.0]
        def mono():
            return clock_time[0]
        def sleep(seconds):
            clock_time[0] += max(0.0, seconds)

        executor = FakeExecutor(["login", "login", "home"])
        self.assertEqual(executor_language_mode(executor), "en")
        self.assertEqual(executor_ocr_texts(executor, "login"), ["点击开始"])
        self.assertIsNotNone(find_executor_login_box(executor, "login"))
        result = handle_launch_login(executor, sleep=sleep, monotonic=mono)
        self.assertEqual(result, LOGIN_CLICKED)
        executor.click.assert_called_once_with(960, 761, move=True, down_time=0.02)

        auto_executor = FakeExecutor(["login"], mode="Auto")
        self.assertIsNone(find_executor_login_box(auto_executor, "login"))

    def test_map_travel_english_ocr_state_machine_and_task_click(self):
        panel = map_frame(button=None)
        dialog = map_frame(panel=False, confirm=False)
        # dialog image needs no template button; OCR rows supply the label.
        rows_goto = [("Go To", 1490, 988)]
        rows_confirm = [("Confirm", 1130, 530)]
        rows_travel = [("Fast Travel", 1621, 988)]

        tracker = MapTravelTracker()
        self.assertEqual(tracker.look_ocr(panel, 0.0, rows_goto), (GOTO, (1490, 988)))
        tracker.clicked(0.0, GOTO)
        self.assertTrue(tracker.awaiting_confirm)
        self.assertTrue(tracker.still_ocr(panel, GOTO, rows_goto))
        self.assertEqual(tracker.look_ocr(dialog, 0.1, rows_confirm), (CONFIRM, (1130, 530)))
        tracker.clicked(0.1, CONFIRM)
        self.assertIsNone(tracker.look_ocr(panel, 0.2, rows_goto))
        self.assertTrue(tracker.done)
        self.assertIsNone(tracker.look_ocr(panel, 5.0, rows_goto))

        standalone = MapTravelTracker()
        self.assertIsNone(standalone.look_ocr(dialog, 0.0, rows_confirm))
        self.assertFalse(standalone.still_ocr(dialog, CONFIRM, rows_confirm))

        travel_tracker = MapTravelTracker()
        self.assertEqual(travel_tracker.look_ocr(panel, 0.0, rows_travel), (TRAVEL, (1621, 988)))
        self.assertEqual(travel_tracker.look_ocr(panel, 0.0, [("Unknown", 1621, 988)]), None)

        task = make_map_task(panel)
        task.get_global_config = Mock(return_value=language_config())
        task.ocr = Mock(return_value=[ocr_box("Fast Travel", x=1580, y=970, width=80, height=36)])
        with patch("src.tasks.AutoMapTravelTask.combat_input.can_drive", return_value=True):
            self.assertTrue(task.run())
        task.move_relative.assert_called_once()
        task.sleep.assert_called_once_with(0.03)
        task.click_relative.assert_called_once()
        args, kwargs = task.click_relative.call_args
        self.assertAlmostEqual(args[0], 1620 / 1920)
        self.assertAlmostEqual(args[1], 988 / 1080)
        self.assertEqual(kwargs, {"down_time": 0.08, "after_sleep": 0.06})

    def test_training_ocr_reader_and_english_list_fallback(self):
        region_tabs = (240, 280, 500, 900)
        region_cards = (520, 280, 1770, 920)
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)

        def box_at(region, name, gx, gy):
            x, y, _r, _b = region
            width, height = 60, 24
            return ocr_box(name, x=(gx - x) * 3 - width / 2,
                           y=(gy - y) * 3 - height / 2, width=width, height=height)

        task = fake_task()
        def ocr(frame=None, threshold=0.8, **kwargs):
            frame_crop = frame
            h, w = frame_crop.shape[:2]
            if (w, h) == ((region_tabs[2] - region_tabs[0]) * 3,
                          (region_tabs[3] - region_tabs[1]) * 3):
                return [box_at(region_tabs, "Daily Prep", 360, 450)]
            if (w, h) == ((region_cards[2] - region_cards[0]) * 3,
                          (region_cards[3] - region_cards[1]) * 3):
                return [
                    box_at(region_cards, "Combat Training", 870, 450),
                    box_at(region_cards, "Go", 870, 585),
                ]
            return []
        task.ocr = Mock(side_effect=ocr)
        self.assertEqual([w.text for w in _read(task, frame, region_tabs)], ["日常筹备"])
        step = _english_list_target(task, frame, "实战锻炼")
        self.assertEqual(step, ("list", (870, 585)))
        self.assertIsNone(_english_list_target(fake_task("Auto"), frame, "实战锻炼"))
        # An ambiguous second Go link stops instead of guessing.
        task_amb = fake_task()
        task_amb.ocr = Mock(return_value=[
            box_at(region_tabs, "Daily Prep", 360, 450),
            box_at(region_cards, "Combat Training", 870, 450),
            box_at(region_cards, "Go", 870, 585),
            box_at(region_cards, "Go", 880, 590),
        ])
        self.assertIsNone(_english_list_target(task_amb, frame, "实战锻炼"))

    def test_training_weekly_list_and_navigation_ocr_fallbacks(self):
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        region_tabs = (260, 720, 480, 880)
        region_titles = (480, 270, 1250, 380)
        region_links = (520, 780, 1250, 900)

        def box_at(region, name, gx, gy):
            x, y, _r, _b = region
            width, height = 60, 24
            return ocr_box(name, x=(gx - x) * 3 - width / 2,
                           y=(gy - y) * 3 - height / 2, width=width, height=height)

        task = fake_task()
        def ocr(frame=None, threshold=0.8, **kwargs):
            frame_crop = frame
            h, w = frame_crop.shape[:2]
            if (w, h) == ((region_tabs[2] - region_tabs[0]) * 3,
                          (region_tabs[3] - region_tabs[1]) * 3):
                return [box_at(region_tabs, "Major Case Review", 350, 774)]
            if (w, h) == ((region_titles[2] - region_titles[0]) * 3,
                          (region_titles[3] - region_titles[1]) * 3):
                return [
                    box_at(region_titles, "The Eternal and the Ephemeral", 700, 320),
                    box_at(region_titles, "Farewells and Cinders", 1100, 320),
                ]
            if (w, h) == ((region_links[2] - region_links[0]) * 3,
                          (region_links[3] - region_links[1]) * 3):
                return [
                    box_at(region_links, "Go To", 700, 840),
                    box_at(region_links, "Go To", 1100, 840),
                ]
            return []
        task.ocr = Mock(side_effect=ocr)
        step = _english_weekly_list_target(task, frame, "永恒与瞬息")
        self.assertEqual(step, ("list", (700, 840)))

        # Menu and roam fallback use exact labels in calibrated regions.
        regions = {
            "menu": ((470, 400, 700, 560), "City Roaming", 570, 480),
            "heading": ((250, 160, 520, 310), "City Roaming", 400, 230),
            "tab": ((510, 170, 800, 300), "Training", 650, 230),
        }
        def nav_ocr(frame=None, threshold=0.8, **kwargs):
            frame_crop = frame
            h, w = frame_crop.shape[:2]
            for _name, (reg, label, gx, gy) in regions.items():
                if (w, h) == ((reg[2] - reg[0]) * 3, (reg[3] - reg[1]) * 3):
                    if _name == "tab" and nav_mode[0] == "roam":
                        return [box_at(reg, label, gx, gy)]
                    if _name == "heading" and nav_mode[0] == "roam":
                        return [box_at(reg, label, gx, gy)]
                    if _name == "menu" and nav_mode[0] == "menu":
                        return [box_at(reg, label, gx, gy)]
            return []
        nav_mode = ["menu"]
        task_nav = fake_task()
        task_nav.ocr = Mock(side_effect=nav_ocr)
        self.assertEqual(navigation_scene(frame, task_nav, lambda *a, **k: None),
                         Scene("menu", (570, 480)))
        nav_mode[0] = "roam"
        self.assertEqual(navigation_scene(frame, task_nav, lambda *a, **k: None),
                         Scene("roam", (650, 230)))
        nav_mode[0] = "menu"
        self.assertEqual(_english_navigation_scene(fake_task("Auto"), frame), Scene())

    def test_daily_rewards_reader_english_scene_and_menu_fallback(self):
        img = np.zeros((720, 1280, 3), dtype=np.uint8)
        task = fake_task()
        task.ocr = Mock(return_value=[ocr_box("Agenda", x=100, y=100)])
        reader = RewardsReader(task=task)
        self.assertEqual(reader.scene(img), "todo")

        task.ocr = Mock(return_value=[ocr_box("City Roaming", x=100, y=100),
                                      ocr_box("Agenda", x=150, y=100)])
        self.assertEqual(reader.scene(img), "roam")

        task.ocr = Mock(return_value=[ocr_box("Items Obtained", x=100, y=100)])
        self.assertEqual(reader.scene(img), "got")

        task.ocr = Mock(return_value=[ocr_box("Stage Plan", x=100, y=100)])
        self.assertEqual(reader.scene(img), "plan")

        task.ocr = Mock(return_value=[ocr_box("Detective Pass", x=640, y=300),
                                      ocr_box("Stage Plan", x=640, y=420)])
        self.assertTrue(reader.is_menu(gray(img)))
        self.assertEqual(reader.menu_point(gray(img), "pass"), (690, 315))
        self.assertEqual(reader.menu_point(gray(img), "plan"), (690, 435))

        # Auto mode keeps the original Chinese-only scene behavior.
        auto = RewardsReader(task=fake_task("Auto"))
        self.assertEqual(auto.scene(img), "")

    def test_activity_navigation_fails_closed_without_english_templates(self):
        from src.activity_nav import navigate

        task = fake_task()
        self.assertFalse(template_ready("activity_navigation"))
        reason = navigate("coffee", ("menu", "esc"), SimpleNamespace(), task=task)
        self.assertIn("缺少已校准的英文模板", reason)
        self.assertIn("activity_navigation", reason)
        self.assertIsNone(english_template_block(fake_task("Auto"), "activity_navigation"))
        self.assertIn("已停止且未发送输入", reason)


if __name__ == "__main__":
    unittest.main()
