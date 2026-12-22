"""One test for each defect found in review."""
import base64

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


class Ctx:
    def __init__(self, con):
        self.con = con
        self.u = {r["username"]: dict(r) for r in con.execute("SELECT * FROM users")}
        self.ent = core.entity(con, "demo")
        self.sam, self.priya, self.alex, self.bot = (self.u[k] for k in ("sam", "priya", "alex", "assistant"))

    def approve(self, eid, who=None, password=PW):
        e = core.entry_row(self.con, eid)
        return core.approve_entry(self.con, who or self.priya, eid, core.confirm_phrase(e), password)

    def post(self, date, lines, who=None, **kw):
        eid = core.create_entry(self.con, who or self.sam, self.ent, date, "t", lines, submit=True, **kw)
        self.approve(eid)
        return eid

    def money(self, account, amount):
        side = ("debit", "credit") if amount > 0 else ("credit", "debit")
        return [{"account": account, side[0]: abs(amount)}, {"account": "4000", side[1]: abs(amount)}]


def year():
    return int(core.today()[:4])


def test_cannot_approve_what_you_control():
    with db.session(True) as con:
        x = Ctx(con)
        by_bot = core.create_entry(con, x.bot, x.ent, core.today(), "t", LINES, submit=True)
        with pytest.raises(core.BooksError, match="control the agent"):
            x.approve(by_bot, x.alex)  # alex created the agent
        extras.create_schedule(con, x.priya, x.ent, "Mine", "m", LINES, "yearly", core.today())
        mine = extras.run_due(con, x.sam, x.ent)["created"][0]
        with pytest.raises(core.BooksError, match="schedule or rule"):
            x.approve(mine)
        sid = modules.statements(con, x.ent)[0]["id"]
        extras.add_rule(con, x.priya, x.ent, "service fee", "6400")
        ruled = extras.apply_rules(con, x.sam, x.ent, sid)["created"][0]
        with pytest.raises(core.BooksError, match="schedule or rule"):
            x.approve(ruled)
        assert x.approve(by_bot) == "posted"


def test_wrong_passwords_lock_and_are_recorded():
    with db.session(True) as con:
        x = Ctx(con)
        eid = core.create_entry(con, x.sam, x.ent, core.today(), "big", [
            {"account": "6000", "debit": "20000"}, {"account": "1000", "credit": "20000"}], submit=True)
    for _ in range(5):
        with pytest.raises(core.BooksError), db.session(True) as con:
            Ctx(con).approve(eid, password="wrong-guess")
    with pytest.raises(core.BooksError, match="too many"), db.session(True) as con:
        Ctx(con).approve(eid)
    with db.session() as con:
        assert con.execute("SELECT COUNT(*) FROM audit WHERE action='password.failed'").fetchone()[0] == 5
        assert core.verify_audit(con)["ok"]


def test_pending_reversal_blocks_payment_and_credit():
    with db.session(True) as con:
        x = Ctx(con)
        inv = next(d for d in modules.documents(con, x.ent, "invoice", open_only=True) if d["balance_cents"] == d["total_cents"])
        core.reverse_entry(con, x.sam, inv["entry_id"], core.today(), "wrong")
        with pytest.raises(core.BooksError, match="reversal"):
            modules.record_payment(con, x.sam, x.ent, "receipt", inv["id"], core.today(), "1", "1000")
        with pytest.raises(core.BooksError, match="reversal"):
            extras.create_credit(con, x.sam, x.ent, "invoice", inv["id"], core.today(), "1", "4000")


def test_payment_uses_the_documents_own_control_account():
    with db.session(True) as con:
        x = Ctx(con)
        inv = modules.documents(con, x.ent, "invoice", open_only=True)[0]
        core.create_account(con, x.priya, x.ent, "1100", "Other Receivable", "asset", "accounts_receivable")
        modules.record_payment(con, x.sam, x.ent, "receipt", inv["id"], core.today(), "1", "1000")
        used = [r[0] for r in con.execute("SELECT a.number FROM lines l JOIN accounts a ON a.id=l.account_id"
                                          " WHERE l.entry_id=(SELECT MAX(id) FROM entries)")]
        assert "1200" in used and "1100" not in used


def test_prior_years_are_closed_on_the_trial_balance_and_ledger():
    with db.session(True) as con:
        x = Ctx(con)
        core.create_entity(con, x.alex, "two", "Two")
        x.ent = core.entity(con, "two")
        x.post(f"{year() - 1}-06-30", x.money("1000", 900))
        x.post(f"{year()}-01-15", x.money("1000", 100))
        tb = {r.get("account"): (r["debit"] or 0) - (r["credit"] or 0)
              for r in reports.run(con, x.ent, "trial_balance", {})["rows"] if r.get("account")}
        assert tb["4000"] == -10000 and tb["3900"] == -90000
        gl = reports.run(con, x.ent, "general_ledger", {"start": f"{year()}-01-01", "account": "4000"})
        assert gl["rows"][1]["balance"] == 0


def test_comparison_periods_follow_the_calendar():
    with db.session() as con:
        x = Ctx(con)
        label = lambda **p: reports.run(con, x.ent, "income_statement", p)["columns"][2]["label"]
        assert label(start="2026-03-01", end="2026-03-31", compare="prior_period") == "2026-02-01 to 2026-02-28"
        assert label(start="2025-02-01", end="2025-02-28", compare="prior_year") == "2024-02-01 to 2024-02-29"


def test_reversed_opening_entry_is_not_a_cash_flow():
    with db.session(True) as con:
        x = Ctx(con)
        core.create_entity(con, x.alex, "two", "Two")
        x.ent = core.entity(con, "two")
        lines = [{"account": "1000", "debit": "1000"}, {"account": "3000", "credit": "1000"}]
        wrong = core.create_entry(con, x.priya, x.ent, f"{year()}-01-01", "open", lines, entry_type="opening", submit=True)
        x.approve(wrong, x.alex)
        x.approve(core.reverse_entry(con, x.sam, wrong, f"{year()}-01-01", "redo"))
        flow = {r["name"]: r.get("v0") for r in reports.run(con, x.ent, "cash_flow", {})["rows"]}
        assert flow["Cash at beginning"] == 0 and flow["Net cash from financing activities"] == 0


def bank_setup(con):
    x = Ctx(con)
    core.create_entity(con, x.alex, "two", "Two")
    x.ent = core.entity(con, "two")
    bank = modules.add_bank_account(con, x.priya, x.ent, "1000", "Bank")

    def statement(start, end, opening, closing, *rows):
        csv = "Date,Description,Amount\n" + "\n".join(f"{d},{t},{a}" for d, t, a in rows)
        return modules.import_statement(con, x.sam, x.ent, bank, start, end, opening, closing, csv)

    def settle(sid):
        for ln in modules.reconciliation(con, x.ent, sid)["lines"]:
            if not ln["matches"] and ln["amount_cents"]:
                modules.match_line(con, x.sam, x.ent, ln["id"], ln["candidates"][0]["id"])
        r = modules.reconciliation(con, x.ent, sid)
        assert r["can_close"], (r["difference_cents"], r["uncleared"], r["outstanding"])
        modules.close_reconciliation(con, x.priya, x.ent, sid)

    return x, statement, settle


def test_bounced_deposit_reconciles_in_both_months():
    with db.session(True) as con:
        x, statement, settle = bank_setup(con)
        deposit = x.post("2026-10-05", x.money("1000", 500))
        first = statement("2026-10-01", "2026-10-31", "0", "500", ("2026-10-06", "dep", "500"))
        settle(first)
        x.approve(core.reverse_entry(con, x.sam, deposit, "2026-11-03", "bounced"))
        settle(statement("2026-11-01", "2026-11-30", "500", "0", ("2026-11-03", "return", "-500"),
                         ("2026-11-04", "zero line", "0")))
        assert all(ln["cleared"] for ln in modules.reconciliation(con, x.ent, first)["lines"])


def test_late_dated_entry_is_not_offered_and_statement_can_be_removed():
    with db.session(True) as con:
        x, statement, _ = bank_setup(con)
        x.post("2026-11-02", x.money("1000", -100))
        sid = statement("2026-10-01", "2026-10-31", "0", "-100", ("2026-10-31", "fee", "-100"))
        assert not modules.reconciliation(con, x.ent, sid)["lines"][0]["candidates"]
        with pytest.raises(core.BooksError, match="approver"):
            modules.delete_statement(con, x.sam, x.ent, sid)
        modules.delete_statement(con, x.priya, x.ent, sid)
        assert not modules.statements(con, x.ent)


def test_close_waits_for_due_recurring_entries():
    with db.session(True) as con:
        x = Ctx(con)
        core.create_entity(con, x.alex, "two", "Two")
        two = core.entity(con, "two")
        extras.create_schedule(con, x.sam, two, "Rent", "m", LINES, "monthly", "2026-01-31")
        with pytest.raises(core.BooksError, match="still due"):
            core.close_period(con, x.priya, two, "2026-01")


def test_new_file_resets_a_first_approval():
    with db.session(True) as con:
        x = Ctx(con)
        eid = core.create_entry(con, x.sam, x.ent, core.today(), "big", [
            {"account": "6000", "debit": "200000"}, {"account": "1000", "credit": "200000"}], submit=True)
        assert x.approve(eid) == "pending"
        extras.attach(con, x.sam, x.ent, eid, "late.txt", base64.b64encode(b"x").decode())
        assert core.entry_row(con, eid)["first_approver"] is None


def test_control_characters_and_formulas_survive_export():
    with db.session(True) as con:
        x = Ctx(con)
        x.post(core.today(), x.money("1000", 5), payee="bad\x0bname")
        report = reports.run(con, x.ent, "journal", {})
        report["rows"][0]["date"] = "memo \x0b"
        report["columns"][0]["label"] = "=HYPERLINK(1)"
        for render, _ in export.FORMATS.values():
            assert render(report)
        assert b"'=HYPERLINK" in export.to_csv(report)


def test_oversized_and_odd_requests():
    with TestClient(create_app()) as web:
        web.headers["X-Books"] = "1"
        assert web.post("/api/login", json={"username": "x" * 20000}).status_code == 413
        assert web.post("/api/login", json={"username": 5, "password": 5}).status_code == 401


def test_one_deposit_made_of_several_receipts():
    with db.session(True) as con:
        x, statement, _ = bank_setup(con)
        a = x.post("2026-11-03", x.money("1000", 1450))
        b = x.post("2026-11-03", x.money("1000", 1600))
        fee = x.post("2026-11-03", x.money("1000", -35))
        sid = statement("2026-11-01", "2026-11-30", "0", "3015", ("2026-11-04", "LOCKBOX", "3015"))
        line = modules.reconciliation(con, x.ent, sid)["lines"][0]
        for wrong in ([a, b], [a, a, b, fee], [a, 999999]):
            with pytest.raises(core.BooksError):
                modules.match_line(con, x.sam, x.ent, line["id"], wrong)
        modules.match_line(con, x.sam, x.ent, line["id"], [a, b, fee])
        r = modules.reconciliation(con, x.ent, sid)
        assert r["can_close"] and not r["unclaimed"] and modules.statements(con, x.ent)[0]["unmatched"] == 0
        report = reports.run(con, x.ent, "bank_reconciliation", {"statement": str(sid)})
        assert all(c["ok"] for c in report["checks"])
        modules.match_line(con, x.sam, x.ent, line["id"], None)
        assert modules.reconciliation(con, x.ent, sid)["uncleared"] == 1


def test_voiding_one_entry_releases_the_whole_group():
    with db.session(True) as con:
        x, statement, _ = bank_setup(con)
        a, b = (core.create_entry(con, x.sam, x.ent, "2026-11-03", "t", x.money("1000", n), submit=True)
                for n in (10, 20))
        sid = statement("2026-11-01", "2026-11-30", "0", "30", ("2026-11-04", "dep", "30"))
        line = modules.reconciliation(con, x.ent, sid)["lines"][0]
        modules.match_line(con, x.sam, x.ent, line["id"], [a, b])
        assert not modules.reconciliation(con, x.ent, sid)["lines"][0]["cleared"]  # still pending
        core.reject_entry(con, x.priya, a, "no")
        core.void_entry(con, x.sam, a)
        assert not modules.reconciliation(con, x.ent, sid)["lines"][0]["matches"]


def test_old_single_matches_are_carried_over():
    with db.session(True) as con:
        x, statement, _ = bank_setup(con)
        a = x.post("2026-11-03", x.money("1000", 10))
        sid = statement("2026-11-01", "2026-11-30", "0", "10", ("2026-11-04", "dep", "10"))
        con.execute("UPDATE statement_lines SET entry_id=? WHERE statement_id=?", (a, sid))
        ent = x.ent
    db.init()
    with db.session() as con:
        assert modules.reconciliation(con, ent, sid)["lines"][0]["matches"][0]["entry_id"] == a
