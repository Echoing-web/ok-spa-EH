"""Offscreen UI test for workshop accounts, community actions and submissions.

Runs Qt in a child process with ``QT_QPA_PLATFORM=offscreen``; the workshop
service is the real standalone loopback server backed by a temporary SQLite
database.  No real network, credentials, ``ok_import`` folder or game input is
used.
"""

import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SCRIPT = r"""
import base64, json, os, sys, tempfile
from pathlib import Path
from PySide6.QtWidgets import QApplication
from ok.ui.qt.common.config import Language, cfg
from src.axis import model as axis_model
from src.workshop_client import Client
from src.workshop_install import WorkshopInstaller
from src.workshop_mock import plugin_archive
from src.workshop_page import WorkshopPage, _SubmitDialog
from workshop_server.http_api import WorkshopServer

cfg.language = Language.CHINESE_SIMPLIFIED
APP = "1.0.3"
app = QApplication([])
works = Path(tempfile.mkdtemp())
base = works / "ok_import"
base.mkdir()
srv = WorkshopServer(works / "workshop.db", admin_token="admin-secret").start()
try:
    admin = srv.store.create_user("admin", "adminpass1", role="admin")
    alice = srv.store.create_user("alice", "password123")
    blob = plugin_archive("helper", "1.0.0")
    meta = {
        "kind": "plugin", "schema": 1, "slug": "helper", "title": "Helper One",
        "description": "Test plugin", "category": "utility", "version": "1.0.0",
        "minimum": "1.0.0", "tags": ["utility"], "license": "AGPL-3.0-or-later",
        "content_base64": base64.b64encode(blob).decode("ascii"),
    }
    row = srv.store.create_submission(alice, meta)
    srv.store.review_work(admin, row["id"], row["revision"], "publish")

    client = Client(srv.origin, app_version=APP, credentials_dir=works / "cred")
    installer = WorkshopInstaller(srv.origin, import_base=base, app_version=APP)
    page = WorkshopPage(
        client=client, installer=installer, auto_refresh=False,
        axis_store=axis_model.Store(works / "axes"),
    )
    try:
        assert page.refresh_catalog() is True
        assert page.wait_idle()
        assert page.list_widget.count() == 1, page.list_widget.count()
        assert "服务 v" in page.origin_label.text(), page.origin_label.text()
        assert "未登录" in page.account_label.text(), page.account_label.text()
        page.list_widget.setCurrentRow(0)
        work = page._current_work
        assert work is not None and work.id == "helper"
        assert "许可证：AGPL-3.0-or-later" in page.detail_view.toPlainText()
        assert page.login_button.isEnabled() and page.submit_button.isEnabled()
        assert page.logout_button.isEnabled() is False

        # Signed-out write actions explain the requirement and send no request.
        assert page._toggle_vote("like") is False
        assert "请先登录" in page.status_label.text(), page.status_label.text()
        page.comment_edit.setText("hello")
        assert page.post_comment() is False
        assert "请先登录" in page.status_label.text(), page.status_label.text()
        assert page.like_button.text() == "点赞 (0)", page.like_button.text()

        # Sign in through the prompt; the session persists in the temp store.
        page._prompt_login = lambda: ("alice", "password123", False)
        page.login_button.click()
        assert page.wait_idle(15)
        assert "已登录工坊账号：@alice" in page.account_label.text(), page.account_label.text()
        assert page.logout_button.isEnabled()
        assert client.is_authenticated and client.token_persisted

        # Like / favorite / subscribe / rate update the work in place.
        page.like_button.click()
        assert page.wait_idle(15)
        assert page.like_button.text() == "已点赞 (1)", page.like_button.text()
        assert page._current_work.liked and page._current_work.likes == 1
        assert "点赞：1" in page.detail_view.toPlainText()
        page.save_button.click()
        assert page.wait_idle(15)
        assert page.save_button.text() == "已收藏", page.save_button.text()
        page.follow_button.click()
        assert page.wait_idle(15)
        assert page.follow_button.text() == "已订阅", page.follow_button.text()
        page._prompt_rating = lambda work: 5
        page.rate_button.click()
        assert page.wait_idle(15)
        assert page.rate_button.text() == "我的评分：5", page.rate_button.text()
        assert page._current_work.rating == 5.0
        assert len(client.collections("save")) == 1

        # Comments: load, post, select, delete own comment.
        page.comment_refresh_button.click()
        assert page.wait_idle(15)
        assert "已加载评论（0 条）" in page.status_label.text(), page.status_label.text()
        assert "暂无评论" in page.comments_list.item(0).text()
        page.comment_edit.setText(" hello community ")
        page.comment_post_button.click()
        assert page.wait_idle(15)
        assert "评论已发布" in page.status_label.text(), page.status_label.text()
        assert page.comment_edit.text() == ""
        assert page.comments_list.count() == 1, page.comments_list.count()
        comment_text = page.comments_list.item(0).text()
        assert "alice" in comment_text and "hello community" in comment_text, comment_text
        page.comments_list.setCurrentRow(0)
        assert page.comment_delete_button.isEnabled() is True
        page._ask = lambda title, text: True
        page.comment_delete_button.click()
        assert page.wait_idle(15)
        assert "评论已删除" in page.status_label.text(), page.status_label.text()
        assert page.comments_list.count() == 1
        assert "暂无评论" in page.comments_list.item(0).text()

        # Author profile dialog uses the public author endpoint.
        seen = {}
        page._show_author_dialog = lambda profile: seen.update(
            login=profile.login, published=profile.published_count, works=profile.works_count,
        )
        page.author_button.click()
        assert page.wait_idle(15)
        assert seen.get("login") == "alice" and seen.get("published") == 1, seen

        # Submit an axis JSON file; it enters review and does not appear publicly yet.
        axis_path = works / "axis.json"
        axis_text = "名称: 社区轴\n队伍: 灰姑娘\n[循环]\n灰姑娘 技能\n"
        axis_path.write_text(json.dumps(
            {"kind": "axis", "schema": 1, "data": {"text": axis_text}},
            ensure_ascii=False,
        ), encoding="utf-8")
        submit_meta = {
            "kind": "axis", "schema": 1, "slug": "", "title": "社区轴",
            "description": "Submitted from the page", "category": "axis",
            "version": "1.0.0", "minimum": "1.0.0", "tags": ["axis"],
            "license": "AGPL-3.0-or-later",
        }
        page._prompt_submit = lambda: (submit_meta, str(axis_path))
        page._ask = lambda title, text: True
        page.submit_button.click()
        assert page.wait_idle(20)
        status = page.status_label.text()
        assert "已提交" in status and "审核中" in status, status
        mine = client.my_works()
        assert any(item.id.startswith("axis-") and item.status == "pending" for item in mine), mine
        assert len(client.listing()[0]) == 1
        assert page.submit_path({"kind": "plugin", "schema": 1, "title": "x"},
                                str(works / "missing.zip")) is False
        assert "无法读取投稿文件" in page.status_label.text(), page.status_label.text()

        # The metadata dialog produces strict metadata and parses both comma forms.
        dialog = _SubmitDialog(page, str(axis_path))
        dialog.title_edit.setText("对话框标题")
        dialog.description_edit.setPlainText("说明")
        dialog.tags_edit.setText("a, b，c")
        metadata = dialog.metadata()
        assert metadata["kind"] == "axis", metadata
        assert metadata["title"] == "对话框标题", metadata
        assert metadata["tags"] == ["a", "b", "c"], metadata
        dialog.deleteLater()

        # Logout clears local state; even offline logout succeeds locally.
        page.logout_button.click()
        assert page.wait_idle(15)
        assert "未登录" in page.account_label.text(), page.account_label.text()
        assert client.token == ""

        srv.stop()
        page.logout_button.click()
        assert page.wait_idle(15)
        assert "未登录" in page.account_label.text()
        before = list(page.controller.items)
        assert page.refresh_catalog() is True
        assert page.wait_idle(15)
        assert page.controller.items == tuple(before)
        assert "已保留上次加载的目录" in page.status_label.text(), page.status_label.text()
        assert not (works / "IMPORTED.marker").exists()
    finally:
        page.deleteLater()
        app.processEvents()
finally:
    srv.stop()
print("WORKSHOP COMMUNITY PAGE OK")
"""


def run_script() -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("OK_SPA_WORKSHOP_URL", None)
    return subprocess.run(
        [sys.executable, "-X", "utf8", "-c", SCRIPT],
        cwd=ROOT, env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=180,
    )


class WorkshopCommunityPageTest(unittest.TestCase):
    def test_account_community_submission_and_offline_offscreen(self):
        result = run_script()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("WORKSHOP COMMUNITY PAGE OK", result.stdout)


if __name__ == "__main__":
    unittest.main()
