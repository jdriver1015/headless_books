"""python -m books init | serve | demo | agent | password | verify | backup | mcp"""
import argparse
import datetime as dt
import getpass
import os
import secrets
import sqlite3
import sys

from . import core, db


def _ask_password() -> str:
    a = os.environ.get("BOOKS_ADMIN_PASSWORD") or getpass.getpass("Password (10+ characters): ")
    if not os.environ.get("BOOKS_ADMIN_PASSWORD") and getpass.getpass("Again: ") != a:
        sys.exit("passwords differ")
    return a


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m books")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("init", help="create the database and first administrator")
    s.add_argument("username")
    s.add_argument("--company", default="main")
    s.add_argument("--company-name", default="My Company")
    s = sub.add_parser("serve", help="run the web app and MCP endpoint")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8765)
    sub.add_parser("demo", help="fill an empty database with sample data")
    s = sub.add_parser("agent", help="create an agent user and print its API key")
    s.add_argument("username")
    s.add_argument("--read-only", action="store_true")
    s = sub.add_parser("password", help="reset a person's password")
    s.add_argument("username")
    sub.add_parser("verify", help="check the audit chain")
    s = sub.add_parser("backup", help="write a consistent copy of the database")
    s.add_argument("path")
    sub.add_parser("mcp", help="MCP over stdio (set BOOKS_TOKEN)")
    args = p.parse_args(argv)
    db.init()

    if args.cmd == "serve":
        import uvicorn

        from .api import create_app
        print(f"Database: {db.db_path()}\nWeb app:  http://{args.host}:{args.port}/\n"
              f"MCP:      http://{args.host}:{args.port}/mcp")
        uvicorn.run(create_app(), host=args.host, port=args.port, log_level="warning")
    elif args.cmd == "mcp":
        from .mcp_server import build_mcp
        build_mcp().run("stdio")
    elif args.cmd == "init":
        password = _ask_password()
        with db.session(True) as con:
            if con.execute("SELECT 1 FROM users").fetchone():
                sys.exit("this database already has users")
            uid = core.create_user(con, None, args.username, args.username, "admin", password=password)
            actor = {"id": uid, "username": args.username, "kind": "human", "role": "admin"}
            core.create_entity(con, actor, args.company, args.company_name)
        print(f"Created {db.db_path()}. Add a second person as approver: nobody can approve their own entries.")
    elif args.cmd == "demo":
        from .demo import load
        password = os.environ.get("BOOKS_DEMO_PASSWORD") or secrets.token_urlsafe(12)
        key = load(password)
        print(f"Sample data loaded into {db.db_path()}\nSign in as sam (preparer), priya (approver) or"
              f" alex (admin). Password: {password}\nAgent API key: {key}")
    elif args.cmd == "agent":
        with db.session(True) as con:
            row = con.execute("SELECT * FROM users WHERE username=?", (args.username.lower(),)).fetchone()
            if row and row["kind"] != "agent":
                sys.exit("that username belongs to a person")
            uid = row["id"] if row else core.create_user(
                con, None, args.username, args.username, "viewer" if args.read_only else "preparer", kind="agent")
            key = core.issue_token(con, uid, "api", "cli")
            core.audit(con, None, None, "key.create", f"user:{args.username.lower()}")
        print(key)
    elif args.cmd == "password":
        password = _ask_password()
        if len(password) < 10:
            sys.exit("password must be at least 10 characters")
        with db.session(True) as con:
            if not con.execute("UPDATE users SET password=?, failed=0, locked_until=NULL WHERE username=?"
                               " AND kind='human'", (core.hash_password(password), args.username.lower())).rowcount:
                sys.exit("no such person")
            con.execute("DELETE FROM tokens WHERE kind='session'")
            core.audit(con, None, None, "user.password_reset", f"user:{args.username.lower()}")
        print("Password changed.")
    elif args.cmd == "verify":
        with db.session() as con:
            result = core.verify_audit(con)
        print(result)
        sys.exit(0 if result["ok"] else 1)
    elif args.cmd == "backup":
        if os.path.exists(args.path):
            sys.exit("refusing to overwrite an existing file")
        src, dst = db.connect(), sqlite3.connect(args.path)
        with dst:
            src.backup(dst)
        src.close()
        dst.close()
        print(f"{dt.datetime.now():%Y-%m-%d %H:%M} backed up to {args.path}")
