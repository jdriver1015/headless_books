"""QuickBooks import, against files laid out the way QuickBooks reports are (titles, groups, totals)."""
import base64
import io

import pytest

pytest.importorskip("mcp")
from openpyxl import Workbook  # noqa: E402

from books import core, db, modules, qbo, reports  # noqa: E402

PW = "test-only-password"
TITLE = [["Old Co LLC"], ["Report"], ["As of December 31, 2026"], []]
END = "2026-11-30"


def xlsx(name, rows):
    wb = Workbook()
    for r in TITLE + rows:
        wb.active.append(r)
    out = io.BytesIO()
    wb.save(out)
    return {"name": name + ".xlsx", "data": base64.b64encode(out.getvalue()).decode()}


ACCOUNTS = [["Account #", "Full name", "Type", "Detail type"],
            ["1000", "Checking", "Bank", "Checking"], ["", "Accounts Receivable (A/R)", "Accounts receivable (A/R)", ""],
            ["1500", "Equipment", "Fixed Assets", "Machinery"], ["1590", "Equipment:Accum Depr", "Fixed Assets", "Accumulated Depreciation"],
            ["2000", "Accounts Payable (A/P)", "Accounts payable (A/P)", ""], ["2100", "Visa", "Credit Card", ""],
            ["", "Owner Equity", "Equity", "Owner's Equity"], ["", "Retained Earnings", "Equity", "Retained Earnings"],
            ["4000", "Service Income", "Income", ""], ["6000", "Utilities", "Expenses", ""],
            ["6010", "Utilities:Water", "Expenses", ""]]
# Retained earnings includes 2025's profit of 300, which QuickBooks never journals.
TB = [["", "Debit", "Credit"], ["1000 Checking", 1650.00, None], ["Accounts Receivable (A/R)", 500, None],
      ["1500 Equipment", "=1000.00", None], ["Accounts Payable (A/P)", None, 200], ["2100 Visa", None, 50],
      ["Owner Equity", None, 2000], ["Retained Earnings", None, 300], ["4000 Service Income", None, 700],
      ["6000 Utilities:6010 Water", 100, None], ["TOTAL", "=SUM(B6:B14)", "=SUM(C6:C14)"]]
JOURNAL = [["Date", "Transaction Type", "Num", "Name", "Memo/Description", "Account", "Debit", "Credit"],
           ["01/02/2025", "Journal Entry", "1", "", "Start", "1000 Checking", 3000, None],
           [None, None, None, None, None, "Owner Equity", None, 2000],
           [None, None, None, None, None, "1500 Equipment", 1000, None],
           [None, None, None, None, None, "Accounts Payable (A/P)", None, 2000],
           [None, None, None, None, None, None, 4000, 4000],
           ["06/01/2025", "Deposit", "", "Client", "", "1000 Checking", 300, None],
           [None, None, None, None, None, "4000 Service Income", None, 300],
           ["03/01/2026", "Bill Payment", "9", "Vendor", "", "Accounts Payable (A/P)", 1800, None],
           [None, None, None, None, None, "1000 Checking", None, 1800],
           ["04/01/2026", "Invoice", "1007", "Acme", "", "Accounts Receivable (A/R)", 700, None],
           [None, None, None, None, None, "4000 Service Income", None, 700],
           ["05/01/2026", "Payment", "", "Acme", "", "1000 Checking", 200, None],
           [None, None, None, None, None, "Accounts Receivable (A/R)", None, 200],
           ["07/01/2026", "Expense", "", "City", "", "6000 Utilities:6010 Water", 100, None],
           [None, None, None, None, None, "1000 Checking", None, 50],
           [None, None, None, None, None, "2100 Visa", None, 50],
           ["08/01/2026", "Check", "", "Voided", "Void", "1000 Checking", 0, 0],
           ["TOTAL", None, None, None, None, None, "=SUM(G6:G22)", "=SUM(H6:H22)"]]
AR = [["", "Date", "Transaction Type", "Num", "Customer", "Due Date", "Amount", "Open Balance"],
      ["31 - 60 days past due"], ["", "04/01/2026", "Invoice", "1007", "Acme", "05/01/2026", 700, 500],
      ["Total for 31 - 60 days past due", None, None, None, None, None, 700, 500], ["TOTAL", None, None, None, None, None, 700, 500]]
AP = [["Date", "Transaction Type", "Num", "Vendor", "Due Date", "Open Balance"],
      ["01/02/2025", "Bill", "B-1", "Lender", "02/01/2025", 200], ["TOTAL", None, None, None, None, 200]]


def files(history=True, **override):
    base = {"accounts": ACCOUNTS, "trial_balance": TB, "ar_detail": AR, "ap_detail": AP}
    if history:
        base["journal"] = JOURNAL
    base.update(override)
    return {k: xlsx(k, v) for k, v in base.items() if v is not None}


@pytest.fixture
def people(tmp_path, monkeypatch):
    monkeypatch.setenv("BOOKS_DB", str(tmp_path / "books.db"))
    db.init()
    with db.session(True) as con:
        core.create_user(con, None, "alex", "Alex", "admin", password=PW)
        alex = dict(con.execute("SELECT * FROM users").fetchone())
        core.create_user(con, alex, "priya", "Priya", "approver", password=PW)
        core.create_entity(con, alex, "old", "Old Co LLC")
        return {"alex": alex, "priya": dict(con.execute("SELECT * FROM users WHERE username='priya'").fetchone())}


def run(people, payload, who="alex"):
    with db.session(True) as con:
        return qbo.run_import(con, people[who], core.entity(con, "old"), END, payload)


def entry_count():
    with db.session() as con:
        return con.execute("SELECT COUNT(*) FROM entries").fetchone()[0]


@pytest.mark.parametrize("history", [True, False])
def test_import_ties_then_needs_a_second_person(people, history):
    result = run(people, files(history))
    assert all(p["difference_cents"] == 0 for p in result["proof"])
    assert result["open_items"] == {"invoice": 1, "bill": 1}
    with db.session(True) as con:
        ent = core.entity(con, "old")
        assert not reports._balances(con, ent)  # nothing is posted yet
        batch = qbo.batches(con, ent, people["priya"])[0]
        with pytest.raises(core.BooksError, match="someone else"):
            qbo.approve_batch(con, people["alex"], ent, batch["id"], batch["confirm_phrase"], PW)
        first = con.execute("SELECT entry_id FROM batch_entries").fetchone()[0]
        with pytest.raises(core.BooksError, match="as a whole"):
            core.approve_entry(con, people["priya"], first, core.confirm_phrase(core.entry_row(con, first)), PW)
        with pytest.raises(core.BooksError, match="as a whole"):
            core.reject_entry(con, people["priya"], first, "no")
        with pytest.raises(core.BooksError, match="password"):
            qbo.approve_batch(con, people["priya"], ent, batch["id"], batch["confirm_phrase"], "nope")
        assert qbo.approve_batch(con, people["priya"], ent, batch["id"], batch["confirm_phrase"], PW) == "posted"
        for name in ("trial_balance", "balance_sheet", "cash_flow", "ar_aging", "ap_aging"):
            checks = reports.run(con, ent, name, {"as_of": END, "start": "2026-01-01", "end": END})["checks"]
            assert all(c["ok"] for c in checks), (name, checks)
        # the carried-over invoice can be collected in the new books
        invoice = modules.documents(con, ent, "invoice", open_only=True)[0]
        assert invoice["balance_cents"] == 50000
        modules.record_payment(con, people["alex"], ent, "receipt", invoice["id"], END, "500", "1000")


@pytest.mark.parametrize("override,message", [
    ({"trial_balance": TB[:1] + [["1000 Checking", 1, None], ["Owner Equity", None, 1]]}, "trial balance shows"),
    ({"ar_detail": None}, "Add the A/R Aging Detail"),
    ({"journal": JOURNAL[:8] + JOURNAL[10:]}, "does not reproduce"),
    ({"accounts": [r for r in ACCOUNTS if "Visa" not in r]}, "missing from the Account List"),
    ({"ar_detail": AR[:1] + [["", "04/01/2026", "Credit Memo", "5", "Acme", "04/01/2026", -5, -5]]}, "unapplied credits"),
    ({"journal": [["Foo", "Bar"], [1, 2]]}, "could not find the columns"),
])
def test_bad_files_change_nothing(people, override, message):
    with pytest.raises(core.BooksError, match=message):
        run(people, files(**override))
    assert entry_count() == 0
    with db.session() as con:
        assert core.account(con, core.entity(con, "old"), "6100")  # starter chart untouched


def test_reject_then_import_again_and_never_twice(people):
    first = run(people, files())
    with pytest.raises(core.BooksError, match="empty company"):
        run(people, files())
    with db.session(True) as con:
        ent = core.entity(con, "old")
        qbo.reject_batch(con, people["priya"], ent, first["batch_id"], "wrong date")
        assert not modules.documents(con, ent, "invoice") and not modules.documents(con, ent, "bill")
    assert run(people, files(history=False))["entries"] == 3


def test_large_import_needs_two_approvers(people):
    with db.session(True) as con:
        core.set_thresholds(con, people["alex"], core.entity(con, "old"), "100", "1000")
        core.create_user(con, people["alex"], "kim", "Kim", "approver", password=PW)
        kim = dict(con.execute("SELECT * FROM users WHERE username='kim'").fetchone())
    result = run(people, files())
    with db.session(True) as con:
        ent = core.entity(con, "old")
        phrase = qbo.batches(con, ent, kim)[0]["confirm_phrase"]
        assert qbo.approve_batch(con, people["priya"], ent, result["batch_id"], phrase, PW) == "pending"
        with pytest.raises(core.BooksError, match="already approved"):
            qbo.approve_batch(con, people["priya"], ent, result["batch_id"], phrase, PW)
        assert qbo.approve_batch(con, kim, ent, result["batch_id"], phrase, PW) == "posted"


def test_csv_exports_work_too(people):
    import csv

    def as_csv(name, rows):
        out = io.StringIO()
        csv.writer(out).writerows(TITLE + [["" if c is None or str(c).startswith("=SUM") else str(c).lstrip("=")
                                            for c in r] for r in rows])
        return {"name": name + ".csv", "data": base64.b64encode(out.getvalue().encode()).decode()}

    payload = {k: as_csv(k, v) for k, v in
               {"accounts": ACCOUNTS, "trial_balance": TB, "journal": JOURNAL, "ar_detail": AR, "ap_detail": AP}.items()}
    assert run(people, payload)["mode"] == "history"
