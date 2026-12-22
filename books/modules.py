"""Sales, purchases and banking. Every money movement becomes a journal entry
that needs the same approval as a manual one; subledgers only count posted ones."""
import csv
import datetime as dt
import io

from . import core
from .core import BooksError, audit, cents, date, money, require, require_human

PARTY = {"invoice": "customer", "receipt": "customer", "bill": "vendor", "payment": "vendor"}


def _control(con, ent, subtype) -> str:
    row = con.execute("SELECT number FROM accounts WHERE entity_id=? AND subtype=? AND active=1 ORDER BY number",
                      (ent["id"], subtype)).fetchone()
    if not row:
        raise BooksError(f"the chart of accounts has no active {subtype.replace('_', ' ')} account")
    return row["number"]


# ---- parties ------------------------------------------------------------------
def create_party(con, actor, ent, kind, name, email="") -> int:
    require(actor, "preparer")
    name = (name or "").strip()
    if kind not in ("customer", "vendor") or not name:
        raise BooksError("give a kind (customer or vendor) and a name")
    if con.execute("SELECT 1 FROM parties WHERE entity_id=? AND kind=? AND lower(name)=lower(?)",
                   (ent["id"], kind, name)).fetchone():
        raise BooksError(f"that {kind} already exists")
    pid = con.execute("INSERT INTO parties(entity_id,kind,name,email) VALUES(?,?,?,?)",
                      (ent["id"], kind, name, email or "")).lastrowid
    audit(con, actor, ent["id"], f"{kind}.create", f"{kind}:{name}")
    return pid


def list_parties(con, ent, kind) -> list[dict]:
    return [dict(r) for r in con.execute(
        "SELECT id,name,email FROM parties WHERE entity_id=? AND kind=? ORDER BY name", (ent["id"], kind))]


def _party(con, ent, kind, ref) -> dict:
    row = con.execute("SELECT * FROM parties WHERE entity_id=? AND kind=? AND (id=? OR lower(name)=lower(?))",
                      (ent["id"], kind, ref, str(ref))).fetchone()
    if not row:
        raise BooksError(f"unknown {kind}: {ref}", 404)
    return dict(row)


# ---- invoices and bills -------------------------------------------------------
def create_document(con, actor, ent, kind, party, doc_date, due_date, lines, number="", memo="", submit=True) -> int:
    """kind 'invoice' or 'bill'; lines are [{account, amount, memo}]."""
    if kind not in ("invoice", "bill"):
        raise BooksError("kind must be invoice or bill")
    p = _party(con, ent, PARTY[kind], party)
    date(doc_date)
    if date(due_date or doc_date, "due date") < doc_date:
        raise BooksError("the due date is before the document date")
    number = (number or "").strip()
    if kind == "bill":
        if not number:
            raise BooksError("enter the vendor's invoice number")
        if _live_document(con, ent, kind, p["id"], number):
            raise BooksError(f"bill {number} from {p['name']} is already entered")
    elif number and _live_document(con, ent, kind, None, number):
        raise BooksError(f"invoice number {number} is already used")
    if not lines:
        raise BooksError("add at least one line")
    body, total = [], 0
    for i, ln in enumerate(lines, 1):
        amount = cents(ln.get("amount"), f"line {i} amount")
        if amount <= 0:
            raise BooksError(f"line {i}: amount must be positive")
        total += amount
        side = "credit" if kind == "invoice" else "debit"
        body.append({"account": ln.get("account"), side: amount / 100, "memo": ln.get("memo", "")})
    control = _control(con, ent, "accounts_receivable" if kind == "invoice" else "accounts_payable")
    body.insert(0, {"account": control, ("debit" if kind == "invoice" else "credit"): total / 100})
    entry_id = core.create_entry(con, actor, ent, doc_date, memo or f"{kind.title()} for {p['name']}", body,
                                 payee=p["name"], entry_type=kind, allow_control=True, submit=submit)
    if not number:
        number = "INV-" + core.entry_row(con, entry_id)["doc_num"]
    return con.execute(
        "INSERT INTO documents(entity_id,kind,party_id,number,doc_date,due_date,total_cents,entry_id)"
        " VALUES(?,?,?,?,?,?,?,?)",
        (ent["id"], kind, p["id"], number, doc_date, due_date or doc_date, total, entry_id)).lastrowid


def _live_document(con, ent, kind, party_id, number):
    sql = ("SELECT 1 FROM documents d JOIN entries e ON e.id=d.entry_id WHERE d.entity_id=? AND d.kind=?"
           " AND lower(d.number)=lower(?) AND e.status<>'void' AND e.reversed_by IS NULL")
    args = [ent["id"], kind, number]
    if party_id:
        sql += " AND d.party_id=?"
        args.append(party_id)
    return con.execute(sql, args).fetchone()


def documents(con, ent, kind, as_of=None, open_only=False) -> list[dict]:
    """Invoices or bills with their balance as of a date (posted activity only when as_of is given)."""
    pay_kind = "receipt" if kind == "invoice" else "payment"
    out = []
    for r in con.execute(
            "SELECT d.*, p.name AS party, e.status, e.reversed_by, e.doc_num AS entry_num, r.tx_date AS rev_date,"
            " r.status AS rev_status FROM documents d JOIN parties p ON p.id=d.party_id"
            " JOIN entries e ON e.id=d.entry_id LEFT JOIN entries r ON r.id=e.reversed_by"
            " WHERE d.entity_id=? AND d.kind=? ORDER BY d.doc_date, d.id", (ent["id"], kind)):
        d = dict(r)
        paid = con.execute(
            "SELECT COALESCE(SUM(a.amount_cents),0) FROM applications a JOIN documents pd ON pd.id=a.payment_id"
            " JOIN entries e ON e.id=pd.entry_id LEFT JOIN entries r ON r.id=e.reversed_by"
            " WHERE a.target_id=? AND pd.kind=? AND e.status='posted' AND e.tx_date<=?"
            " AND (e.reversed_by IS NULL OR r.tx_date>?)",
            (d["id"], pay_kind, as_of or "9999", as_of or "9999")).fetchone()[0]
        reversed_ = d["reversed_by"] and (not as_of or d["rev_date"] <= as_of)
        d["balance_cents"] = 0 if reversed_ or d["status"] == "void" else d["total_cents"] - paid
        d["state"] = ("void" if d["status"] == "void" else "reversed" if d["reversed_by"]
                      else d["status"] if d["status"] != "posted"
                      else "paid" if d["balance_cents"] == 0 else "open")
        if as_of and (d["status"] != "posted" or d["doc_date"] > as_of):
            continue
        if open_only and (d["state"] != "open" if not as_of else d["balance_cents"] == 0):
            continue
        out.append(d)
    return out


def _available(con, target_id) -> int:
    """Balance not yet claimed by any live payment, including ones awaiting approval."""
    total = con.execute("SELECT total_cents FROM documents WHERE id=?", (target_id,)).fetchone()[0]
    used = con.execute("SELECT COALESCE(SUM(a.amount_cents),0) FROM applications a"
                       " JOIN documents p ON p.id=a.payment_id JOIN entries e ON e.id=p.entry_id"
                       " WHERE a.target_id=? AND e.status<>'void' AND e.reversed_by IS NULL", (target_id,)).fetchone()[0]
    return total - used


def _check_not_reversing(con, document) -> None:
    if con.execute("SELECT 1 FROM entries WHERE reversal_of=? AND status<>'void'", (document["entry_id"],)).fetchone():
        raise BooksError("a reversal of that document is waiting; approve or void it first", 409)


def _control_of(con, entry_id) -> str:
    """The receivable or payable account the document itself used."""
    return con.execute("SELECT a.number FROM lines l JOIN accounts a ON a.id=l.account_id WHERE l.entry_id=?"
                       " AND a.subtype IN ('accounts_receivable','accounts_payable') ORDER BY l.id",
                       (entry_id,)).fetchone()[0]


def record_payment(con, actor, ent, kind, document_id, pay_date, amount, bank_account, number="", submit=True) -> int:
    """kind 'receipt' pays an invoice, 'payment' pays a bill."""
    if kind not in ("receipt", "payment"):
        raise BooksError("kind must be receipt or payment")
    target_kind = "invoice" if kind == "receipt" else "bill"
    t = con.execute("SELECT d.*, p.name AS party, e.status, e.reversed_by FROM documents d"
                    " JOIN parties p ON p.id=d.party_id JOIN entries e ON e.id=d.entry_id"
                    " WHERE d.id=? AND d.entity_id=? AND d.kind=?", (document_id, ent["id"], target_kind)).fetchone()
    if not t or t["status"] != "posted" or t["reversed_by"]:
        raise BooksError(f"that {target_kind} is not posted and open")
    _check_not_reversing(con, t)
    date(pay_date)
    if pay_date < t["doc_date"]:
        raise BooksError(f"the payment is dated before the {target_kind}")
    amt = cents(amount)
    avail = _available(con, t["id"])
    if amt <= 0 or amt > avail:
        raise BooksError(f"amount must be between $0.01 and the unclaimed balance of {money(avail)}")
    bank = core.account(con, ent, bank_account)
    if bank["subtype"] != "bank":
        raise BooksError("choose a bank account")
    control = _control_of(con, t["entry_id"])
    dr, cr = (bank["number"], control) if kind == "receipt" else (control, bank["number"])
    entry_id = core.create_entry(
        con, actor, ent, pay_date, f"Payment of {target_kind} {t['number']}",
        [{"account": dr, "debit": amt / 100}, {"account": cr, "credit": amt / 100}],
        payee=t["party"], entry_type=kind, allow_control=True, submit=submit)
    pid = con.execute(
        "INSERT INTO documents(entity_id,kind,party_id,number,doc_date,total_cents,entry_id) VALUES(?,?,?,?,?,?,?)",
        (ent["id"], kind, t["party_id"], number or "", pay_date, amt, entry_id)).lastrowid
    con.execute("INSERT INTO applications VALUES(?,?,?)", (pid, t["id"], amt))
    return pid


# ---- banking ------------------------------------------------------------------
def add_bank_account(con, actor, ent, account_ref, institution, mask="") -> int:
    require(actor, "approver")
    require_human(actor, "adding a bank account")
    a = core.account(con, ent, account_ref)
    if a["subtype"] != "bank":
        raise BooksError("that account is not a bank-type account")
    if con.execute("SELECT 1 FROM bank_accounts WHERE account_id=?", (a["id"],)).fetchone():
        raise BooksError("that account is already set up for banking")
    bid = con.execute("INSERT INTO bank_accounts(entity_id,account_id,institution,mask) VALUES(?,?,?,?)",
                      (ent["id"], a["id"], (institution or "").strip(), (mask or "")[-4:])).lastrowid
    audit(con, actor, ent["id"], "bank.create", f"account:{a['number']}", institution=institution)
    return bid


def bank_accounts(con, ent) -> list[dict]:
    return [dict(r) for r in con.execute(
        "SELECT b.id,b.institution,b.mask,a.number,a.name,"
        " COALESCE((SELECT SUM(l.debit_cents-l.credit_cents) FROM lines l JOIN entries e ON e.id=l.entry_id"
        "   WHERE l.account_id=a.id AND e.status='posted'),0) AS balance_cents"
        " FROM bank_accounts b JOIN accounts a ON a.id=b.account_id WHERE b.entity_id=? ORDER BY a.number",
        (ent["id"],))]


def _bank(con, ent, bank_id) -> dict:
    row = con.execute("SELECT b.*, a.number, a.name FROM bank_accounts b JOIN accounts a ON a.id=b.account_id"
                      " WHERE b.id=? AND b.entity_id=?", (bank_id, ent["id"])).fetchone()
    if not row:
        raise BooksError("unknown bank account", 404)
    return dict(row)


def import_statement(con, actor, ent, bank_id, period_start, period_end, opening, closing, csv_text) -> int:
    """CSV with Date, Description, Amount columns. Imports only if it ties out exactly."""
    require(actor, "preparer")
    b = _bank(con, ent, bank_id)
    date(period_start, "period start")
    date(period_end, "period end")
    if period_end < period_start:
        raise BooksError("the period ends before it starts")
    opening_c, closing_c = cents(opening, "opening balance"), cents(closing, "closing balance")
    reader = csv.DictReader(io.StringIO((csv_text or "").lstrip("\ufeff").strip()))
    fields = {(f or "").strip().lower(): f for f in reader.fieldnames or []}
    if not {"date", "description", "amount"} <= set(fields):
        raise BooksError("the CSV needs Date, Description and Amount columns")
    rows = []
    for i, r in enumerate(reader, 2):
        d = date((r[fields["date"]] or "").strip(), f"row {i} date")
        if not period_start <= d <= period_end:
            raise BooksError(f"row {i}: {d} is outside the statement period")
        rows.append((d, (r[fields["description"]] or "").strip()[:200],
                     cents(r[fields["amount"]], f"row {i} amount")))
    if not rows or len(rows) > 5000:
        raise BooksError("the CSV must have 1 to 5,000 rows")
    diff = opening_c + sum(x[2] for x in rows) - closing_c
    if diff:
        raise BooksError(f"does not tie out: opening plus activity differs from closing by {money(diff)}")
    if con.execute("SELECT 1 FROM statements WHERE bank_account_id=? AND period_start<=? AND period_end>=?",
                   (bank_id, period_end, period_start)).fetchone():
        raise BooksError("a statement already covers some of these dates")
    prior = con.execute("SELECT closing_cents, period_end FROM statements WHERE bank_account_id=? AND period_end<?"
                        " ORDER BY period_end DESC", (bank_id, period_start)).fetchone()
    if prior and prior["closing_cents"] != opening_c:
        raise BooksError(f"opening balance should equal the prior closing balance, {money(prior['closing_cents'])}")
    sid = con.execute(
        "INSERT INTO statements(bank_account_id,period_start,period_end,opening_cents,closing_cents,"
        "imported_by,imported_at) VALUES(?,?,?,?,?,?,?)",
        (bank_id, period_start, period_end, opening_c, closing_c, actor["id"], core.now())).lastrowid
    con.executemany("INSERT INTO statement_lines(statement_id,tx_date,description,amount_cents) VALUES(?,?,?,?)",
                    [(sid, *x) for x in rows])
    audit(con, actor, ent["id"], "statement.import", f"statement:{sid}", account=b["number"], lines=len(rows),
          opening=opening_c, closing=closing_c)
    return sid


def statements(con, ent) -> list[dict]:
    return [dict(r) for r in con.execute(
        "SELECT s.id,s.bank_account_id,s.period_start,s.period_end,s.opening_cents,s.closing_cents,s.reconciled_at,"
        " a.name AS account, COUNT(l.id) AS line_count, SUM(l.id IS NOT NULL AND NOT EXISTS(SELECT 1 FROM statement_matches m WHERE m.line_id=l.id)) AS unmatched"
        " FROM statements s JOIN bank_accounts b ON b.id=s.bank_account_id JOIN accounts a ON a.id=b.account_id"
        " LEFT JOIN statement_lines l ON l.statement_id=s.id WHERE b.entity_id=? GROUP BY s.id"
        " ORDER BY s.period_end DESC", (ent["id"],))]


def _statement(con, ent, statement_id) -> dict:
    row = con.execute("SELECT s.*, b.account_id, a.name AS account, a.number FROM statements s"
                      " JOIN bank_accounts b ON b.id=s.bank_account_id JOIN accounts a ON a.id=b.account_id"
                      " WHERE s.id=? AND b.entity_id=?", (statement_id, ent["id"])).fetchone()
    if not row:
        raise BooksError("unknown statement", 404)
    return dict(row)


def _unclaimed(con, account_id, through="9999-12-31", keep_line=0) -> list[dict]:
    """Entries moving this bank account that no statement line has claimed (keep_line's own count as free)."""
    return [dict(r) for r in con.execute(
        "SELECT e.id,e.doc_num,e.tx_date,e.payee,e.memo,e.status,e.reversed_by,e.reversal_of,"
        " SUM(l.debit_cents-l.credit_cents) AS amount_cents FROM entries e JOIN lines l ON l.entry_id=e.id"
        " WHERE l.account_id=? AND e.status IN ('posted','pending') AND e.tx_date<=? AND e.entry_type<>'opening'"
        " AND e.id NOT IN (SELECT m.entry_id FROM statement_matches m JOIN statement_lines s ON s.id=m.line_id"
        "   JOIN statements st ON st.id=s.statement_id JOIN bank_accounts b ON b.id=st.bank_account_id"
        "   WHERE b.account_id=l.account_id AND s.id<>?)"
        " GROUP BY e.id ORDER BY e.tx_date,e.id", (account_id, through, keep_line))]


def _candidates(open_entries, amount, near, description) -> list[dict]:
    """Single entries with exactly this amount: payee named on the bank line first, then nearest date.
    Reversed pairs stay matchable (a bounced deposit has two bank lines) but are offered last."""
    text, day = description.lower(), dt.date.fromisoformat(near)
    return sorted((e for e in open_entries if e["amount_cents"] == amount), key=lambda e: (
        bool(e["reversed_by"] or e["reversal_of"]), not (e["payee"] and e["payee"].lower() in text),
        abs((dt.date.fromisoformat(e["tx_date"]) - day).days), e["id"]))


def _matches(con, statement_id) -> dict:
    out = {}
    for r in con.execute(
            "SELECT m.line_id, e.id AS entry_id, e.doc_num, e.tx_date, e.payee, e.status,"
            " (SELECT SUM(l.debit_cents-l.credit_cents) FROM lines l WHERE l.entry_id=e.id AND l.account_id=b.account_id)"
            " AS amount_cents FROM statement_matches m JOIN statement_lines s ON s.id=m.line_id"
            " JOIN statements st ON st.id=s.statement_id JOIN bank_accounts b ON b.id=st.bank_account_id"
            " JOIN entries e ON e.id=m.entry_id WHERE s.statement_id=? ORDER BY e.tx_date,e.id", (statement_id,)):
        out.setdefault(r["line_id"], []).append(dict(r))
    return out


def reconciliation(con, ent, statement_id) -> dict:
    s = _statement(con, ent, statement_id)
    lines, matched = [], _matches(con, statement_id)
    open_entries = [] if s["reconciled_at"] else _unclaimed(con, s["account_id"], s["period_end"])
    for r in con.execute("SELECT id,tx_date,description,amount_cents FROM statement_lines WHERE statement_id=?"
                         " ORDER BY tx_date,id", (statement_id,)):
        d = dict(r)
        d["matches"] = matched.get(d["id"], [])
        d["cleared"] = not d["amount_cents"] or (
            bool(d["matches"]) and all(m["status"] == "posted" for m in d["matches"])
            and sum(m["amount_cents"] for m in d["matches"]) == d["amount_cents"])
        d["candidates"] = [] if d["matches"] else _candidates(
            open_entries, d["amount_cents"], d["tx_date"], d["description"])
        lines.append(d)
    gl = con.execute("SELECT COALESCE(SUM(l.debit_cents-l.credit_cents),0) FROM lines l JOIN entries e"
                     " ON e.id=l.entry_id WHERE l.account_id=? AND e.status='posted' AND e.tx_date<=?",
                     (s["account_id"], s["period_end"])).fetchone()[0]
    # Outstanding: posted bank activity that no statement through this period has shown.
    # Activity before the first imported statement is taken to be inside its opening balance;
    # if it is not, the difference below shows it and the reconciliation cannot close.
    first = con.execute("SELECT MIN(period_start) FROM statements WHERE bank_account_id=?",
                        (s["bank_account_id"],)).fetchone()[0]
    shown = {r[0] for r in con.execute(
        "SELECT m.entry_id FROM statement_matches m JOIN statement_lines sl ON sl.id=m.line_id"
        " JOIN statements st ON st.id=sl.statement_id WHERE st.bank_account_id=? AND st.period_end<=?",
        (s["bank_account_id"], s["period_end"]))}
    waiting = {r["id"]: dict(r) for r in con.execute(
        "SELECT e.id,e.doc_num,e.tx_date,e.payee,e.memo,e.reversal_of,SUM(l.debit_cents-l.credit_cents) AS amount_cents"
        " FROM entries e JOIN lines l ON l.entry_id=e.id WHERE l.account_id=? AND e.status='posted'"
        " AND e.tx_date BETWEEN ? AND ? AND e.entry_type<>'opening' GROUP BY e.id ORDER BY e.tx_date",
        (s["account_id"], first, s["period_end"])) if r["id"] not in shown}
    # An entry and its reversal that the bank never saw cancel out; leave both off the list.
    unseen_pairs = {x for e in waiting.values() if e["reversal_of"] in waiting for x in (e["id"], e["reversal_of"])}
    outstanding = [e for i, e in waiting.items() if i not in unseen_pairs]
    out_total = sum(o["amount_cents"] for o in outstanding)
    difference = s["closing_cents"] - (gl - out_total)
    unmatched = sum(1 for ln in lines if not ln["cleared"])
    s.update(lines=lines, book_cents=gl, outstanding=outstanding, outstanding_cents=out_total,
             difference_cents=difference, uncleared=unmatched, unclaimed=open_entries,
             can_close=not s["reconciled_at"] and difference == 0 and unmatched == 0)
    return s


def _open_line(con, ent, line_id) -> dict:
    ln = con.execute("SELECT * FROM statement_lines WHERE id=?", (line_id,)).fetchone()
    if not ln:
        raise BooksError("unknown statement line", 404)
    s = _statement(con, ent, ln["statement_id"])
    if s["reconciled_at"]:
        raise BooksError("that statement is already reconciled", 409)
    return {**dict(ln), "account_number": s["number"], "gl_account_id": s["account_id"], "through": s["period_end"]}


def categorize_line(con, actor, ent, line_id, account_ref, memo="", submit=True) -> int:
    """Create the journal entry for a bank line; the side follows the bank amount."""
    ln = _open_line(con, ent, line_id)
    if con.execute("SELECT 1 FROM statement_matches WHERE line_id=?", (line_id,)).fetchone():
        raise BooksError("this line already has an entry", 409)
    other = core.account(con, ent, account_ref)
    if other["number"] == ln["account_number"]:
        raise BooksError("choose an account other than this bank account")
    amt = abs(ln["amount_cents"]) / 100
    if not ln["amount_cents"]:
        raise BooksError("a zero line needs no entry")
    dr, cr = ((ln["account_number"], other["number"]) if ln["amount_cents"] > 0
              else (other["number"], ln["account_number"]))
    entry_id = core.create_entry(con, actor, ent, ln["tx_date"], memo or ln["description"] or "Bank activity",
                                 [{"account": dr, "debit": amt}, {"account": cr, "credit": amt}],
                                 payee=ln["description"], entry_type="bank", submit=submit)
    con.execute("INSERT INTO statement_matches VALUES(?,?)", (line_id, entry_id))
    return entry_id


def match_line(con, actor, ent, line_id, entry_id=None) -> None:
    """Tie a bank line to one entry, or a list of entries that add up to it; None removes the match."""
    require(actor, "preparer")
    ln = _open_line(con, ent, line_id)
    wanted = [] if entry_id is None else entry_id if isinstance(entry_id, list) else [entry_id]
    if wanted:
        free = {e["id"]: e["amount_cents"]
                for e in _unclaimed(con, ln["gl_account_id"], ln["through"], keep_line=line_id)}
        if len(set(wanted)) != len(wanted) or any(i not in free for i in wanted):
            raise BooksError("each entry must move this bank account, be dated within the statement and not"
                             " be matched elsewhere")
        total = sum(free[i] for i in wanted)
        if total != ln["amount_cents"]:
            raise BooksError(f"the entries chosen total {money(total)} but the bank line is"
                             f" {money(ln['amount_cents'])}")
    con.execute("DELETE FROM statement_matches WHERE line_id=?", (line_id,))
    con.executemany("INSERT INTO statement_matches VALUES(?,?)", [(line_id, i) for i in wanted])
    audit(con, actor, ent["id"], "statement.match" if wanted else "statement.unmatch",
          f"statement:{ln['statement_id']}", line=line_id, entries=wanted)


def delete_statement(con, actor, ent, statement_id) -> None:
    """Remove a wrongly imported statement. Entries it created stay, and can be matched again."""
    require(actor, "approver")
    require_human(actor, "removing a statement")
    s = _statement(con, ent, statement_id)
    if s["reconciled_at"]:
        raise BooksError("a reconciled statement cannot be removed", 409)
    con.execute("DELETE FROM statement_matches WHERE line_id IN"
                " (SELECT id FROM statement_lines WHERE statement_id=?)", (statement_id,))
    con.execute("DELETE FROM statement_lines WHERE statement_id=?", (statement_id,))
    con.execute("DELETE FROM statements WHERE id=?", (statement_id,))
    audit(con, actor, ent["id"], "statement.delete", f"statement:{statement_id}", account=s["number"],
          opening=s["opening_cents"], closing=s["closing_cents"])


def close_reconciliation(con, actor, ent, statement_id) -> None:
    require(actor, "approver")
    require_human(actor, "closing a reconciliation")
    r = reconciliation(con, ent, statement_id)
    if r["reconciled_at"]:
        raise BooksError("already reconciled", 409)
    if r["uncleared"] or r["difference_cents"]:
        raise BooksError(f"cannot close: {r['uncleared']} lines not posted or matched,"
                         f" difference {money(r['difference_cents'])}")
    if actor["id"] == r["imported_by"]:
        raise BooksError("you imported this statement, so someone else must close the reconciliation", 403)
    con.execute("UPDATE statements SET reconciled_by=?, reconciled_at=? WHERE id=?",
                (actor["id"], core.now(), statement_id))
    audit(con, actor, ent["id"], "statement.reconcile", f"statement:{statement_id}", closing=r["closing_cents"])
