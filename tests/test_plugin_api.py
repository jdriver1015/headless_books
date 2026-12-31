"""The Hermes plugin: agent tools and the backend that starts the web app."""
import base64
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
    assert client.get("/app/").status_code == 404  # only a dashboard that requires sign-in serves the app
    assert client.post("/stop").status_code == 200
    assert not (tmp_path / "books.db").exists()


PREFIX = "/api/plugins/headless_books"


def test_a_signed_in_dashboard_serves_the_app_and_first_run_setup(tmp_path, monkeypatch):
    monkeypatch.setenv("BOOKS_DB", str(tmp_path / "books.db"))
    api = _load("headless_books_dashboard", ROOT / "dashboard" / "plugin_api.py")
    app = FastAPI()
    app.state.auth_required = True
    app.include_router(api.router, prefix=PREFIX)
    client = TestClient(app, base_url="https://agent.example")
    base, send = PREFIX + "/app/", {"X-Books": "1"}

    status = client.get(PREFIX + "/status").json()
    assert status["hosted"] and not status["set_up"] and status["url"] == "https://agent.example" + base
    assert client.get(PREFIX + "/app", follow_redirects=False).headers["location"] == base
    assert 'src="static/app.js"' in client.get(base).text
    assert client.get(base + "static/app.js").status_code == 200
    assert client.get(base + "api/setup").json() == {"needed": True}
    who = {"username": "alex", "password": "test-only-password", "company": "main", "company_name": "Test Co"}
    assert client.post(base + "api/setup", json=who).status_code == 403  # no X-Books header
    assert client.post(base + "api/setup", json={**who, "username": "hermes"}, headers=send).status_code == 400
    assert client.post(base + "api/setup", json={**who, "password": "short"}, headers=send).status_code == 400
    assert client.post(base + "api/setup", json=who, headers=send).status_code == 200
    assert client.post(base + "api/setup", json={**who, "username": "eve"}, headers=send).status_code == 409
    assert client.get(base + "api/setup").json() == {"needed": False}

    login = client.post(base + "api/login", json=who, headers=send)
    cookie = login.headers["set-cookie"]
    assert f"Path={base}" in cookie and "Secure" in cookie and "HttpOnly" in cookie
    assert client.get(base + "api/me").json()["user"]["username"] == "alex"
    assert client.post(base + "mcp", headers=send).status_code == 404
    with db.session() as con:
        assert con.execute("SELECT kind,role FROM users WHERE username='hermes'").fetchone()[:] == ("agent", "preparer")


def test_setup_stays_off_unless_asked_for(tmp_path, monkeypatch):
    monkeypatch.setenv("BOOKS_DB", str(tmp_path / "books.db"))
    monkeypatch.setenv("BOOKS_HOSTS", "testserver")
    monkeypatch.delenv("BOOKS_SETUP_AGENT", raising=False)
    from books.api import create_app

    client = TestClient(create_app())
    assert client.get("/api/setup").json() == {"needed": False}
    assert client.post("/api/setup", json={}, headers={"X-Books": "1"}).status_code == 404


def test_hosted_agents_keep_the_books_in_hermes_data(tmp_path, monkeypatch):
    from books import home

    old = tmp_path / "home" / ".headless_books"
    old.mkdir(parents=True)
    (old / "books.db").write_bytes(b"")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "data"))
    monkeypatch.delenv("BOOKS_DB", raising=False)
    monkeypatch.delenv("HERMES_HOSTING", raising=False)
    monkeypatch.setitem(sys.modules, "hermes_constants", None)  # not running inside Hermes
    assert home.hermes_database() == old / "books.db"
    monkeypatch.setenv("HERMES_HOSTING", "nous_cloud")
    assert home.hermes_database() == tmp_path / "data" / "headless_books" / "books.db"


@pytest.fixture
def server(tmp_path, monkeypatch):
    """A real books server on this computer, and the plugin's settings pointing at it."""
    import socket
    import threading
    import time

    import uvicorn

    from books.api import create_app

    monkeypatch.setenv("BOOKS_DB", str(tmp_path / "books.db"))
    set_up()
    with db.session(True) as con:
        agent = con.execute("SELECT id FROM users WHERE username='hermes'").fetchone()[0]
        key = core.issue_token(con, agent, "api", "test")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    web = uvicorn.Server(uvicorn.Config(create_app(), host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=web.run, daemon=True)
    thread.start()
    for _ in range(100):
        if web.started:
            break
        time.sleep(0.05)
    monkeypatch.setenv("BOOKS_URL", f"http://127.0.0.1:{port}")
    monkeypatch.setenv("BOOKS_AGENT_KEY", key)
    yield port
    web.should_exit = True
    thread.join(timeout=10)


def test_a_remote_server_answers_the_same_as_local_books(server, plugin, monkeypatch):
    calls = [("books_whoami", {}), ("books_list_accounts", {"company": "main"}),
             ("books_list_entries", {"company": "main"}),
             ("books_get_report", {"company": "main", "report": "trial_balance"})]
    remote = [run(plugin, tool, **args) for tool, args in calls]
    accounts = remote[1]
    a, b = accounts[0]["number"], accounts[-1]["number"]
    out = run(plugin, "books_create_journal_entry", company="main", date=core.today(), memo="remote", submit=True,
              lines=[{"account": a, "debit": "10.00"}, {"account": b, "credit": "10.00"}])
    assert out["status"] == "pending", out
    assert "error" in run(plugin, "books_get_entry", company="main", entry_id=999)
    remote[2] = run(plugin, "books_list_entries", company="main")
    monkeypatch.delenv("BOOKS_URL")
    assert [run(plugin, tool, **args) for tool, args in calls] == remote


def test_a_remote_server_is_never_replaced_by_local_books(server, plugin, monkeypatch):
    monkeypatch.setenv("BOOKS_AGENT_KEY", "wrong")
    assert "refused the agent key" in run(plugin, "books_whoami")["error"]
    monkeypatch.delenv("BOOKS_AGENT_KEY")
    assert "BOOKS_AGENT_KEY" in run(plugin, "books_whoami")["error"]
    monkeypatch.setenv("BOOKS_URL", "http://books.example.com")
    assert "https://" in run(plugin, "books_whoami")["error"]


def test_the_tab_only_links_to_a_remote_server(tmp_path, monkeypatch):
    monkeypatch.setenv("BOOKS_DB", str(tmp_path / "books.db"))
    monkeypatch.setenv("BOOKS_URL", "https://books.example.com/")
    api = _load("headless_books_dashboard", ROOT / "dashboard" / "plugin_api.py")
    app = FastAPI()
    app.state.auth_required = True
    app.include_router(api.router)
    client = TestClient(app)
    status = client.get("/status").json()
    assert status["remote"] and status["url"] == "https://books.example.com"
    assert client.post("/start").status_code == 200 and client.get("/app/").status_code == 404
    assert not (tmp_path / "books.db").exists()


def _tab(monkeypatch, db_path):
    """The desktop tab's one door, the way Hermes mounts it."""
    monkeypatch.setenv("BOOKS_DB", str(db_path))
    api = _load("headless_books_dashboard", ROOT / "dashboard" / "plugin_api.py")
    app = FastAPI()
    app.include_router(api.router)
    client = TestClient(app)

    def call(path, body=None, session=None):
        return client.post("/call", json={"path": path, "body": body, "session": session}).json()
    return client, call


def test_the_desktop_tab_runs_the_books_with_their_own_sign_in(tmp_path, monkeypatch):
    client, call = _tab(monkeypatch, tmp_path / "books.db")
    assert client.get("/status").json()["native"]
    assert call("/me")["status"] == 401
    assert call("/setup")["data"] == {"needed": True}
    who = {"username": "alex", "password": "test-only-password", "company": "main", "company_name": "Test Co"}
    assert call("/setup", who)["status"] == 200 and call("/setup", {**who, "username": "eve"})["status"] == 409
    assert call("/login", {**who, "password": "wrong"})["status"] == 401
    session = call("/login", who)["session"]
    me = call("/me", session=session)["data"]
    assert me["user"]["username"] == "alex" and call("/me")["status"] == 401  # nothing remembers the session

    accounts = call("/e/main/accounts", session=session)["data"]
    entry = call("/e/main/entries", {"date": me["today"], "memo": "tab", "submit": True, "lines": [
        {"account": accounts[0]["number"], "debit": "10"}, {"account": accounts[-1]["number"], "credit": "10"}]}, session)
    own = call(f"/e/main/entries/{entry['data']['id']}/approve", {}, session)
    assert own["status"] == 403 and own["data"]["detail"]  # the preparer still cannot approve

    out = call("/e/main/reports/trial_balance?format=csv", session=session)["file"]
    assert out["name"].endswith(".csv") and b"Account,Name" in base64.b64decode(out["data"])
    for path in ("/../mcp", "//evil.example/", "/me#x", "/%2e%2e/mcp", "me", "/e/main/../../x", ""):
        assert call(path, session=session)["status"] == 404
    assert call("/me", session="x\r\nX-Evil: 1")["status"] == 401
    assert call("/logout", {}, session)["status"] == 200 and call("/me", session=session)["status"] == 401


def test_the_agent_key_does_not_open_the_desktop_tab(tmp_path, monkeypatch):
    _, call = _tab(monkeypatch, tmp_path / "books.db")
    set_up()
    with db.session(True) as con:
        agent = con.execute("SELECT id FROM users WHERE username='hermes'").fetchone()[0]
        key = core.issue_token(con, agent, "api", "test")
    assert call("/me", session=key)["status"] == 401


def test_the_desktop_tab_reaches_a_remote_server(server, tmp_path, monkeypatch):
    _, call = _tab(monkeypatch, tmp_path / "books.db")  # the server is in this process and reads the same setting
    session = call("/login", {"username": "alex", "password": "test-only-password"})["session"]
    assert call("/me", session=session)["data"]["user"]["username"] == "alex"
    assert sys.modules["headless_books_dashboard"]._hosted_app is None  # no second copy of the books here
    monkeypatch.setenv("BOOKS_URL", "http://127.0.0.1:1")
    assert "did not answer" in call("/me", session=session)["data"]["detail"]
    monkeypatch.setenv("BOOKS_URL", "http://books.example.com")
    assert "https://" in call("/me", session=session)["data"]["detail"]


def test_one_person_is_let_in_unasked_but_approvals_need_their_password(tmp_path, monkeypatch):
    client, call = _tab(monkeypatch, tmp_path / "books.db")
    assert client.post("/tab-session").json() == {}  # no books yet: the setup screen shows
    set_up()
    session = client.post("/tab-session").json()["session"]
    me = call("/me", session=session)["data"]
    assert me["user"]["username"] == "alex"
    accounts = call("/e/main/accounts", session=session)["data"]
    with db.session(True) as con:  # the agent drafts; the person approves
        hermes = dict(con.execute("SELECT * FROM users WHERE username='hermes'").fetchone())
        eid = core.create_entry(con, hermes, core.entity(con, "main"), me["today"], "agent entry", [
            {"account": accounts[0]["number"], "debit": "10"}, {"account": accounts[-1]["number"], "credit": "10"}],
            submit=True)
    entry = call(f"/e/main/entries/{eid}", session=session)["data"]
    assert entry["rules"]["password_required"] and not entry["approve_block"]
    approve = f"/e/main/entries/{eid}/approve"
    phrase = {"confirm": entry["rules"]["confirm_phrase"]}
    assert call(approve, phrase, session)["status"] == 403
    assert call(approve, {**phrase, "password": "wrong"}, session)["status"] == 403

    # anything else that needs the approver or admin role asks, and takes the password
    reject, why = f"/e/main/entries/{eid}/reject", {"reason": "no"}
    for path, body in ((reject, why), ("/users", {"username": "eve", "role": "approver", "password": "x" * 12})):
        assert call(path, body, session)["data"]["need_password"]
    wrong = client.post("/call", json={"path": reject, "body": why, "session": session, "password": "nope"}).json()
    assert wrong["status"] == 403 and wrong["data"]["need_password"]
    assert client.post("/call", json={"path": reject, "body": why, "session": session,
                                      "password": "test-only-password"}).json()["status"] == 200
    with db.session(True) as con:
        core.submit_entry(con, hermes, eid)
    assert call(approve, {**phrase, "password": "test-only-password"}, session)["data"]["status"] == "posted"

    # someone who typed their password to sign in is asked no more than before
    typed = call("/login", {"username": "alex", "password": "test-only-password"})["session"]
    assert call("/users", {"username": "zed", "name": "Zed", "role": "viewer", "password": "x" * 12}, typed)["status"] == 200
    assert client.post("/tab-session").json() == {}  # two people now, so each signs in


def test_the_desktop_tab_file_is_up_to_date():
    build = _load("desktop_build", ROOT / "desktop" / "build.py")
    assert (ROOT / "desktop" / "plugin.js").read_text(encoding="utf-8") == build.build(), "run python desktop/build.py"
