"""The standalone app: controls first, then reports, banking, HTTP and MCP."""
import json
import sqlite3

import pytest

pytest.importorskip("mcp")
from fastapi.testclient import TestClient  # noqa: E402

from books import core, db, export, modules, reports  # noqa: E402
from books.api import create_app  # noqa: E402
from books.demo import load  # noqa: E402

PW = "test-only-password"


@pytest.fixture
def key(tmp_path, monkeypatch):
    monkeypatch.setenv("BOOKS_DB", str(tmp_path / "books.db"))
    monkeypatch.setenv("BOOKS_HOSTS", "testserver")
    return load(PW)


def who(con, name):
    return dict(con.execute("SELECT * FROM users WHERE username=?", (name,)).fetchone())


def setup(con):
    return core.entity(con, "demo"), who(con, "sam"), who(con, "priya"), who(con, "alex"), who(con, "assistant")


def entry(con, ent, maker, amount="100", submit=True, date=None, **kw):
    return core.create_entry(con, maker, ent, date or core.today(), "test", [
        {"account": "6000", "debit": amount}, {"account": "1000", "credit": amount}], submit=submit, **kw)


def approve(con, who_, eid, password=PW):
    return core.approve_entry(con, who_, eid, core.confirm_phrase(core.entry_row(con, eid)), password)


def status(con, eid):
    return core.entry_row(con, eid)["status"]


@pytest.mark.parametrize("value,expected", [("1,250.00", 125000), (0.1, 10), ("(45.10)", -4510), ("$3", 300)])
def test_money_parsing(value, expected):
    assert core.cents(value) == expected


@pytest.mark.parametrize("value", ["1.005", "abc", "", None, "inf", "NaN", True, "1e20"])
def test_money_rejects(value):
    with pytest.raises(core.BooksError):
        core.cents(value)


def test_maker_cannot_approve_and_roles_apply(key):
    with db.session(True) as con:
        ent, sam, priya, alex, bot = setup(con)
        mine = entry(con, ent, priya)
        with pytest.raises(core.BooksError, match="someone else"):
            approve(con, priya, mine)
        theirs = entry(con, ent, sam)
        with pytest.raises(core.BooksError, match="approver role"):
            approve(con, sam, theirs)
        with pytest.raises(core.BooksError, match="only a person"):
            approve(con, bot, theirs)
        assert approve(con, priya, theirs) == "posted"


def test_confirmation_password_limit_and_dual(key):
    with db.session(True) as con:
        ent, sam, priya, alex, _ = setup(con)
        eid = entry(con, ent, sam, "20000")
        with pytest.raises(core.BooksError, match="confirmation"):
            core.approve_entry(con, priya, eid, "yes", PW)
        with pytest.raises(core.BooksError, match="password"):
            approve(con, priya, eid, "wrong")
        core.update_user(con, alex, priya["id"], limit="5000")
        with pytest.raises(core.BooksError, match="limit"):
            approve(con, who(con, "priya"), eid)
        core.update_user(con, alex, priya["id"], limit="")
        big = entry(con, ent, sam, "150000")
        assert approve(con, who(con, "priya"), big) == "pending"
        with pytest.raises(core.BooksError, match="already approved"):
            approve(con, who(con, "priya"), big)
        assert approve(con, alex, big) == "posted"


@pytest.mark.parametrize("lines,message", [
    ([{"account": "6000", "debit": "5"}, {"account": "1000", "credit": "4"}], "out of balance"),
    ([{"account": "6000", "debit": "5"}], "at least two"),
    ([{"account": "6000", "debit": "-5"}, {"account": "1000", "credit": "-5"}], "positive"),
    ([{"account": "1200", "debit": "5"}, {"account": "1000", "credit": "5"}], "control account"),
    ([{"account": "9999", "debit": "5"}, {"account": "1000", "credit": "5"}], "unknown account"),
])
def test_bad_entries_rejected_and_leave_nothing(key, lines, message):
    def count():
        with db.session() as con:
            return con.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
    before = count()
    with pytest.raises(core.BooksError, match=message):
        with db.session(True) as con:
            ent, sam, *_ = setup(con)
            core.create_entry(con, sam, ent, core.today(), "bad", lines)
    assert count() == before


def test_database_refuses_tampering(key):
    con = db.connect()
    for sql in ("UPDATE entries SET total_cents=1 WHERE status='posted'", "UPDATE entries SET memo='x' WHERE status='posted'",
                "DELETE FROM entries", "UPDATE lines SET debit_cents=1", "DELETE FROM lines",
                "UPDATE audit SET username='x'", "DELETE FROM audit"):
        with pytest.raises(sqlite3.DatabaseError):
            con.execute(sql)
    con.close()


def test_audit_chain_detects_edits(key):
    with db.session() as con:
        assert core.verify_audit(con)["ok"]
    con = db.connect()
    con.execute("DROP TRIGGER audit_no_update")
    con.execute("UPDATE audit SET detail='{}' WHERE id=3")
    assert core.verify_audit(con) == {"ok": False, "count": 2, "broken_at": 3}
    con.close()


def test_period_close_and_reopen(key):
    with db.session(True) as con:
        ent, sam, priya, alex, _ = setup(con)
        last = reports._day(core.today()[:8] + "01")
        with pytest.raises(core.BooksError, match="after it has ended"):
            core.close_period(con, priya, ent, core.today()[:7])
        draft = entry(con, ent, sam, submit=False, date=last)
        with pytest.raises(core.BooksError, match="draft or pending"):
            core.close_period(con, priya, ent, last[:7])
        core.void_entry(con, sam, draft)
        core.close_period(con, priya, ent, last[:7])
        with pytest.raises(core.BooksError, match="closed through"):
            entry(con, ent, sam, date=last)
        with pytest.raises(core.BooksError, match="admin"):
            core.reopen_period(con, priya, ent, last[:7], "fix")
        with pytest.raises(core.BooksError, match="reason"):
            core.reopen_period(con, alex, ent, last[:7], " ")
        core.reopen_period(con, alex, ent, last[:7], "late bill")
        entry(con, ent, sam, date=last)


def test_reversal_needs_approval_and_happens_once(key):
    with db.session(True) as con:
        ent, sam, priya, _, _ = setup(con)
        eid = entry(con, ent, sam, "75")
        approve(con, priya, eid)
        before = reports._balances(con, ent)
        rev = core.reverse_entry(con, sam, eid, core.today(), "wrong account")
        assert status(con, rev) == "pending" and reports._balances(con, ent) == before
        with pytest.raises(core.BooksError, match="already"):
            core.reverse_entry(con, sam, eid, core.today(), "again")
        approve(con, priya, rev)
        assert core.entry_row(con, eid)["reversed_by"] == rev
        with pytest.raises(core.BooksError):
            core.reverse_entry(con, sam, rev, core.today(), "undo")


def test_payables_flow_blocks_duplicates_and_overpayment(key):
    with db.session(True) as con:
        ent, sam, priya, _, _ = setup(con)
        line = [{"account": "6000", "amount": "500"}]
        bill = modules.create_document(con, sam, ent, "bill", "City Water", core.today(), core.today(), line, "X-1")
        with pytest.raises(core.BooksError, match="already entered"):
            modules.create_document(con, sam, ent, "bill", "City Water", core.today(), core.today(), line, "x-1")
        with pytest.raises(core.BooksError, match="not posted"):
            modules.record_payment(con, sam, ent, "payment", bill, core.today(), "500", "1000")
        approve(con, priya, con.execute("SELECT entry_id FROM documents WHERE id=?", (bill,)).fetchone()[0])
        modules.record_payment(con, sam, ent, "payment", bill, core.today(), "300", "1000")
        with pytest.raises(core.BooksError, match="unclaimed"):
            modules.record_payment(con, sam, ent, "payment", bill, core.today(), "300", "1000")


def test_bank_import_and_reconciliation_gate(key):
    with db.session(True) as con:
        ent, sam, priya, alex, _ = setup(con)
        sid = modules.statements(con, ent)[0]["id"]
        with pytest.raises(core.BooksError, match="cannot close"):
            modules.close_reconciliation(con, priya, ent, sid)
        with pytest.raises(core.BooksError, match="tie out"):
            modules.import_statement(con, sam, ent, 1, "2030-01-01", "2030-01-31", "0", "5",
                                     "Date,Description,Amount\n2030-01-02,x,4")
        for ln in modules.reconciliation(con, ent, sid)["lines"]:
            if not ln["entry_id"]:
                account = "4900" if ln["amount_cents"] > 0 else "6400"
                approve(con, priya, modules.categorize_line(con, sam, ent, ln["id"], account))
        done = modules.reconciliation(con, ent, sid)
        assert (done["difference_cents"], done["uncleared"]) == (0, 0)
        with pytest.raises(core.BooksError, match="you imported"):
            modules.close_reconciliation(con, {**sam, "role": "approver"}, ent, sid)
        modules.close_reconciliation(con, priya, ent, sid)


def test_every_report_ties_and_exports(key):
    with db.session() as con:
        ent = core.entity(con, "demo")
        for name in reports.NAMES:
            r = reports.run(con, ent, name, {"statement": "1", "compare": "prior_year", "compare_as_of": "2020-01-01"})
            if name != "bank_reconciliation":
                assert all(c["ok"] for c in r["checks"]), (name, r["checks"])
            for render, _ in export.FORMATS.values():
                assert len(render(r)) > 40


def test_exports_neutralise_formulas():
    report = {"company": "=1+1", "title": "T", "subtitle": "s", "columns": [{"key": "a", "label": "A", "type": "text"}],
              "rows": [{"style": "", "a": "=HYPERLINK(1)"}], "checks": []}
    assert b"'=HYPERLINK" in export.to_csv(report)


def test_http_sessions_csrf_lockout_and_approval(key):
    with TestClient(create_app()) as sam, TestClient(create_app()) as other:
        assert sam.get("/api/me").status_code == 401
        assert sam.post("/api/login", json={"username": "sam", "password": PW}).status_code == 403  # no header
        h = {"X-Books": "1"}
        assert sam.post("/api/login", json={"username": "sam", "password": PW}, headers=h).status_code == 200
        body = {"date": core.today(), "memo": "via http", "submit": True,
                "lines": [{"account": "6000", "debit": "10"}, {"account": "1000", "credit": "10"}]}
        assert sam.post("/api/e/demo/entries", json=body).status_code == 403
        eid = sam.post("/api/e/demo/entries", json=body, headers=h).json()["id"]
        detail = sam.get(f"/api/e/demo/entries/{eid}").json()
        assert "approver role" in detail["approve_block"]
        assert sam.get("/api/users").status_code == 403
        other.post("/api/login", json={"username": "priya", "password": PW}, headers=h)
        ok = other.post(f"/api/e/demo/entries/{eid}/approve", headers=h,
                        json={"confirm": detail["rules"]["confirm_phrase"]})
        assert ok.json() == {"status": "posted"}
        pdf = other.get("/api/e/demo/reports/balance_sheet?format=pdf")
        assert pdf.content[:4] == b"%PDF"
        for _ in range(5):
            sam.post("/api/login", json={"username": "alex", "password": "nope"}, headers=h)
        locked = sam.post("/api/login", json={"username": "alex", "password": PW}, headers=h)
        assert locked.status_code == 401 and "too many" in locked.json()["detail"]
        assert sam.get("/", headers={"host": "evil.example"}).status_code == 400


def rpc(client, key, method, params=None):
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    return client.post("/mcp", headers=headers,
                       json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})


def tool(client, key, name, **args):
    result = rpc(client, key, "tools/call", {"name": name, "arguments": args}).json()["result"]
    text = result["content"][0]["text"] if result.get("content") else ""
    return result.get("isError", False), text


def test_mcp_can_draft_but_never_approve(key):
    with TestClient(create_app()) as client:
        assert rpc(client, None, "tools/list").status_code == 401
        assert rpc(client, "hb_wrong", "tools/list").status_code == 401
        names = {t["name"] for t in rpc(client, key, "tools/list").json()["result"]["tools"]}
        assert {"get_report", "create_journal_entry", "import_bank_statement"} <= names
        assert not [n for n in names if any(w in n for w in ("approve", "post", "close", "reopen", "reject", "user"))]
        failed, text = tool(client, key, "create_journal_entry", company="demo", date=core.today(), memo="agent",
                            lines=[{"account": "6000", "debit": "12"}, {"account": "1000", "credit": "12"}], submit=True)
        assert not failed, text
        assert json.loads(text)["status"] == "pending"
        failed, text = tool(client, key, "get_report", company="demo", report="trial_balance")
        assert not failed and "Trial Balance" in text
        failed, text = tool(client, key, "create_journal_entry", company="demo", date=core.today(), memo="x", lines=[])
        assert failed and "two lines" in text


def test_disabled_agent_and_revoked_keys_stop_working(key):
    with db.session(True) as con:
        ent, *_, alex, bot = setup(con)
        core.update_user(con, alex, bot["id"], active=False)
        with pytest.raises(core.BooksError, match="sign in"):
            core.principal(con, key, "api")
    with pytest.raises(core.BooksError, match="viewers or preparers"):
        with db.session(True) as con:
            core.create_user(con, who(con, "alex"), "bot2", "Bot", "approver", kind="agent")
