"""End-to-end tests for the standalone workshop service and community client.

Everything runs against a loopback ``WorkshopServer`` with a temporary SQLite
database; no real production service, external network, credentials or user
configuration is touched.  Qt UI tests live in ``TestWorkshopCommunityPage``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path

import requests

from src import workshop_axis
from src.workshop_client import (
    AuthError,
    Client,
    ConflictError,
    ForbiddenError,
    HttpResponse,
    IntegrityError,
    NotFoundError,
    ProtocolError,
    RateLimitError,
    ResponseTooLarge,
    TransportError,
    UnavailableError,
    ValidationError,
    WorkshopError,
)
from src.workshop_credentials import TokenStore, TokenStoreError
from src.workshop_mock import axis_blob, plugin_archive
from workshop_server.__main__ import main as cli_main
from workshop_server.errors import ServiceError
from workshop_server.http_api import WorkshopServer
from workshop_server.security import RateLimiter
from workshop_server.store import WorkshopStore

APP = "1.0.3"
PNG = b"\x89PNG\r\n\x1a\n" + b"fake-image-bytes"
AXIS_TEXT = "\n".join([
    "名称: 测试轴",
    "队伍: 灰姑娘, 库拉蒂",
    "[启动]",
    "库拉蒂 技能",
    "[循环]",
    "灰姑娘 技能, 普攻 2秒",
]) + "\n"


def plugin_meta(plugin_id: str, version: str = "1.0.0", **overrides) -> dict:
    meta = {
        "kind": "plugin",
        "schema": 1,
        "slug": plugin_id,
        "title": f"{plugin_id} title",
        "description": "Test plugin description",
        "category": "utility",
        "version": version,
        "minimum": "1.0.0",
        "tags": ["utility"],
        "notes": "Initial release",
        "license": "AGPL-3.0-or-later",
    }
    meta.update(overrides)
    return meta


class WorkshopServiceCase(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.tmp = Path(self._temp.name)
        self.clock = [1_700_000_000.0]
        self.server = self.start_server(
            self.tmp / "workshop.db", admin_token="admin-secret",
            rate_limits={"submit": (1000, 3600.0), "comment": (1000, 60.0)},
        )
        self.store = self.server.store
        self.admin = self.store.create_user("admin", "adminpass1", role="admin")
        self.alice = self.store.create_user("alice", "password123")
        self.bob = self.store.create_user("bob", "password456")

    def start_server(self, path, *, admin_token="admin-secret", clock=None, **kwargs):
        server = WorkshopServer(
            path, admin_token=admin_token, clock=clock or (lambda: self.clock[0]), **kwargs,
        )
        server.start()
        self.addCleanup(server.stop)
        return server

    def login_client(self, username="alice", password="password123", *,
                     folder_name=None, server=None, app_version=APP):
        target = server or self.server
        client = Client(
            target.origin, app_version=app_version,
            credentials_dir=self.tmp / (folder_name or f"cred-{username}"),
        )
        client.login(username, password)
        return client

    def submit_plugin(self, client, plugin_id="helper", version="1.0.0", *,
                      meta=None, blob=None, **overrides):
        blob = plugin_archive(plugin_id, version) if blob is None else blob
        payload = plugin_meta(plugin_id, version, **overrides)
        if meta:
            payload.update(meta)
        return client.submit(payload, blob), blob

    def publish(self, number, revision, *, token="admin-secret"):
        response = requests.post(
            f"{self.server.origin}/api/v1/admin/works/{number}/review",
            headers={"X-Admin-Token": token, "Content-Type": "application/json"},
            json={"revision": revision, "action": "publish"}, timeout=5,
        )
        self.assertEqual(200, response.status_code, response.text)
        return response.json()["work"]

    def publish_plugin(self, plugin_id="helper", version="1.0.0", client=None, **overrides):
        client = client or self.login_client()
        work, blob = self.submit_plugin(client, plugin_id, version, **overrides)
        self.publish(work.number, work.revision)
        return client, work, blob

    # -- auth and credential safety ---------------------------------------
    def test_auth_sessions_roles_and_secret_storage(self):
        client = self.login_client()
        self.assertTrue(client.is_authenticated)
        self.assertEqual("alice", client.me()["login"])
        self.assertEqual("user", client.me()["role"])
        token = client.token
        self.assertEqual(64, len(token))
        self.assertTrue(client.token_persisted)

        # Passwords are hashed and session tokens are stored only as digests.
        with sqlite3.connect(self.server.db_path) as conn:
            password_hash, password_salt = conn.execute(
                "SELECT password_hash, password_salt FROM users WHERE login = 'alice'",
            ).fetchone()
            stored_tokens = [row[0] for row in conn.execute("SELECT token_hash FROM sessions")]
        conn.close()
        self.assertNotEqual("password123", password_hash)
        self.assertEqual(64, len(password_hash))
        self.assertNotEqual("password123", password_salt)
        self.assertNotIn(token, stored_tokens)
        self.assertTrue(all(len(item) == 64 for item in stored_tokens))

        # Reopening the credential store loads the same session.
        reloaded = Client(
            self.server.origin, app_version=APP, credentials_dir=self.tmp / "cred-alice",
        )
        self.assertEqual(token, reloaded.token)
        self.assertEqual("alice", reloaded.me()["login"])

        # The credential filename is a hash, never the origin or token.
        credential_file = self.tmp / "cred-alice" / (
            __import__("hashlib").sha256(self.server.origin.encode()).hexdigest()[:20] + ".bin"
        )
        self.assertTrue(credential_file.is_file())
        self.assertNotIn("alice", credential_file.name)
        if os.name == "nt":
            self.assertNotIn(token.encode("ascii"), credential_file.read_bytes())

        result = client.logout()
        self.assertTrue(result["ok"])
        self.assertTrue(result["remote"])
        self.assertFalse(client.is_authenticated)
        self.assertFalse((client._credentials).path.exists())
        with self.assertRaises(AuthError):
            client.me()
        with self.assertRaises(AuthError):
            Client(self.server.origin, app_version=APP, token=token).me()

        # Wrong credentials and duplicate accounts fail with classified errors.
        other = Client(self.server.origin, app_version=APP, credentials_dir=self.tmp / "cred-x")
        with self.assertRaises(AuthError):
            other.login("alice", "wrong-password")
        with self.assertRaises(ConflictError):
            other.register("alice", "anotherpass1")
        with self.assertRaises(ValidationError):
            other.register("bad name", "password123")
        with self.assertRaises(ValidationError):
            other.register("carol", "short")
        self.assertEqual("carol", other.register("carol", "password123")["login"])
        self.assertTrue(other.is_authenticated)

        # Roles: a normal account cannot call admin endpoints; an admin session can.
        alice_client = self.login_client(folder_name="cred-alice-admincheck")
        response = requests.get(
            f"{self.server.origin}/api/v1/admin/reports", headers={"Authorization": "Bearer " + alice_client.token},
            timeout=5,
        )
        self.assertEqual(403, response.status_code)
        self.assertEqual("forbidden", response.json()["error"])
        admin_client = self.login_client("admin", "adminpass1", folder_name="cred-admin")
        self.assertEqual("admin", admin_client.me()["role"])

        # Disabled registration is refused.
        locked = self.start_server(self.tmp / "locked.db", allow_register=False)
        locked.store.create_user("existing", "password123")
        locked_client = Client(locked.origin, app_version=APP, credentials_dir=self.tmp / "cred-locked")
        with self.assertRaises(ForbiddenError):
            locked_client.register("newuser", "password123")
        locked_client.login("existing", "password123")
        self.assertTrue(locked_client.is_authenticated)

        # Invalid credentials or expired sessions do not authenticate.
        expired = self.store.authenticate(token, now=2_000_000_000)
        self.assertIsNone(expired)

    def test_password_change_and_logout_clear_sessions(self):
        client = self.login_client()
        token = client.token
        self.store.set_password("alice", "newpassword1")
        with self.assertRaises(AuthError):
            Client(self.server.origin, app_version=APP, token=token).me()
        with self.assertRaises(AuthError):
            Client(self.server.origin, app_version=APP).login("alice", "password123")

    # -- submissions, versions, review and downloads ----------------------
    def test_submission_review_versions_and_download(self):
        alice = self.login_client()
        work, blob = self.submit_plugin(alice, "helper", "1.0.0", meta={"slug": ""},
                                        license="MIT")
        self.assertEqual("helper", work.id)
        self.assertEqual("pending", work.status)
        self.assertEqual("MIT", work.license)
        self.assertEqual("SP-1", work.code)
        self.assertEqual("1.0.0", work.version)

        public = Client(self.server.origin, app_version=APP, credentials_dir=self.tmp / "cred-pub")
        self.assertEqual((), public.listing()[0])
        with self.assertRaises(NotFoundError):
            public.detail(work.number)
        with self.assertRaises(NotFoundError):
            public.by_code("SP-1")
        self.assertEqual(404, requests.get(
            f"{self.server.origin}/api/v1/download/{work.revision}", timeout=5,
        ).status_code)
        self.assertEqual([1], [item.revision for item in alice.my_works()])
        default_license, _ = self.submit_plugin(alice, "helper2")
        self.assertEqual("AGPL-3.0-or-later", default_license.license)

        # A pending version blocks another submission for the same work.
        with self.assertRaises(ConflictError):
            self.submit_plugin(alice, "helper", "1.1.0")

        self.publish(work.number, work.revision)
        items, _login = public.listing()
        self.assertEqual(["helper"], [item.id for item in items])
        self.assertEqual("MIT", items[0].license)
        detail = public.detail(work.number)
        self.assertEqual(1, len(detail))
        raw = requests.get(f"{self.server.origin}/api/v1/download/{work.revision}", timeout=5)
        self.assertEqual(200, raw.status_code)
        self.assertEqual(blob, raw.content)
        prepared = public.prepare(items[0])
        try:
            self.assertEqual(blob, Path(prepared.path).read_bytes())
            self.assertEqual("helper", prepared.manifest["file_name"])
            self.assertEqual(self.server.origin, prepared.source["workshop"])
        finally:
            prepared.close()
        self.assertEqual(2, public.by_code("SP-1").downloads)

        # A higher version by the same author is accepted; lower/equal or foreign authors are not.
        v2, _ = self.submit_plugin(alice, "helper", "1.1.0", notes="Second release")
        self.assertEqual(work.number, v2.number)
        self.publish(work.number, v2.revision)
        items, _ = public.listing()
        self.assertEqual("1.1.0", items[0].version)
        self.assertEqual(2, len(public.detail(work.number)))
        with self.assertRaises(ConflictError):
            self.submit_plugin(alice, "helper", "1.0.5")
        with self.assertRaises(ConflictError):
            self.submit_plugin(alice, "helper", "1.1.0")
        bob = self.login_client("bob", "password456")
        with self.assertRaises(ForbiddenError):
            self.submit_plugin(bob, "helper", "2.0.0")
        axis_doc = axis_blob(AXIS_TEXT)
        with self.assertRaises(ConflictError):
            alice.submit({**plugin_meta("helper", "2.0.0"), "kind": "axis"}, axis_doc)

        # Reject requires a reason; rejected works stay hidden from the public.
        v3, _ = self.submit_plugin(alice, "helper", "2.0.0")
        rejected_without_reason = requests.post(
            f"{self.server.origin}/api/v1/admin/works/{work.number}/review",
            headers={"X-Admin-Token": "admin-secret", "Content-Type": "application/json"},
            json={"revision": v3.revision, "action": "reject", "reason": ""}, timeout=5,
        )
        self.assertEqual(400, rejected_without_reason.status_code)
        rejected = requests.post(
            f"{self.server.origin}/api/v1/admin/works/{work.number}/review",
            headers={"X-Admin-Token": "admin-secret", "Content-Type": "application/json"},
            json={"revision": v3.revision, "action": "reject", "reason": "Needs work"}, timeout=5,
        )
        self.assertEqual(200, rejected.status_code)
        self.assertEqual("rejected", rejected.json()["work"]["status"])
        self.assertEqual("1.1.0", public.listing()[0][0].version)
        owner_versions = {item.revision: item.status for item in alice.detail(work.number)}
        self.assertEqual("rejected", owner_versions[v3.revision])
        self.assertEqual(3, len(owner_versions))

        # Withdrawing all versions hides the work from public detail/downloads.
        response = requests.post(
            f"{self.server.origin}/api/v1/admin/works/{work.number}/review",
            headers={"X-Admin-Token": "admin-secret", "Content-Type": "application/json"},
            json={"action": "withdraw", "reason": "Withdrawn by author"}, timeout=5,
        )
        self.assertEqual(200, response.status_code)
        self.assertEqual((), public.listing()[0])
        with self.assertRaises(NotFoundError):
            public.detail(work.number)
        self.assertEqual(404, requests.get(
            f"{self.server.origin}/api/v1/download/{work.revision}", timeout=5,
        ).status_code)

    def test_search_category_sort_and_listing_limits(self):
        alice = self.login_client()
        for plugin_id, title, category, tags in (
            ("alpha", "Alpha Tool", "utility", ["one"]),
            ("beta", "Beta Helper", "combat", ["two"]),
            ("gamma", "Gamma Guide", "utility", ["one", "three"]),
        ):
            work, _ = self.submit_plugin(alice, plugin_id, "1.0.0",
                                         meta={"title": title, "category": category, "tags": tags})
            self.publish(work.number, work.revision)
        items, login = alice.search("gamma")
        self.assertEqual(["gamma"], [item.id for item in items])
        self.assertEqual("alice", login)
        items, _ = alice.search("", "utility", sort="name")
        self.assertEqual(["alpha", "gamma"], [item.id for item in items])
        items, _ = alice.search("", "", sort="downloads")
        self.assertEqual(3, len(items))
        self.assertEqual(["alpha", "beta", "gamma"], sorted(item.id for item in items))
        with self.assertRaises(ValidationError):
            alice.search("", "", sort="bogus")
        with self.assertRaises(ValidationError):
            alice.search("", "", limit=151)

        # Client-side listing still works and keeps existing protocol behaviour.
        listed, _ = alice.listing()
        self.assertEqual(3, len(listed))
        with self.assertRaises(UnavailableError):
            alice.listing("mine")

    def test_axis_cover_and_upload_validation(self):
        alice = self.login_client()
        axis_doc = axis_blob(AXIS_TEXT)
        metadata = {
            "kind": "axis", "schema": 1, "slug": "", "title": "演示轴",
            "description": "Battle axis data", "category": "axis",
            "version": "1.0.0", "minimum": "1.0.0", "tags": ["axis"],
            "license": "CC-BY-4.0",
        }
        work = alice.submit(metadata, axis_doc, cover=PNG, cover_type="image/png")
        self.assertTrue(work.id.startswith("axis-"))
        self.assertEqual(("axis", 1), (work.kind, work.schema))
        self.assertTrue(work.cover)
        self.assertEqual("CC-BY-4.0", work.license)
        self.publish(work.number, work.revision)
        items, _ = alice.listing()
        axis_work = next(item for item in items if item.number == work.number)
        self.assertIn("测试轴", alice.preview(axis_work))
        cover_response = requests.get(
            f"{self.server.origin}/api/v1/cover/{work.revision}", timeout=5,
        )
        self.assertEqual(200, cover_response.status_code)
        self.assertEqual(PNG, cover_response.content)
        self.assertEqual("image/png", cover_response.headers["Content-Type"])
        self.assertIn("X-Content-SHA256", cover_response.headers)

        # Invalid axis payloads and oversized data works are rejected.
        bad_axis = json.dumps({"kind": "axis", "schema": 1, "data": {"text": "bad"}}).encode()
        with self.assertRaises(ValidationError):
            alice.submit({**metadata, "slug": "bad-axis"}, bad_axis)
        with self.assertRaises(ValidationError):
            alice.submit({**metadata, "slug": "extra-axis"},
                         json.dumps({"kind": "axis", "schema": 1, "data": {"text": AXIS_TEXT},
                                     "extra": 1}).encode())
        with self.assertRaises(ValidationError):
            alice.submit({**metadata, "slug": "big-axis"}, b"x" * (workshop_axis.MAX_TEXT + 300_000))
        with self.assertRaises(ValidationError):
            alice.submit({**metadata, "slug": "bad-cover"}, axis_doc, cover=b"not-an-image")
        with self.assertRaises((ValidationError, ResponseTooLarge)):
            alice.submit({**metadata, "slug": "big-cover"}, axis_doc, cover=PNG + b"x" * 300_000)

        # Plugin archive and metadata checks.
        with self.assertRaises(ValidationError):
            alice.submit(plugin_meta("notzip"), b"not a zip")
        good_blob = plugin_archive("helper", "1.0.0")
        with self.assertRaises(ValidationError):
            alice.submit(plugin_meta("other-id"), good_blob)
        invalid_metadata = [
            {"title": "<script>alert(1)</script>"},
            {"title": ""},
            {"title": "x" * 49},
            {"description": "x" * 1601},
            {"category": "x" * 13},
            {"version": "1.0"},
            {"minimum": "latest"},
            {"tags": [f"t{i}" for i in range(9)]},
            {"tags": ["a<b"]},
            {"license": "Proprietary-Unknown"},
            {"kind": "task", "schema": 1},
            {"schema": True},
            {"slug": "../evil"},
            {"slug": "oksp-shadow"},
            {"slug": "CON"},
        ]
        for override in invalid_metadata:
            with self.subTest(override=override):
                meta = plugin_meta("helper", "1.0.0")
                meta.update(override)
                with self.assertRaises(ValidationError):
                    alice.submit(meta, good_blob)

    # -- votes, comments, reports and author info --------------------------
    def test_votes_ratings_collections_and_comments(self):
        alice, work, _blob = self.publish_plugin("helper")
        bob = self.login_client("bob", "password456")
        anonymous = Client(self.server.origin, app_version=APP,
                           credentials_dir=self.tmp / "cred-anon")

        with self.assertRaises(AuthError):
            anonymous.vote(work, "like", 1)
        with self.assertRaises(ValidationError):
            alice.vote(work, "bogus", 1)
        with self.assertRaises(ValidationError):
            alice.vote(work, "like", 2)
        with self.assertRaises(ValidationError):
            alice.vote(work, "star", 6)

        updated = alice.vote(work, "like", 1)
        self.assertEqual((1, True), (updated.likes, updated.liked))
        updated = alice.vote(work, "save", 1)
        self.assertTrue(updated.saved)
        updated = alice.vote(work, "follow", 1)
        self.assertTrue(updated.follow)
        updated = alice.vote(work, "star", 5)
        self.assertEqual((1, 5.0, 5, 5), (updated.ratings, updated.rating, updated.stars,
                                          updated.my_rating))
        updated = bob.vote(work, "star", 3)
        self.assertEqual(2, updated.ratings)
        self.assertEqual(4.0, updated.rating)
        updated = bob.vote(work, "star", 4)
        self.assertEqual(4.5, updated.rating)
        updated = bob.vote(work, "star", 0)
        self.assertEqual((1, 5.0), (updated.ratings, updated.rating))
        updated = alice.vote(work, "save", 0)
        self.assertFalse(updated.saved)
        self.assertEqual([], [item.id for item in alice.collections("save")])
        alice.vote(work, "save", 1)
        self.assertEqual(["helper"], [item.id for item in alice.collections("save")])
        self.assertEqual(["helper"], [item.id for item in alice.collections("follow")])

        # Comments: validation, ordering, permissions and detail embedding.
        with self.assertRaises(ValidationError):
            alice.comment(work, "")
        with self.assertRaises(ValidationError):
            alice.comment(work, "x" * 501)
        with self.assertRaises(ValidationError):
            alice.comment(work, "line\n" * 13)
        with self.assertRaises(ValidationError):
            alice.comment(work, "<script>alert(1)</script>")
        with self.assertRaises(AuthError):
            anonymous.comment(work, "hello")
        created = alice.comment(work, "  first comment  ")
        self.assertEqual("first comment", created.body)
        self.assertTrue(created.mine)
        bob_comment = bob.comment(work, "second comment")
        self.assertTrue(bob_comment.mine)
        comments = anonymous.comments(work)
        self.assertEqual(["alice", "bob"], [item.author for item in comments])
        self.assertTrue(all(not item.mine for item in comments))
        self.assertEqual(["alice", "bob"],
                         [item["author"] for item in self.store.get_detail(work.number)["comments"]])
        with self.assertRaises(ForbiddenError):
            bob.delete_comment(created.id)
        self.assertTrue(alice.delete_comment(created.id)["ok"])
        self.assertEqual([bob_comment.id], [item.id for item in alice.comments(work)])
        self.assertTrue(bob.delete_comment(bob_comment.id)["ok"])
        self.assertEqual((), anonymous.comments(work))

        profile = anonymous.author("alice")
        self.assertEqual("alice", profile.login)
        self.assertEqual(1, profile.published_count)
        self.assertGreaterEqual(profile.works_count, 1)
        with self.assertRaises(NotFoundError):
            anonymous.author("nobody")

    def test_reports_moderation_and_concurrent_votes(self):
        alice, work, _ = self.publish_plugin("helper")
        bob = self.login_client("bob", "password456")
        comment = alice.comment(work, "reported comment")
        with self.assertRaises(ValidationError):
            bob.report("comment", comment.id, "")
        with self.assertRaises(NotFoundError):
            bob.report("comment", 9999, "spam")
        first = bob.report("comment", comment.id, "Inappropriate language")
        second = bob.report("work", work.number, "Broken plugin")
        admin = self.login_client("admin", "adminpass1", folder_name="cred-admin")
        with self.assertRaises(ForbiddenError):
            bob._request("admin/reports")  # raw permission probe, 403

        reports = requests.get(
            f"{self.server.origin}/api/v1/admin/reports?status=open",
            headers={"Authorization": "Bearer " + admin.token}, timeout=5,
        )
        self.assertEqual(200, reports.status_code)
        self.assertEqual({first["id"], second["id"]}, {item["id"] for item in reports.json()["items"]})

        def moderate(report_id, action, note=""):
            return requests.post(
                f"{self.server.origin}/api/v1/admin/reports/{report_id}",
                headers={"X-Admin-Token": "admin-secret", "Content-Type": "application/json"},
                json={"action": action, "note": note}, timeout=5,
            )

        dismissed = moderate(first["id"], "dismiss", "No action")
        self.assertEqual(200, dismissed.status_code)
        self.assertEqual("dismissed", dismissed.json()["status"])
        # A removed comment disappears from public comment lists.
        second_comment = alice.comment(work, "another reported comment")
        report_comment = bob.report("comment", second_comment.id, "Spam")
        removed = moderate(report_comment["id"], "remove", "Removed")
        self.assertEqual(200, removed.status_code)
        self.assertEqual("resolved", removed.json()["status"])
        self.assertEqual([comment.id], [item.id for item in alice.comments(work)])
        report_first = bob.report("comment", comment.id, "Spam")
        self.assertEqual(200, moderate(report_first["id"], "remove", "Removed").status_code)
        self.assertEqual((), alice.comments(work))
        # Removing a reported work withdraws all published versions.
        self.assertEqual(200, moderate(second["id"], "remove", "Withdrawn for review").status_code)
        self.assertEqual((), Client(self.server.origin, app_version=APP,
                                    credentials_dir=self.tmp / "cred-p").listing()[0])
        self.assertFalse(self.store.get_detail(work.number, self.alice)["versions"][0]["status"] == "published")

        # Concurrent votes get distinct rows and consistent totals.
        _, concurrent, _ = self.publish_plugin("concurrent")
        users = []
        for index in range(8):
            user = self.store.create_user(f"user{index}", "password123")
            token, _ = self.store.login(f"user{index}", "password123")
            users.append(Client(self.server.origin, app_version=APP, token=token))

        def like(client):
            return client.vote(concurrent.number, "like", 1).likes

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(like, users))
        final = next(item for item in Client(
            self.server.origin, app_version=APP, credentials_dir=self.tmp / "cred-final",
        ).listing()[0] if item.number == concurrent.number)
        self.assertEqual(8, final.likes)

    # -- HTTP hardening, rate limits, retry and persistence ---------------
    def test_http_hardening_errors_and_rate_limits(self):
        health = requests.get(f"{self.server.origin}/api/v1/health", timeout=5)
        self.assertEqual(200, health.status_code)
        self.assertEqual("ok", health.json()["status"])
        self.assertEqual("nosniff", health.headers["X-Content-Type-Options"])
        self.assertIn("default-src 'none'", health.headers["Content-Security-Policy"])
        meta = requests.get(f"{self.server.origin}/api/v1/meta", timeout=5).json()
        self.assertEqual(1, meta["api"])
        self.assertEqual("AGPL-3.0-or-later", meta["license"])
        self.assertTrue(meta["capabilities"]["submit"])
        self.assertIn({"kind": "axis", "schema": 1}, meta["capabilities"]["kinds"])

        for path in ("/api/v1/nope", "/api/v1/works/..%2f..", "/api/v1/works/0", "/api/v1/download/0"):
            with self.subTest(path=path):
                response = requests.get(self.server.origin + path, timeout=5)
                self.assertIn(response.status_code, (400, 404))
                self.assertEqual("application/json", response.headers["Content-Type"].split(";")[0])

        # Strict JSON and content type checks.
        self.assertEqual(400, requests.post(
            f"{self.server.origin}/api/v1/auth/login", data="{}", headers={"Content-Type": "text/plain"},
            timeout=5,
        ).status_code)
        self.assertEqual(400, requests.post(
            f"{self.server.origin}/api/v1/auth/login",
            data=b'{"username":"alice","username":"bob","password":"password123"}',
            headers={"Content-Type": "application/json"}, timeout=5,
        ).status_code)
        self.assertEqual(400, requests.post(
            f"{self.server.origin}/api/v1/auth/login",
            data=b'{"username":NaN,"password":"password123"}',
            headers={"Content-Type": "application/json"}, timeout=5,
        ).status_code)
        self.assertEqual(401, requests.get(
            f"{self.server.origin}/api/v1/me", headers={"Authorization": "Bearer " + "0" * 64},
            timeout=5,
        ).status_code)
        self.assertEqual(401, requests.get(
            f"{self.server.origin}/api/v1/me", headers={"Authorization": "Basic abc"}, timeout=5,
        ).status_code)
        # Request size limit is enforced before buffering unbounded input.
        refused = requests.post(
            f"{self.server.origin}/api/v1/auth/login",
            data=b"{" + b" " * (100 * 1024) + b"}",
            headers={"Content-Type": "application/json"}, timeout=5,
        )
        self.assertEqual(413, refused.status_code)

        # Rate limiting with an injectable clock, mapped by the client too.
        fake_clock = [100.0]
        limited = self.start_server(
            self.tmp / "limited.db", clock=lambda: fake_clock[0],
            rate_limiter=RateLimiter(clock=lambda: fake_clock[0]),
            rate_limits={"auth": (2, 60.0), "register": (2, 60.0)},
        )
        limited.store.create_user("alice", "password123")
        client = Client(limited.origin, app_version=APP, credentials_dir=self.tmp / "cred-limited")
        for _ in range(2):
            with self.assertRaises(AuthError):
                client.login("alice", "wrong-password")
        with self.assertRaises(RateLimitError):
            client.login("alice", "password123")
        fake_clock[0] += 61.0
        client.login("alice", "password123")
        self.assertTrue(client.is_authenticated)

    def test_transport_retries_get_once_and_persistence_across_restart(self):
        attempts = {"count": 0}

        class FlakyHandler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                return

            def do_GET(self):
                attempts["count"] += 1
                if attempts["count"] < 3:
                    self.send_response(503)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                body = b'{"items":[],"user":null}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        flaky = ThreadingHTTPServer(("127.0.0.1", 0), FlakyHandler)
        thread = threading.Thread(target=flaky.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            origin = f"http://127.0.0.1:{flaky.server_address[1]}"
            client = Client(origin, app_version=APP, credentials_dir=self.tmp / "cred-flaky")
            client.transport.retry_backoff = 0.0
            items, login = client.listing()
            self.assertEqual((), items)
            self.assertEqual(3, attempts["count"])
        finally:
            flaky.shutdown()
            flaky.server_close()
            thread.join(timeout=5)

        # Data and sessions survive closing and reopening the SQLite database.
        client = self.login_client()
        work, _ = self.submit_plugin(client, "persist", "1.0.0")
        self.publish(work.number, work.revision)
        alice_token = client.token
        self.server.stop()
        db_path = self.tmp / "workshop.db"
        reopened = self.start_server(db_path)
        self.assertEqual(1, reopened.store.meta()["schema"])
        with sqlite3.connect(db_path) as conn:
            self.assertEqual(1, conn.execute("PRAGMA user_version").fetchone()[0])
            self.assertEqual(0, len(conn.execute("PRAGMA foreign_key_check").fetchall()))
        # sqlite3's context manager commits but does not close on Windows.
        conn.close()
        reloaded = Client(reopened.origin, app_version=APP, token=alice_token)
        self.assertEqual("alice", reloaded.me()["login"])
        self.assertEqual(["persist"], [item.id for item in reloaded.listing()[0]])
        from workshop_server.errors import Conflict as ServerConflict
        with self.assertRaises(ServerConflict):
            reopened.store.create_user("alice", "password123")

        # CLI helpers create users and moderate without exposing passwords.
        cli_db = self.tmp / "cli.db"
        from io import StringIO
        from contextlib import redirect_stdout
        output = StringIO()
        with redirect_stdout(output):
            code = cli_main(["create-user", "--db", str(cli_db), "--username", "cliuser",
                             "--password", "password123", "--admin"])
        self.assertEqual(0, code)
        self.assertNotIn("password123", output.getvalue())
        self.assertIn("cliuser", output.getvalue())
        cli_store = WorkshopStore(cli_db)
        token, _user = cli_store.login("cliuser", "password123")
        self.assertTrue(token)
        self.assertEqual(2, cli_main([
            "create-user", "--db", str(cli_db), "--username", "", "--password", "password123",
        ]))
        self.assertEqual(2, cli_main([
            "create-user", "--db", str(cli_db), "--username", "cliuser", "--password", "password123",
        ]))


class _MemoryTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def _next(self, method, url, headers, limit, json_body=None):
        self.calls.append({"method": method, "url": url, "headers": dict(headers),
                           "limit": limit, "json": json_body})
        status, body = self.responses.pop(0)
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode("utf-8")
        return HttpResponse(status, {}, body)

    def get(self, url, *, headers, limit):
        return self._next("GET", url, headers, limit)

    def post(self, url, *, headers, json_body=None, limit):
        return self._next("POST", url, headers, limit, json_body)

    def delete(self, url, *, headers, limit):
        return self._next("DELETE", url, headers, limit)


class WorkshopClientCommunityUnitTest(unittest.TestCase):
    def test_error_classification_and_request_headers(self):
        origin = "https://workshop.example.test"
        cases = [
            (400, b'{"detail":"bad input"}', ValidationError),
            (401, b'{"detail":"login required"}', AuthError),
            (403, b'{"detail":"forbidden"}', ForbiddenError),
            (404, b'{"detail":"missing"}', NotFoundError),
            (409, b'{"detail":"conflict"}', ConflictError),
            (413, b'{"detail":"too large"}', ResponseTooLarge),
            (429, b'{"detail":"slow down"}', RateLimitError),
            (500, b"oops", TransportError),
        ]
        for status, body, exception in cases:
            with self.subTest(status=status):
                transport = _MemoryTransport([(status, body)])
                client = Client(origin, transport=transport, app_version=APP, token="a" * 64)
                with self.assertRaises(exception):
                    client.listing()
                self.assertEqual("Bearer " + "a" * 64,
                                 transport.calls[0]["headers"]["Authorization"])

        # Public login does not send a stored Authorization header.
        transport = _MemoryTransport([
            (200, {"token": "b" * 64, "user": {"login": "alice", "role": "user"}}),
        ])
        client = Client(origin, transport=transport, app_version=APP, token="a" * 64)
        user = client.login("alice", "password123", remember=False)
        self.assertEqual("alice", user["login"])
        self.assertNotIn("Authorization", transport.calls[0]["headers"])
        self.assertEqual({"username": "alice", "password": "password123"},
                         transport.calls[0]["json"])

        for body in (
            {"token": "short", "user": {"login": "alice"}},
            {"token": "c" * 64, "user": {"login": "<script>"}},
            {"token": "c" * 64, "user": "alice"},
        ):
            transport = _MemoryTransport([(200, body)])
            client = Client(origin, transport=transport, app_version=APP)
            with self.assertRaises(ProtocolError):
                client.login("alice", "password123", remember=False)

    def test_cover_download_validation(self):
        from src.workshop_client import parse_work
        from src.workshop_mock import work_row

        origin = "https://workshop.example.test"
        work = parse_work(work_row(1, "helper", "1.0.0", plugin_archive("helper"), cover=True))
        transport = _MemoryTransport([(200, PNG)])
        client = Client(origin, transport=transport, app_version=APP)
        self.assertEqual(PNG, client.cover(work))
        self.assertTrue(transport.calls[0]["url"].endswith(f"/api/v1/cover/{work.revision}"))
        self.assertNotIn("Authorization", transport.calls[0]["headers"])

        no_cover = parse_work(work_row(1, "helper", "1.0.0", plugin_archive("helper"), cover=False))
        with self.assertRaises(UnavailableError):
            client.cover(no_cover)
        for bad in (b"", b"not-an-image", b"<html>"):
            transport = _MemoryTransport([(200, bad)])
            client = Client(origin, transport=transport, app_version=APP)
            with self.assertRaises(IntegrityError):
                client.cover(work)

    def test_pairing_login_flow(self):
        origin = "https://workshop.example.test"
        cred = tempfile.mkdtemp()
        transport = _MemoryTransport([(200, {"pending": True})])
        client = Client(origin, transport=transport, app_version=APP, credentials_dir=cred)
        secret, code, url = client.pairing()
        self.assertRegex(secret, r"^[0-9a-f]{64}$")
        challenge = hashlib.sha256(secret.encode("ascii")).hexdigest()
        self.assertEqual(code, challenge[:8].upper())
        self.assertEqual(url, origin + "/#pair=" + challenge)
        self.assertIsNone(client.poll_pairing(secret))
        self.assertEqual(transport.calls[0]["url"], origin + "/api/v1/auth/poll")
        self.assertEqual(transport.calls[0]["json"], {"secret": secret})
        self.assertNotIn("Authorization", transport.calls[0]["headers"])

        token = "b" * 64
        client.transport = _MemoryTransport([(200, {"token": token, "user": {"login": "ghuser"}})])
        self.assertEqual(client.poll_pairing(secret), {"login": "ghuser", "token": token})
        self.assertTrue(client.is_authenticated)
        with self.assertRaises(ValidationError):
            client.poll_pairing("bad")
        with self.assertRaises(ProtocolError):
            Client(origin, transport=_MemoryTransport([(200, {"token": "short", "user": {}})]),
                   app_version=APP, credentials_dir=cred).poll_pairing(secret)

    def test_meta_and_client_input_validation_without_network(self):
        origin = "https://workshop.example.test"
        valid_meta = {
            "name": "test", "api": 1, "service_version": "1.0.0",
            "license": "AGPL-3.0-or-later", "capabilities": {"auth": True},
        }
        transport = _MemoryTransport([(200, valid_meta)])
        client = Client(origin, transport=transport, app_version=APP)
        self.assertEqual(1, client.meta()["api"])
        for bad in (
            [], {"name": "", "api": 1, "capabilities": {}},
            {"name": "x", "api": 0, "capabilities": {}},
            {"name": "x", "api": True, "capabilities": {}},
            {"name": "x", "api": 1, "capabilities": []},
            {"name": "x", "api": 1, "capabilities": {}, "license": "a<b"},
        ):
            transport = _MemoryTransport([(200, bad)])
            with self.assertRaises(ProtocolError):
                Client(origin, transport=transport, app_version=APP).meta()

        transport = _MemoryTransport([(503, b"")])
        client = Client(origin, transport=transport, app_version=APP)
        with self.assertRaises(ValidationError):
            client.vote("not-a-number", "like", 1)
        with self.assertRaises(ValidationError):
            client.vote(1, "bogus", 1)
        with self.assertRaises(ValidationError):
            client.vote(1, "like", 2)
        with self.assertRaises(AuthError):
            client.vote(1, "like", 1)  # local login check before any request
        with self.assertRaises(ValidationError):
            client.comment(1, "")
        with self.assertRaises(AuthError):
            client.submit(plugin_meta("helper"), plugin_archive("helper"))
        with self.assertRaises(ValidationError):
            client.author("bad name")
        self.assertEqual([], transport.calls)

        # A transport without write methods reports a classified transport error.
        class ReadOnlyTransport:
            def get(self, url, *, headers, limit):
                return HttpResponse(200, {}, b"{}")

        read_only = Client(origin, transport=ReadOnlyTransport(), app_version=APP, token="a" * 64)
        with self.assertRaises(TransportError):
            read_only.comment(1, "hello")


class TokenStoreTest(unittest.TestCase):
    def test_save_load_clear_and_safe_paths(self):
        with tempfile.TemporaryDirectory() as folder:
            calls = {"protect": 0, "unprotect": 0}

            def protect(data, entropy):
                calls["protect"] += 1
                return b"sealed:" + bytes(a ^ b for a, b in zip(data, entropy * 8))

            def unprotect(data, entropy):
                calls["unprotect"] += 1
                if not data.startswith(b"sealed:"):
                    raise ValueError("corrupt")
                raw = data[7:]
                return bytes(a ^ b for a, b in zip(raw, entropy * 8))

            origin = "https://workshop.example.test"
            store = TokenStore(folder, origin, protect=protect, unprotect=unprotect)
            self.assertNotIn("workshop", store.filename)
            token = "a" * 64
            store.save(token)
            self.assertTrue(store.path.is_file())
            raw = store.path.read_bytes()
            self.assertNotIn(token.encode("ascii"), raw)
            self.assertEqual(token, store.load())
            self.assertEqual(1, calls["protect"])
            self.assertEqual(1, calls["unprotect"])

            other = TokenStore(folder, "https://other.example.test", protect=protect, unprotect=unprotect)
            self.assertEqual("", other.load())
            other.save("b" * 64)
            self.assertEqual(token, store.load())
            self.assertEqual("b" * 64, other.load())

            # Corrupted or oversized files simply return an empty session.
            store.path.write_bytes(b"corrupt")
            self.assertEqual("", store.load())
            store.path.write_bytes(b"x" * 5000)
            self.assertEqual("", store.load())
            store.clear()
            self.assertFalse(store.path.exists())
            store.clear()  # idempotent
            with self.assertRaises(TokenStoreError):
                store.save("")
            with self.assertRaises(TokenStoreError):
                store.save("x" * 600)

    def test_default_windows_dpapi_round_trip(self):
        if os.name != "nt":
            self.skipTest("DPAPI is Windows-only")
        with tempfile.TemporaryDirectory() as folder:
            origin = "https://workshop.example.test"
            store = TokenStore(folder, origin)
            token = "0123456789abcdef" * 2
            store.save(token)
            self.assertNotIn(token.encode("ascii"), store.path.read_bytes())
            self.assertEqual(token, store.load())
            # A blob encrypted for another origin does not decode for this one.
            other = TokenStore(folder, "https://other.example.test")
            store.path.replace(other.path)
            self.assertEqual("", other.load())


if __name__ == "__main__":
    unittest.main()
