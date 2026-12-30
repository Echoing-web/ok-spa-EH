"""Workshop protocol client with read-only catalog and optional accounts.

The client has no built-in service address.  Callers supply an origin (HTTPS,
or loopback HTTP for a local service) and may inject a transport.  Downloaded
plugin archives are validated without importing or executing any code from
them; installation is delegated elsewhere to the public ok-script plugin
entry points.  Account tokens are sent only as a bearer header to that origin
and can be kept in the OS-protected credential store.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import re
import secrets
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode

from src import workshop_axis
from src.workshop_origin import is_loopback_origin, normalize_origin

MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_PLUGIN_BYTES = 8 * 1024 * 1024
MAX_COVER_BYTES = 256 * 1024
# A data work (kind=axis schema=1) is text only and much smaller than a plugin.
MAX_DATA_BYTES = 256 * 1024
MAX_PREVIEW_CHARS = 32768
MAX_LISTING_ROWS = 150
MAX_DETAIL_VERSIONS = 200
MAX_COMMENTS = 200
# Uncompressed content cap for an inspected package; the public ok-script
# validator also caps member count, paths, links and total unpacked size.
_MAX_UNPACKED_BYTES = 64 * 1024 * 1024
# Request body caps for authenticated write endpoints (submission is larger
# because the content is base64 inside JSON).
_MAX_JSON_BYTES = 16 * 1024 * 1024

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


class AuthError(WorkshopError):
    """Authentication is required or the stored session is no longer valid."""


class ForbiddenError(WorkshopError):
    """The signed-in account is not allowed to perform the action."""


class ConflictError(WorkshopError):
    """The request conflicts with existing workshop state (for example a version)."""


class RateLimitError(WorkshopError):
    """The service refused the request because a rate limit was reached."""


class ValidationError(WorkshopError):
    """The service rejected submitted data or a query."""


def version_tuple(value: str) -> tuple[int, int, int]:
    """Parse a workshop release version; raise ValueError for anything else."""
    match = _VERSION.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise ValueError("invalid workshop version")
    return tuple(int(part) for part in match.groups())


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
    license: str = ""
    my_rating: int = 0

    @property
    def is_plugin(self) -> bool:
        return (self.kind, self.schema) == (PLUGIN_KIND, PLUGIN_SCHEMA)

    @property
    def code(self) -> str:
        return f"SP-{self.number}"

    def is_compatible(self, app_version: str) -> bool:
        try:
            needed = version_tuple(self.minimum)
        except ValueError:
            return False
        try:
            current = version_tuple(str(app_version).split("-", 1)[0])
        except ValueError:
            # Source and development builds report "dev"/"packaged"; treat them
            # as newer than any published minimum instead of hiding every work.
            marker = str(app_version).split("-", 1)[0].strip().lower()
            return marker in {"dev", "packaged"}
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
    license_value = row.get("license", "")
    if license_value is None:
        license_value = ""
    if not isinstance(license_value, str) or len(license_value) > 64 or any(
            char in "<>\x00" or not char.isprintable() for char in license_value):
        raise ProtocolError("许可证信息无效")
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
        license=license_value,
        my_rating=_integer(row, "my_rating", 0, 5, default=0),
    )


def _is_cover_bytes(data: bytes) -> bool:
    return (
        data.startswith(b"\x89PNG\r\n\x1a\n")
        or data.startswith(b"\xff\xd8\xff")
        or (len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP")
    )


@dataclass(frozen=True)
class Comment:
    id: int
    work: int
    author: str
    body: str
    created: int
    updated: int
    display_name: str = ""
    mine: bool = False


@dataclass(frozen=True)
class AuthorProfile:
    login: str
    display_name: str
    bio: str
    joined: int
    works_count: int
    published_count: int


def parse_comment(row) -> Comment:
    if not isinstance(row, dict):
        raise ProtocolError("评论数据不是对象")
    body = _text(row, "body", 500, multiline=True)
    display = row.get("display_name", "")
    if display is None:
        display = ""
    if not isinstance(display, str) or len(display) > 32 or any(
            char in "<>\x00" or not char.isprintable() for char in display):
        raise ProtocolError("评论作者信息无效")
    return Comment(
        id=_integer(row, "id", 1),
        work=_integer(row, "work", 1),
        author=_text(row, "author", 40),
        body=body,
        created=_integer(row, "created"),
        updated=_integer(row, "updated", default=_integer(row, "created")),
        display_name=display,
        mine=row.get("mine", False) in (True, 1),
    )


def parse_author_profile(row) -> AuthorProfile:
    if not isinstance(row, dict):
        raise ProtocolError("作者信息不是对象")
    bio = row.get("bio", "")
    if bio is None:
        bio = ""
    if not isinstance(bio, str) or len(bio) > 200 or any(
            char in "<>\x00" or (ord(char) < 32 and char not in "\n\r\t") or ord(char) == 127
            for char in bio):
        raise ProtocolError("作者简介无效")
    display = row.get("display_name", "")
    if display is None:
        display = ""
    if not isinstance(display, str) or len(display) > 32 or any(
            char in "<>\x00" or not char.isprintable() for char in display):
        raise ProtocolError("作者显示名称无效")
    return AuthorProfile(
        login=_text(row, "login", 40),
        display_name=display,
        bio=bio,
        joined=_integer(row, "joined"),
        works_count=_integer(row, "works_count"),
        published_count=_integer(row, "published_count"),
    )


def _loads_strict(data: bytes) -> dict:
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
    """Default transport: no redirects, streamed with a byte cap.

    Idempotent GET requests are retried on connection errors, timeouts and
    transient 502/503/504 responses (bounded attempts with a short backoff).
    POST/DELETE are never retried by the transport, avoiding duplicate writes.
    """

    def __init__(self, *, timeout=(5, 18), trust_env=True, retries: int = 2,
                 retry_backoff: float = 0.05):
        self.timeout = timeout
        self.trust_env = trust_env
        self.retries = max(0, int(retries))
        self.retry_backoff = max(0.0, float(retry_backoff))

    def request(self, method: str, url: str, *, headers: dict, limit: int,
                json_body=None, retry: bool = False) -> HttpResponse:
        import requests

        attempts = self.retries + 1 if retry and method == "GET" else 1
        last_error = None
        for attempt in range(attempts):
            try:
                with requests.Session() as session:
                    session.trust_env = self.trust_env
                    response = session.request(
                        method, url, headers=headers, json=json_body, stream=True,
                        allow_redirects=False, timeout=self.timeout,
                    )
                    with response:
                        status = response.status_code
                        response_headers = {
                            key.lower(): value for key, value in response.headers.items()
                        }
                        transient = status in (502, 503, 504)
                        if transient and attempt + 1 < attempts:
                            last_error = TransportError("工坊服务暂时不可用")
                            if self.retry_backoff:
                                time.sleep(self.retry_backoff * (attempt + 1))
                            continue
                        if 300 <= status < 400:
                            return HttpResponse(status, response_headers, b"")
                        if not 200 <= status < 300:
                            # Include a small error body for status classification
                            # (for example 429 retry-after/details) without ever
                            # buffering an unbounded response.
                            declared = response_headers.get("content-length")
                            if declared is not None:
                                try:
                                    if int(declared) > min(limit, 4096):
                                        return HttpResponse(status, response_headers, b"")
                                except ValueError:
                                    pass
                            buffer = bytearray()
                            for chunk in response.iter_content(chunk_size=4096):
                                if not chunk:
                                    continue
                                buffer.extend(chunk)
                                if len(buffer) > min(limit, 4096):
                                    break
                            return HttpResponse(status, response_headers, bytes(buffer))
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
                last_error = TransportError("无法连接工坊服务")
                if attempt + 1 < attempts:
                    if self.retry_backoff:
                        time.sleep(self.retry_backoff * (attempt + 1))
                    continue
                raise last_error from error
        raise last_error or TransportError("无法连接工坊服务")

    def get(self, url: str, *, headers: dict, limit: int) -> HttpResponse:
        return self.request("GET", url, headers=headers, limit=limit, retry=True)

    def post(self, url: str, *, headers: dict, json_body=None, limit: int) -> HttpResponse:
        return self.request("POST", url, headers=headers, json_body=json_body, limit=limit)

    def delete(self, url: str, *, headers: dict, limit: int) -> HttpResponse:
        return self.request("DELETE", url, headers=headers, limit=limit)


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
        credentials_dir=None,
        token: str | None = None,
    ):
        self.origin = normalize_origin(origin)
        self.app_version = str(app_version) if app_version is not None else _config_version()
        if transport is None:
            transport = HttpTransport(timeout=timeout, trust_env=not is_loopback_origin(self.origin))
        self.transport = transport
        self.previews = dict(PREVIEWS if previews is None else previews)
        self._credentials = None
        if credentials_dir is not None or token is None:
            try:
                from src.workshop_credentials import TokenStore
                folder = (Path(__file__).resolve().parent.parent / "configs" / "workshop"
                          if credentials_dir is None else credentials_dir)
                self._credentials = TokenStore(folder, self.origin)
            except Exception:  # pragma: no cover - storage is optional
                self._credentials = None
        if token is not None and isinstance(token, str) and token:
            self.token = token
            self.token_persisted = False
        elif self._credentials is not None:
            self.token = self._credentials.load()
            self.token_persisted = bool(self.token)
        else:
            self.token = ""
            self.token_persisted = False

    @property
    def is_authenticated(self) -> bool:
        return bool(self.token)

    # -- transport ---------------------------------------------------------
    def _request(
        self, endpoint: str, *, limit: int = MAX_RESPONSE_BYTES,
        method: str = "GET", json_body=None, public: bool = False,
    ) -> bytes:
        if not isinstance(endpoint, str) or not endpoint or endpoint.startswith(("/", "http", "\\")):
            raise ProtocolError("工坊请求地址无效")
        headers = {"X-Workshop": "1", "X-Workshop-Types": "1", "Accept": "application/json"}
        if self.token and not public:
            headers["Authorization"] = "Bearer " + self.token
        body = None
        if json_body is not None:
            try:
                body = json.dumps(json_body, ensure_ascii=False, allow_nan=False).encode("utf-8")
            except (TypeError, ValueError) as error:
                raise ProtocolError("工坊请求数据无效") from error
            if len(body) > _MAX_JSON_BYTES:
                raise ResponseTooLarge("工坊请求数据超过大小限制")
            headers["Content-Type"] = "application/json"
        url = f"{self.origin}/api/v1/{endpoint}"
        try:
            if method == "GET":
                response = self.transport.get(url, headers=headers, limit=limit)
            elif method == "POST":
                sender = getattr(self.transport, "post", None)
                if not callable(sender):
                    raise TransportError("工坊传输不支持写入操作")
                response = sender(url, headers=headers, json_body=json_body, limit=limit)
            elif method == "DELETE":
                sender = getattr(self.transport, "delete", None)
                if not callable(sender):
                    raise TransportError("工坊传输不支持删除操作")
                response = sender(url, headers=headers, limit=limit)
            else:
                raise ProtocolError("工坊请求方法无效")
        except WorkshopError:
            raise
        except Exception as error:  # an injected transport failed unexpectedly
            raise TransportError("无法连接工坊服务") from error
        status = getattr(response, "status", None)
        response_body = getattr(response, "body", None)
        if type(status) is not int or not isinstance(response_body, (bytes, bytearray)):
            raise ProtocolError("工坊响应格式无效")
        if 300 <= status < 400:
            raise RedirectRejected("工坊响应要求跳转，已拒绝")
        body_bytes = bytes(response_body)
        if 200 <= status < 300:
            if len(body_bytes) > limit:
                raise ResponseTooLarge("工坊响应超过大小限制")
            return body_bytes
        detail = ""
        if body_bytes and len(body_bytes) <= 4096:
            try:
                document = json.loads(body_bytes.decode("utf-8"))
                candidate = document.get("detail") if isinstance(document, dict) else None
                if (isinstance(candidate, str) and 0 < len(candidate) <= 200
                        and all(char not in "<>\x00" and (char.isprintable() or char in "\n\t")
                                for char in candidate)):
                    detail = candidate
            except (UnicodeDecodeError, ValueError):
                detail = ""
        if status == 400 or status == 422:
            raise ValidationError(detail or "工坊拒绝了请求")
        if status == 401:
            raise AuthError(detail or "登录状态无效或已过期")
        if status == 403:
            raise ForbiddenError(detail or "没有权限执行此操作")
        if status == 404:
            raise NotFoundError(detail or "工坊没有返回这件作品")
        if status == 409:
            raise ConflictError(detail or "工坊状态冲突")
        if status == 413:
            raise ResponseTooLarge(detail or "工坊请求或响应超过大小限制")
        if status == 429:
            raise RateLimitError(detail or "请求过于频繁，请稍后再试")
        raise TransportError(detail or "工坊请求未完成")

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

    # -- service discovery and account session -----------------------------
    def meta(self) -> dict:
        """Read and validate the service capability advertisement."""
        document = _loads_strict(self._request("meta", public=True))
        if not isinstance(document, dict):
            raise ProtocolError("无效的工坊服务信息")
        name = document.get("name")
        api = document.get("api")
        capabilities = document.get("capabilities")
        license_value = document.get("license")
        if (not isinstance(name, str) or not name.strip() or len(name) > 64
                or any(char in "<>\x00" or not char.isprintable() for char in name)):
            raise ProtocolError("无效的工坊服务信息")
        if type(api) is not int or api < 1:
            raise ProtocolError("工坊服务版本无效")
        if not isinstance(capabilities, dict) or any(
                not isinstance(key, str) or len(key) > 32 for key in capabilities):
            raise ProtocolError("工坊能力信息无效")
        if license_value is not None and (not isinstance(license_value, str) or len(license_value) > 64
                                          or any(char in "<>\x00" for char in license_value)):
            raise ProtocolError("工坊许可证信息无效")
        return document

    def _require_auth(self) -> str:
        if not self.token:
            raise AuthError("请先登录工坊账号")
        return self.token

    def _parse_auth_response(self, body: bytes) -> tuple[str, dict]:
        document = _loads_strict(body)
        if not isinstance(document, dict):
            raise ProtocolError("无效的登录响应")
        token = document.get("token")
        if (not isinstance(token, str) or len(token) != 64
                or not _HEX64.fullmatch(token)):
            raise ProtocolError("工坊会话令牌无效")
        user = document.get("user")
        if not isinstance(user, dict):
            raise ProtocolError("无效的账号信息")
        login = user.get("login")
        if (not isinstance(login, str) or not login.strip() or len(login) > 64
                or any(char in "<>\x00" or not char.isprintable() for char in login)):
            raise ProtocolError("无效的账号信息")
        role = user.get("role", "user")
        if role not in ("user", "admin"):
            raise ProtocolError("无效的账号角色")
        display = user.get("display_name", login)
        if display is None:
            display = login
        if (not isinstance(display, str) or len(display) > 32
                or any(char in "<>\x00" or not char.isprintable() for char in display)):
            raise ProtocolError("无效的账号显示名称")
        parsed = {"login": login, "display_name": display, "role": role}
        if isinstance(user.get("bio"), str):
            parsed["bio"] = user["bio"][:200]
        return token, parsed

    def _apply_session(self, token: str, remember: bool) -> None:
        self.token = token
        self.token_persisted = False
        if remember and self._credentials is not None:
            try:
                self._credentials.save(token)
                self.token_persisted = True
            except Exception:
                self.token_persisted = False

    def login(self, username: str, password: str, *, remember: bool = True) -> dict:
        if not isinstance(username, str) or not isinstance(password, str):
            raise ValidationError("请输入用户名和密码")
        body = self._request(
            "auth/login", method="POST",
            json_body={"username": username, "password": password}, public=True,
        )
        token, user = self._parse_auth_response(body)
        self._apply_session(token, remember)
        return user

    def register(self, username: str, password: str, *, remember: bool = True,
                 display_name: str = "", bio: str = "") -> dict:
        if not isinstance(username, str) or not isinstance(password, str):
            raise ValidationError("请输入用户名和密码")
        payload = {"username": username, "password": password}
        if display_name:
            payload["display_name"] = display_name
        if bio:
            payload["bio"] = bio
        body = self._request("auth/register", method="POST", json_body=payload, public=True)
        token, user = self._parse_auth_response(body)
        self._apply_session(token, remember)
        return user

    def pairing(self) -> tuple[str, str, str]:
        """Create a browser pairing login request: (secret, code, url)."""
        secret = secrets.token_hex(32)
        challenge = hashlib.sha256(secret.encode("ascii")).hexdigest()
        return secret, challenge[:8].upper(), f"{self.origin}/#pair={challenge}"

    def poll_pairing(self, secret: str):
        """Poll a pending browser pairing; return {'login', 'token'} once confirmed."""
        if not isinstance(secret, str) or not re.fullmatch(r"[0-9a-f]{64}", secret):
            raise ValidationError("登录请求无效")
        body = self._request("auth/poll", method="POST", json_body={"secret": secret}, public=True)
        document = _loads_strict(body)
        if not isinstance(document, dict):
            raise ProtocolError("无效的配对响应")
        if document.get("pending") is True:
            return None
        token = document.get("token")
        user = document.get("user")
        if (not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{64}", token)
                or not isinstance(user, dict)):
            raise ProtocolError("无效的配对响应")
        login = user.get("login", "")
        if not isinstance(login, str) or not login or len(login) > 64:
            raise ProtocolError("无效的配对响应")
        self._apply_session(token, True)
        return {"login": login, "token": token}

    def logout(self) -> dict:
        """Invalidate the remote session when possible and always clear local state."""
        remote = False
        try:
            if self.token:
                self._request("auth/logout", method="POST", json_body={})
                remote = True
        except WorkshopError:
            remote = False
        finally:
            self.token = ""
            self.token_persisted = False
            if self._credentials is not None:
                self._credentials.clear()
        return {"ok": True, "remote": remote}

    def me(self) -> dict:
        self._require_auth()
        document = _loads_strict(self._request("me"))
        if not isinstance(document, dict) or not isinstance(document.get("user"), dict):
            raise ProtocolError("无效的账号信息")
        user = document["user"]
        login = user.get("login")
        if (not isinstance(login, str) or not login.strip() or len(login) > 64
                or any(char in "<>\x00" or not char.isprintable() for char in login)):
            raise ProtocolError("无效的账号信息")
        role = user.get("role", "user")
        if role not in ("user", "admin"):
            raise ProtocolError("无效的账号角色")
        display = user.get("display_name", login)
        if display is None:
            display = login
        if (not isinstance(display, str) or len(display) > 32
                or any(char in "<>\x00" or not char.isprintable() for char in display)):
            raise ProtocolError("无效的账号显示名称")
        return {"login": login, "display_name": display, "role": role,
                "bio": user.get("bio", "") if isinstance(user.get("bio"), str) else ""}

    def _parse_work_rows(self, body: bytes) -> tuple[Work, ...]:
        document = _loads_strict(body)
        if not isinstance(document, dict) or not isinstance(document.get("items"), list):
            raise ProtocolError("无效的工坊作品列表")
        rows = document["items"]
        if len(rows) > MAX_LISTING_ROWS * 8:
            raise ProtocolError("无效的工坊作品列表")
        result = []
        for row in rows:
            result.append(parse_work(row))
        return tuple(result)

    def search(self, query: str = "", category: str = "", *,
               sort: str = "updated", limit: int = 150) -> tuple[tuple[Work, ...], str]:
        """Browse with server-side filtering (still keeping existing listing())."""
        if not isinstance(query, str) or not isinstance(category, str):
            raise ValidationError("搜索条件无效")
        if sort not in ("updated", "downloads", "rating", "stars", "name"):
            raise ValidationError("排序方式无效")
        if type(limit) is not int or not 1 <= limit <= MAX_LISTING_ROWS:
            raise ValidationError("条数无效")
        params = {"tab": "all", "sort": sort, "limit": str(limit)}
        if query.strip():
            params["q"] = query.strip()
        if category.strip():
            params["category"] = category.strip()
        document = _loads_strict(self._request("works?" + urlencode(params)))
        if not isinstance(document, dict) or not isinstance(document.get("items"), list):
            raise ProtocolError("无效的工坊目录")
        rows = document["items"]
        if len(rows) > MAX_LISTING_ROWS:
            raise ProtocolError("无效的工坊目录")
        items = []
        for row in rows:
            try:
                work = parse_work(row)
            except (ProtocolError, ValueError, TypeError, KeyError, OverflowError):
                continue
            if work.status == "published":
                items.append(work)
        if rows and not items:
            raise ProtocolError("没有有效的工坊数据")
        login = ""
        user = document.get("user")
        if isinstance(user, dict) and isinstance(user.get("login"), str):
            login = user["login"]
        return tuple(items), login

    def my_works(self) -> tuple[Work, ...]:
        self._require_auth()
        return self._parse_work_rows(self._request("me/works"))

    def collections(self, key: str = "save") -> tuple[Work, ...]:
        if key not in ("save", "follow", "like"):
            raise ValidationError("收藏类型无效")
        self._require_auth()
        return self._parse_work_rows(self._request("me/collections?" + urlencode({"key": key})))

    # -- community actions -------------------------------------------------
    def vote(self, work, key: str, value: int) -> Work:
        if key not in ("like", "save", "follow", "star"):
            raise ValidationError("投票类型无效")
        if type(value) is not int or (value not in (0, 1) if key != "star" else not 0 <= value <= 5):
            raise ValidationError("投票值无效")
        number = work.number if isinstance(work, Work) else None
        if number is None:
            try:
                number = _work_number(work)
            except ValueError as error:
                raise ValidationError("作品编号无效") from error
        self._require_auth()
        body = self._request(
            f"vote/{number}", method="POST", json_body={"key": key, "value": value},
        )
        document = _loads_strict(body)
        if not isinstance(document, dict) or not isinstance(document.get("work"), dict):
            raise ProtocolError("无效的投票响应")
        updated = parse_work(document["work"])
        if updated.number != number:
            raise ProtocolError("投票响应与作品不一致")
        return updated

    def comments(self, number: int | str | Work) -> tuple[Comment, ...]:
        if isinstance(number, Work):
            work_number = number.number
        else:
            try:
                work_number = _work_number(number)
            except ValueError as error:
                raise ValidationError("作品编号无效") from error
        document = _loads_strict(self._request(f"works/{work_number}/comments"))
        if not isinstance(document, dict) or not isinstance(document.get("items"), list):
            raise ProtocolError("无效的评论列表")
        rows = document["items"]
        if len(rows) > MAX_COMMENTS:
            raise ProtocolError("无效的评论列表")
        comments = []
        for row in rows:
            comment = parse_comment(row)
            if comment.work != work_number:
                raise ProtocolError("评论与作品不一致")
            comments.append(comment)
        return tuple(comments)

    def comment(self, number: int | str | Work, body: str) -> Comment:
        if not isinstance(body, str) or not body.strip() or len(body) > 500:
            raise ValidationError("评论内容需为 1–500 个字符")
        if isinstance(number, Work):
            work_number = number.number
        else:
            try:
                work_number = _work_number(number)
            except ValueError as error:
                raise ValidationError("作品编号无效") from error
        self._require_auth()
        response = _loads_strict(self._request(
            f"works/{work_number}/comments", method="POST", json_body={"body": body},
        ))
        if not isinstance(response, dict) or not isinstance(response.get("comment"), dict):
            raise ProtocolError("无效的评论响应")
        comment = parse_comment(response["comment"])
        if comment.work != work_number:
            raise ProtocolError("评论与作品不一致")
        return comment

    def delete_comment(self, comment_id: int) -> dict:
        if type(comment_id) is not int or comment_id < 1:
            raise ValidationError("评论编号无效")
        self._require_auth()
        document = _loads_strict(self._request(f"comments/{comment_id}", method="DELETE"))
        if not isinstance(document, dict):
            raise ProtocolError("无效的删除评论响应")
        return document

    def report(self, target_type: str, target_id: int, reason: str) -> dict:
        if target_type not in ("work", "comment"):
            raise ValidationError("举报对象类型无效")
        if type(target_id) is not int or target_id < 1:
            raise ValidationError("举报对象编号无效")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 200:
            raise ValidationError("举报原因需为 1–200 个字符")
        self._require_auth()
        document = _loads_strict(self._request(
            "report", method="POST",
            json_body={"target_type": target_type, "target_id": target_id, "reason": reason},
        ))
        if not isinstance(document, dict) or not isinstance(document.get("id"), int):
            raise ProtocolError("无效的举报响应")
        return document

    def author(self, login: str) -> AuthorProfile:
        if (not isinstance(login, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{2,23}", login)):
            raise ValidationError("作者名称无效")
        return parse_author_profile(_loads_strict(self._request(f"authors/{login}")))

    def submit(self, metadata: dict, content: bytes, *, cover: bytes | None = None,
               cover_type: str = "") -> Work:
        """Submit a plugin or axis work (or a new version of your own work)."""
        if not isinstance(metadata, dict):
            raise ValidationError("作品元数据无效")
        if not isinstance(content, (bytes, bytearray)) or not content:
            raise ValidationError("作品内容不能为空")
        if len(content) > MAX_PLUGIN_BYTES:
            raise ResponseTooLarge("作品内容超过大小限制")
        payload = dict(metadata)
        payload["content_base64"] = base64.b64encode(bytes(content)).decode("ascii")
        if cover is not None:
            if not isinstance(cover, (bytes, bytearray)) or not cover:
                raise ValidationError("封面内容无效")
            if len(cover) > MAX_COVER_BYTES:
                raise ResponseTooLarge("封面超过大小限制")
            payload["cover_base64"] = base64.b64encode(bytes(cover)).decode("ascii")
            if cover_type:
                payload["cover_type"] = cover_type
        self._require_auth()
        body = self._request("works", method="POST", json_body=payload)
        document = _loads_strict(body)
        if not isinstance(document, dict) or not isinstance(document.get("work"), dict):
            raise ProtocolError("无效的投稿响应")
        return parse_work(document["work"])

    # -- data works (read-only preview / save-as) ---------------------------
    def supports_preview(self, work) -> bool:
        """Whether this work is a published data work of a known kind/schema."""
        return (
            isinstance(work, Work) and not work.is_plugin
            and (work.kind, work.schema) in self.previews
        )

    def cover(self, work: Work) -> bytes:
        """Download a published work's cover image (PNG, JPEG or WebP, <= 256 KiB)."""
        if not isinstance(work, Work) or not work.cover:
            raise UnavailableError("该作品没有封面")
        if work.status != "published":
            raise UnavailableError("封面不可用")
        try:
            data = self._request(f"cover/{work.revision}", limit=MAX_COVER_BYTES)
        except ResponseTooLarge:
            raise IntegrityError("封面超过大小限制") from None
        except NotFoundError as error:
            raise UnavailableError("封面不可用") from error
        if not data or len(data) > MAX_COVER_BYTES:
            raise IntegrityError("封面超过大小限制")
        if not _is_cover_bytes(data):
            raise IntegrityError("封面格式无效")
        return data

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
