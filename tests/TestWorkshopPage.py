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
from src.workshop_origin import DEFAULT_ORIGIN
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
        # The native delegate must not paint a second, offset copy over WorkCard.
        assert page.list_widget.item(0).text() == "", page.list_widget.item(0).text()
        accessible = page.list_widget.item(0).data(Qt.ItemDataRole.AccessibleTextRole)
        assert "Helper One" in accessible and "v1.0.0" in accessible, accessible
        first_card = page.list_widget.itemWidget(page.list_widget.item(0))
        assert first_card.title_label.full_text() == "Helper One"
        assert len(page._cards) == 3, page._cards
        assert "共 3 件作品" in page.page_label.text(), page.page_label.text()
        assert "" in page._category_chips and "utility" in page._category_chips
        page._category_chips["utility"].click()
        assert page.list_widget.count() == 3
        page._category_chips[""].click()
        assert page.list_widget.count() == 3
        page._view_tabs["installed"].click()
        assert page.stack.currentIndex() == 1
        page._view_tabs["all"].click()
        assert page.stack.currentIndex() == 0
        assert page.wait_idle()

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

# No environment override: the built-in official service is used out of the box.
page = WorkshopPage(auto_refresh=False)
try:
    assert page.client is not None
    assert page.client.origin == DEFAULT_ORIGIN, page.client.origin
    assert page.origin_label.text().startswith("工坊服务："), page.origin_label.text()
    assert DEFAULT_ORIGIN in page.origin_label.text()
    assert page.refresh_button.isEnabled() is True
    assert page.view_box.currentData() == "all"
finally:
    page.deleteLater()
    app.processEvents()

# Explicit opt-out keeps the client offline; local import still works.
os.environ[ENV_ORIGIN] = "off"
page = WorkshopPage(auto_refresh=False)
try:
    assert page.client is None
    assert "已关闭工坊联网" in page.origin_label.text(), page.origin_label.text()
    assert page.refresh_button.isEnabled() is False
    assert page.refresh_catalog() is False
    assert page.status_label.property("workshopError") is True
    assert "已关闭工坊联网" in page.status_label.text(), page.status_label.text()
    assert page.find_share_code("SP-1") is False
    assert page.local_import_button.isEnabled() is True
finally:
    page.deleteLater()
    app.processEvents()
    os.environ.pop(ENV_ORIGIN, None)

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

# Local import still works without a service and stays manual.
os.environ[ENV_ORIGIN] = "off"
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
    os.environ.pop(ENV_ORIGIN, None)

# The origin is read from the explicit environment override, never a default.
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


CAPABILITIES_SCRIPT = COMMON + """\
import threading
from src import workshop_page as wp
from src.axis import model as axis_model
app = QApplication([])
origin = 'https://workshop.example.test'
capabilities = {'pairing': True, 'github_login': False}
class DelayedCapabilitiesClient(Client):
    def __init__(self):
        super().__init__(origin, transport=object(), app_version=APP)
        self.listing_gate = None
        self.listing_started = None
        self.meta_calls = 0
    def listing(self, tab='all'):
        if self.listing_gate is not None:
            self.listing_started.set()
            self.listing_gate.wait(timeout=10)
        return (), ''
    def meta(self):
        self.meta_calls += 1
        if capabilities is None:
            from src.workshop_client import TransportError
            raise TransportError('offline')
        return {'name': 'ok-spa-workshop', 'api': 1, 'capabilities': capabilities}
client = DelayedCapabilitiesClient()
opened = []
password_prompts = []
started_pairing = []
wp.QDesktopServices.openUrl = staticmethod(lambda url: opened.append(url.toString()) or True)
page = WorkshopPage(client=client, auto_refresh=False, axis_store=axis_model.Store(Path(tempfile.mkdtemp())))
page._prompt_login = lambda: password_prompts.append('password') or None
try:
    assert page.login_button.text() == '登录', page.login_button.text()
    assert page.controller.supports_pairing() is False
    original_start = page.start_browser_login
    def spy_start():
        started_pairing.append(True)
        return original_start()
    page.start_browser_login = spy_start
    page.login_button.click()
    assert page.wait_idle(15)
    assert page.login_button.text() == '使用 GitHub 登录', page.login_button.text()
    assert page.wait_idle(15)
    assert len(started_pairing) == 1 and len(opened) == 1, (started_pairing, opened)
    assert opened[0].startswith(origin + '/#pair='), opened
    challenge = opened[0].split('#pair=', 1)[1]
    assert '配对码 ' + challenge[:8].upper() in page.status_label.text(), page.status_label.text()
    assert password_prompts == [], password_prompts
    page._stop_pairing()

    # If the capability endpoint fails or the older service lacks pairing,
    # clicking again falls back to the password prompt without a second meta call.
    for caps in ({'auth': True}, None):
        capabilities = caps
        client.listing_gate = threading.Event()
        client.listing_started = threading.Event()
        page.controller.meta_info = {}
        page._update_account_view()
        page.refresh_catalog()
        assert client.listing_started.wait(timeout=5)
        before = len(opened)
        page.login_button.click()    # catalog is still pending
        assert page._busy is not None
        client.listing_gate.set()
        assert page.wait_idle(15)
        assert page.controller.meta_info == ({'name': 'ok-spa-workshop', 'api': 1, 'capabilities': caps} if caps else {})
        page.login_button.click()
        assert page.wait_idle(15)
        assert len(password_prompts) >= 1
        assert page._busy is None or page._busy[0] in ('detail', 'cover', 'comments')
        assert len(opened) == before, opened
        assert page.login_button.text() == '登录', page.login_button.text()
        password_prompts.clear()
        page._stop_pairing()
        # A manual retry after failure re-discovers capabilities; this success
        # enables pairing and starts it without another click.
        capabilities = {'pairing': True}
        page.controller.meta_info = {}
        page._capabilities_checked = False
        page.login_button.click()
        assert page.wait_idle(15)
        assert page.wait_idle(15)
        assert page.controller.supports_pairing() is True
        assert page.login_button.text() == '使用 GitHub 登录', page.login_button.text()
        assert opened[-1].startswith(origin + '/#pair='), opened
        page._stop_pairing()
finally:
    page.deleteLater()
    app.processEvents()
print('WORKSHOP LOGIN CAPABILITIES OK')
"""


CARD_HOVER_SCRIPT = COMMON + """\
from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QWidget
from ok.ui.qt.kit.theme import Theme, theme
from src.workshop_client import Work
from src.workshop_ui import CardHoverTip
app = QApplication([])
theme.install(app)
client = Client("https://workshop.example.test", transport=object(), app_version="dev")
client.meta = lambda: {"capabilities": {"pairing": False}}
client.listing = lambda **kwargs: ((), "")
page = WorkshopPage(client=client, auto_refresh=False)
page.resize(1160, 860)
page.show()
works = [Work(id=f"axis-{i}", number=i, revision=1, name="SP-1 灰姑娘队示例轴 " + "长标题" * 15,
              description="完整的简介展示长文本截断效果，鼠标悬停应显示全部文字，不能叠到卡片其他行或变成黑底。" * 4,
              kind="axis", schema=1, status="published", version="1.0.0", category="灰姑娘",
              author="author", tags=("灰姑娘",), downloads=1234567, likes=123456, rating=4.8,
              ratings=12, updated=1, minimum="1.0.0", sha256="", stars=0, notes="", reason="", size=100)
          for i in range(1, 4)]
page.controller.items = tuple(works)
page.controller.loaded = True
page._populate_list()
def settle():
    for _ in range(5):
        app.processEvents()
        page._relayout_cards()
        app.processEvents()
def hover(pos, typ):
    event = QMouseEvent(typ, QPointF(pos), QPointF(page.catalog_scroll.viewport().mapToGlobal(pos)),
                        Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
    app.sendEvent(page.catalog_scroll.viewport(), event)
try:
    settle()
    for row in range(page.list_widget.count()):
        entry = page.list_widget.item(row)
        card = page.list_widget.itemWidget(entry)
        work = entry.data(Qt.ItemDataRole.UserRole)
        # Regression: a non-empty item label is painted by the native delegate
        # independently of WorkCard, producing offset duplicate title/meta lines.
        assert entry.text() == "", entry.text()
        # Regression: the native item tooltip is painted as an opaque black
        # QTipLabel over CardHoverTip when hovering a card field or its button.
        assert entry.toolTip() == "", entry.toolTip()
        assert card.title_label.full_text() == work.name
        assert work.name in entry.data(Qt.ItemDataRole.AccessibleTextRole)
    # A local stylesheet on a scroll viewport makes Qt drop the primary Button
    # background fill for every card control beneath it (border/text only).
    assert page.catalog_scroll.viewport().styleSheet() == ""
    assert page.list_widget.viewport().styleSheet() == ""
    for viewport in (page.catalog_scroll.viewport(), page.list_widget.viewport()):
        assert page.eventFilter(viewport, QEvent(QEvent.Type.ToolTip)) is True
    for color in (Theme.DARK, Theme.LIGHT):
        theme.set_theme(color)
        page._apply_theme()
        settle()
        for width, height in ((1160, 860), (880, 700), (520, 520), (350, 540), (1160, 860)):
            page.resize(width, height)
            settle()
            cards = list(page._cards.values())
            for card in cards:
                # The frame paints the rounded border; its inset canvas owns the content coordinates.
                card_rect = card._canvas.rect()
                content = [card.cover, card.body, *card.body.findChildren(QWidget)]
                for label in content:
                    rect = label.mapTo(card._canvas, QPoint(0, 0))
                    assert card_rect.contains(rect) and card_rect.contains(rect + QPoint(label.width() - 1, label.height() - 1)), (width, label.objectName(), label.geometry().getRect(), card.size())
                for label in card._elided_labels:
                    assert len(label.text().splitlines()) <= label._max_lines, (label.objectName(), label.text())
                    assert label.geometry().height() >= label.fontMetrics().lineSpacing() * len(label.text().splitlines()), (label.objectName(), label.geometry(), label.text())
                    assert label.has_overflow() == bool(label.toolTip() == "" and label.full_text() != label.text())
                assert card.action_button.variant == "primary", (color.value, card.action_button.text())
                shot = card.action_button.grab().toImage()
                accent = theme.accent().name()
                fill = sum(
                    1 for y in range(shot.height()) for x in range(shot.width())
                    if shot.pixelColor(x, y).alpha() == 255
                    and shot.pixelColor(x, y).name() == accent
                )
                assert fill > 500, (color.value, width, card.action_button.text(), fill)
            bar = page.catalog_scroll.verticalScrollBar()
            if height == 520 and width == 520:
                assert bar.maximum() > 0, "narrow viewport must scroll its third row"
                bar.setValue(bar.maximum())
                app.processEvents()
                last = page.list_widget.itemWidget(page.list_widget.item(page.list_widget.count() - 1))
                outer = page.catalog_scroll.viewport()
                visible_rect = QRect(last.mapTo(outer, QPoint(0, 0)), last.size())
                assert outer.rect().contains(visible_rect.bottomLeft())
                assert bar.maximum() == max(0, page.list_widget.height() - outer.height()), (bar.maximum(), page.list_widget.height(), outer.height())
                # Test the actual hit target against the outer clip boundary.
                footer = last.action_button
                center = footer.mapTo(outer, QPoint(footer.width() // 2, footer.height() // 2))
                assert outer.rect().contains(center), (color.value, bar.value(), bar.maximum(), outer.size(), visible_rect)
                assert page.list_widget.childAt(page.list_widget.mapFrom(outer, center)) is footer, (color.value, bar.value(), bar.maximum(), outer.size(), center)
        bar = page.catalog_scroll.verticalScrollBar()
        bar.setValue(0)
        settle()
        card = page._cards[(1, 1)]
        desc = card.desc_label
        assert desc.has_overflow() and card.title_label.has_overflow()
        meta = card.meta_label
        action = card.action_button
        assert meta.mapTo(card, QPoint(0, 0)).y() + meta.height() <= desc.mapTo(card, QPoint(0, 0)).y(), (meta.geometry(), desc.geometry())
        assert desc.mapTo(card, QPoint(0, 0)).y() + desc.height() <= action.mapTo(card, QPoint(0, 0)).y(), (desc.geometry(), action.geometry())
        assert action.mapTo(card, QPoint(action.width() - 1, action.height() - 1)).x() < card.width(), action.geometry()
        assert page.catalog_scroll.widget() is page.list_widget  # QAbstractScrollArea stores the widget, covering QListWidget with a native viewport.
        tip = page.catalog_tip
        assert isinstance(tip, CardHoverTip) and tip.isHidden()
        viewport = page.catalog_scroll.viewport()
        for label in card._elided_labels:
            if not label.has_overflow():
                at = label.mapTo(viewport, label.rect().center())
                hover(at, QEvent.Type.MouseMove)
                app.processEvents()
                assert tip.isHidden(), label.objectName()
        pos = desc.mapTo(viewport, desc.rect().center())
        assert page.list_widget.childAt(page.list_widget.mapFrom(viewport, pos)) is desc
        hover(pos, QEvent.Type.MouseMove)
        app.processEvents()
        assert tip.isVisible() and not tip.isHidden() and tip.source() is desc
        assert tip.text() == desc.full_text() and len(tip.text()) > len(desc.text())
        assert not [w for w in (tip, *tip.findChildren(QWidget)) if w.metaObject().className() == "QTipLabel" and w.isVisible()]
        assert desc.toolTip() == "" and card.action_button.toolTip() == ""
        assert card.rect().contains(card.action_button.geometry())
        assert card._canvas.rect().contains(card.action_button.geometry())
        img = tip.grab().toImage()
        bg = img.pixelColor(3, 3).name()
        assert bg == theme.color("surface_alt").name(), (color.value, bg)
        bands = [img.pixelColor(x, y).name() for y in range(img.height()) for x in range(img.width())]
        assert theme.color("text").name() in bands and bg != "#000000", (color.value, bg, len(set(bands)))
        assert tip.geometry().right() < viewport.width() and tip.geometry().bottom() < viewport.height()
        hover(QPoint(viewport.width() - 1, viewport.height() - 1), QEvent.Type.MouseMove)
        app.processEvents()
        assert tip.isHidden()
        hover(pos, QEvent.Type.MouseMove)
        app.processEvents()
        assert tip.isVisible()
        hover(pos, QEvent.Type.Leave)
        app.processEvents()
        assert tip.isHidden()
    print("WORKSHOP CARD HOVER OK")
finally:
    page.deleteLater()
    app.processEvents()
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

    def test_card_text_and_hover_follow_light_dark_theme(self):
        result = run_script(CARD_HOVER_SCRIPT)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("WORKSHOP CARD HOVER OK", result.stdout)

    def test_login_discovers_pairing_after_delayed_catalog_or_meta(self):
        result = run_script(CAPABILITIES_SCRIPT)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("WORKSHOP LOGIN CAPABILITIES OK", result.stdout)

    def test_unconfigured_invalid_origin_and_local_import_offscreen(self):
        result = run_script(BOUNDARY_SCRIPT)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("WORKSHOP PAGE BOUNDARY OK", result.stdout)


if __name__ == "__main__":
    unittest.main()
