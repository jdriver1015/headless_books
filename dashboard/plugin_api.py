"""Hermes dashboard backend, mounted at /api/plugins/headless_books/ behind Hermes' own sign-in.

The Hermes Desktop tab draws its own screens and sends every request through /call, whether the books are on
this machine or, with BOOKS_URL set, on their own server. For a browser, it starts and stops the web app on
your own computer, and on a dashboard that requires sign-in (a hosted or remote agent) it serves that app
under app/, because nothing else there can reach it. Every way in needs the books' own sign-in.
"""
from __future__ import annotations

import base64
import importlib
import importlib.util
import os
import re
import sqlite3
import subprocess
import sys
import urllib.request
from email.message import Message
from pathlib import Path

import httpx
from fastapi import APIRouter, Body, Request
from fastapi.responses import RedirectResponse, Response

ROOT = Path(__file__).resolve().parents[1]
APP = "/api/plugins/headless_books/app/"
AGENT = "hermes"  # the agent user the first-run screen creates; the Hermes tools sign in as it
router = APIRouter()
_server: subprocess.Popen | None = None
_hosted_app = None


def _books(module: str):
    """The app package, under its own name so it cannot collide with another `books` module in Hermes."""
    if "headless_books_app" not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            "headless_books_app", ROOT / "books" / "__init__.py", submodule_search_locations=[str(ROOT / "books")])
        package = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = package
        spec.loader.exec_module(package)
    return importlib.import_module("headless_books_app." + module)


def _port() -> int:
    return int(os.environ.get("HEADLESS_BOOKS_PORT") or 8765)


def _database() -> Path:
    return _books("home").use_hermes_database()


def _has_users() -> bool:
    if not _database().exists():
        return False
    try:
        con = sqlite3.connect(_database(), timeout=5)
        try:
            return bool(con.execute("SELECT 1 FROM users LIMIT 1").fetchone())
        finally:
            con.close()
    except sqlite3.Error:
        return False


def _answering() -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{_port()}/", timeout=1) as r:
            return b"Headless Books" in r.read(4000)
    except OSError:
        return False


def _signed_in_dashboard(request: Request) -> bool:
    """True where this dashboard is reached over a network and Hermes requires a sign-in for it."""
    return bool(getattr(request.app.state, "auth_required", False))


def _prefix(request: Request) -> str:
    try:
        from hermes_cli.dashboard_auth.prefix import prefix_from_request

        return prefix_from_request(request) or ""
    except ImportError:
        return ""


def _https(request: Request) -> bool:
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "").startswith("https")


@router.get("/status")
def status(request: Request):
    return {"native": True, **_status(request)}  # native: this version answers /call


def _status(request: Request) -> dict:
    server = _books("remote").url()
    if server:
        return {"remote": True, "hosted": False, "running": True, "started_here": False, "set_up": True,
                "path": server, "url": server}
    if _signed_in_dashboard(request):
        path = _prefix(request) + APP
        host = request.headers.get("host", "")
        scheme = "https" if _https(request) or not host.startswith(("127.0.0.1", "localhost")) else "http"
        return {"hosted": True, "running": True, "started_here": False, "set_up": _has_users(),
                "path": path, "url": f"{scheme}://{host}{path}", "database": str(_database())}
    return {"hosted": False, "running": _answering(), "started_here": bool(_server and _server.poll() is None),
            "set_up": _has_users(), "url": f"http://127.0.0.1:{_port()}/", "database": str(_database())}


@router.post("/start")
def start(request: Request):
    global _server
    if not _books("remote").url() and not _signed_in_dashboard(request) and not _answering() and not (_server and _server.poll() is None):
        # The child gets this process's import path, so it sees the libraries Hermes installed for plugins.
        env = dict(os.environ, BOOKS_DB=str(_database()), BOOKS_SETUP_AGENT=AGENT,
                   PYTHONPATH=os.pathsep.join([str(ROOT), *(p for p in sys.path if p)]))
        _server = subprocess.Popen(
            [sys.executable, "-m", "books", "serve", "--port", str(_port())], cwd=ROOT, env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return status(request)


@router.post("/stop")
def stop(request: Request):
    """Stops only the app this Hermes process started."""
    global _server
    if _server and _server.poll() is None:
        _server.terminate()
        _server.wait(timeout=10)
    _server = None
    return status(request)


def _in_process():
    global _hosted_app
    if _hosted_app is None:
        _database()
        _hosted_app = _books("api").create_app(setup_agent=AGENT)
    return _hosted_app


@router.post("/tab-session")
def tab_session():
    """Lets the desktop tab in without a sign-in screen when one person uses these books (see core.tab_login).

    Not offered for books on their own server, which keep their own sign-in.
    """
    if _books("remote").url() or not _has_users():
        return {}
    _in_process()
    with _books("db").session(True) as con:
        session = _books("core").tab_login(con)
    return {"session": session} if session else {}


@router.post("/call")
async def call(body: dict = Body(...)):
    """One request from the desktop tab to the books' web API, which checks it like any other.

    Hermes passes only JSON, so the session cookie travels as "session" and a file comes back in base64.
    The tab holds the session; nothing here keeps it, so the agent cannot borrow a person's sign-in.
    """
    path, session = str(body.get("path") or ""), str(body.get("session") or "")
    if not re.fullmatch(r"/[\w/-]*(\?[^#\s]*)?", path, re.ASCII) or "//" in path.split("?")[0]:
        return {"status": 404, "data": {"detail": "not found"}}
    headers = {"X-Books": "1"}
    if body.get("password"):
        headers["X-Books-Password"] = base64.b64encode(str(body["password"]).encode()).decode()
    if re.fullmatch(r"[\w-]{1,200}", session, re.ASCII):
        headers["Cookie"] = "hb_session=" + session
    data = body.get("body")
    try:
        if _books("remote").url():
            base, extra = _books("remote").server()
            transport = None
        else:
            base, extra = "http://localhost", {}
            transport = httpx.ASGITransport(app=_in_process(), raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url=base, headers={**extra, **headers}, timeout=110) as web:
            answer = await (web.get("/api" + path) if data is None else web.post("/api" + path, json=data))
    except RuntimeError as exc:
        return {"status": 502, "data": {"detail": str(exc)}}
    except httpx.HTTPError:
        return {"status": 502, "data": {"detail": "The books server did not answer. If you were saving something, "
                                                  "check whether it arrived before trying again."}}
    out = {"status": answer.status_code, "data": {}}
    disposition = Message()
    disposition["Content-Disposition"] = answer.headers.get("content-disposition", "")
    if disposition.get_filename():
        out["file"] = {"name": disposition.get_filename(), "type": answer.headers.get("content-type", ""),
                       "data": base64.b64encode(answer.content).decode()}
    elif answer.headers.get("content-type", "").startswith("application/json"):
        out["data"] = answer.json()
    elif answer.is_success or answer.is_redirect:  # a sign-in page in front of the server, most likely
        out = {"status": 502, "data": {"detail": "BOOKS_URL did not answer like a books server."}}
    if answer.cookies.get("hb_session"):
        out["session"] = answer.cookies["hb_session"]
    return out


class _Forward(Response):
    """Hands one request to the books app in this process, as if it were running by itself."""

    def __init__(self, books_app, path: str, cookie_path: str, secure: bool):
        super().__init__()
        self.books_app, self.path, self.cookie_path, self.secure = books_app, path, cookie_path, secure

    async def __call__(self, scope, receive, send):
        keep = []
        for name, value in scope["headers"]:
            if name == b"cookie":  # the books see their own session cookie, never Hermes'
                value = b"; ".join(c.strip() for c in value.split(b";") if c.strip().startswith(b"hb_session="))
            if name not in (b"host", b"authorization", b"x-hermes-session-token") and value:
                keep.append((name, value))
        inner = {k: v for k, v in scope.items() if k not in ("app", "router", "route", "endpoint", "path_params")}
        inner.update(path=self.path, raw_path=self.path.encode(), root_path="", headers=[(b"host", b"localhost"), *keep])

        async def rewrite(message):
            if message["type"] == "http.response.start":
                headers = []
                for name, value in message["headers"]:
                    if name.lower() == b"set-cookie":
                        value = value.replace(b"Path=/", b"Path=" + self.cookie_path.encode())
                        if self.secure and b"Secure" not in value:
                            value += b"; Secure"
                    headers.append((name, value))
                message = {**message, "headers": headers}
            await send(message)

        await self.books_app(inner, receive, rewrite)


@router.get("/app")
def app_without_slash(request: Request):
    return RedirectResponse(_prefix(request) + APP)  # the page's own links are relative to this


@router.api_route("/app/{path:path}", methods=["GET", "POST"])
async def hosted_app(path: str, request: Request):
    if _books("remote").url() or not _signed_in_dashboard(request) or path.rstrip("/") == "mcp":
        return Response("not found", status_code=404)
    return _Forward(_in_process(), "/" + path, _prefix(request) + APP, _https(request))
