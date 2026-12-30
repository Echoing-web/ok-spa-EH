"""Traditional Chinese (zh_TW) interface language coverage.

These tests are the guard rails for the central-table design: static inline
copy is translated through ``src.ui_text_zh_tw.ZH_TW_TEXT`` instead of a
third argument at every call site, so renaming Simplified copy must fail
here rather than silently fall back.
"""

import ast
import re
import unittest
from pathlib import Path
from unittest.mock import patch

import polib
from PySide6.QtCore import QLocale

import src.ui_text as ui_text
from src.task_ui_i18n import localize_task_text
from src.ui_text_zh_tw import ZH_TW_TEXT, ZH_TW_VALUE_TEXT

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"

# Tuple literals in these modules are OCR word lists, not UI copy.
_OCR_TUPLE_FILES = {
    "src/newspaper_rules.py",
    "src/daily_topup.py",
    "src/tradeport_rules.py",
    "src/axis/roster.py",
    "src/app_ui_i18n.py",
}


def _has_cjk(text):
    return bool(re.search(r"[\u4e00-\u9fff]", text or ""))


def _static_pairs():
    """Every static (zh, en) pair that can reach tr() at runtime."""
    pairs = set()
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in ("tr", "_tr")
                and len(node.args) >= 2
            ):
                zh, en = node.args[0], node.args[1]
                if (
                    isinstance(zh, ast.Constant)
                    and isinstance(en, ast.Constant)
                    and isinstance(zh.value, str)
                    and isinstance(en.value, str)
                    and _has_cjk(zh.value)
                ):
                    pairs.add((zh.value, en.value))
            if rel in _OCR_TUPLE_FILES:
                continue
            if isinstance(node, (ast.Tuple, ast.List)) and len(node.elts) == 2:
                zh, en = node.elts
                if (
                    isinstance(zh, ast.Constant)
                    and isinstance(en, ast.Constant)
                    and isinstance(zh.value, str)
                    and isinstance(en.value, str)
                    and _has_cjk(zh.value)
                    and not _has_cjk(en.value)
                ):
                    pairs.add((zh.value, en.value))
    # DailyStep title/help fields and KeyAction labels reach tr() as
    # variables, so their literal sources are collected explicitly.
    daily = ast.parse((SRC / "daily_plan.py").read_text(encoding="utf-8"))
    fields = []
    for node in ast.walk(daily):
        if isinstance(node, ast.ClassDef) and node.name == "DailyStep":
            fields = [
                stmt.target.id
                for stmt in node.body
                if isinstance(stmt, ast.AnnAssign)
                and isinstance(stmt.target, ast.Name)
            ]
    for node in ast.walk(daily):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "DailyStep"
        ):
            values = {}
            for index, arg in enumerate(node.args):
                if index < len(fields) and isinstance(arg, ast.Constant):
                    values[fields[index]] = arg.value
            for zh_key, en_key in (("title_zh", "title_en"), ("help_zh", "help_en")):
                if zh_key in values and en_key in values:
                    pairs.add((values[zh_key], values[en_key]))
    keybindings = ast.parse((SRC / "keybindings.py").read_text(encoding="utf-8"))
    for node in ast.walk(keybindings):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "KeyAction"
            and len(node.args) >= 6
        ):
            values = [
                arg.value if isinstance(arg, ast.Constant) else None
                for arg in node.args
            ]
            pairs.add((values[2], values[3]))
            pairs.add((values[4], values[5]))
    daily_queue = ast.parse((SRC / "daily_queue.py").read_text(encoding="utf-8"))
    for node in ast.walk(daily_queue):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "TaskOption"
            and len(node.args) >= 3
        ):
            values = [
                arg.value if isinstance(arg, ast.Constant) else None
                for arg in node.args
            ]
            pairs.add((values[1], values[2]))
    return pairs


def _literal_assignment(path, name):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == name
            for target in node.targets
        ):
            return ast.literal_eval(node.value)
    raise AssertionError(f"{name} not found in {path}")


def _load_update_mirror():
    """Import update_mirror with its framework imports stubbed out."""
    import importlib.util
    import sys
    import types

    ok = types.ModuleType("ok")
    ok.Logger = types.SimpleNamespace(
        get_logger=lambda name: types.SimpleNamespace(
            info=lambda *a, **k: None,
            warning=lambda *a, **k: None,
            error=lambda *a, **k: None,
            debug=lambda *a, **k: None,
        )
    )
    contract = types.ModuleType("src.pyappify_contract")
    contract.EXPECTED_PYAPPIFY_VERSION = "0"
    contract.update_mirror_contract_issues = lambda *a, **k: []
    guard = types.ModuleType("src.ui_patch_guard")
    guard.UPDATE_MIRROR_UI_REQUIREMENTS = ()
    guard.guard_ui_patch = lambda *a, **k: None
    stubs = {
        "ok": ok,
        "src.pyappify_contract": contract,
        "src.ui_patch_guard": guard,
    }
    saved = {name: sys.modules.get(name) for name in stubs}
    sys.modules.update(stubs)
    try:
        spec = importlib.util.spec_from_file_location(
            "update_mirror_under_test", SRC / "update_mirror.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        for name, previous in saved.items():
            if previous is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous


class TestZhTwLocaleDetection(unittest.TestCase):
    def test_traditional_chinese_locale_detection(self):
        self.assertTrue(ui_text.uses_traditional_chinese(QLocale("zh_TW")))
        self.assertTrue(ui_text.uses_traditional_chinese(QLocale("zh_HK")))
        self.assertTrue(ui_text.uses_traditional_chinese(QLocale("zh_MO")))
        self.assertFalse(ui_text.uses_traditional_chinese(QLocale("zh_CN")))
        self.assertFalse(ui_text.uses_traditional_chinese(QLocale("zh_SG")))
        self.assertFalse(ui_text.uses_traditional_chinese(QLocale("en_US")))
        self.assertFalse(ui_text.uses_traditional_chinese(None))
        self.assertFalse(ui_text.uses_traditional_chinese("zh_TW"))

    def test_framework_traditional_locale_name_is_zh_tw(self):
        # ok-script 3.0.31 builds its Traditional Chinese option as
        # QLocale(Chinese, TraditionalChineseScript) with no territory.
        # Qt resolves that to zh_TW, which is what ok-script's
        # get_language_fallbacks() maps to the i18n/zh_TW catalog; if a Qt
        # upgrade ever changed this, the framework would silently serve the
        # Simplified catalog and this test should fail first.
        locale = QLocale(
            QLocale.Language.Chinese, QLocale.Script.TraditionalHanScript
        )
        self.assertEqual(locale.name(), "zh_TW")
        self.assertTrue(ui_text.uses_traditional_chinese(locale))
        self.assertFalse(ui_text.uses_simplified_chinese(locale))


class TestZhTwInlineText(unittest.TestCase):
    def _tr_as(self, locale_name, *args):
        with patch.object(
            ui_text, "_configured_locale", return_value=QLocale(locale_name)
        ):
            return ui_text.tr(*args)

    def test_tr_honors_the_simplified_ui_hook_in_an_english_locale(self):
        with (
            patch.object(ui_text, "_configured_locale", return_value=QLocale("en_US")),
            patch.object(ui_text, "uses_simplified_chinese_ui", return_value=True),
        ):
            self.assertEqual(
                ui_text.tr("抓屏正在等待新画面", "Waiting for a fresh capture frame"),
                "抓屏正在等待新画面",
            )

    def test_tr_three_states_and_fallback(self):
        pair = ("城市地产收益", "City Estate Income")
        self.assertIn(pair, ZH_TW_TEXT)
        self.assertEqual(self._tr_as("zh_CN", *pair), "城市地产收益")
        self.assertEqual(self._tr_as("zh_TW", *pair), ZH_TW_TEXT[pair])
        self.assertEqual(self._tr_as("en_US", *pair), "City Estate Income")
        # Unknown pair: Traditional falls back to Simplified, never English.
        unknown = ("未收录的文案", "Unlisted copy")
        self.assertNotIn(unknown, ZH_TW_TEXT)
        self.assertEqual(self._tr_as("zh_TW", *unknown), "未收录的文案")
        # Explicit third argument wins for runtime-assembled sentences.
        self.assertEqual(
            self._tr_as("zh_TW", "已删除「x」。", 'Deleted "x".', "已刪除「x」。"),
            "已刪除「x」。",
        )
        self.assertEqual(
            self._tr_as("zh_CN", "已删除「x」。", 'Deleted "x".', "已刪除「x」。"),
            "已删除「x」。",
        )

    def test_every_static_pair_has_traditional_text(self):
        missing = sorted(_static_pairs() - set(ZH_TW_TEXT))
        self.assertEqual(missing, [])

    def test_fstring_calls_carry_traditional_text(self):
        offenders = []
        for path in sorted(SRC.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id in ("tr", "_tr")
                    and len(node.args) == 2
                    and any(isinstance(arg, ast.JoinedStr) for arg in node.args)
                ):
                    offenders.append(f"{path.relative_to(ROOT)}:{node.lineno}")
        self.assertEqual(offenders, [])


def _task_settings_pairs():
    """Every (zh, en) pair in task_settings_panel schemas.

    These reach the UI through schema dicts (``_field`` labels/tips,
    option triples, summary/note pairs), not literal ``tr()`` calls, so
    the generic static scan cannot see them; a binary zh/en choice here
    once left the whole panel in Simplified Chinese for zh_TW users.
    """
    pairs = set()
    tree = ast.parse(
        (SRC / "task_settings_panel.py").read_text(encoding="utf-8")
    )

    def const(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        return None

    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "_field"
        ):
            if len(node.args) >= 3:
                zh, en = const(node.args[1]), const(node.args[2])
                if zh and en:
                    pairs.add((zh, en))
            keywords = {kw.arg: const(kw.value) for kw in node.keywords}
            for zh_key, en_key in (
                ("tip_zh", "tip_en"),
                ("disabled_zh", "disabled_en"),
            ):
                if keywords.get(zh_key) and keywords.get(en_key):
                    pairs.add((keywords[zh_key], keywords[en_key]))
        if isinstance(node, ast.Dict):
            values = {}
            for key, value in zip(node.keys, node.values):
                if key is not None and const(key):
                    values[const(key)] = const(value)
            for zh_key, en_key in (
                ("summary_zh", "summary_en"),
                ("note_zh", "note_en"),
            ):
                if values.get(zh_key) and values.get(en_key):
                    pairs.add((values[zh_key], values[en_key]))
        if isinstance(node, ast.Tuple) and len(node.elts) == 3:
            values = [const(elt) for elt in node.elts]
            if all(values) and _has_cjk(values[1]):
                pairs.add((values[1], values[2]))
    return pairs


class TestZhTwHardcodedDisplay(unittest.TestCase):
    def test_task_settings_pairs_have_traditional_text(self):
        missing = sorted(_task_settings_pairs() - set(ZH_TW_TEXT))
        self.assertEqual(missing, [])

    def test_no_binary_zh_en_display_choice(self):
        # ``_is_zh()`` two-way choices render Simplified Chinese for
        # Traditional Chinese users; display copy must go through tr().
        offenders = []
        for path in sorted(SRC.rglob("*.py")):
            if "_is_zh" in path.read_text(encoding="utf-8"):
                offenders.append(path.relative_to(ROOT).as_posix())
        self.assertEqual(offenders, [])

    def test_training_summary_goes_through_tr(self):
        tree = ast.parse(
            (SRC / "task_settings_panel.py").read_text(encoding="utf-8")
        )
        calls = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in ("tr", "_tr")
            and node.args
            and isinstance(node.args[0], ast.Name)
            and node.args[0].id == "TRAINING_SUMMARY_ZH"
        ]
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(calls[0].args), 3)
        self.assertIn("歷練", calls[0].args[2].value)

    def test_training_values_have_display_text(self):
        # Stored category/dungeon values are Simplified Chinese OCR
        # targets; every one needs a Traditional display label while the
        # stored value itself stays unchanged.
        options = ast.parse(
            (SRC / "training_options.py").read_text(encoding="utf-8")
        )
        values = set()
        for node in options.body:
            if isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name)
                and target.id
                in ("CHOOSE", "NOT_SELECTED", "FOLLOW_GOAL", "GOAL_CHOOSE")
                for target in node.targets
            ):
                values.add(ast.literal_eval(node.value))
            if isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name)
                and target.id == "GOAL_MATERIALS"
                for target in node.targets
            ):
                values.update(ast.literal_eval(node.value))
        groups = _literal_assignment(SRC / "training_reader.py", "TRAINING_GROUPS")
        for category, dungeons in groups.items():
            values.add(category)
            values.update(dungeons)
        self.assertEqual(sorted(values - set(ZH_TW_VALUE_TEXT)), [])

    def test_display_value_text_only_converts_traditional(self):
        def display_as(locale_name, value):
            with patch.object(
                ui_text, "_configured_locale", return_value=QLocale(locale_name)
            ):
                return ui_text.display_value_text(value)

        self.assertEqual(display_as("zh_TW", "暂未选择"), "暫未選擇")
        self.assertEqual(display_as("zh_CN", "暂未选择"), "暂未选择")
        self.assertEqual(display_as("en_US", "暂未选择"), "暂未选择")
        self.assertEqual(display_as("zh_TW", "未知值"), "未知值")


class TestZhTwCatalog(unittest.TestCase):
    def _catalog(self, locale):
        return polib.pofile(
            str(ROOT / "i18n" / locale / "LC_MESSAGES" / "ok.po")
        )

    def test_zh_tw_catalog_covers_union_and_matches_mo(self):
        zh_cn = {entry.msgid for entry in self._catalog("zh_CN")}
        en_us = {entry.msgid for entry in self._catalog("en_US")}
        catalog = self._catalog("zh_TW")
        self.assertEqual({entry.msgid for entry in catalog}, zh_cn | en_us)
        self.assertTrue(all(entry.msgstr for entry in catalog))
        self.assertEqual(catalog.metadata.get("Language"), "zh_TW")
        mo = ROOT / "i18n" / "zh_TW" / "LC_MESSAGES" / "ok.mo"
        self.assertEqual(mo.read_bytes(), catalog.to_binary())

    def test_zh_tw_placeholders_match_source(self):
        def placeholders(text):
            return sorted(re.findall(r"\{[^{}]*\}", text or ""))

        zh_cn = {e.msgid: e.msgstr for e in self._catalog("zh_CN")}
        for entry in self._catalog("zh_TW"):
            with self.subTest(msgid=entry.msgid):
                expected = placeholders(entry.msgid) or placeholders(
                    zh_cn.get(entry.msgid, "")
                )
                self.assertEqual(placeholders(entry.msgstr), expected)


class TestZhTwTaskText(unittest.TestCase):
    def test_dynamic_sentences_render_traditional(self):
        cases = {
            "Card Game run finished (single_done).": "紅藤卡牌運行結束（單次推關完成）。",
            "City Estate: verified.": "城市地產：已核驗。",
            "Ordinary income is on cooldown 00:00; skipped without claiming.":
                "普通收益冷卻中（00:00）；已跳過，未領取。",
            "Ordinary income is not ready or its income/rate reading is incomplete; no claim.":
                "普通收益尚未就緒，或收益/速率讀數不完整；未領取。",
            "The pre-claim balance was incomplete; no claim.":
                "領取前餘額讀數不完整；未領取。",
            "Daily Automation · completed": "一鍵日常 · 已完成",
            "A · training": "方案 A · 自動歷練",
            "B · estate": "方案 B · 城市地產收益",
            "Returned to the main screen.": "已返回主界面。",
            "Coffee Workshop stopped after ValueError; check the game screen "
            "before retrying.": "咖啡工坊因意外錯誤 ValueError 停止；請檢查遊戲畫面後重試。",
        }
        for english, traditional in cases.items():
            with self.subTest(text=english):
                self.assertEqual(
                    localize_task_text(english, "zh_TW"), traditional
                )

    def test_simplified_and_unknown_text_unchanged(self):
        self.assertEqual(
            localize_task_text("Card Game run finished (single_done)."),
            "红藤卡牌运行结束（单次推关完成）。",
        )
        self.assertEqual(
            localize_task_text("Unknown technical text", "zh_TW"),
            "Unknown technical text",
        )
        # An unsupported language keeps the historical Simplified behaviour.
        self.assertEqual(
            localize_task_text("Returned to the main screen.", "fr_FR"),
            "已返回主界面。",
        )


class TestZhTwShellTables(unittest.TestCase):
    def test_app_tables_have_same_keys(self):
        from src import app_ui_i18n

        for context, zh_table in app_ui_i18n._TEXT_BY_CONTEXT.items():
            with self.subTest(context=context):
                self.assertEqual(
                    set(app_ui_i18n._TEXT_BY_CONTEXT_TW[context]),
                    set(zh_table),
                )
                self.assertTrue(
                    all(app_ui_i18n._TEXT_BY_CONTEXT_TW[context].values())
                )

    def test_admin_and_template_tables_have_same_keys(self):
        # Read the literal tables instead of importing the modules: they
        # pull in QtWidgets/ok-script, which this test does not need.
        copy_table = _literal_assignment(SRC / "admin_mode_ui.py", "_COPY")
        self.assertEqual(set(copy_table["zh_TW"]), set(copy_table["zh"]))
        self.assertEqual(set(copy_table["zh_TW"]), set(copy_table["en"]))
        self.assertTrue(all(copy_table["zh_TW"].values()))
        zh_cn = _literal_assignment(SRC / "template_groups_ui.py", "_ZH_CN")
        zh_tw = _literal_assignment(SRC / "template_groups_ui.py", "_ZH_TW")
        self.assertEqual(set(zh_tw), set(zh_cn))
        self.assertTrue(all(zh_tw.values()))

    def test_mirror_label_is_display_only(self):
        um = _load_update_mirror()

        # The saved value key never changes with the UI language.
        self.assertEqual(um.STORAGE_KEY, "mirror")
        with patch.object(um, "_uses_simplified_chinese_ui", return_value=False), \
                patch.object(um, "_uses_traditional_chinese_ui", return_value=True):
            self.assertEqual(um.mirror_label(), um.UPDATE_MIRROR_KEY_TW)
            self.assertEqual(um.mirror_tooltip(), um.MIRROR_TOOLTIP_TW)
        with patch.object(um, "_uses_simplified_chinese_ui", return_value=True):
            self.assertEqual(um.mirror_label(), um.UPDATE_MIRROR_KEY_ZH)
            self.assertEqual(um.mirror_tooltip(), um.MIRROR_TOOLTIP)


if __name__ == "__main__":
    unittest.main()
