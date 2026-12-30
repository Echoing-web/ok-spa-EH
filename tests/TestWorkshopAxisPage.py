"""Offscreen UI tests for workshop axis data works (N3b).

Qt runs in a child process with ``QT_QPA_PLATFORM=offscreen`` (same reason as
the workshop page tests).  Every download comes from the loopback mock on a
random port; the Axis store is a temporary folder.  Nothing logs in, writes to
production, runs a downloaded work or sends game input.
"""

import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SCRIPT = """\
import json, os, sys, tempfile, time
from pathlib import Path
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QPushButton, QTextBrowser
from ok.ui.qt.common.config import Language, cfg
from src.axis import model
from src.axis.page import AxisPage
from src.workshop_client import Client
from src.workshop_install import WorkshopInstaller
from src.workshop_mock import MockWorkshopService, axis_blob, plugin_archive, work_row
from src.workshop_page import WorkshopPage

cfg.language = Language.CHINESE_SIMPLIFIED
APP = "1.1.0"
TEXT = "\\n".join([
    "名称: 演示轴",
    "队伍: 灰姑娘, 汀思黎, 馨西亚二世, 库拉蒂",
    "[启动]",
    "库拉蒂 绝技?, 技能",
    "+馨西亚二世 绝技?, 技能",
    "[循环]",
    "灰姑娘 技能?, 普攻 2.5秒, 绝技?",
    "库拉蒂 绝技?, 技能?",
]) + "\\n"
OTHER = "\\n".join([
    "名称: 演示轴",
    "队伍: 灰姑娘",
    "[循环]",
    "灰姑娘 技能",
]) + "\\n"

app = QApplication([])
svc = MockWorkshopService().start()
pages = []
try:
    works = Path(tempfile.mkdtemp())
    base = works / "ok_import"
    base.mkdir()
    helper = plugin_archive("helper", "1.0.0")
    svc.add(work_row(1, "helper", "1.0.0", helper, revision=10, title="Helper One", updated=100), helper)
    axis_text = axis_blob(TEXT)
    svc.add(work_row(21, "demo-axes", "1.0.0", axis_text, revision=210, title="演示轴",
                     kind="axis", schema=1, updated=200), axis_text)
    svc.add(work_row(22, "gone-axes", "1.0.0", axis_text, revision=220, title="Gone Axis",
                     kind="axis", schema=1, status="withdrawn", updated=150), axis_text)
    svc.add(work_row(23, "future-axes", "1.0.0", axis_text, revision=230, title="Future Axis",
                     kind="axis", schema=1, minimum="9.0.0", updated=140), axis_text)
    task_blob = axis_blob(TEXT, kind="task")
    svc.add(work_row(24, "task-work", "1.0.0", task_blob, revision=240, title="Task Work",
                     kind="task", schema=1, updated=130), task_blob)

    store = model.Store(works / "axes")
    store.save(model.parse(OTHER))
    store.use("演示轴")
    axis_page = AxisPage(store=store)
    pages.append(axis_page)
    assert axis_page.current == "演示轴", axis_page.current
    assert axis_page.pick.count() == 1, axis_page.pick.count()
    other_store = model.Store(works / "other_axes")
    other_store.save(model.parse(OTHER))
    other_page = AxisPage(store=other_store)
    pages.append(other_page)
    assert other_page.pick.count() == 1

    client = Client(svc.origin, app_version=APP)
    installer = WorkshopInstaller(svc.origin, import_base=base, app_version=APP)
    page = WorkshopPage(client=client, installer=installer, auto_refresh=False, axis_store=store)
    pages.append(page)
    try:
        def select(work_id):
            for row in range(page.list_widget.count()):
                if page.list_widget.item(row).data(Qt.ItemDataRole.UserRole).id == work_id:
                    page.list_widget.setCurrentRow(row)
                    return True
            return False

        assert page.refresh_catalog() is True
        assert page.wait_idle()
        # Withdrawn works are not offered in the catalog listing; the other
        # four rows (plugin, axis, incompatible axis, unknown type) are.
        assert page.list_widget.count() == 4, page.list_widget.count()

        # --- plugin rows keep their original install behaviour -----------
        assert select("helper")
        assert page.install_button.text() == "安装", page.install_button.text()
        assert page.install_button.isEnabled() is True
        assert page.preview_button.isEnabled() is False
        assert "类型：插件" in page.detail_view.toPlainText()

        # --- axis row: read-only data, never installable as a plugin -----
        assert select("demo-axes")
        axis_work = page._current_work
        assert axis_work.id == "demo-axes"
        assert page.preview_button.text() == "只读预览", page.preview_button.text()
        assert page.preview_button.isEnabled() is True
        assert page.install_button.text() == "下载到打轴", page.install_button.text()
        assert page.install_button.isEnabled() is True
        detail = page.detail_view.toPlainText()
        assert "类型：战斗轴（只读数据）" in detail, detail
        assert all(page.list_widget.item(i).text() == "" for i in range(page.list_widget.count()))
        cards = [page.list_widget.itemWidget(page.list_widget.item(i))
                 for i in range(page.list_widget.count())]
        demo_row = next(i for i, card in enumerate(cards) if card.title_label.full_text() == "演示轴")
        demo_card = cards[demo_row]
        assert demo_card.action_button.text() == "下载到打轴"
        demo_details = page.list_widget.item(demo_row).data(Qt.ItemDataRole.AccessibleTextRole)
        assert "战斗轴数据" in demo_details and "战斗轴（只读数据）" in demo_details, demo_details
        # The install path refuses data works and nothing is written.
        assert page.install_work(axis_work) is False
        assert sorted(p.name for p in base.iterdir()) == [], sorted(p.name for p in base.iterdir())

        # --- real read-only preview dialog; Close saves nothing ----------
        seen = {"opened": False, "closed": False}
        before_names = store.names()
        before_using = (store.folder / model.Store.USING).read_text("utf-8")
        before_old = (store.folder / "演示轴.axis").read_text("utf-8")

        def close_dialog():
            if seen["closed"]:
                return
            dialog = QApplication.activeModalWidget()
            if dialog is None:
                QTimer.singleShot(20, close_dialog)
                return
            seen["opened"] = True
            assert dialog.windowTitle().startswith("只读预览：演示轴"), dialog.windowTitle()
            browser = dialog.findChild(QTextBrowser, "workshopPreviewText")
            save_button = dialog.findChild(QPushButton, "workshopPreviewSave")
            close_button = dialog.findChild(QPushButton, "workshopPreviewClose")
            assert browser is not None and save_button is not None and close_button is not None
            assert browser.isReadOnly() is True
            assert browser.openLinks() is False
            assert browser.openExternalLinks() is False
            body = browser.toPlainText()
            assert "—— 只读预览（不会执行、不会发送键鼠）——" in body, body
            assert "战斗轴「演示轴」" in body, body
            assert "连点左键 2.5 秒 · 普攻" in body, body
            assert "类型：战斗轴（只读数据）" in body, body
            assert save_button.isEnabled() is True
            seen["closed"] = True
            dialog.reject()

        QTimer.singleShot(0, close_dialog)
        page._ask = lambda title, text: (_ for _ in ()).throw(AssertionError("ask must not show on Close"))
        page.preview_button.click()
        assert page.wait_idle(20)
        assert seen["opened"] and seen["closed"], seen
        assert "已显示只读预览；未保存任何轴。" in page.status_label.text(), page.status_label.text()
        assert store.names() == before_names, store.names()
        assert (store.folder / model.Store.USING).read_text("utf-8") == before_using
        assert (store.folder / "演示轴.axis").read_text("utf-8") == before_old
        assert page.preview_button.isEnabled() is True

        # --- preview then save: confirmation is required -----------------
        asked = []
        page._show_preview_dialog = lambda work, text: True
        page._ask = lambda title, text: (asked.append((title, text)) or False)
        page.preview_button.click()
        assert page.wait_idle(20)
        assert len(asked) == 1, asked
        assert asked[0][0] == "另存战斗轴", asked[0]
        assert "已有同名轴会自动改名，不会覆盖" in asked[0][1], asked[0][1]
        assert "不会开始战斗或发送键鼠" in asked[0][1], asked[0][1]
        assert "已取消另存；没有改动任何轴。" in page.status_label.text(), page.status_label.text()
        assert store.names() == before_names, store.names()
        assert (store.folder / model.Store.USING).read_text("utf-8") == before_using
        assert (store.folder / "演示轴.axis").read_text("utf-8") == before_old

        # --- confirmed save: new entry, no overwrite, active untouched ---
        page._ask = lambda title, text: True
        page.preview_button.click()
        assert page.wait_idle(20)
        assert store.names() == ["演示轴", "演示轴 2"], store.names()
        assert (store.folder / model.Store.USING).read_text("utf-8") == before_using
        assert (store.folder / "演示轴.axis").read_text("utf-8") == before_old
        saved = store.load("演示轴 2")
        assert len(saved.steps) == 13, len(saved.steps)
        status = page.status_label.text()
        assert "已另存为「演示轴 2」" in status, status
        assert "正在使用的轴没有改动" in status, status
        assert page.status_label.property("workshopError") in (None, False)
        assert store.using() == "演示轴"
        # The open Axis page on the same folder shows the new entry and keeps
        # the axis the user was editing; another folder's page is not reloaded.
        assert axis_page.pick.count() == 2, axis_page.pick.count()
        assert axis_page.pick.findText("演示轴 2") >= 0
        assert axis_page.current == "演示轴", axis_page.current
        assert other_page.pick.count() == 1, other_page.pick.count()
        assert sorted(p.name for p in base.iterdir()) == [], sorted(p.name for p in base.iterdir())

        # --- the action button saves through the same confirmation gate --
        page._ask = lambda title, text: (asked.append((title, text)) or False)
        page.install_button.click()
        assert page.wait_idle(20)
        assert len(asked) == 2 and store.names() == ["演示轴", "演示轴 2"], asked
        assert "已取消另存；没有改动任何轴。" in page.status_label.text(), page.status_label.text()

        # --- a tampered download is reported and saves nothing -----------
        good = svc.blobs[210]
        svc.blobs[210] = good[:-1] + bytes([good[-1] ^ 1])
        page.preview_button.click()
        assert page.wait_idle(20)
        text = page.status_label.text()
        assert "预览失败" in text and "工坊数据大小或摘要不符" in text, text
        assert page.status_label.property("workshopError") is True
        assert store.names() == ["演示轴", "演示轴 2"], store.names()
        svc.blobs[210] = good

        # --- incompatible and unknown types stay disabled ----------------
        for work_id, label in (("future-axes", "需要助手 v9.0.0 或更高"),
                               ("task-work", "暂不支持该作品类型")):
            assert select(work_id) is True, work_id
            actual = page.install_button.text()
            assert actual == label, (work_id, actual)
            assert page.install_button.isEnabled() is False, work_id
            assert page.preview_button.isEnabled() is False, work_id
        assert select("future-axes")
        assert "最低助手版本：v9.0.0" in page.detail_view.toPlainText(), page.detail_view.toPlainText()
        assert select("task-work")
        assert "task/1" in page.detail_view.toPlainText(), page.detail_view.toPlainText()
        assert not (base / "task-work").exists()
        # --- a withdrawn axis (e.g. opened from an old record) stays disabled
        withdrawn = client.detail(22)[0]
        assert withdrawn.id == "gone-axes" and withdrawn.status == "withdrawn"
        page._current_work = withdrawn
        page._show_detail(withdrawn)
        page._update_buttons()
        assert page.install_button.text() == "已下架", page.install_button.text()
        assert page.install_button.isEnabled() is False
        assert page.preview_button.isEnabled() is False
        assert page.preview_work(withdrawn) is False
        assert page.save_axis_work(withdrawn) is False
        assert page.install_work(withdrawn) is False
        assert store.names() == ["演示轴", "演示轴 2"], store.names()
        assert sorted(p.name for p in base.iterdir()) == [], sorted(p.name for p in base.iterdir())

        # --- Axis page hands its current axis to the Workshop share flow --
        seen_share = {}
        page.share_axis_text = lambda text, name="": (seen_share.update(text=text, name=name) or True)
        axis_page.axis = model.parse(TEXT)
        axis_page.current = "演示轴"
        assert axis_page.share_to_workshop() is True, axis_page.message
        assert seen_share.get("name") == "演示轴", seen_share
        assert "灰姑娘" in seen_share.get("text", ""), seen_share
    finally:
        page.deleteLater()
        app.processEvents()
finally:
    for widget in pages:
        widget.deleteLater()
    app.processEvents()
    svc.stop()
print("WORKSHOP AXIS PAGE OK")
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


class WorkshopAxisPageOffscreenTest(unittest.TestCase):
    def test_preview_and_save_axis_offscreen(self):
        result = run_script(SCRIPT)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("WORKSHOP AXIS PAGE OK", result.stdout)


if __name__ == "__main__":
    unittest.main()
