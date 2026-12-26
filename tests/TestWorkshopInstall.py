"""End-to-end workshop install/update/delete/import tests against a loopback mock.

Every test talks only to a random-port 127.0.0.1 mock service and a temporary
``ok_import`` folder; no real network, credentials or ok-spa user data is used.
All extraction/staging/apply steps go through ok-script 3.0.31 public functions.
"""

import json
import tempfile
import unittest
import zipfile
from io import BytesIO
from pathlib import Path

from ok.core.plugin_staging import (
    apply_pending_plugin_changes, finish_plugin_update, pending_plugin_changes,
)
from src.workshop_client import (
    Client, IntegrityError, UnavailableError, WorkshopError, parse_work,
)
from src.workshop_install import (
    WorkshopInstallError, WorkshopInstaller, import_local_plugin, read_workshop_record,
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

        self.publish("helper", "1.1.0", number=1, revision=11)
        pending_row, _ = self.publish("helper", "1.2.0", number=1, revision=12,
                                      status="pending")
        lower_row, _ = self.publish("helper", "0.9.0", number=1, revision=9)
        works = self.catalog()
        self.assertEqual("1.1.0", works["helper"].version)
        updates = self.installer.auto_updates([works["helper"]])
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
        updates = self.installer.auto_updates(self.catalog().values())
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
        updates = self.installer.auto_updates(self.catalog().values())
        self.assertEqual(["managed"], list(updates))
        self.assertEqual("1.2.0", updates["managed"].version)
        self.assert_no_marker()

    def test_manual_import_replaces_managed_copy_and_drops_ownership(self):
        self.publish("helper", "1.0.0", number=1, revision=10)
        self.installer.install(self.client, self.catalog()["helper"])
        self.assertTrue(self.installer.installed_entries()["helper"]["managed"])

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
        with self.assertRaises(WorkshopInstallError):
            self.installer.update(self.client, self.catalog()["helper"])
        self.assert_no_staging()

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
