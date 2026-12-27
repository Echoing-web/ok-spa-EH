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
import json, os, sys, tempfile, time
from pathlib import Path
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from ok.core.plugin_staging import apply_pending_plugin_changes, finish_plugin_update, pending_plugin_changes
from ok.ui.qt.common.config import Language, cfg
from src.workshop_client import Client
from src.workshop_install import WorkshopInstaller, read_workshop_record
from src.workshop_mock import MockWorkshopService, plugin_archive, work_row
from src.workshop_page import ENV_ORIGIN, WorkshopPage

cfg.language = Language.CHINESE_SIMPLIFIED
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
    failer = plugin_archive("failer", "1.0.0", entry_source=marker_source(marker))
    svc.add(work_row(3, "failer", "1.0.0", failer, revision=30, title="Failer Three", updated=40), failer)

    # In-memory stand-in for the GitHub HTTP session used by ok-script's public helpers.
    github_blob = plugin_archive("github_demo", "1.2.0", entry_source=marker_source(marker))
    github_url = "https://github.com/Acme/Plugins/releases/download/v1.2.0/github_demo-1.2.0.zip"
    github_releases = [{
        "tag_name": "v1.2.0", "draft": False, "prerelease": False,
        "assets": [{"name": "github_demo-1.2.0.zip", "size": len(github_blob),
                    "browser_download_url": github_url}],
    }]

    class FakeResponse:
        def __init__(self, payload=None, content=b"", status=200, headers=None):
            self._payload = payload
            self._content = content
            self.status = status
            self.headers = headers or {}
        def __enter__(self):
            return self
        def __exit__(self, *exc):
            return False
        def raise_for_status(self):
            if self.status >= 400:
                raise RuntimeError("HTTP %s" % self.status)
        def json(self):
            return self._payload
        def iter_content(self, chunk_size=65536):
            for i in range(0, len(self._content), 37):
                yield self._content[i:i + 37]

    class FakeGithubSession:
        def __init__(self, releases, downloads):
            self.releases = releases
            self.downloads = downloads
            self.calls = []
        def get(self, url, *, params=None, headers=None, stream=False, timeout=None):
            self.calls.append(url)
            if url.endswith("/releases"):
                return FakeResponse(payload=self.releases, headers={"Content-Type": "application/json"})
            content = self.downloads.get(url)
            if content is None:
                return FakeResponse(status=404)
            return FakeResponse(content=content)

    github_session = FakeGithubSession(github_releases, {github_url: github_blob})
    client = Client(svc.origin, app_version=APP)
    installer = WorkshopInstaller(svc.origin, import_base=base, app_version=APP)
    page = WorkshopPage(client=client, installer=installer, auto_refresh=False,
                        github_session=github_session)
    try:
        def select_catalog(plugin_id):
            for row in range(page.list_widget.count()):
                if page.list_widget.item(row).data(Qt.ItemDataRole.UserRole).id == plugin_id:
                    page.list_widget.setCurrentRow(row)
                    return True
            return False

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
        assert page.list_widget.count() == 3, page.list_widget.count()
        assert "已加载 3 件公开作品" in page.status_label.text(), page.status_label.text()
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
        assert page.list_widget.count() == 3

        # --- consent checkbox defaults to unchecked -----------------------
        prompt_box, consent_box = page._install_prompt(first)
        assert consent_box.objectName() == "workshopAutoUpdateConsent"
        assert consent_box.isChecked() is False, "auto-update consent must default to unchecked"
        assert "自动更新" in consent_box.text(), consent_box.text()
        assert prompt_box.checkBox() is consent_box
        prompt_box.deleteLater()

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

        # --- install: confirmation gate and unchecked-by-default consent --
        page._confirm_install = lambda work: (False, False)
        assert page.install_work(first) is False
        assert not (base / "helper").exists()
        assert page.install_button.isEnabled() is True
        assert page.install_button.text() == "安装", page.install_button.text()
        page._confirm_install = lambda work: (True, False)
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
        assert record["auto_update"] is False, record

        # --- update: manual gate without consent, staged for restart ------
        helper2 = plugin_archive("helper", "1.1.0", entry_source=marker_source(marker))
        svc.add(work_row(1, "helper", "1.1.0", helper2, revision=11, title="Helper One", updated=200), helper2)
        assert page.refresh_catalog() is True
        assert page.wait_idle()
        assert page.list_widget.count() == 3, page.list_widget.count()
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

        # --- simulate restart: staged update applies, consent stays off ----
        apply_pending_plugin_changes(str(base))
        finish_plugin_update("helper", import_base=str(base))
        assert page.refresh_catalog() is True
        assert page.wait_idle(15)
        record = read_workshop_record(base / "helper")
        assert record["plugin_version"] == "1.1.0", record
        assert record["auto_update"] is False, record
        applied_text = page.installed_list.item(0).text()
        assert "helper" in applied_text and "v1.1.0" in applied_text, applied_text
        assert "更新将在重启后生效" not in applied_text, applied_text

        # --- install 'other' with the explicit automatic-update consent ----
        assert select_catalog("other")
        page._confirm_install = lambda work: (True, True)
        page._ask = lambda title, text: True
        page.install_button.click()
        assert page.wait_idle(15)
        assert (base / "other" / "manifest.json").is_file()
        other_record = read_workshop_record(base / "other")
        assert other_record["auto_update"] is True, other_record
        assert page.installed_list.count() == 2, page.installed_list.count()

        # --- automatic update: only the consented plugin, on refresh ------
        other2 = plugin_archive("other", "1.1.0", entry_source=marker_source(marker))
        svc.add(work_row(2, "other", "1.1.0", other2, revision=21, title="Other Two", updated=250), other2)
        helper3 = plugin_archive("helper", "1.2.0", entry_source=marker_source(marker))
        svc.add(work_row(1, "helper", "1.2.0", helper3, revision=12, title="Helper One", updated=300), helper3)
        assert page.refresh_catalog() is True
        assert page.wait_idle(20)
        assert "已自动更新 other" in page.status_label.text(), page.status_label.text()
        assert "已自动更新 other" in page.restart_label.text(), page.restart_label.text()
        assert not page.restart_label.isHidden()
        pending = pending_plugin_changes(str(base))
        assert set(pending) == {"other"}, pending
        assert pending["other"]["action"] == "update", pending["other"]
        assert json.loads((base / "other" / "manifest.json").read_text(encoding="utf-8"))["version"] == "1.0.0"
        items = [page.installed_list.item(i).text() for i in range(page.installed_list.count())]
        assert any("other" in text and "更新将在重启后生效" in text for text in items), items
        assert any("helper" in text and "可更新到 v1.2.0" in text for text in items), items
        assert not marker.exists()

        # --- automatic update failure keeps the old version -----------------
        # A tampered download fails; the old version stays and nothing is staged.
        assert select_catalog("failer")
        page._confirm_install = lambda work: (True, True)
        page.install_button.click()
        assert page.wait_idle(15)
        assert read_workshop_record(base / "failer")["auto_update"] is True
        failer2 = plugin_archive("failer", "1.1.0", entry_source=marker_source(marker))
        svc.add(work_row(3, "failer", "1.1.0", failer2, revision=31, title="Failer Three", updated=350), failer2)
        good31 = svc.blobs[31]
        svc.blobs[31] = good31[:-1] + bytes([good31[-1] ^ 1])
        assert page.refresh_catalog() is True
        assert page.wait_idle(20)
        assert "自动更新失败" in page.status_label.text(), page.status_label.text()
        assert "failer" in page.status_label.text() and "已保留旧版本" in page.status_label.text(), page.status_label.text()
        assert page.status_label.property("workshopError") is True
        assert json.loads((base / "failer" / "manifest.json").read_text(encoding="utf-8"))["version"] == "1.0.0"
        pending = pending_plugin_changes(str(base))
        assert set(pending) == {"other"}, pending
        assert not marker.exists()

        # The failed revision is not downloaded again automatically; the status
        # points to a manual update instead.
        svc.blobs[31] = good31
        downloads_before = sum(1 for r in svc.requests if r["path"].startswith("/api/v1/download/31"))
        assert page.refresh_catalog() is True
        assert page.wait_idle(20)
        assert "自动更新失败" in page.status_label.text(), page.status_label.text()
        assert "手动更新" in page.status_label.text(), page.status_label.text()
        assert sum(1 for r in svc.requests if r["path"].startswith("/api/v1/download/31")) == downloads_before
        assert json.loads((base / "failer" / "manifest.json").read_text(encoding="utf-8"))["version"] == "1.0.0"

        # Manual update after the confirmation still works for the repaired plugin.
        assert select_catalog("failer")
        assert page.install_button.text() == "更新到 v1.1.0", page.install_button.text()
        assert page.install_button.isEnabled() is True
        page._ask = lambda title, text: True
        page.install_button.click()
        assert page.wait_idle(15)
        pending = pending_plugin_changes(str(base))
        assert set(pending) == {"other", "failer"}, pending
        assert pending["failer"]["action"] == "update", pending["failer"]
        assert "更新已排队" in page.status_label.text(), page.status_label.text()
        assert not marker.exists()

        # --- GitHub manual import through ok-script public adapter --------
        page._prompt_github_repository = lambda: ""
        assert page.github_import() is False
        assert "已取消 GitHub 导入" in page.status_label.text(), page.status_label.text()
        page._prompt_github_repository = lambda: "not a repo"
        page.github_button.click()
        assert page.wait_idle(15)
        assert "读取 GitHub 发布资产失败" in page.status_label.text(), page.status_label.text()
        assert page.status_label.property("workshopError") is True
        assert len(github_session.calls) == 0, github_session.calls  # invalid repo never reaches HTTP
        page._prompt_github_repository = lambda: "Acme/Plugins"
        page._ask = lambda title, text: False
        page.github_button.click()
        assert page.wait_idle(15)
        assert "已取消 GitHub 导入" in page.status_label.text(), page.status_label.text()
        assert not (base / "github_demo").exists()
        assert len(github_session.calls) == 1 and github_session.calls[0].endswith("/releases")
        page._ask = lambda title, text: True
        page.github_button.click()
        assert page.wait_idle(20)
        assert (base / "github_demo" / "manifest.json").is_file()
        assert read_workshop_record(base / "github_demo") is None
        assert "已从 GitHub 导入（手动插件）" in page.status_label.text(), page.status_label.text()
        assert "不会被工坊自动更新接管" in page.status_label.text()
        assert not marker.exists()
        assert sum(1 for u in github_session.calls if u.endswith("/releases")) == 2, github_session.calls
        assert sum(1 for u in github_session.calls if "/download/" in u) == 1, github_session.calls
        assert page.installed_list.count() == 3, page.installed_list.count()  # manual import is not listed

        # --- offline keeps the last loaded catalog ------------------------
        before = list(page.controller.items)
        svc.overrides["/api/v1/works"] = (500, {"detail": "down"})
        assert page.refresh_catalog() is True
        assert page.wait_idle()
        assert "已保留上次加载的目录" in page.status_label.text(), page.status_label.text()
        assert page.status_label.property("workshopError") is True
        assert page.list_widget.count() == 3, page.list_widget.count()
        assert page.controller.items == tuple(before)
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
        page2._confirm_install = lambda work: (True, False)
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
        encoding="utf-8", errors="replace", timeout=180,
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
