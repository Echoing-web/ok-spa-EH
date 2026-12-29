"""Offscreen UI tests for the Gather Routes custom page."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[1]

_SETUP = r'''
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import Qt, QItemSelectionModel
from PySide6.QtWidgets import QApplication

from ok.ui.qt.common.config import Language, cfg
from ok.ui.qt.kit.theme import theme, Theme

app = QApplication.instance() or QApplication([])
cfg.language = Language.CHINESE_SIMPLIFIED
theme.set_theme(Theme.LIGHT)
theme.install(app)

from src.patrol import routes
from src.patrol_page import PatrolRoutesPage


def make_task(defaults=None):
    config = {
        'Mode': 'Playback',
        'Routes': [],
        'Rounds': 1,
        'Start Segment': 0,
        'Record Name': '',
        'Start Note': '',
        'Fight When Attacked': True,
        'Combat Timeout (seconds)': 180,
    }
    if defaults:
        config.update(defaults)
    task = SimpleNamespace(
        config=config,
        info={},
        enabled=False,
        running=False,
        paused=False,
        refresh_route_options=Mock(),
    )
    return task


def open_page(folder, task):
    executor = SimpleNamespace(get_task_by_class=lambda cls: task)
    page = PatrolRoutesPage(folder=folder)
    page.executor = executor
    page.resize(1100, 900)
    page.show()
    app.processEvents()
    page.refresh_routes()
    app.processEvents()
    return page, executor


def row_for(page, name):
    for row in range(page.route_table.rowCount()):
        item = page.route_table.item(row, 1)
        if item is not None and item.text() == name:
            return row
    raise AssertionError(f'missing row {name}')
'''

class TestPatrolPageOffscreen(unittest.TestCase):
    def _run_body(self, body, marker):
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["PYTHONIOENCODING"] = "utf-8"
        source = _SETUP + "\n" + textwrap.dedent(body)
        result = subprocess.run(
            [sys.executable, "-c", source], cwd=ROOT, env=env,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=90,
        )
        self.assertEqual(result.returncode, 0, msg=result.stdout + "\n" + result.stderr)
        self.assertIn(marker, result.stdout)

    def test_listing_checkboxes_delete_export_import_and_corrupt_files(self):
        self._run_body(r'''
            import tempfile
            with tempfile.TemporaryDirectory() as temp:
                folder = Path(temp) / 'routes'
                routes.write_route(folder, 'A Route', [
                    {'keys': ['W'], 'ms': 1000}, {'keys': ['D'], 'ms': 500},
                ], start='fountain')
                routes.write_route(folder, 'B Route', [{'keys': ['S'], 'ms': 200}])
                routes.mark_completed(folder, 'A Route', when='2026-02-03 04:05:06')
                (folder / 'Broken.json').write_text('{broken', encoding='utf-8')
                task = make_task({'Routes': ['B Route']})
                task.info = {'Task Result': 'previous result'}
                page, executor = open_page(folder, task)
                try:
                    assert page.name == '采集路线', page.name
                    assert page.route_table.rowCount() == 2
                    # Configured route is listed first and checked; corrupt file is reported untouched.
                    assert page.route_table.item(0, 1).text() == 'B Route'
                    assert page.route_table.item(0, 0).checkState() == Qt.CheckState.Checked
                    assert page.route_table.item(1, 1).text() == 'A Route'
                    assert page.route_table.item(1, 0).checkState() == Qt.CheckState.Unchecked
                    assert not page.routes_error_label.isHidden()
                    assert 'Broken.json' in page.routes_error_label.text()
                    assert 'previous result' in page.info_label.text()
                    assert (folder / 'Broken.json').read_text(encoding='utf-8') == '{broken'
                    assert page.route_table.item(1, 5).text() == '2026-02-03 04:05:06'

                    # Checking a route updates the ordered task config.
                    page.route_table.item(1, 0).setCheckState(Qt.CheckState.Checked)
                    app.processEvents()
                    assert task.config['Routes'] == ['B Route', 'A Route']
                    page.route_table.item(0, 0).setCheckState(Qt.CheckState.Unchecked)
                    app.processEvents()
                    assert task.config['Routes'] == ['A Route']

                    # Export writes only share-safe fields (no local completion time).
                    page.route_table.selectRow(row_for(page, 'A Route'))
                    exported = Path(temp) / 'share.json'
                    with patch(
                        'src.patrol_page.QFileDialog.getSaveFileName',
                        return_value=(str(exported), 'JSON (*.json)'),
                    ):
                        page.export_button.click()
                        app.processEvents()
                    data = json.loads(exported.read_text(encoding='utf-8'))
                    assert set(data) == {'version', 'name', 'duration_ms', 'steps', 'segments', 'start'}, data
                    assert 'last_completed' not in exported.read_text(encoding='utf-8')
                    assert '2026-02-03' not in exported.read_text(encoding='utf-8')

                    # Import creates a new route and refuses duplicate names without overwrite.
                    shared = Path(temp) / 'copy.json'
                    share_doc = dict(data)
                    share_doc['name'] = 'Imported Route'
                    shared.write_text(json.dumps(share_doc, ensure_ascii=False), encoding='utf-8')
                    with patch(
                        'src.patrol_page.QFileDialog.getOpenFileName',
                        return_value=(str(shared), 'JSON (*.json)'),
                    ):
                        page.import_button.click()
                        app.processEvents()
                    assert routes.route_exists(folder, 'Imported Route')
                    assert task.refresh_route_options.called
                    assert page.route_table.rowCount() == 3
                    before = (folder / 'Imported Route.json').read_bytes()
                    # Duplicate import is rejected and existing file remains byte-identical.
                    page.import_route_file(shared)
                    assert '已存在同名路线' in page.status_label.text()
                    assert (folder / 'Imported Route.json').read_bytes() == before

                    # Multi-select delete removes every selected route after confirmation.
                    selection = page.route_table.selectionModel()
                    selection.clearSelection()
                    selection.select(
                        page.route_table.model().index(row_for(page, 'A Route'), 0),
                        QItemSelectionModel.SelectionFlag.Select
                        | QItemSelectionModel.SelectionFlag.Rows,
                    )
                    selection.select(
                        page.route_table.model().index(row_for(page, 'Imported Route'), 0),
                        QItemSelectionModel.SelectionFlag.Select
                        | QItemSelectionModel.SelectionFlag.Rows,
                    )
                    app.processEvents()
                    assert page._selected_names() == ['A Route', 'Imported Route']
                    with patch('src.patrol_page._confirm_dialog', return_value=False):
                        page.delete_button.click()
                        app.processEvents()
                    assert routes.route_exists(folder, 'A Route')
                    assert 'A Route' in task.config['Routes']
                    with patch('src.patrol_page._confirm_dialog', return_value=True):
                        page.delete_button.click()
                        app.processEvents()
                    assert not routes.route_exists(folder, 'A Route')
                    assert not routes.route_exists(folder, 'Imported Route')
                    assert 'A Route' not in task.config['Routes']
                    assert page.route_table.rowCount() == 1
                finally:
                    page.deleteLater()
                    app.processEvents()
            print('PATROL_PAGE_LIST_OK')
        ''', "PATROL_PAGE_LIST_OK")

    def test_recording_and_playback_buttons_only_configure_and_start_publicly(self):
        self._run_body(r'''
            import tempfile
            with tempfile.TemporaryDirectory() as temp:
                folder = Path(temp) / 'routes'
                routes.write_route(folder, 'A Route', [
                    {'keys': ['W'], 'ms': 1000}, {'keys': ['D'], 'ms': 500},
                ])
                routes.write_route(folder, 'B Route', [
                    {'keys': ['S'], 'ms': 200}, {'keys': ['A'], 'ms': 100},
                ])
                routes.write_route(folder, 'Dup', [{'keys': ['A'], 'ms': 100}])
                task = make_task({'Routes': ['B Route']})
                page, executor = open_page(folder, task)
                started = []
                stopped = []
                try:
                    with patch('src.patrol_page.start_task', side_effect=lambda t, p: started.append((t, p))), \
                            patch('src.patrol_page.stop_task', side_effect=lambda t: stopped.append(t)):
                        # Start recording: explicit page/task fields, no F10.
                        page.record_name_edit.setText('  New Route  ')
                        page.start_note_edit.setText('  stand  north ')
                        page.record_button.click()
                        app.processEvents()
                        assert len(started) == 1 and started[0][0] is task
                        assert task.config['Mode'] == 'Record'
                        assert task.config['Record Name'] == 'New Route'
                        assert task.config['Start Note'] == 'stand north'
                        assert 'F10' in page.status_label.text()

                        # Duplicate explicit recording name is refused before start.
                        page.record_name_edit.setText('Dup')
                        page.record_button.click()
                        app.processEvents()
                        assert len(started) == 1
                        assert '已存在同名路线' in page.status_label.text()

                        # Invalid recording name is refused before start.
                        page.record_name_edit.setText('bad/name')
                        page.record_button.click()
                        app.processEvents()
                        assert len(started) == 1
                        assert 'Record Name' in page.status_label.text()

                        # Playback uses checked rows in table order plus rounds/segment.
                        for row in range(page.route_table.rowCount()):
                            name = page.route_table.item(row, 1).text()
                            page.route_table.item(row, 0).setCheckState(
                                Qt.CheckState.Checked if name in ('B Route', 'A Route')
                                else Qt.CheckState.Unchecked
                            )
                        app.processEvents()
                        assert task.config['Routes'] == ['B Route', 'A Route']
                        page.rounds_spin.setValue(2)
                        page.start_segment_spin.setValue(2)
                        page.play_button.click()
                        app.processEvents()
                        assert len(started) == 2
                        assert task.config['Mode'] == 'Playback'
                        assert task.config['Routes'] == ['B Route', 'A Route']
                        assert task.config['Rounds'] == 2
                        assert task.config['Start Segment'] == 2

                        # Start segment beyond first route's segment count is refused.
                        page.start_segment_spin.setValue(3)
                        page.play_button.click()
                        app.processEvents()
                        assert len(started) == 2
                        assert '起始分段' in page.status_label.text()

                        # No checked routes is refused.
                        for row in range(page.route_table.rowCount()):
                            page.route_table.item(row, 0).setCheckState(Qt.CheckState.Unchecked)
                        app.processEvents()
                        page.start_segment_spin.setValue(0)
                        page.play_button.click()
                        app.processEvents()
                        assert len(started) == 2

                        # A busy task disables edits/start and enables Stop.
                        task.running = True
                        page.refresh_routes()
                        app.processEvents()
                        assert not page.play_button.isEnabled()
                        assert not page.record_button.isEnabled()
                        assert not page.route_table.isEnabled()
                        assert page.stop_button.isEnabled()
                        page.stop_button.click()
                        app.processEvents()
                        assert stopped == [task]
                        assert '停止' in page.status_label.text()
                finally:
                    page.deleteLater()
                    app.processEvents()
            print('PATROL_PAGE_ACTIONS_OK')
        ''', "PATROL_PAGE_ACTIONS_OK")

    def test_page_handles_missing_task_gracefully(self):
        self._run_body(r'''
            import tempfile
            with tempfile.TemporaryDirectory() as temp:
                folder = Path(temp) / 'routes'
                routes.write_route(folder, 'Only', [{'keys': ['W'], 'ms': 100}])
                page = PatrolRoutesPage(folder=folder)
                page.executor = None
                page.refresh_routes()
                app.processEvents()
                try:
                    assert page.route_table.rowCount() == 1
                    page.play_button.click()
                    app.processEvents()
                    assert '尚未找到' in page.status_label.text()
                    page.record_button.click()
                    app.processEvents()
                    assert '尚未找到' in page.status_label.text()
                    assert not page.stop_button.isEnabled()
                    assert page._on_stop() is False
                    assert '没有正在运行' in page.status_label.text()
                finally:
                    page.deleteLater()
                    app.processEvents()
            print('PATROL_PAGE_EMPTY_OK')
        ''', "PATROL_PAGE_EMPTY_OK")


if __name__ == "__main__":
    unittest.main()
