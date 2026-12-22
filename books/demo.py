"""Invented sample data, entered through the same controls as real work."""
import datetime as dt

from . import core, db, modules


def load(password: str) -> str:
    db.init()
    today = dt.date.today()

    def day(months_back, d):
        y, m = divmod(today.year * 12 + today.month - 1 - months_back, 12)
        value = dt.date(y, m + 1, d)
        return min(value, today).isoformat()

    with db.session(True) as con:
        if con.execute("SELECT 1 FROM users").fetchone():
            raise SystemExit("demo needs an empty database (set BOOKS_DB to a new file)")
        core.create_user(con, None, "alex", "Alex Admin", "admin", password=password)

        def who(name):
            return dict(con.execute("SELECT * FROM users WHERE username=?", (name,)).fetchone())

        alex = who("alex")
        core.create_user(con, alex, "priya", "Priya Approver", "approver", password=password)
        core.create_user(con, alex, "sam", "Sam Preparer", "preparer", password=password)
        core.create_user(con, alex, "assistant", "AI Assistant", "preparer", kind="agent")
        core.create_entity(con, alex, "demo", "Sample Holdings LLC")
        ent, sam, priya, bot = core.entity(con, "demo"), who("sam"), who("priya"), who("assistant")

        def post(entry_id):
            e = core.entry_row(con, entry_id)
            for approver in (priya, alex):
                if core.approve_entry(con, approver, entry_id, core.confirm_phrase(e), password) == "posted":
                    break

        def je(date, memo, lines, **kw):
            maker = priya if kw.get("entry_type") == "opening" else sam
            eid = core.create_entry(con, maker, ent, date, memo,
                                    [{"account": a, "debit": d, "credit": c} for a, d, c in lines], submit=True, **kw)
            post(alex_approves(eid) if maker is priya else eid)

        def alex_approves(eid):
            e = core.entry_row(con, eid)
            if core.approve_entry(con, alex, eid, core.confirm_phrase(e), password) == "posted":
                return None
            raise SystemExit("opening entry needs a second approver; lower the sample amounts")

        opening = core.create_entry(
            con, priya, ent, day(6, 1), "Opening balances",
            [{"account": "1000", "debit": "84000"}, {"account": "1500", "debit": "12500"},
             {"account": "2500", "credit": "40000"}, {"account": "3000", "credit": "56500"}],
            entry_type="opening", submit=True)
        alex_approves(opening)
        for name, kind in (("Northwind Tenants", "customer"), ("Harbor Retail", "customer"),
                           ("City Water", "vendor"), ("Apex Roofing", "vendor"), ("Summit Insurance", "vendor")):
            modules.create_party(con, sam, ent, kind, name)
        for back in range(5, 0, -1):
            eid = core.create_entry(con, sam, ent, day(back, 3), "Monthly service revenue",
                                    [{"account": "1000", "debit": str(18200 - back * 350)},
                                     {"account": "4000", "credit": str(18200 - back * 350)}],
                                    payee="Customers", submit=True)
            post(eid)
            eid = core.create_entry(con, sam, ent, day(back, 15), "Payroll",
                                    [{"account": "6300", "debit": "7400"}, {"account": "1000", "credit": "7400"}],
                                    payee="Payroll provider", submit=True)
            post(eid)

        def doc(kind, party, date, due, account, amount, number=""):
            did = modules.create_document(con, sam, ent, kind, party, date, due,
                                          [{"account": account, "amount": amount}], number)
            post(con.execute("SELECT entry_id FROM documents WHERE id=?", (did,)).fetchone()[0])
            return did

        def pay(kind, did, date, amount):
            pid = modules.record_payment(con, sam, ent, kind, did, date, amount, "1000")
            post(con.execute("SELECT entry_id FROM documents WHERE id=?", (pid,)).fetchone()[0])

        inv = doc("invoice", "Northwind Tenants", day(2, 5), day(1, 5), "4000", "6400")
        pay("receipt", inv, day(1, 8), "4000")
        doc("invoice", "Harbor Retail", day(1, 2), day(1, 28), "4000", "2850")
        bill = doc("bill", "City Water", day(1, 6), day(1, 26), "6000", "2140.55", "CW-1182")
        pay("payment", bill, day(1, 24), "2140.55")
        doc("bill", "Apex Roofing", day(1, 12), day(0, 12), "6100", "8900", "AR-77")
        doc("bill", "Summit Insurance", day(0, 2), day(0, 28), "6200", "3212", "SI-5521")

        bank = modules.add_bank_account(con, priya, ent, "1000", "First National", "4821")
        first = day(1, 1)
        opening_balance = con.execute(
            "SELECT SUM(l.debit_cents-l.credit_cents) FROM lines l JOIN entries e ON e.id=l.entry_id"
            " JOIN accounts a ON a.id=l.account_id WHERE a.entity_id=? AND a.number='1000' AND e.status='posted'"
            " AND e.tx_date<?", (ent["id"], first)).fetchone()[0]
        rows = [(day(1, 3), "Customer deposits", 17850), (day(1, 8), "Northwind Tenants", 4000),
                (day(1, 15), "Payroll", -7400), (day(1, 24), "City Water", -2140.55),
                (day(1, 27), "Bank service fee", -35), (day(1, 28), "Interest earned", 112.40)]
        closing = opening_balance / 100 + sum(r[2] for r in rows)
        end = (dt.date(today.year, today.month, 1) - dt.timedelta(days=1)).isoformat()
        sid = modules.import_statement(con, sam, ent, bank, first, end, f"{opening_balance / 100:.2f}",
                                       f"{closing:.2f}", "Date,Description,Amount\n" +
                                       "\n".join(f"{d},{t},{a:.2f}" for d, t, a in rows))
        for ln in modules.reconciliation(con, ent, sid)["lines"]:
            if ln["candidates"]:
                modules.match_line(con, sam, ent, ln["id"], ln["candidates"][0]["id"])

        core.create_entry(con, bot, ent, today.isoformat(), "Accrue December professional fees",
                          [{"account": "6400", "debit": "1850"}, {"account": "2100", "credit": "1850"}],
                          payee="Accrual", submit=True)
        core.create_entry(con, sam, ent, today.isoformat(), "Roof replacement deposit",
                          [{"account": "1500", "debit": "24000"}, {"account": "1000", "credit": "24000"}],
                          payee="Apex Roofing", submit=True)
        return core.issue_token(con, bot["id"], "api", "demo")
