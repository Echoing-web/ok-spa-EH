"""Command line entry point for the standalone workshop service.

Examples::

    python -m workshop_server create-user --db configs/workshop.db --username admin --admin
    python -m workshop_server serve --db configs/workshop.db --host 127.0.0.1 --port 8787
    python -m workshop_server admin-review --db configs/workshop.db --number 1 \\
        --revision 1 --action publish
"""

from __future__ import annotations

import argparse
import getpass
import json
import logging
import os
import sys

from workshop_server import __version__
from workshop_server.errors import ServiceError, ValidationFailed
from workshop_server.http_api import WorkshopServer
from workshop_server.store import WorkshopStore


def _store(args) -> WorkshopStore:
    return WorkshopStore(args.db)


def _password(args) -> str:
    if getattr(args, "password", None):
        return args.password
    if getattr(args, "password_stdin", False):
        return sys.stdin.readline().rstrip("\r\n")
    first = getpass.getpass("Password: ")
    second = getpass.getpass("Repeat password: ")
    if first != second:
        raise ValidationFailed("两次输入的密码不一致")
    return first


def _admin(args) -> dict:
    if getattr(args, "admin_login", None):
        store = _store(args)
        with store._read() as conn:
            row = conn.execute(
                "SELECT id, login, role, display_name FROM users WHERE login = ? COLLATE NOCASE",
                (args.admin_login.strip(),),
            ).fetchone()
            if row is None or row["role"] != "admin":
                raise ServiceError("指定的管理员账号不存在或不是管理员")
            return dict(row)
    # Local database operator access does not require a session.
    return {"id": 0, "login": "cli-admin", "role": "admin", "display_name": "cli-admin"}


def cmd_serve(args) -> int:
    token = args.admin_token or os.environ.get("OK_SPA_WORKSHOP_ADMIN_TOKEN") or None
    server = WorkshopServer(
        args.db, host=args.host, port=args.port, admin_token=token,
        allow_register=not args.no_register,
    )
    server.start()
    print(f"ok-spa workshop service {__version__} listening on {server.origin}")
    print(f"database: {server.store.path}")
    try:
        while True:
            __import__("time").sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()
    return 0


def cmd_create_user(args) -> int:
    store = _store(args)
    try:
        password = _password(args)
    except ServiceError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    user = store.create_user(
        args.username, password, role="admin" if args.admin else "user",
        display_name=args.display_name or args.username, bio=args.bio or "",
    )
    print(json.dumps({"ok": True, "user": {k: user[k] for k in ("login", "display_name", "role", "created")}},
                     ensure_ascii=False))
    return 0


def cmd_admin_review(args) -> int:
    store = _store(args)
    admin = _admin(args)
    row = store.review_work(admin, args.number, args.revision, args.action, args.reason or "")
    print(json.dumps({"ok": True, "work": {
        "id": row["id"], "revision": row["revision"], "status": row["status"],
        "version": row["version"], "slug": row["slug"],
    }}, ensure_ascii=False))
    return 0


def cmd_list_reports(args) -> int:
    store = _store(args)
    admin = _admin(args)
    print(json.dumps({"items": store.list_reports(admin, args.status)}, ensure_ascii=False, indent=2))
    return 0


def cmd_resolve_report(args) -> int:
    store = _store(args)
    admin = _admin(args)
    result = store.resolve_report(admin, args.report, args.action, args.note or "")
    print(json.dumps(result, ensure_ascii=False))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m workshop_server")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="run the HTTP workshop service")
    serve.add_argument("--db", default="configs/workshop.db", help="SQLite database path")
    serve.add_argument("--host", default="127.0.0.1", help="bind address (default loopback)")
    serve.add_argument("--port", type=int, default=8787, help="TCP port")
    serve.add_argument("--admin-token", default="", help="optional admin header token")
    serve.add_argument("--no-register", action="store_true", help="disable self-registration")
    serve.set_defaults(func=cmd_serve)

    create = sub.add_parser("create-user", help="create a local workshop account")
    create.add_argument("--db", default="configs/workshop.db")
    create.add_argument("--username", required=True)
    create.add_argument("--password", default="")
    create.add_argument("--password-stdin", action="store_true")
    create.add_argument("--admin", action="store_true")
    create.add_argument("--display-name", default="")
    create.add_argument("--bio", default="")
    create.set_defaults(func=cmd_create_user)

    review = sub.add_parser("admin-review", help="publish/reject/withdraw a submission")
    review.add_argument("--db", default="configs/workshop.db")
    review.add_argument("--number", type=int, required=True)
    review.add_argument("--revision", type=int, default=None)
    review.add_argument("--action", choices=("publish", "reject", "withdraw"), required=True)
    review.add_argument("--reason", default="")
    review.add_argument("--admin-login", default="")
    review.set_defaults(func=cmd_admin_review)

    reports = sub.add_parser("list-reports", help="list moderation reports")
    reports.add_argument("--db", default="configs/workshop.db")
    reports.add_argument("--status", default="open")
    reports.add_argument("--admin-login", default="")
    reports.set_defaults(func=cmd_list_reports)

    resolve = sub.add_parser("resolve-report", help="dismiss or remove a reported item")
    resolve.add_argument("--db", default="configs/workshop.db")
    resolve.add_argument("--report", type=int, required=True)
    resolve.add_argument("--action", choices=("dismiss", "remove"), required=True)
    resolve.add_argument("--note", default="")
    resolve.add_argument("--admin-login", default="")
    resolve.set_defaults(func=cmd_resolve_report)

    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "serve":
        return args.func(args)
    try:
        return args.func(args)
    except ServiceError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
