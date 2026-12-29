"""HTTP API layer for the standalone workshop service.

Uses only the standard library ``ThreadingHTTPServer``.  All requests are
matched against fixed integer/slug routes; uploaded content never touches the
filesystem under a user-controlled path.  Responses are JSON with hardening
headers and never include credentials or tracebacks.
"""

from __future__ import annotations

import hmac
import logging
import re
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from workshop_server import API_VERSION, __version__
from workshop_server.errors import (
    BadRequest, Forbidden, NotFound, PayloadTooLarge, RateLimited, ServiceError,
    Unauthorized, ValidationFailed,
)
from workshop_server.security import RateLimiter, valid_token_shape
from workshop_server.store import WorkshopStore
from workshop_server.validation import (
    MAX_REQUEST_BYTES, load_json_strict, login_field, password_field, report_reason,
    text_field,
)

logger = logging.getLogger(__name__)

_NUMBER = re.compile(r"[1-9][0-9]{0,11}")
_LOGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{2,23}")
_DEFAULT_LIMITS = {
    "auth": (20, 60.0),
    "register": (10, 3600.0),
    "submit": (20, 3600.0),
    "comment": (20, 60.0),
    "vote": (120, 60.0),
    "report": (20, 3600.0),
}


def _query_params(query: str) -> dict[str, str]:
    parsed = parse_qs(query, keep_blank_values=True, strict_parsing=False)
    result: dict[str, str] = {}
    for key, values in parsed.items():
        if len(values) != 1 or len(values[0]) > 200:
            raise ValidationFailed("查询参数无效")
        result[key] = values[0]
    return result


def _positive_int_text(value: str, name: str) -> int:
    if not isinstance(value, str) or not _NUMBER.fullmatch(value):
        raise ValidationFailed(f"{name}无效")
    return int(value)


class WorkshopHandler(BaseHTTPRequestHandler):
    server_version = "ok-spa-workshop/" + __version__
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):  # noqa: A002 - never log headers/bodies
        return

    # -- response helpers --------------------------------------------------
    def _send(self, status: int, body: bytes, content_type: str,
              headers: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Vary", "Authorization, X-Workshop-Types")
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
        import json
        body = json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _error(self, status: int, code: str, detail: str) -> None:
        self._json(status, {"error": code, "detail": detail})

    # -- request helpers ---------------------------------------------------
    @property
    def service(self) -> "WorkshopServer":
        return self.server.service  # type: ignore[attr-defined]

    def _read_body(self, limit: int) -> bytes:
        if self.headers.get("Transfer-Encoding"):
            raise BadRequest("不支持分块传输请求")
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            raise BadRequest("缺少请求体长度")
        try:
            length = int(raw_length)
        except ValueError as error:
            raise BadRequest("请求体长度无效") from error
        if length < 0:
            raise BadRequest("请求体长度无效")
        if length > limit:
            raise PayloadTooLarge("请求体超过大小限制")
        if length == 0:
            return b""
        data = self.rfile.read(length)
        if len(data) != length:
            raise BadRequest("请求体不完整")
        return data

    def _json_body(self, limit: int = 64 * 1024) -> dict:
        content_type = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            raise BadRequest("请求内容类型必须为 application/json")
        body = self._read_body(limit)
        document = load_json_strict(body)
        if not isinstance(document, dict):
            raise BadRequest("请求体必须是 JSON 对象")
        return document

    def _auth_token(self) -> str:
        value = self.headers.get("Authorization", "")
        if not value:
            return ""
        if not value.startswith("Bearer "):
            raise Unauthorized("认证信息格式无效")
        token = value[7:].strip()
        if not valid_token_shape(token):
            raise Unauthorized("登录状态无效或已过期")
        return token

    def _optional_user(self) -> dict | None:
        token = self._auth_token()
        if not token:
            return None
        user = self.service.store.authenticate(token)
        if user is None:
            # A stale token must not make the public catalog unusable.
            return None
        return user

    def _require_user(self) -> tuple[dict, str]:
        token = self._auth_token()
        if not token:
            raise Unauthorized("请先登录工坊账号")
        user = self.service.store.authenticate(token)
        if user is None:
            raise Unauthorized("登录状态无效或已过期")
        return user, token

    def _require_admin(self) -> dict:
        header = self.headers.get("X-Admin-Token", "")
        expected = self.service.admin_token
        if expected and header and hmac.compare_digest(header, expected):
            return {"id": 0, "login": "admin-token", "role": "admin", "display_name": "admin"}
        user, _token = self._require_user()
        if user["role"] != "admin":
            raise Forbidden("需要管理员权限")
        return user

    def _limit(self, bucket: str, identity: str) -> None:
        limit, window = self.service.rate_limits[bucket]
        allowed, retry = self.service.rate_limiter.allow(
            bucket, identity, limit=limit, window=window,
        )
        if not allowed:
            raise RateLimited(f"请求过于频繁，请 {retry} 秒后再试")

    def _client_ip(self) -> str:
        return str(self.client_address[0]) if self.client_address else "unknown"

    def _path(self) -> tuple[str, str]:
        parsed = urlsplit(self.path)
        path = parsed.path
        if "\\" in path or ".." in path or "%" in path:
            raise NotFound("接口不存在")
        return path, parsed.query

    # -- HTTP verbs --------------------------------------------------------
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        self._dispatch(self._get)

    def do_POST(self):
        self._dispatch(self._post)

    def do_DELETE(self):
        self._dispatch(self._delete)

    def _dispatch(self, handler) -> None:
        try:
            handler()
        except ServiceError as error:
            self._error(error.status, error.code, str(error))
        except (sqlite3.Error, OSError, ValueError) as error:
            # Validation errors from internal helpers are still client errors;
            # database/IO failures are reported generically and logged locally.
            if isinstance(error, ValueError):
                self._error(400, "bad_request", str(error) or "请求无效")
            else:
                logger.exception("Workshop service request failed")
                self._error(500, "internal", "服务内部错误")
        except Exception:
            logger.exception("Unexpected workshop service error")
            self._error(500, "internal", "服务内部错误")

    # -- GET routes --------------------------------------------------------
    def _get(self) -> None:
        path, query = self._path()
        store = self.service.store
        if path == "/api/v1/meta":
            self._json(200, store.meta())
            return
        if path == "/api/v1/health":
            self._json(200, {
                "status": "ok", "service_version": __version__, "api": API_VERSION,
            })
            return
        if path == "/api/v1/works":
            params = _query_params(query)
            tab = params.get("tab", "all")
            if tab != "all":
                raise ValidationFailed("当前接口只支持公开目录")
            q = text_field(params.get("q", ""), "搜索词", 80, required=False, default="")
            category = text_field(params.get("category", ""), "分类", 12, required=False, default="")
            sort = params.get("sort", "updated")
            if sort not in ("updated", "downloads", "rating", "stars", "name"):
                raise ValidationFailed("排序方式无效")
            limit = 150
            if "limit" in params:
                limit = _positive_int_text(params["limit"], "条数")
                if not 1 <= limit <= 150:
                    raise ValidationFailed("条数必须在 1–150 之间")
            user = self._optional_user()
            items = store.list_works(user, q=q, category=category, sort=sort, limit=limit)
            self._json(200, {
                "items": items,
                "user": ({"login": user["login"]} if user else None),
            })
            return
        match = re.fullmatch(r"/api/v1/works/([0-9]+)/comments", path)
        if match:
            number = _positive_int_text(match.group(1), "分享码")
            user = self._optional_user()
            items = store.list_comments(number, user)
            self._json(200, {"items": items, "total": len(items)})
            return
        match = re.fullmatch(r"/api/v1/works/([0-9]+)", path)
        if match:
            number = _positive_int_text(match.group(1), "分享码")
            user = self._optional_user()
            self._json(200, store.get_detail(number, user))
            return
        match = re.fullmatch(r"/api/v1/download/([0-9]+)", path)
        if match:
            revision = _positive_int_text(match.group(1), "版本编号")
            body, content_type = store.get_download(revision)
            self._send(200, body, content_type)
            return
        match = re.fullmatch(r"/api/v1/cover/([0-9]+)", path)
        if match:
            revision = _positive_int_text(match.group(1), "版本编号")
            body, content_type, digest = store.get_cover(revision)
            self._send(200, body, content_type, {"X-Content-SHA256": digest})
            return
        match = re.fullmatch(r"/api/v1/authors/([A-Za-z0-9][A-Za-z0-9_.-]{2,23})", path)
        if match:
            self._json(200, store.author_profile(match.group(1)))
            return
        if path == "/api/v1/me":
            user, _token = self._require_user()
            self._json(200, {"user": user})
            return
        if path == "/api/v1/me/works":
            user, _token = self._require_user()
            self._json(200, {"items": store.my_works(user)})
            return
        if path == "/api/v1/me/collections":
            user, _token = self._require_user()
            params = _query_params(query)
            key = params.get("key", "save")
            if key not in ("save", "follow", "like"):
                raise ValidationFailed("收藏类型无效")
            self._json(200, {"items": store.collections(user, key)})
            return
        if path == "/api/v1/admin/reports":
            admin = self._require_admin()
            params = _query_params(query)
            status = params.get("status", "open")
            self._json(200, {"items": store.list_reports(admin, status)})
            return
        raise NotFound("接口不存在")

    # -- POST routes -------------------------------------------------------
    def _post(self) -> None:
        path, _query = self._path()
        store = self.service.store
        if path == "/api/v1/auth/register":
            self._limit("register", self._client_ip())
            body = self._json_body()
            if not self.service.allow_register:
                raise Forbidden("当前工坊未开放自助注册")
            login = login_field(body.get("username") or body.get("login"))
            password = password_field(body.get("password"))
            user = store.create_user(
                login, password,
                display_name=body.get("display_name", "") or login,
                bio=body.get("bio", ""),
            )
            token, user = store.login(login, password)
            self._json(200, {"token": token, "user": user})
            return
        if path == "/api/v1/auth/login":
            self._limit("auth", self._client_ip())
            body = self._json_body()
            login = body.get("username") or body.get("login")
            if not isinstance(login, str) or not isinstance(body.get("password"), str):
                raise ValidationFailed("请输入用户名和密码")
            token, user = store.login(login.strip(), body["password"])
            self._json(200, {"token": token, "user": user})
            return
        if path == "/api/v1/auth/logout":
            token = self._auth_token()
            if token:
                store.logout(token)
            self._json(200, {"ok": True})
            return
        if path == "/api/v1/works":
            user, _token = self._require_user()
            self._limit("submit", str(user["id"]))
            body = self._json_body(MAX_REQUEST_BYTES)
            row = store.create_submission(user, body)
            self._json(200, {"work": row, "status": row["status"]})
            return
        match = re.fullmatch(r"/api/v1/vote/([0-9]+)", path)
        if match:
            number = _positive_int_text(match.group(1), "分享码")
            user, _token = self._require_user()
            self._limit("vote", str(user["id"]))
            body = self._json_body()
            if "key" not in body or "value" not in body:
                raise ValidationFailed("缺少投票类型或数值")
            row = store.vote(user, number, body["key"], body["value"])
            self._json(200, {"ok": True, "work": row})
            return
        match = re.fullmatch(r"/api/v1/works/([0-9]+)/comments", path)
        if match:
            number = _positive_int_text(match.group(1), "分享码")
            user, _token = self._require_user()
            self._limit("comment", str(user["id"]))
            body = self._json_body()
            comment = store.add_comment(user, number, body.get("body"))
            self._json(200, {"ok": True, "comment": comment})
            return
        if path == "/api/v1/report":
            user, _token = self._require_user()
            self._limit("report", str(user["id"]))
            body = self._json_body()
            target_type = body.get("target_type") or body.get("target")
            target_id = body.get("target_id")
            if not isinstance(target_id, int) or isinstance(target_id, bool):
                raise ValidationFailed("举报对象编号无效")
            result = store.report(user, target_type, target_id, body.get("reason"))
            self._json(200, result)
            return
        match = re.fullmatch(r"/api/v1/admin/works/([0-9]+)/review", path)
        if match:
            number = _positive_int_text(match.group(1), "分享码")
            admin = self._require_admin()
            body = self._json_body()
            revision = body.get("revision")
            if revision is not None and (type(revision) is not int or revision < 1):
                raise ValidationFailed("版本编号无效")
            action = body.get("action", "")
            result = store.review_work(admin, number, revision, action, body.get("reason", ""))
            self._json(200, {"ok": True, "work": result})
            return
        match = re.fullmatch(r"/api/v1/admin/reports/([0-9]+)", path)
        if match:
            report_id = _positive_int_text(match.group(1), "举报编号")
            admin = self._require_admin()
            body = self._json_body()
            result = store.resolve_report(
                admin, report_id, body.get("action", ""), body.get("note", ""),
            )
            self._json(200, result)
            return
        raise NotFound("接口不存在")

    # -- DELETE routes -----------------------------------------------------
    def _delete(self) -> None:
        path, _query = self._path()
        match = re.fullmatch(r"/api/v1/comments/([0-9]+)", path)
        if match:
            comment_id = _positive_int_text(match.group(1), "评论编号")
            user, _token = self._require_user()
            self._json(200, self.service.store.delete_comment(user, comment_id))
            return
        raise NotFound("接口不存在")


class _WorkshopHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    block_on_close = False


class WorkshopServer:
    """Loopback-by-default threaded HTTP server wrapping a :class:`WorkshopStore`."""

    def __init__(self, db_path, *, host: str = "127.0.0.1", port: int = 0,
                 admin_token: str | None = None, allow_register: bool = True,
                 rate_limiter: RateLimiter | None = None,
                 rate_limits: dict[str, tuple[int, float]] | None = None,
                 clock=__import__("time").time):
        self.db_path = str(db_path)
        self.host = str(host)
        self.port = int(port)
        self.admin_token = str(admin_token) if admin_token else None
        self.allow_register = bool(allow_register)
        self.store = WorkshopStore(db_path, clock=clock)
        self.rate_limiter = rate_limiter or RateLimiter()
        self.rate_limits = dict(_DEFAULT_LIMITS)
        if rate_limits:
            self.rate_limits.update(rate_limits)
        self._server: _WorkshopHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def origin(self) -> str:
        if self._server is None:
            raise RuntimeError("workshop server is not running")
        host = self.host
        if host in ("0.0.0.0", "::"):
            host = "127.0.0.1"
        return f"http://{host}:{self._server.server_address[1]}"

    def start(self) -> "WorkshopServer":
        if self._server is not None:
            return self
        server = _WorkshopHTTPServer((self.host, self.port), WorkshopHandler)
        server.service = self  # type: ignore[attr-defined]
        self._server = server
        self._thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.05},
            name="workshop-service", daemon=True,
        )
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

    def __enter__(self) -> "WorkshopServer":
        return self.start()

    def __exit__(self, *_exc) -> None:
        self.stop()
