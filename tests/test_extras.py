"""Recurring entries, files, budgets, combined reports, credit memos and bank rules."""
import base64
import sqlite3

import pytest

pytest.importorskip("mcp")
from fastapi.testclient import TestClient  # noqa: E402

from books import core, db, export, extras, modules, reports  # noqa: E402
from books.api import create_app  # noqa: E402
from books.demo import load  # noqa: E402

PW = "test-only-password"
LINES = [{"account": "6000", "debit": "100"}, {"account": "2100", "credit": "100"}]


@pytest.fixture(autouse=True)
def demo(tmp_path, monkeypatch):
    monkeypatch.setenv("BOOKS_DB", str(tmp_path / "books.db"))
    monkeypatch.setenv("BOOKS_HOSTS", "testserver")
    load(PW)


def people(con):
    rows = {r["username"]: dict(r) for r in con.execute("SELECT * FROM users")}
    return core.entity(con, "demo"), rows["sam"], rows["priya"], rows["alex"]


def approve(con, who, eid):
    return core.approve_entry(con, who, eid, core.confirm_phrase(core.entry_row(con, eid)), PW)


def balance(con, ent, number):
    return reports._balances(con, ent).get(core.account(con, ent, number)["id"], 0)


def test_month_end_stays_month_end():
    assert extras.occurrence("2026-01-31", 1) == "2026-02-28"
    assert extras.occurrence("2026-04-30", 1) == "2026-05-31"
    assert extras.occurrence("2026-01-15", 12) == "2027-01-15"


def test_recurring_submits_once_and_reversal_queues_after_posting():
    with db.session(True) as con:
        ent, sam, priya, _ = people(con)
        first = extras.occurrence(core.today()[:8] + "01", -2)
        extras.create_schedule(con, sam, ent, "Accrual", "Utility accrual", LINES, "monthly", first, reverse=True)
        out = extras.run_due(con, sam, ent)
        assert len(out["created"]) == 3 and not out["problems"]
        assert not extras.run_due(con, sam, ent)["created"]
        eid = out["created"][0]
        assert core.entry_row(con, eid)["status"] == "pending"
        assert not con.execute("SELECT 1 FROM entries WHERE reversal_of=?", (eid,)).fetchone()
        approve(con, priya, eid)
        reversal = dict(con.execute("SELECT * FROM entries WHERE reversal_of=?", (eid,)).fetchone())
        assert reversal["status"] == "pending" and reversal["tx_date"] == extras.occurrence(first, 1)
        approve(con, priya, reversal["id"])


def test_files_are_kept_once_submitted():
    with db.session(True) as con:
        ent, sam, *_ = people(con)
        eid = core.create_entry(con, sam, ent, core.today(), "x", LINES)
        pdf = base64.b64encode(b"%PDF-1.4 test").decode()
        with pytest.raises(core.BooksError, match="attach one of"):
            extras.attach(con, sam, ent, eid, "run.exe", pdf)
        first = extras.attach(con, sam, ent, eid, "..\\..\\invoice.pdf", pdf)
        assert extras.download(con, ent, first) == ("invoice.pdf", b"%PDF-1.4 test")
        extras.detach(con, sam, ent, first)
        kept = extras.attach(con, sam, ent, eid, "invoice.pdf", pdf)
        core.submit_entry(con, sam, eid)
        with pytest.raises(core.BooksError, match="only while"):
            extras.detach(con, sam, ent, kept)
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("DELETE FROM attachments WHERE id=?", (kept,))


def test_budget_and_variance():
    with db.session(True) as con:
        ent, sam, priya, _ = people(con)
        year = core.today()[:4]
        with pytest.raises(core.BooksError, match="approver"):
            extras.set_budget(con, sam, ent, year, "6000,1200")
        with pytest.raises(core.BooksError, match="revenue and expense"):
            extras.set_budget(con, priya, ent, year, "1000,5")
        extras.set_budget(con, priya, ent, year, "Account,Amount\n6000,1000.00\n4000,120000")
        r = reports.run(con, ent, "budget_vs_actual", {"start": f"{year}-01-01", "end": f"{year}-12-31"})
        water = next(x for x in r["rows"] if x.get("account") == "6000")
        assert water["budget"] == 100000 and water["variance"] == 100000 - water["actual"]


def test_combined_reports_add_the_companies():
    with db.session(True) as con:
        ent, sam, priya, alex = people(con)
        core.create_entity(con, alex, "two", "Second LLC")
        two = core.entity(con, "two")
        eid = core.create_entry(con, sam, two, core.today(), "rent", [
            {"account": "1000", "debit": "500"}, {"account": "4000", "credit": "500"}], submit=True)
        approve(con, priya, eid)
        for name in ("combined_balance_sheet", "combined_income_statement"):
            r = reports.run(con, ent, name, {})
            assert r["company"] == "All companies" and all(c["ok"] for c in r["checks"])
            for x in r["rows"]:
                if "v2" in x:
                    assert x["v0"] + x["v1"] == x["v2"], x
            for fmt, (render, _) in export.FORMATS.items():
                assert render(r)


def test_credit_memo_reduces_the_invoice_and_aging_still_ties():
    with db.session(True) as con:
        ent, sam, priya, _ = people(con)
        inv = modules.documents(con, ent, "invoice", open_only=True)[0]
        with pytest.raises(core.BooksError, match="not a bank"):
            extras.create_credit(con, sam, ent, "invoice", inv["id"], core.today(), "10", "1000")
        with pytest.raises(core.BooksError, match="unclaimed"):
            extras.create_credit(con, sam, ent, "invoice", inv["id"], core.today(), "999999", "4000")
        approve(con, priya, extras.create_credit(con, sam, ent, "invoice", inv["id"], core.today(), "100", "4000"))
        after = next(d for d in modules.documents(con, ent, "invoice") if d["id"] == inv["id"])
        assert after["balance_cents"] == inv["balance_cents"] - 10000
        assert all(c["ok"] for c in reports.run(con, ent, "ar_aging", {})["checks"])


def test_bank_rules_leave_ambiguous_lines_alone():
    with db.session(True) as con:
        ent, sam, priya, _ = people(con)
        sid = modules.statements(con, ent)[0]["id"]
        extras.add_rule(con, sam, ent, "service fee", "6400")
        extras.add_rule(con, sam, ent, "interest", "4900")
        out = extras.apply_rules(con, sam, ent, sid)
        assert len(out["created"]) == 2
        assert all(core.entry_row(con, e)["status"] == "pending" for e in out["created"])
        assert not extras.apply_rules(con, sam, ent, sid)["created"]


def test_web_routes():
    with TestClient(create_app()) as web:
        web.headers["X-Books"] = "1"
        assert web.post("/api/login", json={"username": "priya", "password": PW}).status_code == 200
        made = web.post("/api/e/demo/entries", json={"date": core.today(), "memo": "m", "lines": LINES}).json()
        data = base64.b64encode(b"a,b").decode()
        fid = web.post(f"/api/e/demo/entries/{made['id']}/files/add", json={"name": "a.csv", "data": data}).json()["id"]
        got = web.get(f"/api/e/demo/files/{fid}")
        assert got.content == b"a,b" and got.headers["content-disposition"].startswith("attachment")
        for path in ("schedules", "rules", "reports/budget_vs_actual", "reports/combined_balance_sheet"):
            assert web.get(f"/api/e/demo/{path}").status_code == 200, path
        assert web.post("/api/e/demo/budget", json={"year": "2026", "csv": "6000,120"}).status_code == 200
