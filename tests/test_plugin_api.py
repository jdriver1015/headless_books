"""The Hermes plugin: agent tools and the backend that starts the web app."""
import importlib.util
import json
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from books import core, db

ROOT = Path(__file__).parents[1]


def _load(name, path, **kwargs):
    spec = importlib.util.spec_from_file_location(name, path, **kwargs)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class Ctx:
    def __init__(self):
        self.tools, self.commands = {}, []

    def register_tool(self, name, toolset, schema, handler, **_):
        self.tools[name] = (schema, handler)

    def register_cli_command(self, name, *args, **kwargs):
        self.commands.append(name)


@pytest.fixture
def plugin(tmp_path, monkeypatch):
    monkeypatch.setenv("BOOKS_DB", str(tmp_path / "books.db"))
    # Loaded under another package name, the way Hermes does it, so nothing may import `books` absolutely.
    module = _load("hermes_plugin_under_test", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
    ctx = Ctx()
    module.register(ctx)
    yield ctx
    for name in [n for n in sys.modules if n.startswith("hermes_plugin_under_test")]:
        del sys.modules[name]


def run(ctx, tool, **args):
    return json.loads(ctx.tools[tool][1](args, task_id="t"))


def set_up(agent=True):
    db.init()
    with db.session(True) as con:
        uid = core.create_user(con, None, "alex", "Alex", "admin", password="test-only-password")
        core.create_entity(con, {"id": uid, "username": "alex", "kind": "human", "role": "admin"}, "main", "Test Co")
        if agent:
            core.create_user(con, None, "hermes", "Hermes", "preparer", kind="agent")


def test_nothing_can_approve_post_or_administer(plugin):
    assert "books_create_journal_entry" in plugin.tools and plugin.commands == ["books"]
    for name in plugin.tools:
        assert not any(word in name for word in ("approve", "post", "reject", "close", "reopen", "user"))
    schema = plugin.tools["books_match_statement_line"][0]["parameters"]
    assert schema["properties"]["entry_ids"] == {"type": "array", "items": {"type": "integer"}}
    assert schema["required"] == ["company", "line_id", "entry_ids"]


def test_without_a_ledger_it_says_how_to_set_one_up(plugin):
    assert "hermes books init" in run(plugin, "books_whoami")["error"]
    assert not db.db_path().exists()


def test_it_never_signs_in_as_a_person(plugin):
    set_up(agent=False)
    with db.session(True) as con:
        core.create_user(con, None, "hermes", "A person", "admin", password="test-only-password")
    assert "no agent user" in run(plugin, "books_whoami")["error"]


def test_drafts_and_submits_but_leaves_posting_to_people(plugin):
    set_up()
    assert run(plugin, "books_whoami")["user"] == "hermes"
    accounts = run(plugin, "books_list_accounts", company="main")
    a, b = accounts[0]["number"], accounts[-1]["number"]
    out = run(plugin, "books_create_journal_entry", company="main", date=core.today(), memo="test", submit=True,
              lines=[{"account": a, "debit": "10.00"}, {"account": b, "credit": "10.00"}])
    assert out["status"] == "pending"
    assert "error" in run(plugin, "books_get_entry", company="main", entry_id=999)


def test_backend_only_reports_and_needs_a_ledger_to_start(tmp_path, monkeypatch):
    monkeypatch.setenv("BOOKS_DB", str(tmp_path / "books.db"))
    monkeypatch.setenv("HEADLESS_BOOKS_PORT", "1")
    api = _load("headless_books_dashboard", ROOT / "dashboard" / "plugin_api.py")
    app = FastAPI()
    app.include_router(api.router)
    client = TestClient(app)
    status = client.get("/status").json()
    assert not status["set_up"] and not status["running"]
    assert client.post("/start").status_code == 409
    assert client.post("/stop").status_code == 200
    assert not (tmp_path / "books.db").exists()
