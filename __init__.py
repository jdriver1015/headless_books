"""Headless Books as a Hermes plugin.

Agent half: the tools in books/tools.py (read, draft, submit; never approve) and `hermes books ...` for setup.
Screen half: desktop/plugin.js and dashboard/, which start the web app where people sign in and approve.
With BOOKS_URL set, the app and its database are on another server and this is only the way in (books/remote.py).
"""
from __future__ import annotations

TOOLSET = "headless_books"
AGENT = "hermes"
NOT_SET_UP = (f"Headless Books has no agent user called '{AGENT}' yet. A person sets it up: open the Headless Books "
              f"tab, start the app and create your login there. In a terminal instead: `hermes books init <username>`, "
              f"then `hermes books agent {AGENT}`.")


def register(ctx):
    """Hermes calls this when the plugin is enabled."""
    from .books import home, remote, tools

    if not remote.url():
        home.use_hermes_database()
    for fn in tools.TOOLS:
        name = "books_" + fn.__name__
        ctx.register_tool(name=name, toolset=TOOLSET, schema=_schema(name, fn, tools.INSTRUCTIONS),
                          handler=_handler(fn), emoji="📒")
    ctx.register_cli_command("books", "Headless Books ledger: init, serve, agent, backup", _cli_setup,
                             handler_fn=_cli_run)


def _schema(name, fn, instructions) -> dict:
    import inspect
    from typing import get_args, get_origin

    kinds = {str: "string", int: "integer", bool: "boolean", dict: "object"}
    properties, required = {}, []
    for p in inspect.signature(fn).parameters.values():
        if get_origin(p.annotation) is list:
            properties[p.name] = {"type": "array", "items": {"type": kinds[get_args(p.annotation)[0]]}}
        else:
            properties[p.name] = {"type": kinds[p.annotation]}
        if p.default is inspect.Parameter.empty:
            required.append(p.name)
    description = " ".join((fn.__doc__ or "").split())
    if fn.__name__ == "whoami":  # Hermes has no per-plugin instructions, so the ground rules ride here
        description += "\n" + instructions
    return {"name": name, "description": "Headless Books: " + description,
            "parameters": {"type": "object", "properties": properties, "required": required}}


def _agent(con) -> dict:
    """Always the agent user, never a person: agents cannot approve or post."""
    from .books.core import BooksError

    row = con.execute("SELECT id,username,name,kind,role,limit_cents FROM users"
                      " WHERE username=? AND kind='agent' AND active=1", (AGENT,)).fetchone()
    if not row:
        raise BooksError(NOT_SET_UP, 401)
    return dict(row)


def _handler(fn):
    def handle(args: dict, **_) -> str:
        import inspect
        import json
        from typing import get_origin

        from .books import db, remote, tools

        try:
            signature = inspect.signature(fn)
            given = {k: v for k, v in (args or {}).items() if k in signature.parameters}
            if remote.url():  # never fall back to books on this machine
                out = remote.call(fn.__name__, given)
                if get_origin(signature.return_annotation) is list:
                    out = out["result"]  # MCP wraps a list in an object
                return json.dumps(out)
            if not db.db_path().exists():
                return json.dumps({"error": NOT_SET_UP})
            db.init()  # brings an older database up to date
            with tools.signed_in(_agent):
                return json.dumps(fn(**given), default=str)
        except Exception as exc:  # a Hermes tool reports failures, it does not raise them
            return json.dumps({"error": str(exc)})

    return handle


def _cli_setup(parser):
    import argparse

    parser.add_argument("books_args", nargs=argparse.REMAINDER,
                        help="init <username> | agent hermes | serve | backup <path> | verify | password <username>")


def _cli_run(args):
    from .books.cli import main

    main(args.books_args or ["--help"])
