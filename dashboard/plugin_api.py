"""Hermes dashboard backend, mounted at /api/plugins/headless_books/ behind Hermes' own sign-in.

It only starts, stops and reports on the web app. The books are reached through the web app's sign-in,
so nothing here can read or change them.
"""
from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import urllib.request
from pathlib import Path

from fastapi import APIRouter, HTTPException

ROOT = Path(__file__).resolve().parents[1]
router = APIRouter()
_server: subprocess.Popen | None = None


def _port() -> int:
    return int(os.environ.get("HEADLESS_BOOKS_PORT") or 8765)


def _database() -> Path:
    return Path(os.environ.get("BOOKS_DB") or Path.home() / ".headless_books" / "books.db")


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


@router.get("/status")
def status():
    return {"running": _answering(), "started_here": bool(_server and _server.poll() is None),
            "set_up": _has_users(), "url": f"http://127.0.0.1:{_port()}/", "database": str(_database())}


@router.post("/start")
def start():
    global _server
    if not _has_users():
        raise HTTPException(409, "No ledger yet. In a terminal run: hermes books init <username>")
    if not _answering() and not (_server and _server.poll() is None):
        # The child gets this process's import path, so it sees the libraries Hermes installed for plugins.
        env = dict(os.environ, BOOKS_DB=str(_database()),
                   PYTHONPATH=os.pathsep.join([str(ROOT), *(p for p in sys.path if p)]))
        _server = subprocess.Popen(
            [sys.executable, "-m", "books", "serve", "--port", str(_port())], cwd=ROOT, env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return status()


@router.post("/stop")
def stop():
    """Stops only the app this Hermes process started."""
    global _server
    if _server and _server.poll() is None:
        _server.terminate()
        _server.wait(timeout=10)
    _server = None
    return status()
