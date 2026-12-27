"""Offline tests for workshop axis data works (N3b).

The "service" is the loopback-only mock bound to a random port; nothing here
logs in, uploads, writes to production or executes any downloaded content.
"""

import json
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from src import workshop_axis as axis_data
from src.axis import model
from src.workshop_client import (
    Client,
    IntegrityError,
    MAX_DATA_BYTES,
    ProtocolError,
    UnavailableError,
    WorkshopError,
    parse_work,
)
from src.workshop_install import WorkshopInstaller
from src.workshop_mock import MockWorkshopService, axis_blob, plugin_archive, work_row

TEXT = "\n".join([
    "名称: 演示轴",
    "队伍: 灰姑娘, 汀思黎, 馨西亚二世, 库拉蒂",
    "[启动]",
    "库拉蒂 绝技?, 技能",
    "+馨西亚二世 绝技?, 技能",
    "[循环]",
    "灰姑娘 技能?, 普攻 2.5秒, 绝技?",
    "库拉蒂 绝技?, 技能?",
]) + "\n"
OTHER_TEXT = "\n".join([
    "名称: 演示轴",
    "队伍: 灰姑娘",
    "[循环]",
    "灰姑娘 技能",
]) + "\n"
INVALID_TEXT = "\n".join([
    "队伍: 灰姑娘",
    "[循环]",
    "灰姑娘 跳个舞",
]) + "\n"


class AxisPayloadTest(unittest.TestCase):
    """Pure validation, preview and save-as behaviour on a temporary store."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = model.Store(Path(self.temp.name) / "axes")

    def test_read_normalizes_name_and_checks_the_local_model(self):
        axis = axis_data.read({"text": TEXT})
        self.assertEqual("演示轴", axis.name)
        self.assertEqual(("灰姑娘", "汀思黎", "馨西亚二世", "库拉蒂"), axis.team)
        self.assertEqual(13, len(axis.steps))
        self.assertEqual(6, len(axis.opening))
        self.assertEqual(7, len(axis.loop))
        self.assertEqual([], model.check(axis))
        # An axis without an explicit name falls back to the model default.
        unnamed = axis_data.read({"text": "\n".join(TEXT.split("\n")[1:])})
        self.assertEqual("新的轴", unnamed.name)

    def test_preview_is_a_read_only_description(self):
        before = model.Store(self.store.folder).names()
        text = axis_data.preview({"text": TEXT})
        self.assertEqual(before, model.Store(self.store.folder).names())
        self.assertFalse(self.store.folder.exists())
        self.assertIn("战斗轴「演示轴」", text)
        self.assertIn("队伍：1号位 灰姑娘  2号位 汀思黎  3号位 馨西亚二世  4号位 库拉蒂", text)
        self.assertIn("【启动（只打一遍）】共 6 步", text)
        self.assertIn("【循环（之后反复执行）】共 7 步", text)
        self.assertIn("1. 按 4 · 换库拉蒂", text)
        self.assertIn("按 Q · 绝技（没亮就跳过）", text)
        self.assertIn("按 3 · 换馨西亚二世（紧跟上一步）", text)
        self.assertIn("连点左键 2.5 秒 · 普攻", text)
        self.assertIn("只读预览：不会开始战斗、不会发送键鼠", text)
        # Nothing in the preview looks like a clickable link or script.
        self.assertNotIn("<script", text)
        self.assertNotIn("http://", text)
        self.assertNotIn("https://", text)

    def test_read_rejects_malformed_payload_shapes(self):
        for payload in (None, [], "text", 5, {}, {"text": TEXT, "extra": 1}, {"body": TEXT}):
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError) as caught:
                    axis_data.read(payload)
                self.assertIn("数据格式不对", str(caught.exception))
        for text in (5, None, b"bytes", "", "   \n "):
            with self.subTest(text=text):
                with self.assertRaises(ValueError) as caught:
                    axis_data.read({"text": text})
                self.assertIn("空的", str(caught.exception))

    def test_read_enforces_size_line_character_and_step_limits(self):
        with self.assertRaises(ValueError) as caught:
            axis_data.read({"text": "a" * (axis_data.MAX_TEXT + 1)})
        self.assertIn("太长", str(caught.exception))
        with self.assertRaises(ValueError) as caught:
            axis_data.read({"text": "a" + "\n" * axis_data.MAX_LINES})
        self.assertIn("行数太多", str(caught.exception))
        with self.assertRaises(ValueError) as caught:
            axis_data.read({"text": TEXT.rstrip("\n") + "\x01"})
        self.assertIn("控制字符", str(caught.exception))
        # Two steps per line (switch + skill): 202 decoded steps exceed the
        # workshop cap of 200 while the local model still accepts the text.
        lines = axis_data.MAX_STEPS // 2 + 1
        steps = "\n".join(["灰姑娘 技能"] * lines)
        with self.assertRaises(ValueError) as caught:
            axis_data.read({"text": "队伍: 灰姑娘\n[循环]\n" + steps})
        message = str(caught.exception)
        self.assertIn("步骤太多", message)

    def test_read_rejects_invalid_axis_content_and_names(self):
        with self.assertRaises(ValueError) as caught:
            axis_data.read({"text": INVALID_TEXT})
        message = str(caught.exception)
        self.assertIn("这条轴不能用", message)
        self.assertIn("第 3 行", message)
        # Missing loop steps: the local model does not accept a draft.
        with self.assertRaises(ValueError) as caught:
            axis_data.read({"text": "队伍: 灰姑娘\n[启动]\n灰姑娘 技能\n"})
        self.assertIn("这条轴不能用", str(caught.exception))
        # The local model allows up to 20 characters per member; a workshop
        # axis is stricter (16) because of the protocol cap.
        long_member = "甲" * 17
        with self.assertRaises(ValueError) as caught:
            axis_data.read({"text": f"队伍: {long_member}\n[循环]\n{long_member} 技能\n"})
        self.assertIn("角色名太长", str(caught.exception))
        # Names are limited to the local model's 30 characters.
        with self.assertRaises(ValueError):
            axis_data.read({"text": "名称: " + "长" * 31 + "\n" + "\n".join(TEXT.split("\n")[1:])})

    def test_save_never_overwrites_or_changes_the_active_axis(self):
        self.assertEqual(self.store.names(), [])
        existing = model.parse(OTHER_TEXT)
        self.assertEqual("演示轴", existing.name)
        self.store.save(existing)
        self.store.use("演示轴")
        original = (self.store.folder / "演示轴.axis").read_text("utf-8")
        using_before = (self.store.folder / model.Store.USING).read_text("utf-8")

        saved = axis_data.save({"text": TEXT}, store=self.store)
        self.assertEqual("演示轴 2", saved)
        self.assertEqual(["演示轴", "演示轴 2"], self.store.names())
        self.assertEqual(original, (self.store.folder / "演示轴.axis").read_text("utf-8"))
        self.assertEqual(using_before, (self.store.folder / model.Store.USING).read_text("utf-8"))
        self.assertEqual("演示轴", self.store.using())
        loaded = self.store.load("演示轴 2")
        self.assertEqual("演示轴 2", loaded.name)
        self.assertEqual(13, len(loaded.steps))
        self.assertIn("普攻 2.5秒", (self.store.folder / "演示轴 2.axis").read_text("utf-8"))
        # Saving the same work again makes another numbered copy.
        self.assertEqual("演示轴 3", axis_data.save({"text": TEXT}, store=self.store))
        self.assertEqual(original, (self.store.folder / "演示轴.axis").read_text("utf-8"))
        self.assertEqual(using_before, (self.store.folder / model.Store.USING).read_text("utf-8"))

    def test_save_rejects_bad_payload_without_touching_the_store(self):
        self.store.save(model.parse(OTHER_TEXT))
        before = sorted(p.name for p in self.store.folder.iterdir())
        content = (self.store.folder / "演示轴.axis").read_text("utf-8")
        for payload in ({"text": INVALID_TEXT}, {"text": ""}, None):
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError):
                    axis_data.save(payload, store=self.store)
        self.assertEqual(before, sorted(p.name for p in self.store.folder.iterdir()))
        self.assertEqual(content, (self.store.folder / "演示轴.axis").read_text("utf-8"))
        with self.assertRaises(TypeError):
            axis_data.save({"text": TEXT}, store=object())


class WorkshopAxisServiceTest(unittest.TestCase):
    """Client, public installer boundary and mock service over real loopback."""

    def setUp(self):
        self.service = MockWorkshopService().start()
        self.addCleanup(self.service.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name) / "ok_import"
        self.base.mkdir()
        self.client = Client(self.service.origin, app_version="1.1.0")

    def publish_axis(self, number, plugin_id="demo-axis", version="1.0.0", blob=None, **overrides):
        blob = axis_blob(TEXT) if blob is None else blob
        kind = overrides.pop("kind", "axis")
        schema = overrides.pop("schema", 1)
        row = work_row(number, plugin_id, version, blob, kind=kind, schema=schema, **overrides)
        self.service.add(row, blob)
        return row

    def publish_plugin(self, number=1, plugin_id="helper", version="1.0.0"):
        blob = plugin_archive(plugin_id, version)
        row = work_row(number, plugin_id, version, blob)
        self.service.add(row, blob)
        return row

    def test_catalog_detail_preview_and_save_over_loopback(self):
        self.publish_plugin(1, "helper")
        self.publish_axis(21, "demo-axis", "1.0.0", revision=210, title="演示轴")
        items, login = self.client.listing()
        self.assertEqual("", login)
        by_id = {work.id: work for work in items}
        self.assertEqual({"helper", "demo-axis"}, set(by_id))
        work = by_id["demo-axis"]
        self.assertEqual("axis", work.kind)
        self.assertEqual(1, work.schema)
        self.assertFalse(work.is_plugin)
        self.assertTrue(self.client.supports_preview(work))
        # Lookup by share code and detail both resolve the axis work.
        self.assertEqual(work.id, self.client.by_code(work.code).id)
        self.assertEqual(work.id, self.client.detail(21)[0].id)
        published, _versions = self.client.detail_for_published(str(work.number))
        self.assertEqual(work.id, published.id)

        preview = self.client.preview(work)
        self.assertIn("战斗轴「演示轴」", preview)
        self.assertIn("连点左键 2.5 秒 · 普攻", preview)
        self.assertEqual({"text": TEXT}, self.client.data(work))

        store = model.Store(Path(self.temp.name) / "axes")
        self.store_existing_with_active(store)
        active_before = (store.folder / model.Store.USING).read_text("utf-8")
        old_before = (store.folder / "演示轴.axis").read_text("utf-8")
        saved = axis_data.save(self.client.data(work), store=store)
        self.assertEqual("演示轴 2", saved)
        self.assertEqual("演示轴", store.using())
        self.assertEqual(active_before, (store.folder / model.Store.USING).read_text("utf-8"))
        self.assertEqual(old_before, (store.folder / "演示轴.axis").read_text("utf-8"))

    def store_existing_with_active(self, store):
        store.save(model.parse(OTHER_TEXT))
        store.use("演示轴")

    def test_untyped_client_never_sees_or_downloads_new_kind(self):
        self.publish_axis(21, "demo-axis", revision=210)
        origin = self.service.origin
        plain = urllib.request.Request(
            origin + "/api/v1/works?tab=all", headers={"X-Workshop": "1", "Accept": "application/json"})
        with urllib.request.urlopen(plain, timeout=10) as response:
            load_plain = json.loads(response.read().decode("utf-8"))
        self.assertEqual([], load_plain["items"])
        typed_request = urllib.request.Request(
            origin + "/api/v1/works?tab=all",
            headers={"X-Workshop": "1", "X-Workshop-Types": "1", "Accept": "application/json"})
        with urllib.request.urlopen(typed_request, timeout=10) as response:
            load_typed = json.loads(response.read().decode("utf-8"))
        self.assertEqual(["demo-axis"], [row["slug"] for row in load_typed["items"]])
        for path in ("/api/v1/works/21", "/api/v1/download/210"):
            with self.subTest(path=path):
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    urllib.request.urlopen(urllib.request.Request(
                        origin + path, headers={"X-Workshop": "1"}), timeout=10)
                self.assertEqual(404, caught.exception.code)
        # The client opts in to typed rows itself and downloads the axis body.
        items = self.client.listing()[0]
        self.assertEqual(["demo-axis"], [work.id for work in items])
        self.assertIn("战斗轴「演示轴」", self.client.preview(items[0]))
        downloads = [row for row in self.service.requests if row["path"].startswith("/api/v1/download/")]
        self.assertTrue(downloads)
        self.assertEqual("1", downloads[-1]["headers"].get("x-workshop-types"))

    def test_unpublished_incompatible_unknown_and_plugin_boundary(self):
        self.publish_plugin(35, "helper")
        self.publish_axis(31, "withdrawn-axis", status="withdrawn", reason="下架")
        self.publish_axis(32, "future-axis", minimum="9.0.0")
        self.publish_axis(33, "task-axis", blob=axis_blob(TEXT, kind="task"), kind="task")
        self.publish_axis(34, "future-schema-axis", blob=axis_blob(TEXT, schema=2), schema=2)
        withdrawn = self.client.detail(31)[0]
        future = self.client.detail(32)[0]
        task = self.client.detail(33)[0]
        wrong_schema = self.client.detail(34)[0]
        plugin = self.client.detail(35)[0]
        self.assertEqual(("task", 1), (task.kind, task.schema))
        self.assertEqual(("axis", 2), (wrong_schema.kind, wrong_schema.schema))

        self.assertTrue(self.client.supports_preview(withdrawn))
        self.assertTrue(self.client.supports_preview(future))
        self.assertFalse(self.client.supports_preview(task))
        self.assertFalse(self.client.supports_preview(wrong_schema))
        for work, text in ((withdrawn, "该版本不可下载"), (future, "该版本不可下载"),
                           (task, "该作品当前不能预览或另存"), (wrong_schema, "该作品当前不能预览或另存")):
            with self.subTest(work=work.id):
                with self.assertRaises(UnavailableError) as caught:
                    self.client.preview(work)
                self.assertIn(text, str(caught.exception))
                with self.assertRaises(UnavailableError):
                    self.client.data(work)
        downloads_before = len([r for r in self.service.requests if "/download/" in r["path"]])

        installer = WorkshopInstaller(self.service.origin, import_base=self.base, app_version="1.1.0")
        for work in (withdrawn, future, task, wrong_schema):
            with self.subTest(install=work.id):
                with self.assertRaises(UnavailableError):
                    installer.install(self.client, work)
                with self.assertRaises(UnavailableError):
                    self.client.prepare(work)
                with self.assertRaises(UnavailableError):
                    installer.update(self.client, work)
        self.assertEqual([], sorted(p.name for p in self.base.iterdir()))
        self.assertEqual(downloads_before, len([r for r in self.service.requests if "/download/" in r["path"]]),
                         "data works must never reach the plugin download path")

        # The plugin path still works and only plugins get installed.
        prepared = self.client.prepare(plugin)
        try:
            self.assertEqual("helper", prepared.manifest["file_name"])
            self.assertTrue(Path(prepared.path).is_file())
        finally:
            prepared.close()
        result = installer.install(self.client, plugin)
        self.assertIn("folder", result)
        self.assertTrue((self.base / "helper" / "manifest.json").is_file())
        self.assertFalse((self.base / "demo-axis").exists())
        self.assertEqual(["helper"], sorted(p.name for p in self.base.iterdir()))

    def test_tampered_downloads_and_invalid_content_are_rejected(self):
        good = axis_blob(TEXT)
        other = axis_blob(TEXT + "\n")
        cases = []
        # Row hash computed from a different body than the one served.
        self.service.add(work_row(41, "hash-mismatch", "1.0.0", good, kind="axis", schema=1, revision=410), other)
        cases.append(("工坊数据大小或摘要不符", 41))
        # Row size larger than the served body.
        self.service.add(work_row(42, "size-large", "1.0.0", good, kind="axis", schema=1, revision=420,
                                  bytes=len(good) + 10), good)
        cases.append(("工坊数据大小或摘要不符", 42))
        # Row size smaller than the served body (transport limit trips).
        self.service.add(work_row(43, "size-small", "1.0.0", good, kind="axis", schema=1, revision=430,
                                  bytes=len(good) - 10), good)
        cases.append(("工坊数据大小或摘要不符", 43))
        # Correct hash and size, but JSON that is not an object.
        not_object = b"[]"
        self.service.add(work_row(44, "not-object", "1.0.0", not_object, kind="axis", schema=1, revision=440),
                         not_object)
        cases.append(("工坊数据内容与条目不符", 44))
        # Extra top-level key.
        extra = axis_blob(TEXT, extra={"extra": 1})
        self.service.add(work_row(45, "extra-key", "1.0.0", extra, kind="axis", schema=1, revision=450), extra)
        cases.append(("工坊数据内容与条目不符", 45))
        # kind inside the document differs from the catalog row.
        wrong_kind = axis_blob(TEXT, kind="plugin", schema=1)
        self.service.add(work_row(46, "wrong-kind", "1.0.0", wrong_kind, kind="axis", schema=1, revision=460),
                         wrong_kind)
        cases.append(("工坊数据内容与条目不符", 46))
        # schema inside the document differs.
        wrong_schema = axis_blob(TEXT, schema=2)
        self.service.add(work_row(47, "wrong-schema-doc", "1.0.0", wrong_schema, kind="axis", schema=1,
                                  revision=470), wrong_schema)
        cases.append(("工坊数据内容与条目不符", 47))
        # data is not an object.
        data_text = axis_blob(TEXT, data="text")
        self.service.add(work_row(48, "data-not-object", "1.0.0", data_text, kind="axis", schema=1, revision=480),
                         data_text)
        cases.append(("工坊数据内容与条目不符", 48))
        # data has extra keys next to text.
        data_extra = axis_blob(TEXT, data={"text": TEXT, "run": "yes"})
        self.service.add(work_row(49, "data-extra", "1.0.0", data_extra, kind="axis", schema=1, revision=490),
                         data_extra)
        cases.append(("数据格式不对", 49))
        # Well-formed JSON that is not a valid axis text.
        bad_axis = axis_blob(INVALID_TEXT)
        self.service.add(work_row(50, "bad-axis", "1.0.0", bad_axis, kind="axis", schema=1, revision=500), bad_axis)
        cases.append(("这条轴不能用", 50))
        # Malformed JSON with matching hash/size.
        garbage = b"{not json"
        self.service.add(work_row(51, "garbage", "1.0.0", garbage, kind="axis", schema=1, revision=510), garbage)
        cases.append(("工坊数据格式无效", 51))
        # Duplicate JSON keys.
        duplicate = b'{"kind":"axis","schema":1,"data":{"text":"x"},"data":{"text":"y"}}'
        self.service.add(work_row(52, "duplicate", "1.0.0", duplicate, kind="axis", schema=1, revision=520), duplicate)
        cases.append(("重复字段", 52))

        for message, number in cases:
            work = self.client.detail(number)[0]
            expected = ProtocolError if message.startswith("工坊数据格式") or message == "重复字段" else IntegrityError
            with self.subTest(number=number, message=message):
                # 49 and 50 are intact downloads whose content is only checked
                # when the preview handler reads it.
                if number in (49, 50):
                    self.assertIn("text", self.client.data(work))
                else:
                    with self.assertRaises(expected) as caught:
                        self.client.data(work)
                    self.assertIn(message, str(caught.exception))
                with self.assertRaises(expected) as caught:
                    self.client.preview(work)
                self.assertIn(message, str(caught.exception))

    def test_oversized_data_row_and_unknown_kind_are_rejected_at_parse(self):
        self.assertEqual(256 * 1024, MAX_DATA_BYTES)
        row = work_row(60, "too-big", "1.0.0", b"x", kind="axis", schema=1, bytes=MAX_DATA_BYTES + 1)
        with self.assertRaises(ProtocolError):
            parse_work(row)
        # A plugin row may still be up to 8 MiB; data works are held to 256 KiB.
        plugin_row = work_row(61, "plugin-size", "1.0.0", b"x", bytes=MAX_DATA_BYTES + 1)
        work = parse_work(plugin_row)
        self.assertEqual(MAX_DATA_BYTES + 1, work.size)
        # kind/schema must be both present or both absent.
        partial = work_row(62, "partial", "1.0.0", b"x")
        partial.pop("schema")
        with self.assertRaises(ProtocolError):
            parse_work(partial)
        self.assertFalse(Client(self.service.origin, app_version="1.1.0").supports_preview(
            parse_work(work_row(63, "task-kind", "1.0.0", b"x", kind="task", schema=1))))

    def test_unknown_preview_handler_cannot_be_injected(self):
        self.publish_axis(21, "demo-axis", revision=210)
        work = self.client.detail(21)[0]
        client = Client(self.service.origin, app_version="1.1.0", previews={})
        self.assertFalse(client.supports_preview(work))
        with self.assertRaises(UnavailableError):
            client.preview(work)
        client = Client(self.service.origin, app_version="1.1.0",
                        previews={("axis", 1): lambda data: ""})
        with self.assertRaises(IntegrityError) as caught:
            client.preview(work)
        self.assertIn("预览内容无效", str(caught.exception))
        client = Client(self.service.origin, app_version="1.1.0",
                        previews={("axis", 1): lambda data: "x" * 40000})
        with self.assertRaises(IntegrityError) as caught:
            client.preview(work)
        self.assertIn("预览内容无效", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
