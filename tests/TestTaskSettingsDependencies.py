"""Offscreen Qt tests for declarative dependencies in compact task settings."""
import os
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class TestTaskSettingsDependencies(unittest.TestCase):
    def test_card_selling_dependency_is_visible_locked_live_and_translatable(self):
        script = textwrap.dedent(
            r"""
            import os
            from unittest.mock import Mock

            os.environ['QT_QPA_PLATFORM'] = 'offscreen'

            from PySide6.QtWidgets import QApplication, QLabel

            app = QApplication.instance() or QApplication([])
            from ok.ui.qt.common.config import Language, cfg
            from src.hover_help import HelpCue
            from src.task_settings_panel import TASK_SETTINGS, create_task_settings_panel
            from src.tasks.AutoCardGameTask import AutoCardGameTask

            ES = 'Use E_s Strategy'
            SELL = 'Allow Selling Knowers'
            SELL_HELP = 'taskSetting_allow_selling_knowersHelp'
            SELL_REASON = 'taskSetting_allow_selling_knowersDependency'
            REASON_ZH = '未生效：需先开启「使用 E_s 策略」'
            REASON_EN = 'Inactive: turn on “Use E_s strategy” first.'

            schema = TASK_SETTINGS['AutoCardGameTask']
            fields = {spec['key']: spec for spec in schema['fields']}
            # Only the selling switch is dependent; the other card options
            # (including 3/3 stopping and the E_s switch itself) stay standalone.
            dependent = [
                (name, spec['key'])
                for name, candidate in TASK_SETTINGS.items()
                for spec in candidate['fields']
                if spec.get('requires') is not None
            ]
            assert dependent == [('AutoCardGameTask', SELL)], dependent
            assert fields[SELL]['requires'] == (ES, True)
            assert fields[SELL]['disabled_zh'] == REASON_ZH
            assert fields[SELL]['disabled_en'] == REASON_EN

            actual = AutoCardGameTask(Mock(), None)
            assert actual.default_config[ES] is False
            assert actual.default_config[SELL] is False

            class Config(dict):
                def __init__(self, values):
                    super().__init__(values)
                    self.defaults = dict(values)

                def has_user_config(self):
                    return True

                def get_default(self, key):
                    return self.defaults.get(key)

                def reset_to_default(self):
                    self.clear()
                    self.update(self.defaults)

            def make_panel(es=False, sell=False):
                values = dict(actual.default_config)
                values[ES] = es
                values[SELL] = sell
                Task = type('AutoCardGameTask', (), {})
                task = Task()
                task.name = 'AutoCardGameTask'
                task.default_config = dict(values)
                task.config = Config(values)
                return task, create_task_settings_panel(task)

            def reason_label(panel):
                label = panel.findChild(QLabel, SELL_REASON)
                assert label is not None, 'the visible dependency reason is missing'
                return label

            def assert_inactive(task, panel, language, checked):
                label = reason_label(panel)
                widget = panel.controls[SELL]
                cue = panel.findChild(HelpCue, SELL_HELP)
                reason = REASON_ZH if language == 'zh' else REASON_EN
                title = fields[SELL][language]
                base_tip = fields[SELL]['tip_' + language]
                assert widget.isEnabled() is False
                assert widget.isChecked() is checked
                assert label.text() == reason
                assert label.accessibleName() == reason
                assert not label.isHidden() and label.isVisibleTo(panel)
                assert widget.toolTip() == reason
                assert widget.accessibleName() == f'{title} — {reason}'
                assert cue.toolTip() == f'{reason}\n\n{base_tip}'
                assert cue.accessibleName() == cue.toolTip()
                # Nothing but the dependent switch is locked.
                for key, control in panel.controls.items():
                    if key != SELL:
                        assert control.isEnabled() is True, key

            def assert_active(task, panel, language, checked):
                label = reason_label(panel)
                widget = panel.controls[SELL]
                cue = panel.findChild(HelpCue, SELL_HELP)
                title = fields[SELL][language]
                base_tip = fields[SELL]['tip_' + language]
                assert widget.isEnabled() is True
                assert widget.isChecked() is checked
                assert label.text() == '' and label.isHidden()
                assert widget.toolTip() == ''
                assert widget.accessibleName() == title
                assert cue.toolTip() == base_tip
                assert cue.accessibleName() == base_tip
                for control in panel.controls.values():
                    assert control.isEnabled() is True

            def assert_saved_value_and_signal_guard(task, panel, es, sell):
                before = dict(task.config)
                changes = []
                record = lambda: changes.append(True)
                panel.value_changed.connect(record)
                try:
                    widget = panel.controls[SELL]
                    # Even a programmatic attempt must neither write the stored
                    # preference nor leave the disabled control out of sync.
                    widget.setChecked(not sell)
                    assert task.config == before
                    assert task.config[SELL] is sell
                    assert widget.isChecked() is sell
                    assert changes == []
                finally:
                    panel.value_changed.disconnect(record)

            # Chinese, E_s off: both saved selling values are shown, locked and
            # left untouched. The reason is real visible text, not hover-only.
            cfg.language = Language.CHINESE_SIMPLIFIED
            for saved_sell in (False, True):
                task, panel = make_panel(es=False, sell=saved_sell)
                assert_inactive(task, panel, 'zh', saved_sell)
                assert_saved_value_and_signal_guard(task, panel, False, saved_sell)

            # Chinese, E_s on: the same switch becomes editable and can write
            # both values again, with the original tip/accessibility restored.
            task, panel = make_panel(es=True, sell=True)
            assert_active(task, panel, 'zh', True)
            changes = []
            record = lambda: changes.append(task.config[SELL])
            panel.value_changed.connect(record)
            try:
                panel.controls[SELL].setChecked(False)
                assert task.config[SELL] is False
                panel.controls[SELL].setChecked(True)
                assert task.config[SELL] is True
                assert changes == [False, True], changes
            finally:
                panel.value_changed.disconnect(record)

            # Runtime refresh without reopening the panel. Turning E_s off
            # keeps an already-saved True value (checked but disabled); turning
            # it back on immediately restores editing.
            task, panel = make_panel(es=False, sell=True)
            assert_inactive(task, panel, 'zh', True)
            panel.controls[ES].setChecked(True)
            assert task.config[ES] is True and task.config[SELL] is True
            assert_active(task, panel, 'zh', True)
            panel.controls[ES].setChecked(False)
            assert task.config[ES] is False and task.config[SELL] is True
            assert_inactive(task, panel, 'zh', True)

            # Turning E_s on also unlocks a previously saved False value; it
            # does not silently enable selling.
            task, panel = make_panel(es=False, sell=False)
            panel.controls[ES].setChecked(True)
            assert task.config[ES] is True and task.config[SELL] is False
            assert_active(task, panel, 'zh', False)

            # An intentional Reset restores both task defaults, then refreshes
            # dependency state immediately: E_s stays off, selling becomes
            # unchecked and remains disabled with the visible reason.
            panel.controls[SELL].setChecked(True)
            assert task.config[SELL] is True
            task.config.reset_to_default()
            panel.update_config()
            assert task.config[ES] is False and task.config[SELL] is False
            assert task.default_config[ES] is False
            assert task.default_config[SELL] is False
            assert_inactive(task, panel, 'zh', False)

            # Reset a second time from E_s=True/selling=True as well.
            panel.controls[ES].setChecked(True)
            panel.controls[SELL].setChecked(True)
            assert task.config[ES] is True and task.config[SELL] is True
            task.config.reset_to_default()
            panel.update_config()
            assert_inactive(task, panel, 'zh', False)

            # English UI carries the English reason in the visible label,
            # tooltip and accessible text, and restores the English base tip.
            cfg.language = Language.ENGLISH
            task, panel = make_panel(es=False, sell=True)
            assert_inactive(task, panel, 'en', True)
            panel.controls[ES].setChecked(True)
            assert_active(task, panel, 'en', True)
            panel.controls[ES].setChecked(False)
            assert_inactive(task, panel, 'en', True)

            task, panel = make_panel(es=True, sell=False)
            assert_active(task, panel, 'en', False)
            panel.controls[SELL].setChecked(True)
            assert task.config[SELL] is True

            print('C5_TASK_SETTINGS_DEPENDENCY_OK')
            """
        )
        env = os.environ.copy()
        env['QT_QPA_PLATFORM'] = 'offscreen'
        env['PYTHONIOENCODING'] = 'utf-8'
        result = subprocess.run(
            [sys.executable, '-c', script],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=90,
        )
        self.assertEqual(result.returncode, 0, msg=result.stdout + '\n' + result.stderr)
        self.assertIn('C5_TASK_SETTINGS_DEPENDENCY_OK', result.stdout)


if __name__ == '__main__':
    unittest.main()
