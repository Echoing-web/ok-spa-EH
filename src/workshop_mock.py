"""Loopback-only workshop service double and plugin archive factory for tests.

This is a test/local-development stand-in for the old-plugin workshop protocol
used by the client.  It never binds a non-loopback address, never uses
credentials, and only serves the synthetic rows and blobs a caller registers.
"""

from __future__ import annotations

import hashlib
import json
import threading
import zipfile
from io import BytesIO
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

_FIXED_TIME = (2026, 1, 1, 0, 0, 0)
_DEFAULT_TASK_SOURCE = "class MainTask:\n    pass\n"


def _member(name: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, date_time=_FIXED_TIME)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o644 << 16
    return info


def plugin_archive(
    plugin_id: str = "helper",
    version: str = "1.0.0",
    *,
    script_name: str | None = None,
    tasks: list | None = None,
    custom_tabs: list | None = None,
    files: dict | None = None,
    manifest_extra: dict | None = None,
    entry_source: str | None = None,
    folder: str | None = None,
) -> bytes:
    """Build a plugin ZIP with a valid public ok-script manifest.

    ``entry_source`` replaces the default entry module source, which lets a
    test detect (by a marker file) whether anything ever imported the plugin.
    """
    module = plugin_id.replace("-", "_")
    if tasks is None:
        tasks = [[f"{module}_tasks", "MainTask"]]
    if custom_tabs is None:
        custom_tabs = []
    manifest = {
        "file_name": plugin_id,
        "script_name": script_name or plugin_id,
        "version": version,
        "tasks": tasks,
        "custom_tabs": custom_tabs,
    }
    if manifest_extra:
        manifest.update(manifest_extra)
    members: dict[str, str | bytes] = {}
    for name, content in (files or {}).items():
        members[name] = content
    if f"{module}_tasks.py" not in members:
        members[f"{module}_tasks.py"] = entry_source or _DEFAULT_TASK_SOURCE
    members["manifest.json"] = json.dumps(manifest, ensure_ascii=False)
    prefix = f"{folder}/" if folder else ""
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(members):
            data = members[name]
            payload = data.encode("utf-8") if isinstance(data, str) else data
            archive.writestr(_member(prefix + name), payload)
    return buffer.getvalue()


def work_row(
    number: int,
    plugin_id: str,
    version: str,
    blob: bytes,
    *,
    revision: int | None = None,
    author: str = "tester",
    title: str | None = None,
    description: str = "Test work description",
    category: str = "utility",
    minimum: str = "1.0.0",
    kind: str | None = "plugin",
    schema: int | None = 1,
    status: str = "published",
    tags: list | None = None,
    updated: int = 1_700_000_000,
    downloads: int = 0,
    notes: str = "",
    **overrides,
) -> dict:
    """Build one catalog/detail row matching the old plugin protocol.

    Pass ``kind=None, schema=None`` for a legacy row without type markers.
    Extra keyword arguments override or add fields for negative tests.
    """
    row = {
        "id": number,
        "slug": plugin_id,
        "title": title or f"{plugin_id} title",
        "description": description,
        "category": category,
        "version": version,
        "minimum": minimum,
        "author": author,
        "tags": list(tags or ["utility"]),
        "updated": updated,
        "downloads": downloads,
        "likes": 0,
        "ratings": 0,
        "rating": 0,
        "stars": 0,
        "notes": notes,
        "status": status,
        "reason": "",
        "bytes": len(blob),
        "hash": hashlib.sha256(blob).hexdigest(),
        "revision": revision if revision is not None else number * 10,
        "cover": False,
    }
    if kind is not None:
        row["kind"] = kind
    if schema is not None:
        row["schema"] = schema
    row.update(overrides)
    return row


def axis_blob(
    text: str,
    *,
    kind: str = "axis",
    schema: int = 1,
    data=None,
    extra=None,
) -> bytes:
    """Build the JSON download body of an axis data work (or a tampered one)."""
    document = {"kind": kind, "schema": schema, "data": {"text": text} if data is None else data}
    if extra:
        document.update(extra)
    return json.dumps(document, ensure_ascii=False).encode("utf-8")


def _plugin_like(row) -> bool:
    """Legacy rows (no kind/schema) and explicit plugin/1 rows are plugins."""
    return row.get("kind", "plugin") == "plugin" and row.get("schema", 1) == 1


def _visible(row, typed: bool) -> bool:
    """New-type rows are only served to a client that opted in (X-Workshop-Types)."""
    return typed or _plugin_like(row)


class _Handler(BaseHTTPRequestHandler):
    server_version = "WorkshopMock/1.0"

    def log_message(self, format, *args):  # noqa: A002 - silence test server
        return

    def _send(self, status: int, body: bytes, headers: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Vary", "X-Workshop-Types")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command == "HEAD":
            return
        try:
            self.wfile.write(body)
        except OSError:
            return

    def _json(self, status: int, document) -> None:
        self._send(status, json.dumps(document, ensure_ascii=False).encode("utf-8"))

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        service: MockWorkshopService = self.server.service
        service.requests.append({
            "method": self.command,
            "path": self.path,
            "headers": {key.lower(): value for key, value in self.headers.items()},
        })
        typed = self.headers.get("X-Workshop-Types") == "1"
        parsed = urlsplit(self.path)
        override = service.overrides.get(parsed.path)
        if override is not None:
            status, body, headers = _normalize_override(override)
            self._send(status, body, headers)
            return
        if parsed.path == "/api/v1/works":
            items = [row for row in service.rows if isinstance(row, dict) and _visible(row, typed)]
            self._json(200, {"items": items, "user": service.user})
            return
        if parsed.path.startswith("/api/v1/works/"):
            raw = parsed.path[len("/api/v1/works/"):]
            if not raw.isdigit():
                self._json(404, {"detail": "not found"})
                return
            number = int(raw)
            versions = [
                row for row in service.rows
                if isinstance(row, dict) and row.get("id") == number and _visible(row, typed)
            ]
            if not versions:
                self._json(404, {"detail": "not found"})
                return
            self._json(200, {"versions": versions, "comments": [], "user": service.user, "admin": False})
            return
        if parsed.path.startswith("/api/v1/download/"):
            raw = parsed.path[len("/api/v1/download/"):]
            if not raw.isdigit() or int(raw) not in service.blobs:
                self._json(404, {"detail": "not found"})
                return
            row = next(
                (item for item in service.rows
                 if isinstance(item, dict) and item.get("revision") == int(raw)),
                None,
            )
            if row is not None and not _visible(row, typed):
                self._json(404, {"detail": "not found"})
                return
            blob = service.blobs[int(raw)]
            self.send_response(200)
            content_type = "application/zip" if row is None or _plugin_like(row) else "application/json; charset=utf-8"
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(blob)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Vary", "X-Workshop-Types")
            self.end_headers()
            if self.command == "HEAD":
                return
            try:
                self.wfile.write(blob)
            except OSError:
                return
            return
        self._json(404, {"detail": "not found"})

    def do_POST(self):
        self._json(405, {"detail": "read-only mock service"})


def _normalize_override(override):
    if isinstance(override, (bytes, bytearray)):
        return 200, bytes(override), {}
    if callable(override):
        override = override()
        return _normalize_override(override)
    if isinstance(override, tuple):
        if len(override) == 2:
            status, body = override
            headers = {}
        elif len(override) == 3:
            status, body, headers = override
        else:
            raise ValueError("invalid override tuple")
        if isinstance(status, str) and status == "redirect":
            return 302, b"", {"Location": str(body)}
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        return int(status), bytes(body), dict(headers or {})
    raise ValueError("invalid override")


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    block_on_close = False


class MockWorkshopService:
    """Threaded HTTP workshop double bound to 127.0.0.1 on a random port."""

    def __init__(self, host: str = "127.0.0.1"):
        if host not in ("127.0.0.1", "localhost"):
            raise ValueError("mock workshop service only binds loopback")
        self.host = "127.0.0.1"
        self.rows: list[dict] = []
        self.blobs: dict[int, bytes] = {}
        self.overrides: dict[str, object] = {}
        self.user: dict | None = None
        self.requests: list[dict] = []
        self._server: _Server | None = None
        self._thread: threading.Thread | None = None

    @property
    def origin(self) -> str:
        if self._server is None:
            raise RuntimeError("mock workshop service is not running")
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def add(self, row: dict, blob: bytes | None = None) -> dict:
        """Register a catalog row and optionally the blob for its revision."""
        self.rows.append(row)
        if blob is not None:
            self.blobs[int(row["revision"])] = blob
        return row

    def start(self) -> "MockWorkshopService":
        if self._server is not None:
            return self
        server = _Server((self.host, 0), _Handler)
        server.service = self
        self._server = server
        self._thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05},
                                        name="workshop-mock", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        server, self._server = self._server, None
        thread, self._thread = self._thread, None
        if server is not None:
            server.shutdown()
            server.server_close()
        if thread is not None:
            thread.join(timeout=5)

    def __enter__(self) -> "MockWorkshopService":
        return self.start()

    def __exit__(self, *_exc) -> None:
        self.stop()
