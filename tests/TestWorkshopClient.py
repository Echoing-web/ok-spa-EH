"""Unit tests for the independent workshop client (zero real network)."""

import json
import sys
import unittest
import zipfile
from io import BytesIO
from pathlib import Path

from src.workshop_client import (
    MAX_PLUGIN_BYTES, MAX_RESPONSE_BYTES, Client, HttpResponse, IntegrityError,
    NotFoundError, ProtocolError, RedirectRejected, ResponseTooLarge,
    TransportError, UnavailableError, WorkshopError, normalize_origin,
    parse_share_code, version_tuple,
)
from src.workshop_mock import MockWorkshopService, plugin_archive, work_row

APP_VERSION = "1.0.3"


class FakeTransport:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = []

    def get(self, url, *, headers, limit):
        self.calls.append({"url": url, "headers": dict(headers), "limit": limit})
        if self.error is not None:
            raise self.error
        return self.response


def fake_client(body, status=200, *, app_version=APP_VERSION):
    payload = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
    transport = FakeTransport(HttpResponse(status, {"content-type": "application/json"}, payload))
    return Client("https://workshop.example.test", transport=transport, app_version=app_version), transport


def raw_zip(members, symlinks=()):
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in members.items():
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.external_attr = 0o644 << 16
            archive.writestr(info, content if isinstance(content, bytes) else content.encode("utf-8"))
        for name, target in symlinks:
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.external_attr = 0o120777 << 16
            archive.writestr(info, target)
    return buffer.getvalue()


class TestWorkshopClient(unittest.TestCase):
    def setUp(self):
        self.service = MockWorkshopService().start()
        self.addCleanup(self.service.stop)
        self.client = Client(self.service.origin, app_version=APP_VERSION)

    def publish(self, plugin_id="helper", version="1.0.0", number=1, revision=None, blob=None,
                store=True, **overrides):
        blob = plugin_archive(plugin_id, version) if blob is None else blob
        row = work_row(number, plugin_id, version, blob, revision=revision, **overrides)
        if store:
            self.service.add(row, blob)
        else:
            self.service.rows.append(row)
        return row, blob

    def reset_service(self):
        self.service.rows.clear()
        self.service.blobs.clear()
        self.service.overrides.clear()

    # -- listing -----------------------------------------------------------
    def test_listing_legacy_and_typed_rows(self):
        legacy = work_row(1, "legacy", "1.0.0", plugin_archive("legacy", "1.0.0"),
                          kind=None, schema=None, downloads=5, stars=2, rating=4.5, ratings=3)
        typed = work_row(2, "typed", "1.2.0", plugin_archive("typed", "1.2.0"), minimum="1.0.3")
        self.service.rows.extend([legacy, typed])
        items, login = self.client.listing()
        self.assertEqual("", login)
        self.assertEqual(["legacy", "typed"], [work.id for work in items])
        self.assertEqual(("plugin", 1), (items[0].kind, items[0].schema))
        self.assertTrue(items[0].is_plugin)
        self.assertEqual("SP-1", items[0].code)
        self.assertEqual(5, items[0].downloads)
        self.assertEqual(2, items[0].stars)
        self.assertEqual(4.5, items[0].rating)
        self.assertTrue(items[1].is_compatible(APP_VERSION))
        self.assertFalse(items[1].is_compatible("1.0.2"))
        # only headers are sent; no cookie or authorization credential
        request = [r for r in self.service.requests if r["path"].startswith("/api/v1/works?")][-1]
        self.assertEqual("1", request["headers"].get("x-workshop"))
        self.assertEqual("1", request["headers"].get("x-workshop-types"))
        self.assertNotIn("authorization", request["headers"])
        self.assertNotIn("cookie", request["headers"])

    def test_listing_keeps_one_row_per_work_preferring_compatible_then_highest(self):
        for version, revision, minimum in (
                ("1.0.0", 10, "1.0.0"), ("1.2.0", 12, "1.0.0"), ("1.1.0", 11, "1.0.0")):
            self.publish("proj", version, number=1, revision=revision, minimum=minimum)
        self.publish("proj", "2.0.0", number=1, revision=20, minimum="9.0.0")
        self.publish("other", "2.0.0", number=2, revision=21, minimum="9.0.0")
        self.publish("other", "1.5.0", number=2, revision=15, minimum="1.0.0")
        self.publish("future", "9.0.0", number=3, revision=30, minimum="9.0.0")
        items, _ = self.client.listing()
        self.assertEqual(["proj", "other", "future"], [work.id for work in items])
        self.assertEqual(("1.2.0", 12), (items[0].version, items[0].revision))
        self.assertEqual(("1.5.0", 15), (items[1].version, items[1].revision))
        self.assertEqual(("9.0.0", 30), (items[2].version, items[2].revision))

    def test_listing_other_tab_is_rejected_without_a_request(self):
        with self.assertRaises(UnavailableError):
            self.client.listing("mine")
        self.assertEqual([], self.service.requests)

    def test_listing_empty_catalog_is_valid(self):
        items, login = self.client.listing()
        self.assertEqual((), items)
        self.assertEqual("", login)

    def test_listing_skips_malformed_rows_when_a_valid_row_exists(self):
        self.publish("good", "1.0.0", number=1)
        bad = work_row(2, "bad", "1.0.0", b"x", slug="../evil")
        pending = work_row(3, "pending", "1.0.0", b"x", status="pending")
        self.service.rows.extend([bad, pending, {"id": 4}])
        items, _ = self.client.listing()
        self.assertEqual(["good"], [work.id for work in items])

    def test_listing_rejects_all_invalid_rows(self):
        items, _ = fake_client({"items": [{"bad": 1}], "user": None})
        with self.assertRaises(ProtocolError):
            items.listing()
        client, _ = fake_client({"items": [work_row(1, "ok", "1.0.0", b"x", status="pending")], "user": None})
        with self.assertRaises(ProtocolError):
            client.listing()

    def test_listing_limits_rows(self):
        row = work_row(1, "helper", "1.0.0", plugin_archive("helper", "1.0.0"))
        self.service.rows.extend([row] * 151)
        with self.assertRaises(ProtocolError):
            self.client.listing()
        self.service.rows[:] = [row] * 150
        items, _ = self.client.listing()
        self.assertEqual(1, len(items))
        body = b'{"items":[{"bad":1}],"x":' + b"[" * 100 + b"]" * 100 + b"}"
        client, _ = fake_client(body)
        with self.assertRaises(ProtocolError):
            client.listing()

    def test_listing_user_validation(self):
        self.service.user = {"login": "alice"}
        items, login = self.client.listing()
        self.assertEqual("alice", login)
        for bad_user in ({"login": "<script>"}, {"login": 5}, "alice"):
            self.service.user = bad_user
            with self.assertRaises(ProtocolError):
                self.client.listing()

    def test_listing_protocol_and_transport_failures(self):
        cases = [
            b"not json",
            b"\xff\xfe",
            b'{"items": [], "items": []}',
            b'{"items": [NaN], "user": null}',
            b'{"items": [], "user": {"login": "a", "login": "b"}}',
            b"[]",
            b'{"items": "nope"}',
        ]
        for body in cases:
            with self.subTest(body=body[:40]):
                client, _ = fake_client(body)
                with self.assertRaises(ProtocolError):
                    client.listing()
        client, _ = fake_client({"items": []}, status=500)
        with self.assertRaises(TransportError):
            client.listing()
        client, _ = fake_client({"items": []}, status=404)
        with self.assertRaises(NotFoundError):
            client.listing()
        client, _ = fake_client({"items": []}, status=302)
        with self.assertRaises(RedirectRejected):
            client.listing()
        client = Client("https://workshop.example.test", app_version=APP_VERSION,
                        transport=FakeTransport(error=OSError("boom")))
        with self.assertRaises(TransportError):
            client.listing()
        huge = HttpResponse(200, {}, b"x" * (MAX_RESPONSE_BYTES + 1))
        client = Client("https://workshop.example.test", app_version=APP_VERSION,
                        transport=FakeTransport(huge))
        with self.assertRaises(ResponseTooLarge):
            client.listing()
        weird = HttpResponse(200, {}, "not bytes")
        client = Client("https://workshop.example.test", app_version=APP_VERSION,
                        transport=FakeTransport(weird))
        with self.assertRaises(ProtocolError):
            client.listing()

    def test_row_field_validation(self):
        blob = plugin_archive("helper", "1.0.0")

        def base(**extra):
            row = work_row(1, "helper", "1.0.0", blob)
            row.update(extra)
            return row

        overrides = [
            {"slug": "../evil"}, {"slug": "oksp-shadow"}, {"slug": "CON"}, {"slug": "Bad"},
            {"hash": "abc"}, {"hash": "A" * 64}, {"version": "1.0"}, {"version": 1.0},
            {"minimum": "v1.2"}, {"status": "weird"}, {"title": "a<b"}, {"title": ""},
            {"description": "x" * 1601}, {"description": "line\x00break"},
            {"tags": [f"t{i}" for i in range(9)]}, {"tags": ["a<b"]}, {"tags": "nope"},
            {"rating": 6}, {"rating": -1}, {"rating": True}, {"rating": float("nan")},
            {"bytes": 0}, {"bytes": MAX_PLUGIN_BYTES + 1}, {"id": 0}, {"id": 10**12 + 1},
            {"id": True}, {"revision": 0}, {"updated": -1}, {"author": 5},
            {"kind": "plugin", "schema": True}, {"kind": "Plugin", "schema": 1},
            {"kind": "plugin", "schema": 0},
        ]
        for override in overrides:
            with self.subTest(override=override):
                row = base(**override)
                self.service.rows[:] = [row]
                with self.assertRaises(ProtocolError):
                    self.client.listing()
        # only kind, without schema; only schema, without kind
        row = base()
        row.pop("schema")
        self.service.rows[:] = [row]
        with self.assertRaises(ProtocolError):
            self.client.listing()
        row = base()
        row.pop("kind")
        self.service.rows[:] = [row]
        with self.assertRaises(ProtocolError):
            self.client.listing()
        # missing required fields
        for key in ("title", "description", "author", "category", "version", "minimum",
                    "bytes", "hash", "revision", "id", "status"):
            with self.subTest(missing=key):
                row = base()
                row.pop(key)
                self.service.rows[:] = [row]
                with self.assertRaises(ProtocolError):
                    self.client.listing()

    # -- detail and share codes -------------------------------------------
    def test_detail_and_share_code_lookup(self):
        filler = b"x"
        rows = [
            work_row(17, "proj", "1.3.0", filler, revision=103, status="published"),
            work_row(17, "proj", "1.2.0", filler, revision=102, status="withdrawn", reason="下架"),
            work_row(17, "proj", "1.1.0", filler, revision=101, status="pending"),
            work_row(17, "proj", "1.0.0", filler, revision=100, status="published"),
        ]
        self.service.rows.extend(rows)
        versions = self.client.detail(17)
        self.assertEqual(["1.3.0", "1.2.0", "1.1.0", "1.0.0"], [work.version for work in versions])
        published, all_versions = self.client.detail_for_published("17")
        self.assertEqual(("1.3.0", 103), (published.version, published.revision))
        self.assertEqual(4, len(all_versions))
        for code in ("SP-17", "sp-17", " SP-17 ", 17, "17"):
            with self.subTest(code=code):
                self.assertEqual(103, self.client.by_code(code).revision)
        # the first published version in service order wins
        self.service.rows[:] = [rows[3], rows[0]]
        self.assertEqual(100, self.client.by_code("SP-17").revision)
        # pending/withdrawn only, missing work, invalid codes
        self.service.rows[:] = [rows[1], rows[2]]
        with self.assertRaises(NotFoundError):
            self.client.by_code("SP-17")
        with self.assertRaises(NotFoundError):
            self.client.by_code("SP-18")
        for bad in ("bad", "SP-0", "SP-", "SP-1234567890123", True, None):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    self.client.by_code(bad)

    def test_detail_validation(self):
        for body in (b"[]", b'{"versions": []}', b'{"versions": "x"}', b"{}", b"not json"):
            with self.subTest(body=body):
                client, _ = fake_client(body)
                with self.assertRaises(ProtocolError):
                    client.detail(1)
        row = work_row(2, "other", "1.0.0", b"x")
        client, _ = fake_client({"versions": [row]})
        with self.assertRaises(ProtocolError):
            client.detail(1)
        with self.assertRaises(NotFoundError):
            self.client.detail(999)

    def test_detail_redirect_is_rejected(self):
        self.service.overrides["/api/v1/works/5"] = ("redirect", "https://example.org/elsewhere")
        with self.assertRaises(RedirectRejected):
            self.client.detail(5)
        self.assertEqual(1, len(self.service.requests))
        self.assertEqual("/api/v1/works/5", self.service.requests[0]["path"])

    # -- download and integrity -------------------------------------------
    def test_prepare_verifies_and_cleans_up(self):
        row, blob = self.publish("helper", "1.0.0", number=3, revision=31)
        items, _ = self.client.listing()
        work = items[0]
        prepared = self.client.prepare(work)
        manifest = prepared.manifest
        self.assertEqual("helper", manifest["file_name"])
        self.assertEqual("1.0.0", manifest["version"])
        self.assertEqual(row["hash"], prepared.source["sha256"])
        self.assertEqual(self.service.origin, prepared.source["workshop"])
        self.assertEqual(("helper", 3, 31, "1.0.0"), (
            prepared.source["plugin"], prepared.source["work"], prepared.source["revision"],
            prepared.source["plugin_version"]))
        path = Path(prepared.path)
        self.assertTrue(path.is_file())
        self.assertEqual(blob, path.read_bytes())
        prepared.close()
        self.assertFalse(path.exists())
        self.assertNotIn("helper_tasks", sys.modules)
        prepared.close()  # idempotent

    def test_prepare_accepts_single_top_level_folder(self):
        blob = plugin_archive("helper", "2.0.0", folder="helper-2.0.0")
        self.service.add(work_row(4, "helper", "2.0.0", blob, revision=41), blob)
        work, _ = self.client.listing()
        prepared = self.client.prepare(work[0])
        self.assertEqual("2.0.0", prepared.manifest["version"])
        prepared.close()

    def test_download_integrity_failures(self):
        def prepare_with(blob, row_blob=None, **row_extra):
            self.reset_service()
            row = work_row(1, "helper", "1.0.0", row_blob if row_blob is not None else blob, **row_extra)
            self.service.rows.append(row)
            self.service.blobs[int(row["revision"])] = blob
            work = self.client.listing()[0][0]
            return self.client.prepare(work)

        good = plugin_archive("helper", "1.0.0")
        cases = [
            ("same-length-tamper", bytes([good[0] ^ 1]) + good[1:], good, {}),
            ("short-blob", good[:-1], good, {}),
            ("long-blob", good + b"extra", good, {}),
            ("wrong-hash", good, None, {"hash": "0" * 64}),
            ("declared-size-small", good, None, {"bytes": len(good) - 1}),
            ("declared-size-big", good, None, {"bytes": len(good) + 1}),
            ("wrong-id", plugin_archive("other", "1.0.0"), None, {}),
            ("wrong-version", plugin_archive("helper", "2.0.0"), None, {}),
            ("missing-entry", plugin_archive("helper", "1.0.0", tasks=[["gone_tasks", "MainTask"]],
                                             files={"helper_tasks.py": "class MainTask: pass"}),
             None, {}),
            ("no-entries", plugin_archive("helper", "1.0.0", tasks=[], custom_tabs=[]), None, {}),
            ("not-a-zip", b"PK-not-a-real-archive", None, {}),
        ]
        for name, blob, row_blob, extra in cases:
            with self.subTest(case=name):
                with self.assertRaises(IntegrityError):
                    prepare_with(blob, row_blob, **extra)

        manifest = {"file_name": "helper", "script_name": "helper", "version": "1.0.0",
                    "tasks": [["helper_tasks", "MainTask"]], "custom_tabs": []}
        entry = "class MainTask: pass\n"
        zip_slip = raw_zip({"manifest.json": json.dumps(manifest), "helper_tasks.py": entry,
                            "../evil.py": "print('escaped')"})
        symlink = raw_zip({"manifest.json": json.dumps(manifest), "helper_tasks.py": entry},
                          symlinks=[("link.py", "/etc/passwd")])
        duplicate = raw_zip({"manifest.json": json.dumps(manifest), "helper_tasks.py": entry,
                             "Helper_tasks.py": entry})
        for name, blob in (("zip-slip", zip_slip), ("symlink", symlink), ("casefold-duplicate", duplicate)):
            with self.subTest(case=name):
                with self.assertRaises(IntegrityError):
                    prepare_with(blob)
                self.assertFalse(Path("evil.py").exists())

    def test_prepare_rejects_unavailable_or_incompatible_works(self):
        # incompatible minimum
        self.publish("newer", "1.0.0", number=1, minimum="9.0.0")
        work = self.client.listing()[0][0]
        with self.assertRaises(UnavailableError):
            self.client.prepare(work)
        # not a plugin kind
        self.reset_service()
        self.publish("taskish", "1.0.0", number=2, kind="task", schema=1)
        work = self.client.listing()[0][0]
        with self.assertRaises(UnavailableError):
            self.client.prepare(work)
        # withdrawn version from detail
        self.reset_service()
        blob = plugin_archive("old", "1.0.0")
        self.service.rows.append(work_row(3, "old", "1.0.0", blob, status="withdrawn"))
        work = self.client.detail(3)[0]
        with self.assertRaises(UnavailableError):
            self.client.prepare(work)
        # blob missing on the service (404 download)
        self.reset_service()
        self.publish("gone", "1.0.0", number=4, revision=44, store=False)
        work = self.client.listing()[0][0]
        with self.assertRaises(UnavailableError):
            self.client.prepare(work)

    def test_download_redirect_is_rejected(self):
        self.publish("helper", "1.0.0", number=1, revision=10)
        self.service.overrides["/api/v1/download/10"] = ("redirect", "https://example.org/plugin.zip")
        work = self.client.listing()[0][0]
        with self.assertRaises(RedirectRejected):
            self.client.prepare(work)
        paths = [request["path"] for request in self.service.requests]
        self.assertIn("/api/v1/download/10", paths)
        self.assertTrue(all(path.startswith("/api/") for path in paths))

    def test_response_size_limits(self):
        # real HTTP transport stops reading an oversized listing
        self.service.overrides["/api/v1/works"] = (200, b"{" + b" " * MAX_RESPONSE_BYTES + b"}")
        with self.assertRaises(ResponseTooLarge):
            self.client.listing()
        # injected transport cannot bypass the client-side cap
        client, _ = fake_client(b"x" * (MAX_RESPONSE_BYTES + 1))
        with self.assertRaises(ResponseTooLarge):
            client.listing()
        # plugin rows declaring a size above the plugin cap are rejected at parse time
        self.reset_service()
        self.publish("helper", "1.0.0", number=1, bytes=MAX_PLUGIN_BYTES + 1)
        with self.assertRaises(ProtocolError):
            self.client.listing()

    # -- origin and helpers ------------------------------------------------
    def test_origin_validation(self):
        self.assertEqual("https://workshop.example.com", normalize_origin("https://workshop.example.com/"))
        self.assertEqual("https://workshop.example.com", normalize_origin(" https://workshop.example.com "))
        for ok_origin in ("https://shop.example:8443", "http://127.0.0.1:8787", "http://localhost:8787",
                          "http://[::1]:8787", "https://127.0.0.1:1234"):
            with self.subTest(origin=ok_origin):
                self.assertEqual(ok_origin, normalize_origin(ok_origin))
        for bad in ("http://workshop.example.com", "https://user:pass@workshop.example.com",
                    "https://user@workshop.example.com", "https://workshop.example.com/path",
                    "https://workshop.example.com?x=1", "https://workshop.example.com#frag",
                    "ftp://workshop.example.com", "workshop.example.com", "", None, 5,
                    "http://127.0.0.1:99999", "http://127.0.0.1:0", "http://evil.test@127.0.0.1:8787",
                    "https://workshop.example.com:", "http://127.0.0.1\\@evil.test"):
            with self.subTest(origin=bad):
                with self.assertRaises(ValueError):
                    normalize_origin(bad)

    def test_client_has_no_default_origin(self):
        with self.assertRaises(TypeError):
            Client()  # origin is a required positional argument
        with self.assertRaises(ValueError):
            Client(None)
        with self.assertRaises(ValueError):
            Client("http://public.example.com")

    def test_version_and_share_code_helpers(self):
        self.assertEqual((1, 2, 3), version_tuple("1.2.3"))
        self.assertEqual((1, 0, 0), version_tuple("v1.0.0"))
        for bad in ("1.2", "1.2.3.4", "1.2.3-beta", "", None, "latest"):
            with self.assertRaises(ValueError):
                version_tuple(bad)
        self.assertEqual(17, parse_share_code("SP-17"))
        self.assertEqual(17, parse_share_code(" sp-17 "))
        self.assertEqual(17, parse_share_code(17))
        self.assertEqual(17, parse_share_code("17"))
        self.assertEqual(10**12 - 1, parse_share_code("SP-999999999999"))
        for bad in ("SP-0", "SP-1234567890123", "SP-1000000000000", "sp17", "0", True, None, 0, -1, 1.5):
            self.assertIsNone(parse_share_code(bad))

    def test_injected_transport_is_the_only_io(self):
        transport = FakeTransport(HttpResponse(200, {}, b'{"items": [], "user": null}'))
        client = Client("https://workshop.example.test", transport=transport, app_version=APP_VERSION)
        items, login = client.listing()
        self.assertEqual((), items)
        self.assertEqual("", login)
        self.assertEqual(1, len(transport.calls))
        call = transport.calls[0]
        self.assertEqual("https://workshop.example.test/api/v1/works?tab=all", call["url"])
        self.assertEqual({"X-Workshop": "1", "X-Workshop-Types": "1", "Accept": "application/json"},
                         call["headers"])
        self.assertEqual(MAX_RESPONSE_BYTES, call["limit"])

    def test_offline_service_raises_transport_error(self):
        self.publish("helper", "1.0.0", number=1)
        self.assertTrue(self.client.listing()[0])
        self.service.stop()
        with self.assertRaises(TransportError):
            self.client.listing()

    def test_mock_service_only_binds_loopback(self):
        with self.assertRaises(ValueError):
            MockWorkshopService("0.0.0.0")
        with MockWorkshopService() as service:
            self.assertTrue(service.origin.startswith("http://127.0.0.1:"))
            other = Client(service.origin, app_version=APP_VERSION)
            self.assertEqual((), other.listing()[0])


if __name__ == "__main__":
    unittest.main()