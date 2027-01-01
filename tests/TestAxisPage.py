"""Offscreen Qt test of the Axis page: real widgets, no display, no clipboard."""
from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import unittest


SCRIPT = r'''
import tempfile
from pathlib import Path
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication
from ok.ui.qt.common.config import Language, cfg
from src.axis import model, roster
from src.axis.page import AxisPage
from src.axis.model import Store

cfg.language = Language.CHINESE_SIMPLIFIED
app = QApplication.instance() or QApplication([])
tmp = tempfile.TemporaryDirectory()
store = Store(Path(tmp.name) / 'axes')
page = AxisPage(store)
page.resize(1200, 800)
page.show()
app.processEvents()

def settle():
    app.processEvents()

# --- empty state -----------------------------------------------------------
assert page.axis is None
assert not page.editor.isVisible()
assert page.empty_label.isVisible()
assert page.empty_actions.isVisible()
assert page.sample_button.isVisible()
assert not page.open_button.isEnabled()
assert page.new_button.isEnabled()
assert page.pick.count() == 0

# Preset sample: creates a usable axis, shows avatars, and can be re-suggested.
page.sample_button.click()
settle()
assert page.current == '灰姑娘队（示例）', page.current
assert page.editor.isVisible() and not page.empty_actions.isVisible()
assert page.problems == [], page.problems
assert page.team_avatars[0].pixmap() is not None
assert not page.team_avatars[0].pixmap().isNull()
assert not page.lists['loop'].item(0).icon().isNull()

# A single left click on a team slot opens the full preset role list without typing.
team_edit = page.team_edits[0]
completer = team_edit.completer()
assert completer is not None and not completer.popup().isVisible()
local = QPointF(5, 5)
glob = QPointF(team_edit.mapToGlobal(QPoint(5, 5)))
QApplication.sendEvent(team_edit, QMouseEvent(
    QEvent.Type.MouseButtonPress, local, glob,
    Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
    Qt.KeyboardModifier.NoModifier))
QApplication.sendEvent(team_edit, QMouseEvent(
    QEvent.Type.MouseButtonRelease, local, glob,
    Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton,
    Qt.KeyboardModifier.NoModifier))
for _ in range(5):
    settle()
assert completer.popup().isVisible()
assert completer.completionPrefix() == ''
names = {completer.completionModel().index(i, 0).data()
         for i in range(completer.completionCount())}
assert names == {info['name'] for info in roster.ROLES.values()}, names
completer.popup().hide()
settle()

assert page.suggest(ask=False) is True
assert page.axis.opening == () and page.axis.loop
assert '参考轴' in page.message
assert page.delete_current(ask=False) is True
assert page.axis is None and page.sample_button.isVisible()

# New through the real button -> starts blank and explains what is missing.
page.new_button.click()
settle()
assert page.current == '新的轴', page.current
assert page.axis is not None and page.axis.name == '新的轴'
assert page.editor.isVisible() and not page.empty_label.isVisible()
assert '还不能用' in page.status_label.text()
assert any('还没选队伍' in p for p in page.problems), page.problems
assert page.export_text(copy=False) == ''
assert '还不能导出' in page.message
assert store.names() == ['新的轴']
assert page.pick.currentText() == '新的轴'

# Duplicate through the button, then delete the copy without confirmation.
page.copy_button.click()
settle()
assert page.current == '新的轴 副本', page.current
assert set(store.names()) == {'新的轴', '新的轴 副本'}
assert page.delete_current(ask=False) is True
assert set(store.names()) == {'新的轴'}
assert page.current == '新的轴'
assert page.axis is not None

# Rename, including collisions and rejected names.
assert page.rename('周本') is True
assert page.current == '周本' and page.axis.name == '周本'
assert '已改名' in page.message
assert store.names() == ['周本']
before = store.load('周本', draft=True)
for bad in ('bad\x00', '名' * 31, '', ' 前后 '):
    assert page.rename(bad) is False, repr(bad)
    assert page.current == '周本' and page.axis == before
    assert page.title_edit.text() == '周本'
    assert '名称没改' in page.message
assert store.names() == ['周本']

# Team editing and validation.
assert page.set_team(['甲', '乙']) is True
assert page.axis.team == ('甲', '乙')
assert page.set_team(['甲' * 21]) is False
assert page.axis.team == ('甲', '乙')
assert store.load('周本', draft=True).team == ('甲', '乙')
assert page.problems == ['循环里还没有步骤'], page.problems
assert '还不能用' in page.status_label.text()

# Build a valid axis: switch first, then a timed attack.
assert page.add_step('loop', 'switch', slot=1) is True
assert page.add_step('loop', 'attack', seconds=2.0) is True
assert page.problems == [], page.problems
assert page.axis.loop[0].kind == 'switch' and page.axis.loop[1].kind == 'attack'
assert page.lists['loop'].count() == 2
assert '可以用' in page.status_label.text()
assert page.add_step('loop', 'dance') is False
assert '没有添加' in page.message
assert store.load('周本') == page.axis
assert page.tips == list(__import__('src.axis.advice', fromlist=['tips']).tips(page.axis))

# Row selection + toolbar buttons: join, optional (ignored for non-lit), move.
page.lists['loop'].setCurrentRow(1)
settle()
assert page._target == 'loop'
page.join_button.click()
settle()
assert page.axis.loop[1].joined is True
page.join_button.click()
settle()
assert page.axis.loop[1].joined is False
page.optional_button.click()
settle()
assert page.axis.loop[1].optional is False
assert page.set_seconds('loop', 1, 3.0) is True
assert page.axis.loop[1].seconds == 3.0
assert page.axis.loop[1].seconds <= 90.0
page.up_button.click()
settle()
assert [s.kind for s in page.axis.loop] == ['attack', 'switch']
assert any('第一步要先选谁上场' in p for p in page.problems), page.problems
page.lists['loop'].setCurrentRow(0)
settle()
page.down_button.click()
settle()
assert [s.kind for s in page.axis.loop] == ['switch', 'attack']
assert page.problems == [], page.problems

# Export round-trips to the same axis.
exported = page.export_text(copy=False)
assert exported == model.dump(page.axis)
assert model.parse(exported) == page.axis
assert store.load('周本') == page.axis

# Import a new axis, then the same name again: suffix, never overwrite.
new_text = '名称: 新来的\n队伍: 甲\n[循环]\n甲 普攻 1秒\n'
assert page.import_text(new_text) is True
assert page.current == '新来的' and page.axis.name == '新来的'
first = store.load('新来的')
assert first.name == '新来的'
assert page.import_text(new_text) is True
assert page.current == '新来的 2', page.current
assert '没有覆盖' in page.message
assert store.load('新来的') == first
assert store.load('新来的 2').name == '新来的 2'

# Switch axes through the combo box (real signal -> open).
index = page.pick.findText('周本')
assert index >= 0
page.pick.setCurrentIndex(index)
settle()
assert page.current == '周本'
assert page.title_edit.text() == '周本'
assert page.lists['loop'].count() == 2
assert store.using() == '周本'

# A bad import keeps the previous axis, the selection, and every file.
snapshot = {name: store.load(name) for name in store.names()}
for bad in ('名称: 坏\n队伍: 甲\n[循环]\n甲 跳舞\n',
            'garbage',
            '名称: x\n队伍: 甲\n[循环]\n甲 普攻 1秒\x07\n',
            'a' * (model.TEXT_LIMIT + 1)):
    assert page.import_text(bad) is False
    assert page.current == '周本' and page.axis == snapshot['周本']
    assert '导入失败' in page.message
    assert {name: store.load(name) for name in store.names()} == snapshot

# Renaming to an existing name keeps the original file intact.
page.create()
settle()
assert page.current == '新的轴', page.current
assert page.rename('周本') is True
assert page.current == '周本 2', page.current
assert store.load('周本') == snapshot['周本']
assert store.load('周本 2', draft=True).name == '周本 2'

# A corrupt file explains itself and disables the editor; a valid file reopens.
folder = Path(tmp.name) / 'axes'
(folder / '坏的.axis').write_text('名称: 坏的\n[循环]\n乱写\n', 'utf-8')
page.reload(prefer='坏的')
settle()
assert page.axis is None
assert not page.editor.isVisible()
assert '打不开这套轴' in page.empty_label.text()
assert not page.open_button.isEnabled()
page.reload(prefer='周本')
settle()
assert page.axis is not None and page.axis.name == '周本'
assert page.editor.isVisible()
assert page.status_label.text()

# Script axes expose the DSL editor and hide step-building buttons.
assert page.import_text(
    '名称: 脚本导入\n队伍: 甲, 乙\n[启动脚本]\nwait(0.2)\n[脚本]\nswitch(2), E, attack(0.5)\n'
) is True
assert page.current == '脚本导入' and page.axis.is_script
assert page.script_panel.isVisible()
assert page.script_edit.toPlainText() == 'switch(2), E, attack(0.5)'
assert not page.add_button.isEnabled()
assert not page.join_button.isEnabled()
assert not page.suggest_button.isEnabled()
assert page.save_script('E; import os') is False
assert '没有保存' in page.message
assert store.load('脚本导入').script == 'switch(2), E, attack(0.5)'
assert page.save_script('switch(2), E, attack(1)') is True
assert store.load('脚本导入').script == 'switch(2), E, attack(1)'
assert page.save_script('   ') is False
assert '不能为空' in page.message
assert '[脚本]' in page.export_text(copy=False)
page.import_text('名称: 旧式\n队伍: 甲\n[循环]\n甲 普攻 1秒\n')
assert page.current == '旧式' and not page.axis.is_script
assert not page.script_panel.isVisible()
assert page.add_button.isEnabled()
assert page.suggest_button.isEnabled()

# Delete the active axis: the page falls back to another saved axis.
page.delete_current(ask=False)
assert '旧式' not in store.names()
assert page.axis is not None
assert page.current in store.names()

page.close()
settle()
print('AXIS_PAGE_OK')
'''


class TestAxisPageOffscreen(unittest.TestCase):
    def test_offscreen_page_workflow(self):
        env = os.environ.copy()
        env['QT_QPA_PLATFORM'] = 'offscreen'
        env['PYTHONIOENCODING'] = 'utf-8'
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        result = subprocess.run(
            [sys.executable, '-c', SCRIPT],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=120,
        )
        output = (result.stdout or '') + (result.stderr or '')
        self.assertEqual(result.returncode, 0, output)
        self.assertIn('AXIS_PAGE_OK', output)
        self.assertNotIn('Traceback', output)


TILE_SCRIPT = r'''
import tempfile
from pathlib import Path
from PySide6.QtWidgets import QApplication
from ok.ui.qt.common.config import Language, cfg
from ok.ui.qt.kit.theme import theme, Theme
from src.axis.model import Store
from src.axis.page import AxisPage

cfg.language = Language.CHINESE_SIMPLIFIED
app = QApplication.instance() or QApplication([])
theme.install(app)
tmp = tempfile.TemporaryDirectory()
store = Store(Path(tmp.name) / 'axes')
page = AxisPage(store)
page.resize(1100, 850)
page.show()
app.processEvents()

page.new_button.click()
app.processEvents()
assert page.set_team(['灰姑娘', '汀思黎']) is True
app.processEvents()

# Palette character tiles append a switch step; action tiles append defaults.
palette = page.palette_list
assert palette.count() == 17, palette.count()
palette.itemClicked.emit(palette.item(0))
app.processEvents()
assert [step.kind for step in page.axis.loop] == ['switch']
assert page.axis.loop[0].slot == 1
attack = next(palette.item(i) for i in range(palette.count())
              if palette.item(i).text() == '普攻 2.5秒')
palette.itemClicked.emit(attack)
app.processEvents()
assert page.axis.loop[-1].kind == 'attack'
assert abs(page.axis.loop[-1].seconds - 2.5) < 1e-6
click = next(palette.item(i) for i in range(palette.count())
             if palette.item(i).text() == '点按普攻')
palette.itemClicked.emit(click)
app.processEvents()
assert page.axis.loop[-1].kind == 'click_attack'
assert page.axis.loop[-1].seconds == 0
assert page.kind_combo.findData('click_attack') >= 0

# The add-to combo changes the target and the palette heading; selecting a
# step in the other section moves the target back.
page.section_combo.setCurrentIndex(page.section_combo.findData('opening'))
app.processEvents()
assert page._target == 'opening'
assert '启动' in page.palette_title.text()
skill = next(palette.item(i) for i in range(palette.count())
             if palette.item(i).text() == '技能')
palette.itemClicked.emit(skill)
app.processEvents()
assert page.axis.opening[-1].kind == 'skill'
page.lists['loop'].setCurrentRow(1)
app.processEvents()
assert page._target == 'loop'
assert '循环' in page.palette_title.text()

# Precise controls stay available behind the custom-action toggle.
assert page.custom_panel.isHidden()
page.custom_toggle.click()
app.processEvents()
assert page.custom_panel.isVisible()
page.kind_combo.setCurrentIndex(page.kind_combo.findData('switch'))
page.slot_combo.setCurrentIndex(page.slot_combo.findData(2))
page.add_button.click()
app.processEvents()
assert page.axis.loop[-1].kind == 'switch' and page.axis.loop[-1].slot == 2

theme.set_theme(Theme.DARK)
app.processEvents()
theme.set_theme(Theme.LIGHT)
app.processEvents()

# Script axes hide the tile editor but keep the old disabled state contract.
assert page.import_text('名称: 脚本测试\n队伍: 灰姑娘\n[脚本]\nE, attack(1)\n') is True
app.processEvents()
assert page.script_panel.isVisible()
assert not page.palette_card.isVisible()
assert not page.add_button.isEnabled()
assert page.import_text('名称: 普通测试\n队伍: 灰姑娘\n[循环]\n灰姑娘 技能\n') is True
app.processEvents()
assert page.palette_card.isVisible()
assert page.add_button.isEnabled()
page.close()
print('AXIS_TILES_OK')
'''


class TestAxisPageTilesOffscreen(unittest.TestCase):
    def test_tile_palette_targets_and_script_visibility(self):
        env = os.environ.copy()
        env['QT_QPA_PLATFORM'] = 'offscreen'
        env['PYTHONIOENCODING'] = 'utf-8'
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        result = subprocess.run(
            [sys.executable, '-c', TILE_SCRIPT],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=120,
        )
        output = (result.stdout or '') + (result.stderr or '')
        self.assertEqual(result.returncode, 0, output)
        self.assertIn('AXIS_TILES_OK', output)
        self.assertNotIn('Traceback', output)


if __name__ == '__main__':
    unittest.main()
