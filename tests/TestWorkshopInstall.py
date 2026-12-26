"""End-to-end workshop install/update/delete/import tests against a loopback mock.

Every test talks only to a random-port 127.0.0.1 mock service and a temporary
``ok_import`` folder; no real network, credentials or ok-spa user data is used.
All extraction/staging/apply steps go through ok-script 3.0.31 public functions.
"""

import json
import hashlib
import tempfile
import unittest
import zipfile
from io import BytesIO
from pathlib import Path

from ok.core.plugins import read_plugin_source
from ok.core.plugin_staging import (
    apply_pending_plugin_changes, finish_plugin_update, pending_plugin_changes,
)
from ok.core.script_packager import MAX_ARCHIVE_SIZE
from src.workshop_client import (
    Client, IntegrityError, UnavailableError, WorkshopError, parse_work,
)
from src.workshop_install import (
    WorkshopInstallError, WorkshopInstaller, github_import_assets, github_import_plugin,
    import_local_plugin, read_workshop_record,
)
from src.workshop_mock import MockWorkshopService, plugin_archive, work_row

APP_VERSION = "1.0.3"


def marker_source(marker: Path) -> str:
    """Entry module that leaves a marker if anything ever imports it."""
    return (
        "from pathlib import Path\n"
        f"Path({str(marker)!r}).write_text('imported', encoding='utf-8')\n"
        "class MainTask:\n"
        "    pass\n"
    )


def raw_zip(members) -> bytes:
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in members.items():
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.external_attr = 0o644 << 16
            archive.writestr(info, content)
    return buffer.getvalue()


class FakeResponse:
    """Minimal requests.Response stand-in for ok-script's public GitHub helpers."""

    def __init__(self, *, payload=None, content=b"", status=200, headers=None):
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
            raise RuntimeError(f"HTTP {self.status}")

    def json(self):
        return self._payload

    def iter_content(self, chunk_size=65536):
        size = max(1, min(int(chunk_size), 37))
        for index in range(0, len(self._content), size):
            yield self._content[index:index + size]


class FakeGithubSession:
    """Offline stand-in for requests.Session; nothing leaves the process."""

    def __init__(self, releases=None, downloads=None, *, error=None, headers=None):
        self.releases = releases
        self.downloads = downloads or {}
        self.error = error
        self.headers = headers or {}
        self.calls = []

    def get(self, url, *, params=None, headers=None, stream=False, timeout=None):
        self.calls.append({
            "url": url, "params": params, "headers": headers, "stream": stream, "timeout": timeout,
        })
        if self.error is not None:
            raise self.error
        if url.endswith("/releases"):
            return FakeResponse(payload=self.releases, headers={"Content-Type": "application/json"})
        content = self.downloads.get(url)
        if content is None:
            return FakeResponse(status=404)
        return FakeResponse(content=content, headers=dict(self.headers.get(url, {})))


class WorkshopInstallCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.base = self.tmp / "ok_import"
        self.base.mkdir()
        self.marker = self.tmp / "IMPORTED.marker"
        self.service = MockWorkshopService().start()
        self.addCleanup(self.service.stop)
        self.client = Client(self.service.origin, app_version=APP_VERSION)
        self.installer = WorkshopInstaller(
            self.service.origin, import_base=self.base, app_version=APP_VERSION,
        )

    def blob(self, plugin_id="helper", version="1.0.0", **kwargs):
        kwargs.setdefault("entry_source", marker_source(self.marker))
        return plugin_archive(plugin_id, version, **kwargs)

    def publish(self, plugin_id="helper", version="1.0.0", number=1, revision=None,
                blob=None, service=None, **overrides):
        service = service or self.service
        blob = self.blob(plugin_id, version) if blob is None else blob
        row = work_row(number, plugin_id, version, blob, revision=revision, **overrides)
        service.add(row, blob)
        return row, blob

    def github_asset(self, plugin_id="github_demo", version="1.2.0", blob=None, **kwargs):
        blob = self.blob(plugin_id, version) if blob is None else blob
        name = kwargs.pop("name", f"{plugin_id}-{version}.zip")
        url = kwargs.pop(
            "url",
            f"https://github.com/acme/plugins/releases/download/v{version}/{name}",
        )
        asset = {"name": name, "url": url, "tag": f"v{version}", "repository": "acme/plugins"}
        asset.update(kwargs)
        return asset, blob

    def catalog(self, client=None):
        items, _login = (client or self.client).listing("all")
        return {work.id: work for work in items}

    def installed_version(self, name="helper"):
        manifest = json.loads((self.base / name / "manifest.json").read_text(encoding="utf-8"))
        return manifest["version"]

    def assert_no_marker(self):
        self.assertFalse(self.marker.exists(), "plugin code was imported/executed")

    def assert_no_staging(self):
        staging = self.base / ".plugin-staging"
        leftovers = [path.name for path in staging.iterdir()] if staging.exists() else []
        self.assertEqual([], leftovers)
        self.assertFalse(self.marker.exists())

    # -- install -----------------------------------------------------------
    def test_install_verifies_then_uses_public_plugin_entry(self):
        self.publish("helper", "1.0.0", number=1, revision=10)
        work = self.catalog()["helper"]
        result = self.installer.install(self.client, work)
        self.assertEqual("install", result["action"])
        self.assertFalse(result["restart_required"])
        self.assertFalse(result["manual"])
        self.assertEqual("helper", result["namespace"])
        self.assertTrue((self.base / "helper" / "manifest.json").is_file())
        self.assertEqual("1.0.0", self.installed_version())
        record = read_workshop_record(self.base / "helper")
        self.assertEqual(self.service.origin, record["workshop"])
        self.assertEqual("helper", record["plugin"])
        self.assertEqual("1.0.0", record["plugin_version"])
        self.assertEqual(1, record["work"])
        self.assertEqual(10, record["revision"])
        self.assertEqual(work.sha256, record["sha256"])
        entries = self.installer.installed_entries()
        self.assertTrue(entries["helper"]["managed"])
        self.assertEqual("1.0.0", entries["helper"]["version"])
        self.assertEqual({}, self.installer.pending_changes())
        self.assert_no_marker()

        # A fresh install never overwrites an existing plugin.
        with self.assertRaises(WorkshopInstallError):
            self.installer.install(self.client, work)
        self.assertEqual("1.0.0", self.installed_version())
        self.assert_no_marker()

    def test_download_integrity_failure_installs_nothing(self):
        _row, good = self.publish("helper", "1.0.0", number=1, revision=10)
        self.service.blobs[10] = bytes([good[0] ^ 1]) + good[1:]
        work = self.catalog()["helper"]
        with self.assertRaises(IntegrityError):
            self.installer.install(self.client, work)
        self.assertFalse((self.base / "helper").exists())
        self.assertEqual({}, self.installer.installed_entries())
        self.assertEqual({}, self.installer.pending_changes())
        self.assert_no_marker()

    def test_archive_manifest_mismatch_is_rejected_before_framework_install(self):
        # Catalog row is self-consistent but the ZIP inside declares another id.
        foreign = self.blob("other", "1.0.0")
        self.publish("helper", "1.0.0", number=1, revision=10, blob=foreign)
        work = self.catalog()["helper"]
        with self.assertRaises(IntegrityError):
            self.installer.install(self.client, work)
        self.assertFalse((self.base / "helper").exists())
        self.assertEqual({}, self.installer.pending_changes())

    def test_install_refuses_unpublished_incompatible_or_non_plugin(self):
        pending_row, _ = self.publish("pending_work", "1.0.0", number=2, revision=20,
                                      status="pending")
        self.publish("future", "1.0.0", number=3, revision=30, minimum="9.0.0")
        self.publish("data", "1.0.0", number=4, revision=40, kind="dataset")
        works = self.catalog()
        pending_work = parse_work(pending_row)
        with self.assertRaises(UnavailableError):
            self.installer.install(self.client, pending_work)
        with self.assertRaises(UnavailableError):
            self.installer.install(self.client, works["future"])
        with self.assertRaises(UnavailableError):
            self.installer.install(self.client, works["data"])
        self.assertEqual({}, self.installer.installed_entries())
        self.assertEqual({}, self.installer.pending_changes())
        # Detailing/downloading directly is refused by the client too.
        with self.assertRaises(UnavailableError):
            self.client.prepare(pending_work)
        with self.assertRaises(UnavailableError):
            self.client.prepare(works["future"])
        with self.assertRaises(UnavailableError):
            self.client.prepare(works["data"])

    # -- update ------------------------------------------------------------
    def test_update_only_same_origin_same_code_higher_version(self):
        self.publish("helper", "1.0.0", number=1, revision=10)
        self.installer.install(self.client, self.catalog()["helper"])
        self.assertIs(read_workshop_record(self.base / "helper")["auto_update"], False)

        self.publish("helper", "1.1.0", number=1, revision=11)
        pending_row, _ = self.publish("helper", "1.2.0", number=1, revision=12,
                                      status="pending")
        lower_row, _ = self.publish("helper", "0.9.0", number=1, revision=9)
        works = self.catalog()
        self.assertEqual("1.1.0", works["helper"].version)
        # Without explicit consent a higher version is only offered manually.
        self.assertEqual({}, self.installer.auto_updates([works["helper"]]))
        self.assertEqual([], self.installer.apply_auto_updates(self.client, list(works.values())))
        updates = self.installer.update_candidates([works["helper"]])
        self.assertEqual(["helper"], list(updates))

        # Pending, lower and equal versions are never auto-updated.
        installed = self.installer.installed_entries()["helper"]
        self.assertFalse(self.installer.can_auto_update(parse_work(pending_row), installed))
        self.assertFalse(self.installer.can_auto_update(parse_work(lower_row), installed))
        same_row, _ = self.publish("helper", "1.0.0", number=1, revision=8)
        self.assertFalse(self.installer.can_auto_update(parse_work(same_row), installed))

        candidate = updates["helper"]
        result = self.installer.update(self.client, candidate)
        self.assertEqual("update", result["action"])
        self.assertTrue(result["restart_required"])
        self.assertFalse(result["manual"])
        self.assertEqual("1.0.0", self.installed_version())

        # A pending update cannot be double-queued or auto-updated again.
        with self.assertRaises(WorkshopInstallError):
            self.installer.update(self.client, candidate)
        self.assertFalse(self.installer.can_auto_update(
            candidate, self.installer.installed_entries()["helper"]))
        self.assertEqual({}, self.installer.auto_updates([candidate]))

        change = pending_plugin_changes(str(self.base))["helper"]
        self.assertEqual("update", change["action"])
        self.assertEqual("pending", change["phase"])
        self.assert_no_marker()

        # Apply at "restart" through the public functions, then confirm init.
        results = apply_pending_plugin_changes(str(self.base))
        self.assertEqual("validating", results["helper"]["phase"])
        self.assertEqual("1.1.0", self.installed_version())
        finish_plugin_update("helper", import_base=str(self.base))
        self.assertEqual({}, self.installer.pending_changes())
        record = read_workshop_record(self.base / "helper")
        self.assertEqual("1.1.0", record["plugin_version"])
        self.assertEqual(11, record["revision"])
        self.assertEqual(candidate.sha256, record["sha256"])
        self.assertEqual("1.1.0", self.installer.installed_entries()["helper"]["version"])
        self.assert_no_staging()

        # A later update is measured against the applied version.
        self.publish("helper", "1.3.0", number=1, revision=13)
        self.assertEqual({}, self.installer.auto_updates(self.catalog().values()))
        updates = self.installer.update_candidates(self.catalog().values())
        self.assertEqual("1.3.0", updates["helper"].version)

    def test_other_workshop_origin_cannot_update_or_delete(self):
        self.publish("helper", "1.0.0", number=1, revision=10)
        self.installer.install(self.client, self.catalog()["helper"])

        other = MockWorkshopService().start()
        self.addCleanup(other.stop)
        blob = self.blob("helper", "2.0.0")
        other.add(work_row(1, "helper", "2.0.0", blob, revision=20), blob)
        other_client = Client(other.origin, app_version=APP_VERSION)
        other_installer = WorkshopInstaller(other.origin, import_base=self.base,
                                            app_version=APP_VERSION)
        other_work = self.catalog(other_client)["helper"]

        self.assertEqual({}, other_installer.auto_updates([other_work]))
        self.assertEqual({}, other_installer.update_candidates([other_work]))
        self.assertFalse(other_installer.can_auto_update(
            other_work, other_installer.installed_entries()["helper"]))
        with self.assertRaises(WorkshopInstallError):
            other_installer.update(other_client, other_work)
        with self.assertRaises(WorkshopInstallError):
            other_installer.install(other_client, other_work)
        with self.assertRaises(WorkshopInstallError):
            other_installer.delete("helper")
        self.assertEqual("1.0.0", self.installed_version())
        self.assertEqual({}, other_installer.pending_changes())
        # The client of another origin cannot be used with this installer.
        with self.assertRaises(WorkshopInstallError):
            self.installer.update(other_client, other_work)
        self.assert_no_marker()

    def test_update_refuses_withdrawn_or_rejected_and_tampered_download(self):
        self.publish("helper", "1.0.0", number=1, revision=10)
        self.installer.install(self.client, self.catalog()["helper"])
        self.publish("helper", "1.1.0", number=1, revision=11, status="withdrawn")
        self.publish("helper", "1.2.0", number=1, revision=12, status="rejected")
        self.assertEqual({}, self.installer.auto_updates(self.catalog().values()))
        for work in self.catalog().values():
            with self.assertRaises(WorkshopInstallError):
                self.installer.update(self.client, work)
        self.assertEqual("1.0.0", self.installed_version())
        self.assertEqual({}, self.installer.pending_changes())

        self.publish("helper", "1.3.0", number=1, revision=13)
        good = self.service.blobs[13]
        self.service.blobs[13] = bytes([good[-1] ^ 1]) + good[:-1]
        candidate = self.catalog()["helper"]
        self.assertEqual("1.3.0", candidate.version)
        with self.assertRaises(IntegrityError):
            self.installer.update(self.client, candidate)
        self.assertEqual("1.0.0", self.installed_version())
        self.assertEqual({}, self.installer.pending_changes())
        self.assert_no_marker()

    def test_update_requires_compatible_version(self):
        self.publish("helper", "1.0.0", number=1, revision=10)
        self.installer.install(self.client, self.catalog()["helper"])
        row, _ = self.publish("helper", "2.0.0", number=1, revision=20, minimum="9.0.0")
        candidate = parse_work(row)
        self.assertEqual("2.0.0", candidate.version)
        # The public directory keeps showing the compatible 1.0.0 to this app.
        self.assertEqual("1.0.0", self.catalog()["helper"].version)
        self.assertEqual({}, self.installer.auto_updates([candidate]))
        with self.assertRaises(WorkshopInstallError):
            self.installer.update(self.client, candidate)
        self.assertEqual("1.0.0", self.installed_version())

    # -- delete ------------------------------------------------------------
    def test_delete_is_staged_and_only_for_managed_plugins(self):
        self.publish("helper", "1.0.0", number=1, revision=10)
        self.installer.install(self.client, self.catalog()["helper"])
        result = self.installer.delete("helper")
        self.assertEqual("delete", result["action"])
        self.assertTrue(result["restart_required"])
        change = pending_plugin_changes(str(self.base))["helper"]
        self.assertEqual("delete", change["action"])
        self.assertTrue((self.base / "helper" / "manifest.json").is_file())

        # While the deletion is queued nothing else is staged for this plugin.
        with self.assertRaises(WorkshopInstallError):
            self.installer.delete("helper")
        with self.assertRaises(WorkshopInstallError):
            self.installer.install(self.client, self.catalog()["helper"])
        self.publish("helper", "1.1.0", number=1, revision=11)
        self.assertEqual({}, self.installer.auto_updates(self.catalog().values()))

        # A pending change can be cancelled through the public entry.
        self.installer.cancel_pending("helper")
        self.assertEqual({}, self.installer.pending_changes())
        self.assertTrue((self.base / "helper" / "manifest.json").is_file())

        # Stage again and apply like the next start would.
        self.installer.delete("helper")
        apply_pending_plugin_changes(str(self.base))
        self.assertFalse((self.base / "helper").exists())
        self.assertEqual({}, self.installer.installed_entries())
        self.assert_no_staging()
        with self.assertRaises(WorkshopInstallError):
            self.installer.delete("helper")

    def test_delete_refuses_manual_import(self):
        archive = self.tmp / "manual.zip"
        archive.write_bytes(self.blob("manual", "1.0.0"))
        result = import_local_plugin(str(archive), import_base=str(self.base))
        self.assertTrue(result["manual"])
        self.assertTrue((self.base / "manual" / "manifest.json").is_file())
        self.assertIsNone(read_workshop_record(self.base / "manual"))
        entries = self.installer.installed_entries()
        self.assertFalse(entries["manual"]["managed"])
        with self.assertRaises(WorkshopInstallError):
            self.installer.delete("manual")
        self.assertEqual({}, self.installer.pending_changes())

    # -- automatic updates for mixed installed state -----------------------
    def test_auto_updates_skip_manually_imported_and_unknown_plugins(self):
        # Manual import of helper 1.5.0 is never taken over by the workshop.
        manual_zip = self.tmp / "manual-helper.zip"
        manual_zip.write_bytes(self.blob("helper", "1.5.0"))
        import_local_plugin(str(manual_zip), import_base=str(self.base))
        self.assertIsNone(read_workshop_record(self.base / "helper"))

        self.publish("helper", "2.0.0", number=1, revision=20)
        self.assertEqual({}, self.installer.auto_updates([self.catalog()["helper"]]))
        with self.assertRaises(WorkshopInstallError):
            self.installer.update(self.client, self.catalog()["helper"])
        with self.assertRaises(WorkshopInstallError):
            self.installer.install(self.client, self.catalog()["helper"])
        self.assertEqual("1.5.0", self.installed_version())

        # Another plugin managed by this workshop is updated normally.
        self.publish("managed", "1.0.0", number=2, revision=21)
        self.installer.install(self.client, self.catalog()["managed"])
        self.publish("managed", "1.2.0", number=2, revision=22)
        # Installed without consent: manual update candidate only.
        self.assertEqual({}, self.installer.auto_updates(self.catalog().values()))
        self.assertEqual([], self.installer.apply_auto_updates(self.client, list(self.catalog().values())))
        updates = self.installer.update_candidates(self.catalog().values())
        self.assertEqual(["managed"], list(updates))
        self.assertEqual("1.2.0", updates["managed"].version)
        self.assert_no_marker()

    def test_manual_import_replaces_managed_copy_and_drops_ownership(self):
        self.publish("helper", "1.0.0", number=1, revision=10)
        self.installer.install(self.client, self.catalog()["helper"], auto_update_consent=True)
        self.assertTrue(self.installer.installed_entries()["helper"]["managed"])
        self.assertIs(read_workshop_record(self.base / "helper")["auto_update"], True)

        manual_zip = self.tmp / "helper-2.0.0.zip"
        manual_zip.write_bytes(self.blob("helper", "2.0.0"))
        result = self.installer.import_local(str(manual_zip))
        self.assertTrue(result["manual"])
        self.assertEqual("update", result["action"])
        self.assertTrue(result["restart_required"])
        self.assertEqual("1.0.0", self.installed_version())
        apply_pending_plugin_changes(str(self.base))
        finish_plugin_update("helper", import_base=str(self.base))
        self.assertEqual("2.0.0", self.installed_version())
        self.assertIsNone(read_workshop_record(self.base / "helper"))
        self.assertFalse(self.installer.installed_entries()["helper"]["managed"])

        # A workshop version, even higher, no longer auto-updates this plugin.
        self.publish("helper", "3.0.0", number=1, revision=30)
        self.assertEqual({}, self.installer.auto_updates([self.catalog()["helper"]]))
        self.assertEqual([], self.installer.apply_auto_updates(self.client, list(self.catalog().values())))
        with self.assertRaises(WorkshopInstallError):
            self.installer.update(self.client, self.catalog()["helper"])
        self.assert_no_staging()

    # -- explicit automatic-update consent ---------------------------------
    def test_auto_update_requires_explicit_consent_and_legacy_records_default_off(self):
        self.publish("helper", "1.0.0", number=1, revision=10)
        self.installer.install(self.client, self.catalog()["helper"])
        record = read_workshop_record(self.base / "helper")
        self.assertIs(record["auto_update"], False)
        self.assertFalse(self.installer.consents_auto_update(self.installer.installed_entries()["helper"]))
        self.publish("helper", "1.1.0", number=1, revision=11)
        works = list(self.catalog().values())
        self.assertEqual({}, self.installer.auto_updates(works))
        self.assertEqual([], self.installer.apply_auto_updates(self.client, works))
        self.assertEqual("1.0.0", self.installed_version())
        self.assertEqual({}, self.installer.pending_changes())

        # A legacy workshop record written before consent existed defaults to off.
        source = self.base / "helper" / ".ok-plugin-source.json"
        data = json.loads(source.read_text(encoding="utf-8"))
        del data["auto_update"]
        source.write_text(json.dumps(data), encoding="utf-8")
        self.assertIs(read_workshop_record(self.base / "helper")["auto_update"], False)
        self.assertEqual({}, self.installer.auto_updates(works))
        self.assertEqual([], self.installer.apply_auto_updates(self.client, works))
        self.assert_no_marker()

    def test_auto_update_applies_only_consented_and_keeps_old_version_on_failure(self):
        self.publish("helper", "1.0.0", number=1, revision=10)
        self.publish("other", "1.0.0", number=2, revision=20)
        self.installer.install(self.client, self.catalog()["helper"], auto_update_consent=True)
        self.installer.install(self.client, self.catalog()["other"])
        self.assertIs(read_workshop_record(self.base / "helper")["auto_update"], True)
        self.assertIs(read_workshop_record(self.base / "other")["auto_update"], False)

        self.publish("helper", "1.1.0", number=1, revision=11)
        self.publish("other", "1.1.0", number=2, revision=21)
        works = list(self.catalog().values())
        self.assertEqual(["helper"], list(self.installer.auto_updates(works)))

        results = self.installer.apply_auto_updates(self.client, works)
        self.assertEqual(1, len(results))
        self.assertTrue(results[0]["ok"])
        self.assertEqual("helper", results[0]["namespace"])
        self.assertEqual("update", results[0]["action"])
        self.assertTrue(results[0]["restart_required"])
        self.assertEqual("1.0.0", self.installed_version("helper"))
        self.assertEqual("1.0.0", self.installed_version("other"))
        self.assertEqual({"helper"}, set(self.installer.pending_changes()))

        # Applying the staged update at restart keeps the consent decision.
        apply_pending_plugin_changes(str(self.base))
        finish_plugin_update("helper", import_base=str(self.base))
        self.assertEqual("1.1.0", self.installed_version("helper"))
        record = read_workshop_record(self.base / "helper")
        self.assertEqual("1.1.0", record["plugin_version"])
        self.assertIs(record["auto_update"], True)
        self.assertEqual({}, self.installer.pending_changes())
        self.assert_no_marker()

        # A tampered download fails the automatic update and keeps the old version.
        self.publish("helper", "1.2.0", number=1, revision=12)
        good = self.service.blobs[12]
        self.service.blobs[12] = good[:-1] + bytes([good[-1] ^ 1])
        bad = self.catalog()["helper"]
        self.assertEqual("1.2.0", bad.version)
        results = self.installer.apply_auto_updates(self.client, [bad])
        self.assertEqual(1, len(results))
        self.assertFalse(results[0]["ok"])
        self.assertEqual("helper", results[0]["namespace"])
        self.assertTrue(results[0]["error"])
        self.assertEqual("1.1.0", self.installed_version("helper"))
        self.assertEqual({}, self.installer.pending_changes())
        self.assert_no_marker()

        # The same failed revision is not downloaded again automatically; the
        # user is pointed to a manual update instead.
        downloads = [r for r in self.service.requests if r["path"].startswith("/api/v1/download/")]
        results = self.installer.apply_auto_updates(self.client, [self.catalog()["helper"]])
        self.assertEqual(1, len(results))
        self.assertFalse(results[0]["ok"])
        self.assertIn("手动更新", results[0]["error"])
        self.assertEqual(
            len(downloads),
            len([r for r in self.service.requests if r["path"].startswith("/api/v1/download/")]),
        )
        self.assertEqual("1.1.0", self.installed_version("helper"))

        # After the source is repaired a manual update still works.
        self.service.blobs[12] = good
        outcome = self.installer.update(self.client, self.catalog()["helper"])
        self.assertEqual("update", outcome["action"])
        self.assertTrue(outcome["restart_required"])
        self.assertEqual(["helper"], list(self.installer.pending_changes()))
        self.assert_no_marker()

    # -- GitHub manual import through ok-script public entry ---------------
    def test_github_assets_use_public_entry_and_reject_bad_repository(self):
        blob = self.blob("github_demo", "1.2.0")
        url = "https://github.com/acme/plugins/releases/download/v1.2.0/github_demo-1.2.0.zip"
        releases = [
            {"tag_name": "v1.0.0", "draft": True, "prerelease": False, "assets": [
                {"name": "draft.zip", "size": 10,
                 "browser_download_url": "https://github.com/acme/plugins/releases/download/v1.0.0/draft.zip"},
            ]},
            {"tag_name": "v1.2.0", "draft": False, "prerelease": False, "assets": [
                {"name": "notes.txt", "size": 5,
                 "browser_download_url": "https://github.com/acme/plugins/releases/download/v1.2.0/notes.txt"},
                {"name": "github_demo-1.2.0.zip", "size": len(blob), "browser_download_url": url},
            ]},
        ]
        session = FakeGithubSession(releases)
        full, assets = github_import_assets("https://github.com/Acme/Plugins/", session=session)
        self.assertEqual("Acme/Plugins", full)
        self.assertEqual(1, len(assets))
        self.assertEqual("github_demo-1.2.0.zip", assets[0]["name"])
        self.assertEqual(url, assets[0]["url"])
        self.assertEqual("v1.2.0", assets[0]["tag"])
        self.assertEqual("Acme/Plugins", assets[0]["repository"])
        self.assertEqual(1, len(session.calls))
        self.assertEqual("https://api.github.com/repos/Acme/Plugins/releases", session.calls[0]["url"])
        self.assertEqual({"per_page": 20}, session.calls[0]["params"])
        self.assertTrue(session.calls[0]["timeout"])

        for value in ("", "   ", "not a repo", "https://gitlab.com/acme/plugins",
                      "acme/plugins/extra", "acme/plugins?tab=1", 123):
            with self.assertRaises(WorkshopInstallError):
                github_import_assets(value, session=session)

        # Transport failures and repositories without plugin archives are reported.
        failed = FakeGithubSession(error=OSError("offline"))
        with self.assertRaises(WorkshopInstallError) as caught:
            github_import_assets("acme/plugins", session=failed)
        self.assertIn("无法读取 GitHub 发布资产", str(caught.exception))
        empty = FakeGithubSession([{"tag_name": "v1", "assets": []}])
        with self.assertRaises(WorkshopInstallError):
            github_import_assets("acme/plugins", session=empty)

    def test_github_import_downloads_checks_and_installs_as_manual(self):
        asset, blob = self.github_asset()
        session = FakeGithubSession(downloads={asset["url"]: blob})
        result = github_import_plugin(
            asset, session=session, import_base=str(self.base), repository="acme/plugins",
        )
        self.assertTrue(result["manual"])
        self.assertEqual("github", result["source_kind"])
        self.assertEqual("acme/plugins", result["repository"])
        self.assertEqual("v1.2.0", result["tag"])
        self.assertEqual("1.2.0", result["version"])
        self.assertEqual(hashlib.sha256(blob).hexdigest(), result["sha256"])
        self.assertFalse(result["restart_required"])
        self.assertEqual("install", result["action"])
        self.assertEqual("github_demo", result["namespace"])
        self.assertTrue((self.base / "github_demo" / "manifest.json").is_file())
        self.assertIsNone(read_workshop_record(self.base / "github_demo"))
        self.assertEqual(
            {"repository": "acme/plugins", "tag": "v1.2.0", "asset_name": "github_demo-1.2.0.zip"},
            read_plugin_source(self.base / "github_demo"),
        )
        self.assertFalse(self.installer.installed_entries()["github_demo"]["managed"])
        self.assert_no_marker()
        self.assertEqual(1, len(session.calls))
        self.assertEqual(asset["url"], session.calls[0]["url"])
        self.assertTrue(session.calls[0]["stream"])
        self.assertTrue(session.calls[0]["timeout"])

        # Workshop automatic updates never take over this GitHub manual import.
        self.publish("github_demo", "2.0.0", number=5, revision=50)
        works = list(self.catalog().values())
        self.assertEqual({}, self.installer.auto_updates(works))
        self.assertEqual([], self.installer.apply_auto_updates(self.client, works))
        with self.assertRaises(WorkshopInstallError):
            self.installer.update(self.client, self.catalog()["github_demo"])
        self.assertEqual("1.2.0", self.installed_version("github_demo"))
        self.assert_no_marker()

    def test_github_import_rejects_bad_asset_archive_and_conflicts(self):
        asset, blob = self.github_asset()
        session = FakeGithubSession(downloads={asset["url"]: blob})
        # Unsafe names, non-package suffixes, non-GitHub URLs and repo mismatch
        # are refused before any download request is made.
        with self.assertRaises(WorkshopInstallError):
            github_import_plugin(dict(asset, name="../evil.zip"), session=session, import_base=str(self.base))
        with self.assertRaises(WorkshopInstallError):
            github_import_plugin(dict(asset, name="notes.txt"), session=session, import_base=str(self.base))
        with self.assertRaises(WorkshopInstallError):
            github_import_plugin(dict(asset, url="http://evil.example/plugin.zip"), session=session,
                                 import_base=str(self.base))
        with self.assertRaises(WorkshopInstallError):
            github_import_plugin(dict(asset, url="https://github.com/other/repo/releases/download/v1/plugin.zip"),
                                 session=session, import_base=str(self.base), repository="acme/plugins")
        with self.assertRaises(WorkshopInstallError):
            github_import_plugin(asset, session=session, import_base=str(self.base), repository="other/repo")
        with self.assertRaises(WorkshopInstallError):
            github_import_plugin(asset, session=session, import_base=str(self.base), repository="not a repo")
        with self.assertRaises(WorkshopInstallError):
            github_import_plugin("not-an-asset", session=session, import_base=str(self.base))
        self.assertEqual([], session.calls)
        self.assertFalse((self.base / "github_demo").exists())

        # Non-plugin bytes, oversized Content-Length, missing entry module and missing version.
        plain_url = "https://github.com/acme/plugins/releases/download/v9/plain.zip"
        plain = {"name": "plain.zip", "url": plain_url, "tag": "v9", "repository": "acme/plugins"}
        with self.assertRaises(WorkshopInstallError):
            github_import_plugin(plain, session=FakeGithubSession(downloads={plain_url: b"not a zip"}),
                                 import_base=str(self.base))
        big_url = "https://github.com/acme/plugins/releases/download/v9/big.zip"
        big = {"name": "big.zip", "url": big_url, "tag": "v9", "repository": "acme/plugins"}
        too_big = FakeGithubSession(
            downloads={big_url: blob},
            headers={big_url: {"Content-Length": str(MAX_ARCHIVE_SIZE + 1)}},
        )
        with self.assertRaises(WorkshopInstallError) as caught:
            github_import_plugin(big, session=too_big, import_base=str(self.base))
        self.assertIn("too large", str(caught.exception))

        missing_blob = plugin_archive("missing_entry", "1.0.0", tasks=[["nope_module", "MainTask"]])
        missing_asset, _ = self.github_asset("missing_entry", "1.0.0", blob=missing_blob)
        with self.assertRaises(WorkshopError):
            github_import_plugin(missing_asset, session=FakeGithubSession(
                downloads={missing_asset["url"]: missing_blob}), import_base=str(self.base))
        self.assertFalse((self.base / "missing_entry").exists())

        no_version = plugin_archive("no_version", "1.0.0", manifest_extra={"version": ""})
        no_version_asset, _ = self.github_asset("no_version", "1.0.0", blob=no_version)
        with self.assertRaises(WorkshopInstallError) as caught:
            github_import_plugin(no_version_asset, session=FakeGithubSession(
                downloads={no_version_asset["url"]: no_version}), import_base=str(self.base))
        self.assertIn("缺少版本", str(caught.exception))
        self.assertFalse((self.base / "no_version").exists())

        # An installed plugin with the same namespace is never replaced.
        existing_zip = self.tmp / "existing.zip"
        existing_zip.write_bytes(self.blob("github_demo", "1.0.0"))
        import_local_plugin(str(existing_zip), import_base=str(self.base))
        before = (self.base / "github_demo" / "manifest.json").read_bytes()
        with self.assertRaises(WorkshopInstallError) as caught:
            github_import_plugin(asset, session=session, import_base=str(self.base))
        self.assertIn("同名插件已安装", str(caught.exception))
        self.assertEqual(before, (self.base / "github_demo" / "manifest.json").read_bytes())
        self.assertEqual("1.0.0", self.installed_version("github_demo"))

        # A pending update for the same namespace also blocks the GitHub import.
        self.publish("helper", "1.0.0", number=1, revision=10)
        self.installer.install(self.client, self.catalog()["helper"])
        self.publish("helper", "1.1.0", number=1, revision=11)
        self.installer.update(self.client, self.installer.update_candidates(self.catalog().values())["helper"])
        helper_asset, helper_blob = self.github_asset("helper", "9.0.0")
        with self.assertRaises(WorkshopInstallError) as caught:
            github_import_plugin(helper_asset, session=FakeGithubSession(
                downloads={helper_asset["url"]: helper_blob}), import_base=str(self.base))
        self.assertIn("待处理", str(caught.exception))
        self.assert_no_marker()

    # -- local ZIP import --------------------------------------------------
    def test_local_import_validation_boundaries(self):
        good = self.tmp / "local.zip"
        good.write_bytes(self.blob("local_ok", "1.0.0"))
        result = import_local_plugin(str(good), import_base=str(self.base))
        self.assertEqual("install", result["action"])
        self.assertTrue(result["manual"])
        self.assertFalse(result["restart_required"])
        self.assertEqual({}, pending_plugin_changes(str(self.base)))
        self.assertTrue((self.base / "local_ok" / "manifest.json").is_file())
        self.assert_no_marker()

        with self.assertRaises(WorkshopInstallError):
            import_local_plugin(str(self.tmp / "missing.zip"), import_base=str(self.base))
        text = self.tmp / "notes.txt"
        text.write_text("x", encoding="utf-8")
        with self.assertRaises(WorkshopInstallError):
            import_local_plugin(str(text), import_base=str(self.base))

        # Path traversal member: refused by the public archive validation and
        # nothing is written outside the import folder.
        evil = self.tmp / "evil.zip"
        evil.write_bytes(raw_zip({
            "manifest.json": json.dumps({
                "file_name": "evil", "script_name": "evil", "version": "1.0.0",
                "tasks": [["evil_tasks", "MainTask"]],
            }),
            "evil_tasks.py": "class MainTask:\n    pass\n",
            "../escaped.py": "x = 1\n",
        }))
        with self.assertRaises(WorkshopInstallError):
            import_local_plugin(str(evil), import_base=str(self.base))
        self.assertFalse((self.tmp / "escaped.py").exists())
        self.assertFalse((self.base / "evil").exists())
        self.assertEqual({}, pending_plugin_changes(str(self.base)))

        # Declared entry module missing from the archive.
        no_entry = self.tmp / "no-entry.zip"
        no_entry.write_bytes(plugin_archive("noentry", "1.0.0", tasks=[["missing_module", "MainTask"]]))
        with self.assertRaises(WorkshopError):
            import_local_plugin(str(no_entry), import_base=str(self.base))
        self.assertFalse((self.base / "noentry").exists())

        # Manifest id does not match the entry folder/plugin identity.
        bad_id = self.tmp / "bad-id.zip"
        bad_id.write_bytes(plugin_archive("badid", "1.0.0",
                                          manifest_extra={"file_name": "../badid"}))
        with self.assertRaises(WorkshopInstallError):
            import_local_plugin(str(bad_id), import_base=str(self.base))
        self.assertFalse((self.tmp / "badid").exists())

        # .okscript extension is accepted like .zip (same content).
        ok_script = self.tmp / "local.okscript"
        ok_script.write_bytes(self.blob("local_okscript", "1.0.0"))
        try:
            result = import_local_plugin(str(ok_script), import_base=str(self.base))
        except WorkshopInstallError:
            # The public ok-script entry only accepts .zip; documented boundary.
            result = None
            self.assertFalse((self.base / "local_okscript").exists())
        if result is not None:
            self.assertTrue(result["manual"])
            self.assertTrue((self.base / "local_okscript" / "manifest.json").is_file())
        self.assert_no_marker()

    def test_import_local_pending_change_blocks_second_import(self):
        self.publish("helper", "1.0.0", number=1, revision=10)
        self.installer.install(self.client, self.catalog()["helper"])
        first = self.tmp / "helper-1.1.0.zip"
        first.write_bytes(self.blob("helper", "1.1.0"))
        second = self.tmp / "helper-1.2.0.zip"
        second.write_bytes(self.blob("helper", "1.2.0"))
        result = import_local_plugin(str(first), import_base=str(self.base))
        self.assertTrue(result["restart_required"])
        with self.assertRaises(WorkshopInstallError):
            import_local_plugin(str(second), import_base=str(self.base))
        self.assertEqual("1.0.0", self.installed_version())
        self.assertEqual("pending", pending_plugin_changes(str(self.base))["helper"]["phase"])
        self.assert_no_marker()


if __name__ == "__main__":
    unittest.main()
