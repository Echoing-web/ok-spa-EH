"""Read-only workshop protocol client.

The client has no built-in service address and no credentials.  Callers supply
an origin (HTTPS, or loopback HTTP for a local service) and may inject a
transport.  Downloaded plugin archives are validated without importing or
executing any code from them; installation is delegated elsewhere to the
public ok-script plugin entry points.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from src import workshop_axis

MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_PLUGIN_BYTES = 8 * 1024 * 1024
# A data work (kind=axis schema=1) is text only and much smaller than a plugin.
MAX_DATA_BYTES = 256 * 1024
MAX_PREVIEW_CHARS = 32768
MAX_LISTING_ROWS = 150
MAX_DETAIL_VERSIONS = 200
# Uncompressed content cap for an inspected package; the public ok-script
# validator also caps member count, paths, links and total unpacked size.
_MAX_UNPACKED_BYTES = 64 * 1024 * 1024

STATUSES = ("published", "pending", "withdrawn", "rejected")
PLUGIN_KIND = "plugin"
PLUGIN_SCHEMA = 1
PLUGIN_SOURCE_FILE = ".ok-plugin-source.json"
SOURCE_FILE_VERSION = 1
# Data works this client can read: (kind, schema) -> preview handler(payload).
PREVIEWS = {("axis", 1): workshop_axis.preview}

_VERSION = re.compile(r"v?(\d{1,6})\.(\d{1,6})\.(\d{1,6})")
_SLUG = re.compile(r"[a-z0-9][a-z0-9_-]*")
_KIND = re.compile(r"[a-z][a-z0-9_-]*")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_RESERVED = re.compile(r"con|prn|aux|nul|com[1-9]|lpt[1-9]")
_SHARE_CODE = re.compile(r"SP-([1-9][0-9]{0,11})", re.IGNORECASE)
_HTTPS_ORIGIN = re.compile(r"https://[A-Za-z0-9.-]+(?::\d{1,5})?")
_LOOPBACK_ORIGIN = re.compile(r"http://(?:127\.0\.0\.1|localhost|\[::1\])(?::\d{1,5})?")


class WorkshopError(ValueError):
    """Base class for failures that are safe to show to the user."""


class TransportError(WorkshopError):
    """The service could not be reached or returned a non-success response."""


class RedirectRejected(WorkshopError):
    """The service tried to redirect the client; redirects are never followed."""


class ResponseTooLarge(WorkshopError):
    """A response exceeded the size limit allowed by the caller."""


class ProtocolError(WorkshopError):
    """The service returned malformed or inconsistent data."""


class NotFoundError(WorkshopError):
    """The requested work or version is not available from the service."""


class UnavailableError(WorkshopError):
    """The work exists but cannot be downloaded or used in this state."""


class IntegrityError(WorkshopError):
    """Downloaded package bytes, manifest or entry points failed verification."""


def version_tuple(value: str) -> tuple[int, int, int]:
    """Parse a workshop release version; raise ValueError for anything else."""
    match = _VERSION.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise ValueError("invalid workshop version")
    return tuple(int(part) for part in match.groups())


def normalize_origin(origin: str) -> str:
    """Validate an explicitly configured origin and return it without a slash.

    Only HTTPS origins and loopback HTTP origins are accepted.  URL userinfo,
    paths, queries and fragments are rejected so a stored origin cannot smuggle
    credentials or arbitrary endpoints.
    """
    if not isinstance(origin, str):
        raise ValueError("workshop origin must be a string")
    value = origin.strip().rstrip("/")
    if not (_HTTPS_ORIGIN.fullmatch(value) or _LOOPBACK_ORIGIN.fullmatch(value)):
        raise ValueError("workshop origin must be HTTPS or loopback HTTP")
    parsed = urlsplit(value)
    try:
        port = parsed.port
    except ValueError as error:
        raise ValueError("workshop origin has an invalid port") from error
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("workshop origin has an invalid port")
    if parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path:
        raise ValueError("workshop origin must not contain credentials or a path")
    return value


def is_loopback_origin(origin: str) -> bool:
    host = urlsplit(origin).hostname
    return host in {"127.0.0.1", "localhost", "::1"}


def parse_share_code(value) -> int | None:
    """Return the numeric id of an ``SP-123`` share code, else None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if 1 <= value <= 10**12 else None
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text.isdigit() and text.isascii():
        number = int(text)
        return number if 1 <= number <= 10**12 else None
    match = _SHARE_CODE.fullmatch(text.lower())
    return int(match.group(1)) if match else None


@dataclass(frozen=True)
class Work:
    """One validated workshop row (a work or one of its versions)."""

    id: str
    name: str
    description: str
    category: str
    version: str
    minimum: str
    kind: str
    schema: int
    sha256: str
    number: int
    revision: int
    author: str
    tags: tuple[str, ...]
    updated: int
    downloads: int
    likes: int
    ratings: int
    rating: float
    stars: int
    notes: str
    status: str
    reason: str
    size: int
    cover: bool = False
    liked: bool = False
    saved: bool = False
    follow: bool = False

    @property
    def is_plugin(self) -> bool:
        return (self.kind, self.schema) == (PLUGIN_KIND, PLUGIN_SCHEMA)

    @property
    def code(self) -> str:
        return f"SP-{self.number}"

    def is_compatible(self, app_version: str) -> bool:
        try:
            current = version_tuple(str(app_version).split("-", 1)[0])
            needed = version_tuple(self.minimum)
        except ValueError:
            return False
        return current >= needed

    def matches(self, query: str = "", category: str = "") -> bool:
        haystack = " ".join((
            self.id, self.name, self.description, self.category,
            "@" + self.author, self.code, *self.tags,
        )).casefold()
        terms = query.casefold().split()
        return (not category or category == self.category) and all(
            term.lstrip("#") in haystack for term in terms
        )


def _text(row, key, maximum, *, empty=False, multiline=False, default=None):
    if key not in row:
        if default is not None:
            return default
        raise ProtocolError("工坊数据缺少字段")
    value = row[key]
    if not isinstance(value, str) or len(value) > maximum:
        raise ProtocolError("工坊文字字段无效")
    if not empty and not value.strip():
        raise ProtocolError("工坊文字字段为空")
    for char in value:
        code = ord(char)
        if char in "<>" or code == 0 or code == 127 or (code < 32 and not (
                multiline and char in "\n\r\t")):
            raise ProtocolError("工坊文字字段含控制字符")
    return value


def _integer(row, key, start=0, end=10**12, *, default=None):
    if key not in row:
        if default is not None:
            return default
        raise ProtocolError("工坊数据缺少字段")
    value = row[key]
    if type(value) is not int or not start <= value <= end:
        raise ProtocolError("工坊数值字段无效")
    return value


def parse_work(row) -> Work:
    """Validate one catalog/detail row and return a Work.

    Legacy services omit both ``kind`` and ``schema``; those rows are plugins.
    A row with only one of the two fields, or an unsupported value type, is
    rejected rather than guessed.
    """
    if not isinstance(row, dict):
        raise ProtocolError("工坊条目不是对象")
    if "kind" in row or "schema" in row:
        if "kind" not in row or "schema" not in row:
            raise ProtocolError("作品类型或格式缺失")
        kind = _text(row, "kind", 32)
        schema = _integer(row, "schema", 1, 65535)
        if not _KIND.fullmatch(kind):
            raise ProtocolError("作品类型无效")
    else:
        kind, schema = PLUGIN_KIND, PLUGIN_SCHEMA
    slug = _text(row, "slug", 64)
    digest = _text(row, "hash", 64)
    if (not _SLUG.fullmatch(slug) or slug.startswith("oksp-") or _RESERVED.fullmatch(slug)
            or not _HEX64.fullmatch(digest)):
        raise ProtocolError("作品标识无效")
    version = _text(row, "version", 22)
    minimum = _text(row, "minimum", 22)
    version_tuple(version)
    version_tuple(minimum)
    status = _text(row, "status", 16)
    if status not in STATUSES:
        raise ProtocolError("作品状态无效")
    tags = row.get("tags", [])
    if (not isinstance(tags, list) or len(tags) > 8
            or not all(isinstance(tag, str) and tag.isprintable() and len(tag) <= 16
                       and "<" not in tag and ">" not in tag for tag in tags)):
        raise ProtocolError("作品标签无效")
    raw_rating = row.get("rating", 0)
    if raw_rating is None:
        raw_rating = 0
    if isinstance(raw_rating, bool) or not isinstance(raw_rating, (int, float)):
        raise ProtocolError("作品评分无效")
    rating = float(raw_rating)
    if not math.isfinite(rating) or not 0 <= rating <= 5:
        raise ProtocolError("作品评分无效")
    notes = _text(row, "notes", 500, empty=True, multiline=True, default="")
    reason_value = row.get("reason", "")
    if reason_value is None:
        reason_value = ""
    if not isinstance(reason_value, str) or len(reason_value) > 500 or any(
            char in "<>\x00" for char in reason_value):
        raise ProtocolError("审核说明无效")
    cover = row.get("cover", False)
    if cover not in (True, False, 0, 1):
        raise ProtocolError("封面标记无效")
    return Work(
        id=slug,
        name=_text(row, "title", 48),
        description=_text(row, "description", 1600, multiline=True),
        category=_text(row, "category", 12),
        version=version,
        minimum=minimum,
        kind=kind,
        schema=schema,
        sha256=digest,
        number=_integer(row, "id", 1),
        revision=_integer(row, "revision", 1),
        author=_text(row, "author", 40),
        tags=tuple(tags),
        updated=_integer(row, "updated"),
        downloads=_integer(row, "downloads"),
        likes=_integer(row, "likes"),
        ratings=_integer(row, "ratings"),
        rating=rating,
        stars=_integer(row, "stars", 0, 5, default=0),
        notes=notes,
        status=status,
        reason=reason_value,
        size=_integer(
            row, "bytes", 1,
            MAX_PLUGIN_BYTES if (kind, schema) == (PLUGIN_KIND, PLUGIN_SCHEMA) else MAX_DATA_BYTES,
        ),
        cover=bool(cover),
        liked=row.get("liked", 0) == 1,
        saved=row.get("saved", 0) == 1,
        follow=row.get("follow", 0) == 1,
    )


def _loads_strict(data: bytes):
    """Decode JSON text, rejecting duplicate keys and non-standard numbers."""

    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ProtocolError("工坊数据含重复字段")
            result[key] = value
        return result

    def invalid(_value):
        raise ProtocolError("工坊数据含无效数字")

    try:
        text = data.decode("utf-8-sig")
        return json.loads(text, object_pairs_hook=unique, parse_constant=invalid)
    except ProtocolError:
        raise
    except (UnicodeDecodeError, ValueError, RecursionError, TypeError) as error:
        raise ProtocolError("工坊数据格式无效") from error


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: dict = field(default_factory=dict)
    body: bytes = b""


class HttpTransport:
    """Default transport: GET only, no redirects, streamed with a byte cap.

    The client re-checks status and body size, so an injected transport cannot
    bypass those checks either.  A transport raises TransportError for network
    failures and ResponseTooLarge before buffering more than ``limit`` bytes.
    """

    def __init__(self, *, timeout=(5, 18), trust_env=True):
        self.timeout = timeout
        self.trust_env = trust_env

    def get(self, url: str, *, headers: dict, limit: int) -> HttpResponse:
        import requests

        try:
            with requests.Session() as session:
                session.trust_env = self.trust_env
                with session.get(
                    url, headers=headers, stream=True, allow_redirects=False,
                    timeout=self.timeout,
                ) as response:
                    status = response.status_code
                    response_headers = {key.lower(): value for key, value in response.headers.items()}
                    if 300 <= status < 400:
                        return HttpResponse(status, response_headers, b"")
                    if status != 200:
                        return HttpResponse(status, response_headers, b"")
                    declared = response_headers.get("content-length")
                    if declared is not None:
                        try:
                            if int(declared) > limit:
                                raise ResponseTooLarge("工坊响应超过大小限制")
                        except ValueError:
                            pass
                    buffer = bytearray()
                    for chunk in response.iter_content(chunk_size=64 * 1024):
                        if not chunk:
                            continue
                        buffer.extend(chunk)
                        if len(buffer) > limit:
                            raise ResponseTooLarge("工坊响应超过大小限制")
                    return HttpResponse(status, response_headers, bytes(buffer))
        except (ResponseTooLarge, RedirectRejected):
            raise
        except requests.RequestException as error:
            raise TransportError("无法连接工坊服务") from error


def _config_version() -> str:
    try:
        from src.config import version
        return str(version)
    except Exception:  # pragma: no cover - configuration always exists in the app
        return ""


class Client:
    """Workshop API client for one explicitly configured origin."""

    def __init__(
        self,
        origin: str,
        *,
        transport=None,
        app_version: str | None = None,
        timeout=(5, 18),
        previews=None,
    ):
        self.origin = normalize_origin(origin)
        self.app_version = str(app_version) if app_version is not None else _config_version()
        if transport is None:
            transport = HttpTransport(timeout=timeout, trust_env=not is_loopback_origin(self.origin))
        self.transport = transport
        self.previews = dict(PREVIEWS if previews is None else previews)

    # -- transport ---------------------------------------------------------
    def _request(self, endpoint: str, *, limit: int = MAX_RESPONSE_BYTES) -> bytes:
        if not isinstance(endpoint, str) or not endpoint or endpoint.startswith(("/", "http", "\\")):
            raise ProtocolError("工坊请求地址无效")
        headers = {"X-Workshop": "1", "X-Workshop-Types": "1", "Accept": "application/json"}
        url = f"{self.origin}/api/v1/{endpoint}"
        try:
            response = self.transport.get(url, headers=headers, limit=limit)
        except (WorkshopError,):
            raise
        except Exception as error:  # an injected transport failed unexpectedly
            raise TransportError("无法连接工坊服务") from error
        status = getattr(response, "status", None)
        body = getattr(response, "body", None)
        if type(status) is not int or not isinstance(body, (bytes, bytearray)):
            raise ProtocolError("工坊响应格式无效")
        if 300 <= status < 400:
            raise RedirectRejected("工坊响应要求跳转，已拒绝")
        if status == 404:
            raise NotFoundError("工坊没有返回这件作品")
        if status != 200:
            raise TransportError("工坊请求未完成")
        if len(body) > limit:
            raise ResponseTooLarge("工坊响应超过大小限制")
        return bytes(body)

    # -- catalog -----------------------------------------------------------
    def listing(self, tab: str = "all") -> tuple[tuple[Work, ...], str]:
        if tab != "all":
            raise UnavailableError("当前客户端只能浏览公开目录")
        document = _loads_strict(self._request(f"works?tab={tab}"))
        if not isinstance(document, dict) or not isinstance(document.get("items"), list):
            raise ProtocolError("无效的工坊目录")
        rows = document["items"]
        if len(rows) > MAX_LISTING_ROWS:
            raise ProtocolError("无效的工坊目录")
        items: list[Work] = []
        best: dict[int, Work] = {}
        for row in rows:
            try:
                work = parse_work(row)
            except (ProtocolError, ValueError, TypeError, KeyError, OverflowError):
                continue
            if work.status != "published":
                continue
            current = best.get(work.number)
            if current is None:
                best[work.number] = work
                items.append(work)
                continue
            # A listing may repeat one work with several published versions.
            # Keep one row per work: prefer a version compatible with this app,
            # then the highest version/revision (so a newer release is visible
            # to the automatic-update check).
            new_compatible = work.is_compatible(self.app_version)
            old_compatible = current.is_compatible(self.app_version)
            if new_compatible != old_compatible:
                if new_compatible:
                    items[items.index(current)] = work
                    best[work.number] = work
                continue
            if (version_tuple(work.version), work.revision) > (
                    version_tuple(current.version), current.revision):
                items[items.index(current)] = work
                best[work.number] = work
        if rows and not items:
            raise ProtocolError("没有有效的工坊数据")
        user = document.get("user")
        login = ""
        if user is not None:
            if not isinstance(user, dict):
                raise ProtocolError("无效的工坊目录信息")
            candidate = user.get("login", "")
            if not isinstance(candidate, str) or len(candidate) > 64 or any(
                    char in "<>\x00" or not char.isprintable() for char in candidate):
                raise ProtocolError("无效的工坊目录信息")
            login = candidate
        return tuple(items), login

    def detail(self, number: int | str) -> tuple[Work, ...]:
        """Return every valid version row for one work, in service order."""
        work_number = _work_number(number)
        document = _loads_strict(self._request(f"works/{work_number}"))
        if not isinstance(document, dict) or not isinstance(document.get("versions"), list):
            raise ProtocolError("无效的工坊详情")
        rows = document["versions"]
        if not rows or len(rows) > MAX_DETAIL_VERSIONS:
            raise ProtocolError("无效的工坊详情")
        versions: list[Work] = []
        for row in rows:
            try:
                work = parse_work(row)
            except (ProtocolError, ValueError, TypeError, KeyError, OverflowError):
                continue
            if work.number == work_number:
                versions.append(work)
        if not versions:
            raise ProtocolError("没有有效的工坊数据")
        return tuple(versions)

    def by_code(self, code) -> Work:
        """Look up a share code (``SP-17`` or 17) and return its published version."""
        number = parse_share_code(code)
        if number is None:
            raise ValueError("分享码格式无效")
        versions = self.detail(number)
        published = next((work for work in versions if work.status == "published"), None)
        if published is None:
            raise NotFoundError("未找到公开作品")
        if published.number != number:
            raise ProtocolError("分享码与作品不一致")
        return published

    def detail_for_published(self, number: int | str) -> tuple[Work, tuple[Work, ...]]:
        number = _work_number(number)
        versions = self.detail(number)
        published = next((work for work in versions if work.status == "published"), None)
        if published is None:
            raise NotFoundError("未找到公开作品")
        if published.number != number:
            raise ProtocolError("分享码与作品不一致")
        return published, versions

    # -- data works (read-only preview / save-as) ---------------------------
    def supports_preview(self, work) -> bool:
        """Whether this work is a published data work of a known kind/schema."""
        return (
            isinstance(work, Work) and not work.is_plugin
            and (work.kind, work.schema) in self.previews
        )

    def data(self, work: Work) -> dict:
        """Download and verify one data work, returning its ``data`` object.

        Only non-plugin kinds with a registered preview handler are accepted.
        The download is capped at the row size and checked against both the
        advertised size and SHA-256; the body must be strict JSON shaped
        exactly ``{"kind": ..., "schema": ..., "data": {...}}`` matching the
        row.  Nothing is executed or installed here.
        """
        if not isinstance(work, Work) or work.is_plugin or (work.kind, work.schema) not in self.previews:
            raise UnavailableError("该作品当前不能预览或另存")
        if work.status != "published" or not work.is_compatible(self.app_version):
            raise UnavailableError("该版本不可下载")
        if work.size > MAX_DATA_BYTES:
            raise IntegrityError("工坊数据大小或摘要不符")
        try:
            body = self._request(f"download/{work.revision}", limit=work.size)
        except ResponseTooLarge:
            raise IntegrityError("工坊数据大小或摘要不符") from None
        except NotFoundError as error:
            raise UnavailableError("该版本不可下载") from error
        if len(body) != work.size or hashlib.sha256(body).hexdigest() != work.sha256:
            raise IntegrityError("工坊数据大小或摘要不符")
        document = _loads_strict(body)
        if (
            not isinstance(document, dict)
            or set(document) != {"kind", "schema", "data"}
            or document.get("kind") != work.kind
            or document.get("schema") != work.schema
            or not isinstance(document.get("data"), dict)
        ):
            raise IntegrityError("工坊数据内容与条目不符")
        return document["data"]

    def preview(self, work: Work) -> str:
        """Download, verify and render the read-only preview text of a data work."""
        data = self.data(work)
        handler = self.previews.get((work.kind, work.schema))
        if handler is None:
            raise UnavailableError("该作品当前不能预览或另存")
        try:
            text = handler(data)
        except WorkshopError:
            raise
        except ValueError as error:
            raise IntegrityError(str(error) or "工坊数据内容无效") from None
        except Exception as error:
            raise IntegrityError("工坊数据内容无效") from error
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_PREVIEW_CHARS:
            raise IntegrityError("预览内容无效")
        return text

    # -- download ----------------------------------------------------------
    def _download(self, work: Work) -> bytes:
        if not isinstance(work, Work) or not work.is_plugin:
            raise UnavailableError("该作品不能作为插件安装")
        if work.status != "published" or not work.is_compatible(self.app_version):
            raise UnavailableError("该版本不可下载")
        if work.size > MAX_PLUGIN_BYTES:
            raise IntegrityError("插件包大小或摘要不符")
        try:
            data = self._request(f"download/{work.revision}", limit=work.size)
        except ResponseTooLarge:
            raise IntegrityError("插件包大小或摘要不符") from None
        except NotFoundError as error:
            raise UnavailableError("该版本不可下载") from error
        if len(data) != work.size or hashlib.sha256(data).hexdigest() != work.sha256:
            raise IntegrityError("插件包大小或摘要不符")
        return data

    def prepare(self, work: Work) -> "PreparedWorkshopPackage":
        """Download and fully verify a plugin archive, returning a temp package.

        The caller owns the returned package and must call ``close()``.  No
        module from the archive is imported or executed here.
        """
        if not isinstance(work, Work) or not work.is_plugin:
            raise UnavailableError("该作品不能作为插件安装")
        data = self._download(work)
        temporary = TemporaryDirectory(prefix="oksp-workshop-")
        path = Path(temporary.name) / "plugin.zip"
        try:
            path.write_bytes(data)
            manifest = verify_plugin_archive(
                path, expected_id=work.id, expected_version=work.version,
                expected_size=work.size, expected_sha256=work.sha256,
            )
            source = {
                "record": "workshop",
                "version": SOURCE_FILE_VERSION,
                "workshop": self.origin,
                "work": work.number,
                "revision": work.revision,
                "plugin": work.id,
                "plugin_version": work.version,
                "sha256": work.sha256,
            }
            return PreparedWorkshopPackage(str(path), manifest, temporary, source, work)
        except Exception:
            temporary.cleanup()
            raise


def _work_number(value) -> int:
    if isinstance(value, bool):
        raise ValueError("分享码格式无效")
    if isinstance(value, int):
        number = value
    elif isinstance(value, str) and value.strip().isdigit():
        number = int(value.strip())
    else:
        raise ValueError("分享码格式无效")
    if not 1 <= number <= 10**12:
        raise ValueError("分享码格式无效")
    return number


@dataclass
class PreparedWorkshopPackage:
    """A verified workshop archive waiting for an explicit install action."""

    path: str
    manifest: dict
    temporary: object = None
    source: dict | None = None
    work: Work | None = None

    def close(self) -> None:
        if self.temporary is not None:
            self.temporary.cleanup()
            self.temporary = None


def _archive_prefix(names: set[str]) -> str:
    if "manifest.json" in names:
        return ""
    candidates = [
        name for name in names
        if len(Path(name).parts) == 2 and Path(name).name == "manifest.json"
    ]
    if len(candidates) != 1:
        raise IntegrityError("插件包不符合公共插件要求")
    prefix = candidates[0][: -len("manifest.json")]
    if any(not name.startswith(prefix) for name in names):
        raise IntegrityError("插件包不符合公共插件要求")
    return prefix


def verify_plugin_archive(
    path: str,
    *,
    expected_id: str,
    expected_version: str,
    expected_size: int | None = None,
    expected_sha256: str | None = None,
) -> dict:
    """Verify a plugin ZIP against catalog identity and public ok-script rules.

    Checks size, SHA-256 (when given), the public archive path/link/size rules,
    zipped manifest validity, plugin id, release version and that each declared
    task/tab entry module exists in the archive.  It never imports the archive.
    """
    file_path = Path(path)
    try:
        if expected_size is not None and file_path.stat().st_size != expected_size:
            raise IntegrityError("插件包大小或摘要不符")
        if expected_sha256 is not None:
            digest = hashlib.sha256(file_path.read_bytes()).hexdigest()
            if digest != expected_sha256:
                raise IntegrityError("插件包大小或摘要不符")
        from ok.core.script_packager import inspect_script_archive
        try:
            manifest = inspect_script_archive(str(file_path), max_size=_MAX_UNPACKED_BYTES)
        except (ValueError, zipfile.BadZipFile, OSError, RecursionError) as error:
            raise IntegrityError("插件包不符合公共插件要求") from None
        if not isinstance(manifest, dict):
            raise IntegrityError("插件包不符合公共插件要求")
        try:
            if manifest.get("file_name") != expected_id:
                raise IntegrityError("插件清单与目录不一致")
            declared = manifest.get("version")
            if not isinstance(declared, str) or version_tuple(declared) != version_tuple(expected_version):
                raise IntegrityError("插件清单与目录不一致")
        except ValueError:
            raise IntegrityError("插件清单与目录不一致") from None
        entries = []
        for key in ("tasks", "custom_tabs"):
            value = manifest.get(key) or []
            if not isinstance(value, list):
                raise IntegrityError("插件包不符合公共插件要求")
            entries.extend(value)
        if not entries:
            raise IntegrityError("插件清单没有任务或页签入口")
        check_plugin_entries(file_path, manifest)
        return manifest
    except IntegrityError:
        raise
    except OSError:
        raise IntegrityError("插件包不符合公共插件要求") from None


def check_plugin_entries(path: str, manifest: dict) -> None:
    """Ensure every declared task/tab module exists in the archive.

    This is an existence check on archive member names; nothing is imported.
    """
    if not isinstance(manifest, dict):
        raise IntegrityError("插件包不符合公共插件要求")
    entries = []
    for key in ("tasks", "custom_tabs"):
        value = manifest.get(key) or []
        if not isinstance(value, list):
            raise IntegrityError("插件包不符合公共插件要求")
        entries.extend(value)
    if not entries:
        raise IntegrityError("插件清单没有任务或页签入口")
    with zipfile.ZipFile(path) as archive:
        names = {
            member.filename.replace("\\", "/")
            for member in archive.infolist() if not member.is_dir()
        }
    prefix = _archive_prefix(names)
    for entry in entries:
        if (not isinstance(entry, (list, tuple)) or len(entry) != 2
                or not all(isinstance(part, str) and part.isidentifier()
                           for part in entry[0].split("."))
                or not isinstance(entry[1], str) or not entry[1].isidentifier()):
            raise IntegrityError("插件包不符合公共插件要求")
        relative = entry[0].replace(".", "/")
        if (prefix + relative + ".py" not in names
                and prefix + relative + "/__init__.py" not in names):
            raise IntegrityError("插件入口与清单不一致")
