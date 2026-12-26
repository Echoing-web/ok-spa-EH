"""Offscreen UI tests for the workshop page against a loopback mock service.

Qt runs in a child process with ``QT_QPA_PLATFORM=offscreen`` because ok-script's
theme singleton cannot be rebuilt in-process after a QApplication is destroyed.
The page gets an injected client and installer, so nothing touches the real
``ok_import`` folder, the real network or any stored credential.
"""

import os
import subprocess
import sys
import textwrap
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

COMMON = """\
import os, sys, tempfile, time
from pathlib import Path
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from src.workshop_client import Client
from src.workshop_install import WorkshopInstaller, read_workshop_record
from src.workshop_mock import MockWorkshopService, plugin_archive, work_row
from src.workshop_page import ENV_ORIGIN, WorkshopPage

APP = "1.0.3"

def marker_source(marker):
    return (
        "from pathlib import Path\\n"
        + f"Path({str(marker)!r}).write_text('imported', encoding='utf-8')\\n"
        + "class MainTask:\\n    pass\\n"
    )
"""

MAIN_SCRIPT = COMMON + """\
app = QApplication([])
svc = MockWorkshopService().start()
try:
    works = tempfile.mkdtemp()
    base = Path(works) / "ok_import"
    base.mkdir()
    marker = Path(works) / "IMPORTED.marker"
    helper = plugin_archive("helper", "1.0.0", entry_source=marker_source(marker))
    svc.add(work_row(1, "helper", "1.0.0", helper, revision=10, title="Helper One", updated=100), helper)
    other = plugin_archive("other", "1.0.0", entry_source=marker_source(marker))
    svc.add(work_row(2, "other", "1.0.0", other, revision=20, title="Other Two", updated=50), other)

    client = Client(svc.origin, app_version=APP)
    installer = WorkshopInstaller(svc.origin, import_base=base, app_version=APP)
    page = WorkshopPage(client=client, installer=installer, auto_refresh=False)
    try:
        # --- initial state and catalog -----------------------------------
        assert page.content.objectName() == "workshopContent"
        assert page.origin_label.parent() is page.content, page.origin_label.parent()
        assert page.status_label.parent() is page.content
        assert page.status_label.text() == "尚未加载目录。", page.status_label.text()
        assert page.origin_label.text().startswith("工坊服务："), page.origin_label.text()
        assert page.refresh_button.isEnabled()
        assert page.install_button.isEnabled() is False
        assert page.refresh_catalog() is True
        assert page.wait_idle()
        assert page.list_widget.count() == 2, page.list_widget.count()
        assert "已加载 2 件公开作品" in page.status_label.text(), page.status_label.text()
        first = page.list_widget.item(0).data(Qt.ItemDataRole.UserRole)
        assert first.id == "helper", first.id  # sorted by most recently updated
        assert "Helper One" in page.list_widget.item(0).text()
        assert "v1.0.0" in page.list_widget.item(0).text()

        # --- search filter -------------------------------------------------
        page.search_edit.setText("other")
        assert page.list_widget.count() == 1, page.list_widget.count()
        assert page.list_widget.item(0).data(Qt.ItemDataRole.UserRole).id == "other"
        page.search_edit.setText("nothing-matches")
        assert page.list_widget.count() == 0
        page.search_edit.setText("")
        assert page.list_widget.count() == 2

        # --- share code lookup --------------------------------------------
        assert page.find_share_code("SP-1") is True
        assert page.wait_idle()
        assert page._current_work is not None and page._current_work.id == "helper"
        assert "Helper One" in page.detail_view.toPlainText()
        assert "已找到" in page.status_label.text(), page.status_label.text()
        assert page.find_share_code("not-a-code") is False
        assert "分享码格式无效" in page.status_label.text()
        assert page.find_share_code("SP-999") is True
        assert page.wait_idle()
        assert "查找失败" in page.status_label.text(), page.status_label.text()

        # --- all versions detail ------------------------------------------
        page.list_widget.setCurrentRow(0)
        assert page.detail_button.isEnabled()
        page.detail_button.click()
        assert page.wait_idle()
        assert "全部版本" in page.detail_view.toPlainText(), page.detail_view.toPlainText()
        assert "已加载全部版本" in page.status_label.text(), page.status_label.text()

        # --- install: confirmation gate and queue -------------------------
        page._ask = lambda title, text: False
        assert page.install_work(first) is False
        assert not (base / "helper").exists()
        assert page.install_button.isEnabled() is True
        assert page.install_button.text() == "安装", page.install_button.text()
        page._ask = lambda title, text: True
        page.install_button.click()
        assert page.wait_idle(15)
        assert (base / "helper" / "manifest.json").is_file()
        assert not marker.exists(), "plugin code must not be imported by the page"
        assert page.install_button.text() == "已安装 v1.0.0", page.install_button.text()
        assert page.install_button.isEnabled() is False
        assert page.installed_list.count() == 1, page.installed_list.count()
        installed_text = page.installed_list.item(0).text()
        assert "helper" in installed_text and "v1.0.0" in installed_text, installed_text
        assert "已安装，重启后生效" in page.status_label.text(), page.status_label.text()
        record = read_workshop_record(base / "helper")
        assert record is not None and record["workshop"] == svc.origin

        # --- update: only higher version, staged for restart --------------
        helper2 = plugin_archive("helper", "1.1.0", entry_source=marker_source(marker))
        svc.add(work_row(1, "helper", "1.1.0", helper2, revision=11, title="Helper One", updated=200), helper2)
        assert page.refresh_catalog() is True
        assert page.wait_idle()
        assert page.list_widget.count() == 2, page.list_widget.count()
        page.list_widget.setCurrentRow(0)
        assert page.install_button.text() == "更新到 v1.1.0", page.install_button.text()
        assert page.install_button.isEnabled() is True
        assert "可更新到 v1.1.0" in page.installed_list.item(0).text(), page.installed_list.item(0).text()
        page._ask = lambda title, text: False
        page.install_button.click()
        assert page.wait_idle(15)
        # the declined confirmation left the installed version untouched
        assert page.install_button.text() == "更新到 v1.1.0", page.install_button.text()
        assert page._busy is None
        page._ask = lambda title, text: True
        page.install_button.click()
        assert page.wait_idle(15)
        assert not page.restart_label.isHidden()
        assert "更新已排队" in page.status_label.text(), page.status_label.text()
        assert page.install_button.text() == "等待重启完成", page.install_button.text()
        assert page.install_button.isEnabled() is False
        assert not marker.exists()
        pending_text = page.installed_list.item(0).text()
        assert "更新将在重启后生效" in pending_text, pending_text
        page.installed_list.setCurrentRow(0)
        assert page.uninstall_button.isEnabled() is False
        assert page.install_work(first) is False

        # --- offline keeps the last loaded catalog ------------------------
        before = list(page.controller.items)
        svc.overrides["/api/v1/works"] = (500, {"detail": "down"})
        assert page.refresh_catalog() is True
        assert page.wait_idle()
        assert "已保留上次加载的目录" in page.status_label.text(), page.status_label.text()
        assert page.status_label.property("workshopError") is True
        assert page.list_widget.count() == 2, page.list_widget.count()
        assert page.controller.items == tuple(before)

        # --- GitHub import is only an explanatory boundary ----------------
        page.github_button.click()
        assert "GitHub" in page.status_label.text(), page.status_label.text()
    finally:
        page.deleteLater()
        app.processEvents()

    # --- install then uninstall on a disjoint import folder --------------
    base2 = Path(tempfile.mkdtemp()) / "ok_import"
    base2.mkdir()
    svc.overrides.clear()
    client2 = Client(svc.origin, app_version=APP)
    installer2 = WorkshopInstaller(svc.origin, import_base=base2, app_version=APP)
    page2 = WorkshopPage(client=client2, installer=installer2, auto_refresh=False)
    try:
        assert page2.refresh_catalog() is True
        assert page2.wait_idle()
        target_row = None
        for row in range(page2.list_widget.count()):
            if page2.list_widget.item(row).data(Qt.ItemDataRole.UserRole).id == "other":
                target_row = row
        assert target_row is not None
        page2.list_widget.setCurrentRow(target_row)
        page2._ask = lambda title, text: True
        page2.install_button.click()
        assert page2.wait_idle(15)
        assert (base2 / "other" / "manifest.json").is_file()
        assert page2.installed_list.count() == 1
        page2.installed_list.setCurrentRow(0)
        assert page2.uninstall_button.isEnabled() is True
        page2._ask = lambda title, text: False
        page2.uninstall_button.click()
        assert page2.wait_idle(15)
        assert page2.installed_list.count() == 1
        page2._ask = lambda title, text: True
        page2.uninstall_button.click()
        assert page2.wait_idle(15)
        assert "已排队卸载" in page2.restart_label.text(), page2.restart_label.text()
        assert "已排队卸载" in page2.status_label.text()
        assert page2.installed_list.count() == 1
        pending_row_text = page2.installed_list.item(0).text()
        assert "删除将在重启后生效" in pending_row_text, pending_row_text
        assert page2.uninstall_button.isEnabled() is False
        assert (base2 / "other" / "manifest.json").is_file()  # applies on restart
    finally:
        page2.deleteLater()
        app.processEvents()
finally:
    svc.stop()
print("WORKSHOP PAGE MAIN OK")
"""

BOUNDARY_SCRIPT = COMMON + """\
app = QApplication([])
os.environ.pop(ENV_ORIGIN, None)

# No configured origin: page builds, explains how to configure, blocks catalog.
page = WorkshopPage(auto_refresh=False)
try:
    assert page.client is None
    assert "未配置工坊服务" in page.origin_label.text(), page.origin_label.text()
    assert "OK_SPA_WORKSHOP_URL" in page.origin_label.text()
    assert page.refresh_button.isEnabled() is False
    assert page.refresh_catalog() is False
    assert page.status_label.property("workshopError") is True
    assert "未配置工坊服务地址" in page.status_label.text(), page.status_label.text()
    assert page.find_share_code("SP-1") is False
    assert page.local_import_button.isEnabled() is True
finally:
    page.deleteLater()
    app.processEvents()

# An explicit invalid origin is reported, not silently replaced.
page = WorkshopPage(origin="ftp://workshop.example", auto_refresh=False)
try:
    assert page.client is None
    assert "工坊服务地址无效" in page.origin_label.text(), page.origin_label.text()
    assert page.refresh_catalog() is False
    assert page.status_label.property("workshopError") is True
finally:
    page.deleteLater()
    app.processEvents()

# Local import still works without a configured service and stays manual.
svc = MockWorkshopService().start()
try:
    work_path = Path(tempfile.mkdtemp())
    base = work_path / "ok_import"
    base.mkdir()
    archive = work_path / "local.zip"
    archive.write_bytes(plugin_archive("local_tool", "1.0.0"))
    installer = WorkshopInstaller(svc.origin, import_base=base, app_version=APP)
    page = WorkshopPage(installer=installer, auto_refresh=False)
    try:
        assert page.client is None
        page._ask = lambda title, text: True
        assert page.import_local_path(str(archive), confirmed=False) is True
        assert page.wait_idle(15)
        assert (base / "local_tool" / "manifest.json").is_file()
        assert read_workshop_record(base / "local_tool") is None
        assert page.installed_list.count() == 1
        placeholder = page.installed_list.item(0)
        assert "暂无本工坊安装的插件" in placeholder.text(), placeholder.text()
        assert placeholder.flags() == Qt.ItemFlag.NoItemFlags, "manual imports are not listed as workshop-managed"
        assert "不会被工坊自动更新接管" in page.status_label.text() or \
            "manual" in page.status_label.text().lower(), page.status_label.text()
        assert page.install_button.isEnabled() is False
    finally:
        page.deleteLater()
        app.processEvents()
finally:
    svc.stop()

# The origin is read from the explicit environment variable, never a default.
os.environ[ENV_ORIGIN] = "https://workshop.example.test"
page = WorkshopPage(installer=WorkshopInstaller("https://workshop.example.test",
                                                 import_base=Path(tempfile.mkdtemp()) / "ok_import", app_version=APP),
                    auto_refresh=False)
try:
    assert page.client is not None
    assert page.client.origin == "https://workshop.example.test"
    assert "https://workshop.example.test" in page.origin_label.text()
finally:
    page.deleteLater()
    app.processEvents()
    os.environ.pop(ENV_ORIGIN, None)
print("WORKSHOP PAGE BOUNDARY OK")
"""


def run_script(script: str) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("OK_SPA_WORKSHOP_URL", None)
    return subprocess.run(
        [sys.executable, "-X", "utf8", "-c", script],
        cwd=ROOT, env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=120,
    )


class WorkshopPageOffscreenTest(unittest.TestCase):
    def test_browse_install_update_uninstall_offscreen(self):
        result = run_script(MAIN_SCRIPT)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("WORKSHOP PAGE MAIN OK", result.stdout)

    def test_unconfigured_invalid_origin_and_local_import_offscreen(self):
        result = run_script(BOUNDARY_SCRIPT)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("WORKSHOP PAGE BOUNDARY OK", result.stdout)


if __name__ == "__main__":
    unittest.main()
