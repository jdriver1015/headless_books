"""Regression tests for dashboard/plugin_api.py.

Uses a temporary SQLite ledger and stand-in post.py/bank.py/ar.py scripts that
only record how they were called. Never touches a real ledger.
Run: python -m pytest tests   (needs fastapi, httpx, pytest)
"""
import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

API_FILE = Path(__file__).parents[1] / "dashboard" / "plugin_api.py"
TOKEN = "test-only-token"

SCHEMA = """
CREATE TABLE entities(id INTEGER PRIMARY KEY, short_name, legal_name);
CREATE TABLE accounts(id INTEGER PRIMARY KEY, entity_id, qbo_id, name, type, subtype, normal_side, contra, active, parent_id);
CREATE TABLE journal_entries(id INTEGER PRIMARY KEY, entity_id, doc_num, tx_date, entry_type, payee, memo, status, reversal_of_id);
CREATE TABLE je_lines(id INTEGER PRIMARY KEY, je_id, account_id, debit_cents, credit_cents, memo);
CREATE TABLE bank_accounts(id INTEGER PRIMARY KEY, entity_id, account_id, mask, institution);
CREATE TABLE statements(id INTEGER PRIMARY KEY, bank_account_id, period_start, period_end, opening_cents, closing_cents);
CREATE TABLE bank_recs(id INTEGER PRIMARY KEY, entity_id, bank_account_id, statement_id, period, status, residual_cents);
CREATE TABLE customers(id INTEGER PRIMARY KEY, entity_id, qbo_id, name, bill_email, active);
CREATE TABLE vendors(id INTEGER PRIMARY KEY, entity_id, qbo_id, name, bill_email, active);
CREATE TABLE invoices(id INTEGER PRIMARY KEY, customer_id, balance_cents);
CREATE TABLE bills(id INTEGER PRIMARY KEY, entity_id, vendor_id, due_date, status, balance_cents);
INSERT INTO entities VALUES(1,'crcapital','Test Co');
INSERT INTO accounts VALUES
 (1,1,'q1','Checking','Bank','Checking','debit',0,1,NULL),
 (2,1,'q2','Fees','Revenue','Service','credit',0,1,NULL),
 (3,1,'q3','Rent','Expense','Rent','debit',0,1,NULL),
 (4,1,'q4','Partner Capital','Equity','OwnersEquity','credit',0,1,NULL),
 (5,1,'q5','Sales Tax','Liability','GlobalTaxPayable','credit',0,1,NULL);
INSERT INTO journal_entries VALUES
 (1,1,'000001','2026-03-01','journal','A','','posted',NULL),
 (2,1,'000002','2026-03-02','journal','B','','posted',NULL),
 (3,1,'000003','2026-03-03','journal','C','','posted',NULL),
 (4,1,'000004','2026-03-04','journal','D','','reversed',NULL);
INSERT INTO je_lines(je_id,account_id,debit_cents,credit_cents,memo) VALUES
 (1,1,100000,0,''),(1,2,0,100000,''),
 (2,3,30000,0,''),(2,1,0,30000,''),
 (3,1,5000,0,''),(3,4,0,5000,'');
INSERT INTO bank_accounts VALUES(1,1,1,'1234','Test Bank');
INSERT INTO customers VALUES(1,1,'c1','Customer One','',1);
INSERT INTO vendors VALUES(1,1,'v1','Vendor One','',1);
"""

STUB = """import json, os, sys
with open({log!r}, "a") as f:
    f.write(json.dumps({{"argv": [os.path.basename(sys.argv[0])] + sys.argv[1:],
                        "db": os.environ.get("HEADLESS_BOOKS_DB")}}) + "\\n")
print("ok")
"""


class Env:
    def __init__(self, client, db, log, backups):
        self.client, self.db, self.log, self.backups = client, db, log, backups

    def calls(self):
        return [json.loads(x) for x in self.log.read_text().splitlines()] if self.log.exists() else []

    def preview(self, path, body):
        r = self.client.post(path, json=body)
        assert r.status_code == 200, r.text
        return r.json()

    def post(self, path, pv, approver="jimmy", token="", phrase=None):
        """Dashboard-style post."""
        return self.client.post(path, json=self.gate(pv, approver, token, phrase))

    @staticmethod
    def gate(pv, approver="jimmy", token="", phrase=None):
        phrase = phrase or pv.get("preview", {}).get("confirm_phrase")
        return {"preview_id": pv["preview_id"], "confirm_phrase": phrase,
                "approver": approver, "approver_token": token}


def build_env(tmp_path):
    db, log, ledger, backups = (tmp_path / n for n in ("books.db", "calls.log", "ledger", "backups"))
    con = sqlite3.connect(db)
    con.executescript(SCHEMA)
    con.commit()
    con.close()
    ledger.mkdir()
    for name in ("post.py", "bank.py", "ar.py", "report.py"):
        (ledger / name).write_text(STUB.format(log=str(log)))
    spec = importlib.util.spec_from_file_location("hb_plugin_api", API_FILE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.DB_PATH, mod.LEDGER, mod.BACKUP_ROOT = str(db), str(ledger), str(backups)
    mod.DELIVERABLES = str(tmp_path / "deliverables")
    app = FastAPI()
    app.include_router(mod.router, prefix="/api/plugins/headless_books")
    client = TestClient(app, base_url="http://testserver/api/plugins/headless_books/")
    return Env(client, str(db), log, backups), app


@pytest.fixture
def env(tmp_path, monkeypatch):
    # The plugin's own setting is absent, as when it relies on its default DB.
    monkeypatch.delenv("HEADLESS_BOOKS_DB", raising=False)
    monkeypatch.setenv("PHASE6_APPROVER_TOKEN", TOKEN)
    return build_env(tmp_path)[0]


def je(amount=1000, credit_account=2):
    return {"entity": "crcapital", "tx_date": "2026-12-01", "lines": [
        {"account_id": 1, "debit_cents": amount}, {"account_id": credit_account, "credit_cents": amount}]}


def doc(kind, rate=10000, qty=1, account=3):
    who = {"invoice": "customer_id", "bill": "vendor_id"}[kind]
    return {"entity": "crcapital", who: 1, "date": "2026-12-01",
            "lines": [{"rate_cents": rate, "qty": qty, "account_id": account, "description": "work"}]}


PATHS = {"invoice": "sales/invoice", "bill": "purchases/bill"}


def test_ytd_net_subtracts_expenses(env):
    assert env.client.get("dashboard").json()["ytd_net_cents"] == 70000


def test_post_reverse_and_close_use_the_plugins_database(env):
    pv = env.preview("preview", je())
    assert env.client.post("post", json=env.gate(pv)).status_code == 200
    pv = env.preview("reverse-preview", {"je_id": 1, "reason": "dup"})
    assert env.client.post("reverse", json=env.gate(pv)).status_code == 200
    assert env.client.post("close", params={"entity": "crcapital", "period": "2026-08"}).status_code == 200
    assert [c["argv"][:2] for c in env.calls()] == [["post.py", "entry"], ["post.py", "reverse"], ["bank.py", "close"]]
    assert {c["db"] for c in env.calls()} == {env.db}


@pytest.mark.parametrize("kind", ["invoice", "bill"])
@pytest.mark.parametrize("rate,qty,expected", [
    (10000, 2, "10000|2|3|work"),
    (10000, 1.5, "15000|1|3|work (1.5 x $100.00)"),
    (333, 0.5, "166|1|3|work (0.5 x $3.33)"),
])
def test_posted_line_equals_previewed_amount(env, kind, rate, qty, expected):
    pv = env.preview(PATHS[kind] + "-preview", doc(kind, rate, qty))
    assert env.post(PATHS[kind] + "-post", pv).status_code == 200
    argv = env.calls()[0]["argv"]
    line = argv[argv.index("--line") + 1]
    assert line == expected
    assert int(line.split("|")[0]) * int(line.split("|")[1]) == pv["preview"]["total_cents"]


@pytest.mark.parametrize("kind", ["invoice", "bill"])
@pytest.mark.parametrize("overrides", [{"account": 4}, {"account": 5}, {"rate": 1_000_000}])
def test_documents_escalate(env, kind, overrides):
    pv = env.preview(PATHS[kind] + "-preview", doc(kind, **overrides))
    assert pv["preview"]["escalation"] is True
    assert env.post(PATHS[kind] + "-post", pv).status_code == 403
    assert env.calls() == []
    assert env.post(PATHS[kind] + "-post", pv, token=TOKEN).status_code == 200


@pytest.mark.parametrize("kind", ["invoice", "bill"])
def test_document_total_escalates_when_each_line_is_small(env, kind):
    body = doc(kind, rate=600_000)
    body["lines"] *= 2
    pv = env.preview(PATHS[kind] + "-preview", body)
    assert env.post(PATHS[kind] + "-post", pv).status_code == 403


def test_reverse_needs_preview_and_phrase_and_makes_backup(env):
    assert env.client.post("reverse", json={"preview_id": "x", "confirm_phrase": "", "approver": "jimmy"}).status_code == 403
    pv = env.preview("reverse-preview", {"je_id": 1, "reason": "dup"})
    assert [(l["debit_cents"], l["credit_cents"]) for l in pv["preview"]["preview_lines"]] == [(0, 100000), (100000, 0)]
    assert env.client.post("reverse", json=env.gate(pv, phrase="nope")).status_code == 403
    assert env.calls() == [] and not env.backups.exists()
    assert env.client.post("reverse", json=env.gate(pv)).status_code == 200
    assert len(list(env.backups.rglob("*.backup"))) == 1


def test_reverse_escalates_equity(env):
    pv = env.preview("reverse-preview", {"je_id": 3, "reason": "wrong"})
    assert env.client.post("reverse", json=env.gate(pv)).status_code == 403
    assert env.client.post("reverse", json=env.gate(pv, token=TOKEN)).status_code == 200


def test_reverse_rejects_entry_that_is_not_posted(env):
    assert env.client.post("reverse-preview", json={"je_id": 4, "reason": "x"}).status_code == 409


def test_import_enforces_maker_checker(env):
    pv = env.preview("statements/import-preview", {
        "bank_account_id": 1, "period_start": "2026-09-01", "period_end": "2026-09-30",
        "opening_cents": 0, "closing_cents": 1000, "csv_text": "Date,Description,Amount\n2026-09-02,x,10\n"})
    phrase = "I approve importing 1 lines; residual=0 cents."
    for bad in ("console", " "):
        assert env.post("statements/import-post", pv, approver=bad, phrase=phrase).status_code == 403
    assert env.calls() == []


def test_every_write_gets_its_own_backup(env):
    for amount in (1000, 2000):
        pv = env.preview("preview", je(amount))
        assert env.client.post("post", json=env.gate(pv)).status_code == 200
    assert len(list(env.backups.rglob("*.backup"))) == 2


def test_backup_includes_rows_still_in_the_wal(env):
    writer = sqlite3.connect(env.db)
    writer.execute("PRAGMA journal_mode=WAL")
    writer.execute("INSERT INTO entities VALUES(2,'wal','In WAL only')")
    writer.commit()
    pv = env.preview("preview", je())
    assert env.client.post("post", json=env.gate(pv)).status_code == 200
    copy = sqlite3.connect(next(env.backups.rglob("*.backup")))
    assert copy.execute("SELECT count(*) FROM entities").fetchone()[0] == 2
    copy.close()
    writer.close()


def test_gate_fields_are_not_accepted_in_the_url(env):
    pv = env.preview(PATHS["bill"] + "-preview", doc("bill"))
    assert env.client.post(PATHS["bill"] + "-post", params=env.gate(pv)).status_code == 422
    assert env.calls() == []


@pytest.mark.parametrize("out_name", ["..", "elsewhere"])
def test_reports_cannot_write_outside_deliverables(env, tmp_path, out_name):
    r = env.client.post("reports/run", params={"report": "bs", "entity": "crcapital", "year": 2026,
                                              "month": 1, "out_name": str(tmp_path / out_name)})
    assert r.status_code == 403
    assert env.calls() == []


def test_downloads_stay_inside_deliverables(env, tmp_path):
    good = tmp_path / "deliverables" / "r.txt"
    good.parent.mkdir()
    good.write_text("ok")
    assert env.client.get("reports/download", params={"path": str(good)}).text == "ok"
    for bad in (env.db, str(good.parent / ".." / "books.db")):
        assert env.client.get("reports/download", params={"path": bad}).status_code == 403


@pytest.mark.parametrize("path", ["accounts?entity=crcapital", "register?bank_account_id=1",
                                  "reconciliation?entity=crcapital", "dashboard",
                                  "purchases/aging?entity=crcapital"])
def test_read_screens_work_without_a_date(env, path):
    assert env.client.get(path).status_code == 200
