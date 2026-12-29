"""SQLite persistence and business rules for the workshop service.

Every write runs inside an explicit transaction (``BEGIN IMMEDIATE`` for
writes) so concurrent HTTP threads see consistent versions, votes and comments.
Uploaded bytes are stored in the database as BLOBs; no user-supplied slug,
filename or path is ever used to build a filesystem path.
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from workshop_server import API_VERSION, __version__
from workshop_server.errors import (
    BadRequest, Conflict, Forbidden, NotFound, Unauthorized, ValidationFailed,
)
from workshop_server.security import (
    RateLimiter, hash_password, new_token, token_hash, valid_token_shape, verify_password,
)
from workshop_server.validation import (
    ALLOWED_LICENSES, DEFAULT_LICENSE, KINDS, MAX_COMMENT_BYTES, MAX_COVER_BYTES,
    MAX_DATA_BYTES, MAX_PLUGIN_BYTES, MAX_REPORT_REASON, cover_content, decode_base64,
    comment_body, license_field, login_field, password_field, report_reason,
    text_field, validate_content, validate_metadata, version_field, version_tuple,
)

SCHEMA_VERSION = 1
SESSION_TTL = 30 * 24 * 3600
ROLES = ("user", "admin")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    login TEXT NOT NULL COLLATE NOCASE UNIQUE,
    display_name TEXT NOT NULL DEFAULT '',
    bio TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL,
    password_salt TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'user' CHECK(role IN ('user','admin')),
    disabled INTEGER NOT NULL DEFAULT 0,
    created INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created INTEGER NOT NULL,
    expires INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
CREATE TABLE IF NOT EXISTS works (
    number INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT NOT NULL COLLATE NOCASE UNIQUE,
    owner_id INTEGER NOT NULL REFERENCES users(id),
    kind TEXT NOT NULL,
    schema INTEGER NOT NULL,
    created INTEGER NOT NULL,
    updated INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_works_owner ON works(owner_id);
CREATE TABLE IF NOT EXISTS versions (
    revision INTEGER PRIMARY KEY AUTOINCREMENT,
    work_number INTEGER NOT NULL REFERENCES works(number) ON DELETE CASCADE,
    version TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    category TEXT NOT NULL,
    minimum TEXT NOT NULL,
    tags TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    license TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK(status IN ('pending','published','withdrawn','rejected')),
    reason TEXT NOT NULL DEFAULT '',
    bytes INTEGER NOT NULL,
    hash TEXT NOT NULL,
    content BLOB NOT NULL,
    author TEXT NOT NULL,
    downloads INTEGER NOT NULL DEFAULT 0,
    created INTEGER NOT NULL,
    updated INTEGER NOT NULL,
    UNIQUE(work_number, version)
);
CREATE INDEX IF NOT EXISTS idx_versions_work ON versions(work_number);
CREATE INDEX IF NOT EXISTS idx_versions_status ON versions(status);
CREATE TABLE IF NOT EXISTS covers (
    revision INTEGER PRIMARY KEY REFERENCES versions(revision) ON DELETE CASCADE,
    content_type TEXT NOT NULL,
    bytes INTEGER NOT NULL,
    hash TEXT NOT NULL,
    content BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS votes (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    work_number INTEGER NOT NULL REFERENCES works(number) ON DELETE CASCADE,
    key TEXT NOT NULL CHECK(key IN ('like','save','follow','star')),
    value INTEGER NOT NULL,
    updated INTEGER NOT NULL,
    PRIMARY KEY (user_id, work_number, key)
);
CREATE INDEX IF NOT EXISTS idx_votes_work ON votes(work_number);
CREATE TABLE IF NOT EXISTS comments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    work_number INTEGER NOT NULL REFERENCES works(number) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id),
    body TEXT NOT NULL,
    created INTEGER NOT NULL,
    updated INTEGER NOT NULL,
    deleted INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_comments_work ON comments(work_number, deleted);
CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    reporter_id INTEGER NOT NULL REFERENCES users(id),
    target_type TEXT NOT NULL CHECK(target_type IN ('work','comment')),
    target_id INTEGER NOT NULL,
    reason TEXT NOT NULL,
    created INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    handled_by INTEGER REFERENCES users(id),
    note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_reports_status ON reports(status, created);
"""


def _now() -> int:
    return int(time.time())


def _public_user(row) -> dict:
    return {
        "id": row["id"],
        "login": row["login"],
        "display_name": row["display_name"] or row["login"],
        "bio": row["bio"] or "",
        "role": row["role"],
        "created": row["created"],
    }


class WorkshopStore:
    """Thread-safe store; callers create short-lived SQLite connections."""

    def __init__(self, db_path, *, clock=time.time):
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.clock = clock
        self._migrate()

    # -- database helpers --------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=15, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 15000")
        return conn

    @contextmanager
    def _tx(self, immediate: bool = False):
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    @contextmanager
    def _read(self):
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    def _migrate(self) -> None:
        conn = self._connect()
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("BEGIN IMMEDIATE")
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise RuntimeError("workshop database schema is newer than this server")
            if version < 1:
                for statement in _SCHEMA.split(";"):
                    if statement.strip():
                        conn.execute(statement)
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            conn.execute("COMMIT")
        except BaseException:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    # -- auth --------------------------------------------------------------
    def create_user(self, login, password, *, role: str = "user",
                    display_name: str = "", bio: str = "", now: int | None = None) -> dict:
        login = login_field(login)
        password = password_field(password)
        if role not in ROLES:
            raise ValidationFailed("用户角色无效")
        display_name = text_field(display_name or login, "显示名称", 32, required=False,
                                  default=login)
        bio = text_field(bio, "个人简介", 200, required=False, multiline=True, default="")
        digest, salt = hash_password(password)
        stamp = int(self.clock()) if now is None else int(now)
        try:
            with self._tx(immediate=True) as conn:
                cursor = conn.execute(
                    "INSERT INTO users(login, display_name, bio, password_hash, password_salt, "
                    "role, created) VALUES(?,?,?,?,?,?,?)",
                    (login, display_name, bio, digest, salt, role, stamp),
                )
                row = conn.execute("SELECT * FROM users WHERE id = ?", (cursor.lastrowid,)).fetchone()
                return _public_user(row)
        except sqlite3.IntegrityError as error:
            raise Conflict("用户名已被占用") from error

    def _user_by_login(self, conn, login: str):
        return conn.execute("SELECT * FROM users WHERE login = ? COLLATE NOCASE", (login,)).fetchone()

    def login(self, login, password, *, now: int | None = None) -> tuple[str, dict]:
        if not isinstance(login, str) or not isinstance(password, str):
            raise Unauthorized("用户名或密码错误")
        stamp = int(self.clock()) if now is None else int(now)
        with self._tx(immediate=True) as conn:
            row = self._user_by_login(conn, login.strip())
            if row is None or row["disabled"]:
                # Keep a comparable PBKDF2 cost for unknown accounts.
                verify_password(password, "00" * 32, "00" * 16)
                raise Unauthorized("用户名或密码错误")
            if not verify_password(password, row["password_hash"], row["password_salt"]):
                raise Unauthorized("用户名或密码错误")
            conn.execute("DELETE FROM sessions WHERE expires <= ?", (stamp,))
            token = new_token()
            conn.execute(
                "INSERT INTO sessions(token_hash, user_id, created, expires) VALUES(?,?,?,?)",
                (token_hash(token), row["id"], stamp, stamp + SESSION_TTL),
            )
            return token, _public_user(row)

    def authenticate(self, token, *, now: int | None = None) -> dict | None:
        if not valid_token_shape(token):
            return None
        stamp = int(self.clock()) if now is None else int(now)
        with self._read() as conn:
            row = conn.execute(
                "SELECT users.* FROM sessions JOIN users ON users.id = sessions.user_id "
                "WHERE sessions.token_hash = ? AND sessions.expires > ? AND users.disabled = 0",
                (token_hash(token), stamp),
            ).fetchone()
            return _public_user(row) if row is not None else None

    def logout(self, token) -> None:
        if not valid_token_shape(token):
            return
        with self._tx(immediate=True) as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash(token),))

    def set_password(self, login: str, password: str) -> None:
        """Change a password and invalidate all existing sessions for that user."""
        password = password_field(password)
        digest, salt = hash_password(password)
        with self._tx(immediate=True) as conn:
            row = self._user_by_login(conn, login)
            if row is None:
                raise NotFound("用户不存在")
            conn.execute(
                "UPDATE users SET password_hash = ?, password_salt = ? WHERE id = ?",
                (digest, salt, row["id"]),
            )
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (row["id"],))

    # -- row rendering -----------------------------------------------------
    def _stats(self, conn, number: int, user: dict | None) -> dict:
        likes = conn.execute(
            "SELECT COUNT(*) FROM votes WHERE work_number = ? AND key = 'like' AND value = 1",
            (number,),
        ).fetchone()[0]
        stars = conn.execute(
            "SELECT COUNT(*), AVG(value) FROM votes WHERE work_number = ? AND key = 'star' AND value > 0",
            (number,),
        ).fetchone()
        ratings = int(stars[0] or 0)
        rating = float(stars[1] or 0.0)
        downloads = conn.execute(
            "SELECT COALESCE(SUM(downloads), 0) FROM versions WHERE work_number = ?",
            (number,),
        ).fetchone()[0]
        mine = {"like": 0, "save": 0, "follow": 0, "star": 0}
        if user is not None:
            for row in conn.execute(
                "SELECT key, value FROM votes WHERE work_number = ? AND user_id = ?",
                (number, user["id"]),
            ):
                if row["key"] in mine:
                    mine[row["key"]] = int(row["value"] or 0)
        return {
            "likes": int(likes or 0),
            "ratings": ratings,
            "rating": round(rating, 4),
            "downloads": int(downloads or 0),
            "stars": min(5, max(0, int(math.floor(rating + 0.5)))) if ratings else 0,
            "liked": 1 if mine["like"] == 1 else 0,
            "saved": 1 if mine["save"] == 1 else 0,
            "follow": 1 if mine["follow"] == 1 else 0,
            "my_rating": mine["star"],
        }

    def _row(self, conn, version_row, work_row, user: dict | None) -> dict:
        stats = self._stats(conn, work_row["number"], user)
        cover = conn.execute(
            "SELECT 1 FROM covers WHERE revision = ?", (version_row["revision"],),
        ).fetchone() is not None
        try:
            tags = json.loads(version_row["tags"])
        except (TypeError, ValueError):
            tags = []
        return {
            "id": work_row["number"],
            "slug": work_row["slug"],
            "title": version_row["title"],
            "description": version_row["description"],
            "category": version_row["category"],
            "version": version_row["version"],
            "minimum": version_row["minimum"],
            "author": version_row["author"],
            "tags": tags if isinstance(tags, list) else [],
            "updated": version_row["updated"],
            "downloads": stats["downloads"],
            "likes": stats["likes"],
            "ratings": stats["ratings"],
            "rating": stats["rating"],
            "stars": stats["stars"],
            "liked": stats["liked"],
            "saved": stats["saved"],
            "follow": stats["follow"],
            "my_rating": stats["my_rating"],
            "notes": version_row["notes"],
            "status": version_row["status"],
            "reason": version_row["reason"],
            "bytes": version_row["bytes"],
            "hash": version_row["hash"],
            "revision": version_row["revision"],
            "cover": cover,
            "kind": work_row["kind"],
            "schema": work_row["schema"],
            "license": version_row["license"],
        }

    def _version_by_revision(self, conn, revision: int):
        return conn.execute(
            "SELECT versions.*, works.slug, works.number AS work_number, works.owner_id, "
            "works.kind, works.schema FROM versions JOIN works ON works.number = versions.work_number "
            "WHERE versions.revision = ?",
            (revision,),
        ).fetchone()

    def _row_by_revision(self, conn, revision: int, user: dict | None):
        version = self._version_by_revision(conn, revision)
        if version is None:
            return None
        work = conn.execute("SELECT * FROM works WHERE number = ?", (version["work_number"],)).fetchone()
        return self._row(conn, version, work, user)

    def _published_versions(self, conn, number: int):
        rows = conn.execute(
            "SELECT * FROM versions WHERE work_number = ? AND status = 'published' "
            "ORDER BY revision DESC",
            (number,),
        ).fetchall()
        return rows

    def _latest_published(self, conn, number: int):
        rows = self._published_versions(conn, number)
        if not rows:
            return None
        return max(rows, key=lambda row: (version_tuple(row["version"]), row["revision"]))

    def _can_see_work(self, conn, number: int, user: dict | None):
        work = conn.execute("SELECT * FROM works WHERE number = ?", (number,)).fetchone()
        if work is None:
            return None
        if self._published_versions(conn, number):
            return work
        if user is not None and (user["role"] == "admin" or work["owner_id"] == user["id"]):
            return work
        return None

    # -- catalog -----------------------------------------------------------
    def list_works(self, user: dict | None = None, *, q: str = "", category: str = "",
                   sort: str = "updated", limit: int = 150) -> list[dict]:
        limit = max(1, min(150, int(limit)))
        with self._read() as conn:
            works = conn.execute(
                "SELECT * FROM works WHERE EXISTS (SELECT 1 FROM versions WHERE "
                "versions.work_number = works.number AND versions.status = 'published')"
            ).fetchall()
            rows = []
            for work in works:
                version = self._latest_published(conn, work["number"])
                if version is None:
                    continue
                row = self._row(conn, version, work, user)
                if category and row["category"] != category:
                    continue
                if q:
                    haystack = " ".join((
                        row["slug"], row["title"], row["description"], row["category"],
                        "@" + row["author"], f"SP-{row['id']}", *row["tags"],
                    )).casefold()
                    if not all(term.lstrip("#") in haystack for term in q.casefold().split()):
                        continue
                rows.append(row)
            if sort == "downloads":
                rows.sort(key=lambda row: (-row["downloads"], row["title"].casefold()))
            elif sort == "rating":
                rows.sort(key=lambda row: (-row["rating"], -row["ratings"], row["title"].casefold()))
            elif sort == "stars":
                rows.sort(key=lambda row: (-row["stars"], -row["rating"], row["title"].casefold()))
            elif sort == "name":
                rows.sort(key=lambda row: row["title"].casefold())
            else:
                rows.sort(key=lambda row: (-row["updated"], row["title"].casefold()))
            return rows[:limit]

    def get_detail(self, number: int, user: dict | None = None) -> dict:
        with self._read() as conn:
            work = self._can_see_work(conn, number, user)
            if work is None:
                raise NotFound("未找到作品")
            if user is not None and (user["role"] == "admin" or work["owner_id"] == user["id"]):
                versions = conn.execute(
                    "SELECT * FROM versions WHERE work_number = ? ORDER BY revision DESC",
                    (number,),
                ).fetchall()
            else:
                versions = self._published_versions(conn, number)
            rows = [self._row(conn, version, work, user) for version in versions]
            comments = self._comments_for(conn, number, user)
            return {
                "versions": rows,
                "comments": comments,
                "user": ({"login": user["login"], "role": user["role"],
                          "display_name": user["display_name"]} if user else None),
                "admin": bool(user and user["role"] == "admin"),
            }

    def get_download(self, revision: int) -> tuple[bytes, str]:
        with self._tx(immediate=True) as conn:
            row = conn.execute(
                "SELECT versions.content, versions.hash, versions.status, works.kind "
                "FROM versions JOIN works ON works.number = versions.work_number "
                "WHERE versions.revision = ?",
                (revision,),
            ).fetchone()
            if row is None or row["status"] != "published":
                raise NotFound("未找到可下载的版本")
            conn.execute(
                "UPDATE versions SET downloads = downloads + 1 WHERE revision = ?", (revision,),
            )
            content_type = "application/zip" if row["kind"] == "plugin" else "application/json; charset=utf-8"
            return bytes(row["content"]), content_type

    def get_cover(self, revision: int) -> tuple[bytes, str, str]:
        with self._read() as conn:
            row = conn.execute(
                "SELECT covers.content, covers.content_type, covers.hash "
                "FROM covers JOIN versions ON versions.revision = covers.revision "
                "WHERE covers.revision = ? AND versions.status = 'published'",
                (revision,),
            ).fetchone()
            if row is None:
                raise NotFound("未找到封面")
            return bytes(row["content"]), row["content_type"], row["hash"]

    # -- submissions -------------------------------------------------------
    def create_submission(self, user: dict, payload, *, now: int | None = None) -> dict:
        if not isinstance(payload, dict):
            raise ValidationFailed("请求体必须是 JSON 对象")
        metadata = validate_metadata(payload)
        kind, schema = metadata["kind"], metadata["schema"]
        max_bytes = MAX_PLUGIN_BYTES if kind == "plugin" else MAX_DATA_BYTES
        content = decode_base64(payload.get("content_base64"), "作品内容", maximum=max_bytes)
        slug, digest = validate_content(kind, schema, metadata["slug"], metadata["version"], content)
        metadata["slug"] = slug
        cover = None
        if payload.get("cover_base64") not in (None, ""):
            cover = cover_content(payload.get("cover_base64"), payload.get("cover_type"))
        stamp = int(self.clock()) if now is None else int(now)
        with self._tx(immediate=True) as conn:
            existing = conn.execute(
                "SELECT * FROM works WHERE slug = ? COLLATE NOCASE", (slug,),
            ).fetchone()
            if existing is not None:
                if existing["owner_id"] != user["id"]:
                    raise Forbidden("不能更新其他作者的作品")
                if (existing["kind"], existing["schema"]) != (kind, schema):
                    raise Conflict("新版本的作品类型和格式必须与原作品一致")
                pending = conn.execute(
                    "SELECT COUNT(*) FROM versions WHERE work_number = ? AND status = 'pending'",
                    (existing["number"],),
                ).fetchone()[0]
                if pending:
                    raise Conflict("该作品已有待审核版本，请等待审核后再提交")
                versions = conn.execute(
                    "SELECT version FROM versions WHERE work_number = ?", (existing["number"],),
                ).fetchall()
                if versions and version_tuple(metadata["version"]) <= max(
                    version_tuple(row["version"]) for row in versions
                ):
                    raise Conflict("新版本号必须高于该作品已有的所有版本")
                number = existing["number"]
                conn.execute("UPDATE works SET updated = ? WHERE number = ?", (stamp, number))
            else:
                try:
                    cursor = conn.execute(
                        "INSERT INTO works(slug, owner_id, kind, schema, created, updated) "
                        "VALUES(?,?,?,?,?,?)",
                        (slug, user["id"], kind, schema, stamp, stamp),
                    )
                except sqlite3.IntegrityError as error:
                    raise Conflict("作品 ID 已被占用") from error
                number = int(cursor.lastrowid)
            try:
                cursor = conn.execute(
                    "INSERT INTO versions(work_number, version, title, description, category, "
                    "minimum, tags, notes, license, status, bytes, hash, content, author, "
                    "created, updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        number, metadata["version"], metadata["title"], metadata["description"],
                        metadata["category"], metadata["minimum"], json.dumps(
                            metadata["tags"], ensure_ascii=False,
                        ), metadata["notes"], metadata["license"], "pending",
                        len(content), digest, sqlite3.Binary(content), user["login"], stamp, stamp,
                    ),
                )
            except sqlite3.IntegrityError as error:
                raise Conflict("该版本号已存在") from error
            revision = int(cursor.lastrowid)
            if cover is not None:
                cover_bytes, cover_type = cover
                conn.execute(
                    "INSERT INTO covers(revision, content_type, bytes, hash, content) VALUES(?,?,?,?,?)",
                    (revision, cover_type, len(cover_bytes),
                     hashlib.sha256(cover_bytes).hexdigest(), sqlite3.Binary(cover_bytes)),
                )
            return self._row_by_revision(conn, revision, user)

    def my_works(self, user: dict) -> list[dict]:
        with self._read() as conn:
            works = conn.execute(
                "SELECT * FROM works WHERE owner_id = ? ORDER BY updated DESC", (user["id"],),
            ).fetchall()
            rows: list[dict] = []
            for work in works:
                versions = conn.execute(
                    "SELECT * FROM versions WHERE work_number = ? ORDER BY revision DESC",
                    (work["number"],),
                ).fetchall()
                for version in versions:
                    rows.append(self._row(conn, version, work, user))
            return rows

    def review_work(self, admin: dict, number: int, revision: int | None, action: str,
                    reason: str = "", *, now: int | None = None) -> dict:
        if admin.get("role") != "admin":
            raise Forbidden("需要管理员权限")
        if action not in ("publish", "reject", "withdraw"):
            raise ValidationFailed("审核动作无效")
        reason = text_field(reason, "审核说明", 500, required=False, multiline=True, default="")
        if action == "reject" and not reason:
            raise ValidationFailed("驳回必须填写审核说明")
        stamp = int(self.clock()) if now is None else int(now)
        with self._tx(immediate=True) as conn:
            work = conn.execute("SELECT * FROM works WHERE number = ?", (number,)).fetchone()
            if work is None:
                raise NotFound("未找到作品")
            if action == "withdraw" and revision is None:
                conn.execute(
                    "UPDATE versions SET status = 'withdrawn', reason = ?, updated = ? "
                    "WHERE work_number = ? AND status IN ('published')",
                    (reason, stamp, number),
                )
                conn.execute("UPDATE works SET updated = ? WHERE number = ?", (stamp, number))
                latest = conn.execute(
                    "SELECT revision FROM versions WHERE work_number = ? ORDER BY revision DESC LIMIT 1",
                    (number,),
                ).fetchone()
                if latest is None:
                    raise NotFound("未找到作品版本")
                return self._row_by_revision(conn, latest["revision"], admin)
            if revision is None:
                raise ValidationFailed("请指定版本编号")
            version = conn.execute(
                "SELECT * FROM versions WHERE revision = ? AND work_number = ?", (revision, number),
            ).fetchone()
            if version is None:
                raise NotFound("未找到作品版本")
            if action == "publish":
                status, stored_reason = "published", ""
            elif action == "reject":
                status, stored_reason = "rejected", reason
            else:
                status, stored_reason = "withdrawn", reason
            conn.execute(
                "UPDATE versions SET status = ?, reason = ?, updated = ? WHERE revision = ?",
                (status, stored_reason, stamp, revision),
            )
            conn.execute("UPDATE works SET updated = ? WHERE number = ?", (stamp, number))
            return self._row_by_revision(conn, revision, admin)

    # -- votes and collections --------------------------------------------
    def vote(self, user: dict, number: int, key: str, value, *, now: int | None = None) -> dict:
        if key not in ("like", "save", "follow", "star"):
            raise ValidationFailed("投票类型无效")
        if type(value) is not int:
            raise ValidationFailed("投票值必须是整数")
        if key == "star":
            if not 0 <= value <= 5:
                raise ValidationFailed("评分必须在 0–5 之间")
        elif value not in (0, 1):
            raise ValidationFailed("投票值必须是 0 或 1")
        stamp = int(self.clock()) if now is None else int(now)
        with self._tx(immediate=True) as conn:
            if self._can_see_work(conn, number, user) is None:
                raise NotFound("未找到作品")
            if not self._published_versions(conn, number):
                raise NotFound("未找到已发布作品")
            if value == 0:
                conn.execute(
                    "DELETE FROM votes WHERE user_id = ? AND work_number = ? AND key = ?",
                    (user["id"], number, key),
                )
            else:
                conn.execute(
                    "INSERT INTO votes(user_id, work_number, key, value, updated) VALUES(?,?,?,?,?) "
                    "ON CONFLICT(user_id, work_number, key) DO UPDATE SET "
                    "value = excluded.value, updated = excluded.updated",
                    (user["id"], number, key, value, stamp),
                )
            latest = self._latest_published(conn, number)
            return self._row(conn, latest, conn.execute(
                "SELECT * FROM works WHERE number = ?", (number,),
            ).fetchone(), user)

    def collections(self, user: dict, key: str = "save") -> list[dict]:
        if key not in ("save", "follow", "like"):
            raise ValidationFailed("收藏类型无效")
        with self._read() as conn:
            numbers = [
                row["work_number"] for row in conn.execute(
                    "SELECT work_number FROM votes WHERE user_id = ? AND key = ? AND value = 1 "
                    "ORDER BY updated DESC", (user["id"], key),
                )
            ]
            rows = []
            for number in numbers:
                work = conn.execute("SELECT * FROM works WHERE number = ?", (number,)).fetchone()
                version = self._latest_published(conn, number) if work else None
                if work is not None and version is not None:
                    rows.append(self._row(conn, version, work, user))
            return rows

    # -- comments and reports ---------------------------------------------
    def _comments_for(self, conn, number: int, user: dict | None) -> list[dict]:
        rows = conn.execute(
            "SELECT comments.*, users.login, users.display_name FROM comments "
            "JOIN users ON users.id = comments.user_id "
            "WHERE comments.work_number = ? AND comments.deleted = 0 "
            "ORDER BY comments.created ASC, comments.id ASC LIMIT 100",
            (number,),
        ).fetchall()
        return [
            {
                "id": row["id"], "work": number, "author": row["login"],
                "display_name": row["display_name"] or row["login"],
                "body": row["body"], "created": row["created"], "updated": row["updated"],
                "mine": bool(user and user["id"] == row["user_id"]),
            }
            for row in rows
        ]

    def list_comments(self, number: int, user: dict | None = None) -> list[dict]:
        with self._read() as conn:
            if self._can_see_work(conn, number, user) is None:
                raise NotFound("未找到作品")
            return self._comments_for(conn, number, user)

    def add_comment(self, user: dict, number: int, body, *, now: int | None = None) -> dict:
        body = comment_body(body)
        stamp = int(self.clock()) if now is None else int(now)
        with self._tx(immediate=True) as conn:
            if self._can_see_work(conn, number, user) is None or not self._published_versions(conn, number):
                raise NotFound("未找到已发布作品")
            cursor = conn.execute(
                "INSERT INTO comments(work_number, user_id, body, created, updated) VALUES(?,?,?,?,?)",
                (number, user["id"], body, stamp, stamp),
            )
            comment_id = int(cursor.lastrowid)
            row = conn.execute(
                "SELECT comments.*, users.login, users.display_name FROM comments "
                "JOIN users ON users.id = comments.user_id WHERE comments.id = ?",
                (comment_id,),
            ).fetchone()
            return {
                "id": row["id"], "work": number, "author": row["login"],
                "display_name": row["display_name"] or row["login"],
                "body": row["body"], "created": row["created"], "updated": row["updated"],
                "mine": True,
            }

    def delete_comment(self, user: dict, comment_id: int, *, now: int | None = None) -> dict:
        stamp = int(self.clock()) if now is None else int(now)
        with self._tx(immediate=True) as conn:
            row = conn.execute("SELECT * FROM comments WHERE id = ?", (comment_id,)).fetchone()
            if row is None or row["deleted"]:
                raise NotFound("评论不存在")
            if row["user_id"] != user["id"] and user["role"] != "admin":
                raise Forbidden("只能删除自己的评论")
            conn.execute(
                "UPDATE comments SET deleted = 1, updated = ? WHERE id = ?", (stamp, comment_id),
            )
            return {"ok": True, "id": comment_id}

    def report(self, user: dict, target_type: str, target_id, reason, *,
               now: int | None = None) -> dict:
        if target_type not in ("work", "comment"):
            raise ValidationFailed("举报对象类型无效")
        if isinstance(target_id, bool) or not isinstance(target_id, int) or target_id < 1:
            raise ValidationFailed("举报对象编号无效")
        reason = report_reason(reason)
        stamp = int(self.clock()) if now is None else int(now)
        with self._tx(immediate=True) as conn:
            if target_type == "work":
                target = conn.execute(
                    "SELECT 1 FROM works WHERE number = ?", (target_id,),
                ).fetchone()
            else:
                target = conn.execute(
                    "SELECT 1 FROM comments WHERE id = ? AND deleted = 0", (target_id,),
                ).fetchone()
            if target is None:
                raise NotFound("举报对象不存在")
            cursor = conn.execute(
                "INSERT INTO reports(reporter_id, target_type, target_id, reason, created) "
                "VALUES(?,?,?,?,?)",
                (user["id"], target_type, target_id, reason, stamp),
            )
            return {"id": int(cursor.lastrowid), "status": "open", "created": stamp}

    def list_reports(self, admin: dict, status: str = "open") -> list[dict]:
        if admin.get("role") != "admin":
            raise Forbidden("需要管理员权限")
        if status not in ("open", "resolved", "dismissed", "all"):
            raise ValidationFailed("举报状态无效")
        with self._read() as conn:
            query = (
                "SELECT reports.*, users.login AS reporter FROM reports "
                "JOIN users ON users.id = reports.reporter_id "
            )
            params: tuple = ()
            if status != "all":
                query += "WHERE reports.status = ? "
                params = (status,)
            query += "ORDER BY reports.created DESC LIMIT 200"
            return [
                {
                    "id": row["id"], "target_type": row["target_type"],
                    "target_id": row["target_id"], "reason": row["reason"],
                    "reporter": row["reporter"], "created": row["created"],
                    "status": row["status"], "note": row["note"],
                }
                for row in conn.execute(query, params)
            ]

    def resolve_report(self, admin: dict, report_id: int, action: str, note: str = "",
                       *, now: int | None = None) -> dict:
        if admin.get("role") != "admin":
            raise Forbidden("需要管理员权限")
        if action not in ("dismiss", "remove"):
            raise ValidationFailed("处理动作无效")
        note = text_field(note, "处理备注", 200, required=False, multiline=True, default="")
        stamp = int(self.clock()) if now is None else int(now)
        with self._tx(immediate=True) as conn:
            report = conn.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()
            if report is None:
                raise NotFound("举报不存在")
            if action == "remove":
                if report["target_type"] == "comment":
                    conn.execute(
                        "UPDATE comments SET deleted = 1, updated = ? WHERE id = ?",
                        (stamp, report["target_id"]),
                    )
                else:
                    conn.execute(
                        "UPDATE versions SET status = 'withdrawn', reason = ?, updated = ? "
                        "WHERE work_number = ? AND status = 'published'",
                        (note or "举报处理", stamp, report["target_id"]),
                    )
                    conn.execute(
                        "UPDATE works SET updated = ? WHERE number = ?",
                        (stamp, report["target_id"]),
                    )
            new_status = "resolved" if action == "remove" else "dismissed"
            conn.execute(
                "UPDATE reports SET status = ?, handled_by = ?, note = ? WHERE id = ?",
                (new_status, admin.get("id") or None, note, report_id),
            )
            return {"ok": True, "id": report_id, "status": new_status}

    # -- author profile ----------------------------------------------------
    def author_profile(self, login: str) -> dict:
        with self._read() as conn:
            row = self._user_by_login(conn, login)
            if row is None or row["disabled"]:
                raise NotFound("未找到作者")
            works_count = conn.execute(
                "SELECT COUNT(*) FROM works WHERE owner_id = ?", (row["id"],),
            ).fetchone()[0]
            published_count = conn.execute(
                "SELECT COUNT(DISTINCT versions.work_number) FROM versions "
                "JOIN works ON works.number = versions.work_number "
                "WHERE works.owner_id = ? AND versions.status = 'published'",
                (row["id"],),
            ).fetchone()[0]
            return {
                "login": row["login"],
                "display_name": row["display_name"] or row["login"],
                "bio": row["bio"] or "",
                "joined": row["created"],
                "works_count": int(works_count or 0),
                "published_count": int(published_count or 0),
            }

    # -- health/meta -------------------------------------------------------
    def meta(self) -> dict:
        return {
            "name": "ok-spa-workshop",
            "service_version": __version__,
            "api": API_VERSION,
            "schema": SCHEMA_VERSION,
            "license": DEFAULT_LICENSE,
            "licenses": sorted(ALLOWED_LICENSES),
            "capabilities": {
                "auth": True,
                "vote": True,
                "comments": True,
                "rating": True,
                "report": True,
                "submit": True,
                "search": True,
                "cover": True,
                "my_works": True,
                "kinds": [{"kind": kind, "schema": schema} for kind, schema in sorted(KINDS)],
            },
            "limits": {
                "plugin_bytes": MAX_PLUGIN_BYTES,
                "data_bytes": MAX_DATA_BYTES,
                "cover_bytes": MAX_COVER_BYTES,
                "comment_chars": MAX_COMMENT_BYTES,
                "report_chars": MAX_REPORT_REASON,
                "listing_rows": 150,
            },
        }
