"""Two months (Oct and Nov 2026) of a made-up apartment property, driven through the web API.

Every name and figure is invented. The script keeps its own books on the side and checks the
app's reports against them. Run it to build a practice database:

    python tests/simulation.py <folder>
"""
import base64
import os
import sys
from collections import defaultdict
from pathlib import Path

PW = "test-only-password"
MONTHS = [("2026-10", "2026-10-31"), ("2026-11", "2026-11-30")]
RENTS = [1450, 1450, 1450, 1450, 1450, 1450, 1600, 1600, 1725, 1725, 1850, 1850]
NAMES = ["Alvarez", "Brooks", "Chen", "Dawson", "Ellis", "Fontaine", "Garza", "Huang", "Ibrahim", "Jensen",
         "Kowalski", "Lund"]


def c(amount) -> int:
    return round(float(amount) * 100)


def d(cents) -> str:
    return f"{cents / 100:.2f}"


class Sim:
    def __init__(self, web, others, folder=None):
        self.web, self.folder = others, folder
        self.books = defaultdict(int)          # account -> debit less credit, cents
        self.pl = defaultdict(int)             # (month, account) -> cents
        self.cash = []                         # dicts: account, book_date, bank_date, amount, desc, entry, payee
        self.opening_bank = {}
        self.findings = []

    # ---- talking to the app --------------------------------------------------------
    def call(self, who, method, path, body=None, expect=200):
        url = path if path.startswith("/api/") else "/api/e/oaks" + path
        client = self.web[who]
        r = client.get(url) if method == "get" else client.post(url, json=body or {})
        assert r.status_code == expect, f"{who} {method} {url} -> {r.status_code}: {r.text[:300]}"
        return r.json()

    def approve(self, entry_id, approvers=("priya", "kim")):
        for who in approvers:
            e = self.call(who, "get", f"/entries/{entry_id}")
            if e["status"] == "posted":
                return e
            out = self.call(who, "post", f"/entries/{entry_id}/approve",
                            {"confirm": e["rules"]["confirm_phrase"], "password": PW})
            if out["status"] == "posted":
                return self.call(who, "get", f"/entries/{entry_id}")
        raise AssertionError(f"entry {entry_id} did not post")

    def note(self, date, account, cents):
        self.books[account] += cents
        if account[0] in "4568":
            self.pl[(date[:7], account)] += cents

    def entry(self, date, memo, lines, payee="", who="sam", **extra):
        """lines: [(account, signed cents)], debit positive."""
        body = {"date": date, "memo": memo, "payee": payee, "submit": True, **extra, "lines": [
            {"account": a, ("debit" if v > 0 else "credit"): d(abs(v))} for a, v in lines]}
        return self.call(who, "post", "/entries", body)["id"]

    def post(self, date, memo, lines, payee="", **extra):
        eid = self.entry(date, memo, lines, payee, **extra)
        self.approve(eid)
        for a, v in lines:
            self.note(date, a, v)
        return eid

    def bank_move(self, account, book_date, bank_date, cents, desc, entry, payee=""):
        self.cash.append(dict(account=account, book_date=book_date, bank_date=bank_date, amount=cents,
                              desc=desc, entry=entry, payee=payee))

    def document(self, kind, party, date, due, account, amount, number="", attach=True):
        did = self.call("sam", "post", "/documents", {
            "kind": kind, "party": party, "date": date, "due_date": due, "number": number,
            "lines": [{"account": account, "amount": d(amount)}]})["id"]
        doc = next(x for x in self.call("sam", "get", f"/documents?kind={kind}") if x["id"] == did)
        if attach:
            self.call("sam", "post", f"/entries/{doc['entry_id']}/files/add", {
                "name": f"{kind}-{number or doc['number']}.txt",
                "data": base64.b64encode(f"SAMPLE {kind} {party} {d(amount)}".encode()).decode()})
        self.approve(doc["entry_id"])
        control, sign = ("1200", 1) if kind == "invoice" else ("2000", -1)
        self.note(date, control, sign * amount)
        self.note(date, account, -sign * amount)
        return doc

    def pay(self, kind, doc, date, amount, bank_date, desc):
        pay_kind = "receipt" if kind == "invoice" else "payment"
        pid = self.call("sam", "post", "/payments", {
            "kind": pay_kind, "document_id": doc["id"], "date": date, "amount": d(amount), "bank_account": "1000"})["id"]
        assert pid
        rows = self.call("priya", "get", "/entries?status=pending")
        eid = max(r["id"] for r in rows if r["entry_type"] == pay_kind)
        self.approve(eid)
        sign = 1 if kind == "invoice" else -1
        self.note(date, "1000", sign * amount)
        self.note(date, "1200" if kind == "invoice" else "2000", -sign * amount)
        self.bank_move("1000", date, bank_date, sign * amount, desc, eid, doc["party"])

    # ---- setup -----------------------------------------------------------------------
    def setup(self):
        self.call("alex", "post", "/api/entities", {"code": "oaks", "name": "Sample Oaks Apartments LLC"})
        for number, name, kind, subtype in (("1010", "Security Deposit Cash", "asset", "bank"),
                                            ("2200", "Security Deposits Held", "liability", "current_liability"),
                                            ("6600", "Management Fees", "expense", "operating_expense"),
                                            ("6700", "Landscaping", "expense", "operating_expense"),
                                            ("6800", "Bank Charges", "expense", "operating_expense")):
            self.call("priya", "post", "/accounts", {"number": number, "name": name, "type": kind, "subtype": subtype})
        for i, name in enumerate(NAMES):
            self.call("sam", "post", "/parties", {"kind": "customer", "name": f"Unit {101 + i} {name}"})
        for name in ("Metro Water", "Lone Power", "Greenway Landscaping", "Apex Roofing", "Summit Insurance",
                     "Keystone Management"):
            self.call("sam", "post", "/parties", {"kind": "vendor", "name": name})
        self.bank = {}
        for account, mask in (("1000", "4821"), ("1010", "9930")):
            self.bank[account] = self.call("priya", "post", "/bank-accounts", {
                "account": account, "institution": "Sample National", "mask": mask})["id"]
        opening = [("1000", c(150000)), ("1010", c(18500)), ("1300", c(14400)), ("1500", c(4200000)),
                   ("2200", -c(18500)), ("2500", -c(3100000)), ("3000", -c(1264400))]
        eid = self.entry("2026-09-30", "Opening balances", opening, who="priya", opening=True)
        first = self.call("alex", "get", f"/entries/{eid}")
        assert first["rules"]["approvals_required"] == 2
        self.approve(eid, ("alex", "kim"))
        for a, v in opening:
            self.note("2026-09-30", a, v)
        self.opening_bank = {"1000": c(150000), "1010": c(18500)}
        for contains, account in (("service fee", "6800"), ("interest paid", "4900")):
            self.call("sam", "post", "/rules", {"contains": contains, "account": account})
        self.call("priya", "post", "/budget", {"year": "2026", "csv":
                  "4000,228000\n6000,30000\n6300,108000\n6600,9000\n6700,7200\n6500,120000\n8000,186000"})
        for name, memo, lines, reverse in (
                ("Depreciation", "Monthly depreciation", [("6500", c(10500)), ("1590", -c(10500))], False),
                ("Insurance", "Insurance amortization", [("6200", c(1200)), ("1300", -c(1200))], False),
                ("Utility accrual", "Accrue unbilled utilities", [("6000", c(900)), ("2100", -c(900))], True)):
            self.call("sam", "post", "/schedules", {
                "name": name, "memo": memo, "frequency": "monthly", "start_date": "2026-10-31", "reverse": reverse,
                "lines": [{"account": a, ("debit" if v > 0 else "credit"): d(abs(v))} for a, v in lines]})
        out = self.call("sam", "post", "/schedules/run")
        assert len(out["created"]) == 6 and not out["problems"], out
        self.recurring = out["created"]

    # ---- a month ----------------------------------------------------------------------
    def month(self, m, end):
        n = int(m[5:])
        day = lambda x: f"{m}-{x:02d}"
        following = f"2026-{n + 1:02d}"
        # rent
        invoices = [self.document("invoice", f"Unit {101 + i} {NAMES[i]}", day(1), day(5), "4000", c(rent),
                                  attach=False) for i, rent in enumerate(RENTS)]
        if n == 11:  # the October late payer catches up
            self.pay("invoice", self.late, day(3), c(RENTS[8]), day(4), "DEPOSIT Unit 109 Ibrahim")
        for i, inv in enumerate(invoices):
            amount, name = c(RENTS[i]), f"Unit {101 + i} {NAMES[i]}"
            if i == 8 and n == 10:
                self.late = inv
                continue
            if i == 11:
                continue  # never pays
            if i == 10:  # partial
                self.pay("invoice", inv, day(6), c(1000), day(7), f"DEPOSIT {name}")
                continue
            paid_on = 2 + i % 3
            self.pay("invoice", inv, day(paid_on), amount, day(paid_on + 1), f"DEPOSIT {name}")
            if paid_on == 2:
                self.cash[-1]["batch"] = "LOCKBOX DEPOSIT"  # banked together, one line on the statement
        # concession credit on the resident who has not paid
        out = self.call("sam", "post", "/credits", {"kind": "invoice", "document_id": invoices[11]["id"],
                        "date": day(8), "amount": "150.00", "account": "4000", "memo": "Move-in concession"})
        self.approve(out["id"])
        self.note(day(8), "4000", c(150))
        self.note(day(8), "1200", -c(150))
        # vendor bills and checks
        for party, account, amount, number, billed, paid, cleared in (
                ("Metro Water", "6000", c(2140.55), "MW", 6, 18, day(22)),
                ("Lone Power", "6000", c(1876.20), "LP", 7, 19, day(21)),
                ("Greenway Landscaping", "6700", c(600), "GL", 10, 20, day(27)),
                ("Keystone Management", "6600", c(742.50), "KM", 12, 28, f"{following}-03"),  # outstanding
                ("Apex Roofing", "6100", c(8900), "AR", 15, None, None),                       # unpaid
        ):
            bill = self.document("bill", party, day(billed), day(28), account, amount, f"{number}-{n}01")
            if paid:
                self.pay("bill", bill, day(paid), amount, cleared, f"CHECK {party}")
        # payroll, mortgage, deposits
        for when in (15, end[-2:]):
            when = int(when)
            eid = self.post(day(when), "Payroll", [("6300", c(4350)), ("1000", -c(4350))], "Sample Payroll Co")
            self.bank_move("1000", day(when), day(when) if when == 15 else f"{following}-01", -c(4350),
                           "ACH Sample Payroll Co", eid, "Sample Payroll Co")
        eid = self.post(day(1), "Mortgage payment", [("8000", c(15500)), ("2500", c(4200)), ("1000", -c(19700))],
                        "Sample Lender")
        self.bank_move("1000", day(1), day(2), -c(19700), "ACH Sample Lender", eid, "Sample Lender")
        eid = self.post(day(9), "Security deposit received", [("1010", c(1500)), ("2200", -c(1500))], "New resident")
        self.bank_move("1010", day(9), day(9), c(1500), "DEPOSIT New resident", eid, "New resident")
        # a mistake that gets rejected, then fixed
        wrong = self.entry(day(16), "Pool supplies", [("6100", c(4850)), ("1000", -c(4850))], "Pool Co")
        self.call("priya", "post", f"/entries/{wrong}/reject", {"reason": "Receipt says 485.00"})
        self.call("sam", "post", f"/entries/{wrong}/void")
        eid = self.post(day(16), "Pool supplies", [("6100", c(485)), ("1000", -c(485))], "Pool Co")
        self.bank_move("1000", day(16), day(17), -c(485), "CARD Pool Co", eid, "Pool Co")
        # a posted mistake, reversed
        wrong = self.post(day(23), "Entered twice by mistake", [("6400", c(375)), ("2100", -c(375))])
        rev = self.call("sam", "post", f"/entries/{wrong}/reverse", {"date": day(24), "reason": "duplicate"})["id"]
        self.approve(rev)
        self.note(day(24), "6400", -c(375))
        self.note(day(24), "2100", c(375))
        # bank-only items, coded from the statement
        self.cash += [dict(account="1000", book_date=None, bank_date=day(28), amount=-c(35),
                           desc="Monthly service fee", entry=None, payee="", code="6800"),
                      dict(account="1000", book_date=None, bank_date=day(29), amount=c(61.14),
                           desc="Interest paid", entry=None, payee="", code="4900"),
                      dict(account="1010", book_date=None, bank_date=day(29), amount=c(7.71),
                           desc="Interest paid", entry=None, payee="", code="4900")]

    def reconcile(self, m, end):
        # this month's recurring entries post before the reconciliation
        for eid in self.recurring:
            e = self.call("priya", "get", f"/entries/{eid}")
            if e["tx_date"][:7] == m and e["status"] == "pending":
                self.approve(eid)
                for ln in e["lines"]:
                    self.note(e["tx_date"], ln["number"], ln["debit_cents"] - ln["credit_cents"])
        for account, bank_id in self.bank.items():
            lines = sorted((x for x in self.cash if x["account"] == account and x["bank_date"][:7] == m),
                           key=lambda x: x["bank_date"])
            lines = self.bank_lines(lines)
            opening = self.opening_bank[account]
            closing = opening + sum(x["amount"] for x in lines)
            csv = "Date,Description,Amount\n" + "\n".join(
                f"{x['bank_date']},{x['desc']},{d(x['amount'])}" for x in lines) + "\n"
            if self.folder:
                Path(self.folder, f"bank-{account}-{m}.csv").write_text(
                    csv + "", encoding="utf-8", newline="\n")
                Path(self.folder, "balances.txt").open("a").write(
                    f"bank-{account}-{m}.csv  opening {d(opening)}  closing {d(closing)}\n")
            sid = self.call("sam", "post", "/statements", {
                "bank_account_id": bank_id, "period_start": f"{m}-01", "period_end": end,
                "opening": d(opening), "closing": d(closing), "csv": csv})["id"]
            self.opening_bank[account] = closing
            self.call("sam", "post", f"/statements/{sid}/apply-rules")
            todo = list(lines)
            for row in self.call("sam", "get", f"/statements/{sid}")["lines"]:
                item = next(x for x in todo if x["bank_date"] == row["tx_date"] and x["desc"] == row["description"]
                            and x["amount"] == row["amount_cents"])
                todo.remove(item)
                if item.get("code"):
                    assert row["matches"], f"rule did not code {row['description']}"
                    self.approve(row["matches"][0]["entry_id"])
                    self.note(row["tx_date"], account, item["amount"])
                    self.note(row["tx_date"], item["code"], -item["amount"])
                elif not row["matches"]:
                    if len(item["entries"]) == 1:
                        offered = [x["id"] for x in row["candidates"]]
                        if item["entries"][0] not in offered:
                            self.findings.append(f"{row['description']} {d(item['amount'])}: right entry not offered")
                    self.call("sam", "post", f"/statement-lines/{row['id']}/match", {"entry_id": item["entries"]})
            r = self.call("priya", "get", f"/statements/{sid}")
            waiting = sum(x["amount"] for x in self.cash
                          if x["account"] == account and x["book_date"] and x["book_date"] <= end < x["bank_date"])
            assert r["outstanding_cents"] == waiting, (m, account, r["outstanding_cents"], waiting, r["outstanding"])
            assert r["difference_cents"] == 0 and not r["uncleared"], (m, account, r["difference_cents"])
            assert r["book_cents"] == closing + waiting
            self.call("priya", "post", f"/statements/{sid}/close")

    def check(self, m, end):
        report = lambda name, q="": self.call("priya", "get", f"/reports/{name}?{q}")

        def ok(r):
            assert all(x["ok"] for x in r["checks"]), (r["title"], r["checks"])
            return r

        tb = ok(report("trial_balance", f"as_of={end}"))
        theirs = {r["account"]: (r["debit"] or 0) - (r["credit"] or 0) for r in tb["rows"] if r.get("account")}
        ours = {a: v for a, v in self.books.items() if v}
        # Entries dated after this month end are not in it.
        later = defaultdict(int)
        for e in self.call("priya", "get", "/entries?status=posted"):
            if e["tx_date"] > end:
                for ln in self.call("priya", "get", f"/entries/{e['id']}")["lines"]:
                    later[ln["number"]] += ln["debit_cents"] - ln["credit_cents"]
        ours = {a: self.books[a] - later[a] for a in set(self.books) | set(later) if self.books[a] - later[a]}
        assert theirs == ours, {a: (theirs.get(a), ours.get(a)) for a in set(theirs) | set(ours)
                                if theirs.get(a) != ours.get(a)}
        income = ok(report("income_statement", f"start={m}-01&end={end}"))
        net = next(r["v0"] for r in income["rows"] if r["name"] == "Net income")
        assert net == -sum(v for (month, _), v in self.pl.items() if month == m), (m, net)
        for name, account, sign in (("ar_aging", "1200", 1), ("ap_aging", "2000", -1)):
            r = ok(report(name, f"as_of={end}"))
            assert r["rows"][-1]["total"] == sign * ours.get(account, 0), (name, r["rows"][-1])
        ok(report("balance_sheet", f"as_of={end}"))
        ok(report("cash_flow", f"start={m}-01&end={end}"))
        ok(report("general_ledger", f"start={m}-01&end={end}"))
        ok(report("journal", f"start={m}-01&end={end}"))
        ok(report("audit_trail"))
        for name in ("monthly_income", "budget_vs_actual", "combined_balance_sheet", "unposted"):
            report(name)
        for fmt in ("csv", "xlsx", "pdf"):
            r = self.web["priya"].get(f"/api/e/oaks/reports/balance_sheet?format={fmt}&as_of={end}")
            assert r.status_code == 200 and len(r.content) > 100, fmt
        return net

    @staticmethod
    def bank_lines(items):
        """What the bank shows: items banked together come through as one line."""
        out, batches = [], {}
        for x in items:
            if not x.get("batch"):
                out.append({**x, "entries": [x.get("entry")]})
                continue
            key = (x["bank_date"], x["batch"])
            if key not in batches:
                batches[key] = dict(bank_date=x["bank_date"], desc=x["batch"], amount=0, entries=[])
                out.append(batches[key])
            batches[key]["amount"] += x["amount"]
            batches[key]["entries"].append(x["entry"])
        return sorted(out, key=lambda x: x["bank_date"])

    def december(self):
        """Partial December, with its bank file written out but not imported, to try by hand."""
        first = lambda x: f"2026-12-{x:02d}"
        for i, rent in enumerate(RENTS[:8]):
            name = f"Unit {101 + i} {NAMES[i]}"
            inv = self.document("invoice", name, first(1), first(5), "4000", c(rent), attach=False)
            self.pay("invoice", inv, first(2 + i % 3), c(rent), first(3 + i % 3), f"DEPOSIT {name}")
            if i % 3 == 0:
                self.cash[-1]["batch"] = "LOCKBOX DEPOSIT"
        lines = sorted((x for x in self.cash if x["account"] == "1000" and "2026-12-01" <= x["bank_date"] <= "2026-12-18"),
                       key=lambda x: x["bank_date"])
        lines = self.bank_lines(lines) + [dict(bank_date=first(18), desc="Monthly service fee", amount=-c(35))]
        opening = self.opening_bank["1000"]
        closing = opening + sum(x["amount"] for x in lines)
        Path(self.folder, "bank-1000-2026-12.csv").write_text("Date,Description,Amount\n" + "".join(
            f"{x['bank_date']},{x['desc']},{d(x['amount'])}\n" for x in lines), encoding="utf-8", newline="\n")
        Path(self.folder, "balances.txt").open("a").write(
            f"bank-1000-2026-12.csv  opening {d(opening)}  closing {d(closing)}  period 2026-12-01 to 2026-12-18\n")

    def run(self):
        self.setup()
        nets = {}
        for m, end in MONTHS:
            self.month(m, end)
            self.reconcile(m, end)
            self.check(m, end)
            left = [e for e in self.call("priya", "get", "/entries?status=pending") if e["tx_date"] <= end]
            for e in left:  # automatic reversals dated inside the month
                full = self.approve(e["id"])
                for ln in full["lines"]:
                    self.note(full["tx_date"], ln["number"], ln["debit_cents"] - ln["credit_cents"])
            nets[m] = self.check(m, end)
            self.call("priya", "post", "/periods/close", {"month": m})
            self.call("sam", "post", "/entries", {"date": end, "memo": "late", "lines": [
                {"account": "6000", "debit": "1"}, {"account": "1000", "credit": "1"}]}, expect=400)
        counts = self.call("priya", "get", "/entries")
        return {"net_income": nets, "entries": len(counts), "bank_lines": len(self.cash), "findings": self.findings}


def simulate(folder=None, december=False):
    """Needs BOOKS_DB pointing at a new database and BOOKS_HOSTS including testserver."""
    from fastapi.testclient import TestClient

    from books import core, db
    from books.api import create_app

    app = create_app()
    with db.session(True) as con:
        assert not con.execute("SELECT 1 FROM users").fetchone(), "use a new, empty database"
        core.create_user(con, None, "alex", "Alex Admin", "admin", password=PW)
        alex = dict(con.execute("SELECT * FROM users").fetchone())
        for name, full, role in (("priya", "Priya Approver", "approver"), ("kim", "Kim Controller", "approver"),
                                 ("sam", "Sam Preparer", "preparer")):
            core.create_user(con, alex, name, full, role, password=PW)
    clients = {}
    for name in ("alex", "priya", "kim", "sam"):
        client = TestClient(app, headers={"X-Books": "1"})
        assert client.post("/api/login", json={"username": name, "password": PW}).status_code == 200
        clients[name] = client
    sim = Sim(None, clients, folder)
    result = sim.run()
    if december:
        sim.december()
    return result


if __name__ == "__main__":
    target = Path(sys.argv[1]).resolve()
    target.mkdir(parents=True, exist_ok=True)
    if (target / "books.db").exists():
        raise SystemExit(f"{target / 'books.db'} already exists; choose a new folder")
    os.environ["BOOKS_DB"] = str(target / "books.db")
    os.environ["BOOKS_HOSTS"] = "testserver"
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    print(simulate(target, december=True))
