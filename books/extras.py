"""Recurring entries, supporting files, budgets, credit memos and bank rules.

Nothing here posts. Anything that reaches the ledger goes through the normal approval.
"""
import base64
import calendar
import csv
import datetime as dt
import hashlib
import io
import json
import re

from . import core, modules
from .core import BooksError, audit, cents, date, money, require, require_human

FREQUENCIES = {"monthly": 1, "quarterly": 3, "yearly": 12}


# ---- recurring entries -----------------------------------------------------------
def occurrence(start: str, months: int) -> str:
    """start plus n months; a month-end start stays at month end."""
    d = dt.date.fromisoformat(start)
    y, m = divmod(d.year * 12 + d.month - 1 + months, 12)
    last = calendar.monthrange(y, m + 1)[1]
    at_end = d.day == calendar.monthrange(d.year, d.month)[1]
    return dt.date(y, m + 1, last if at_end else min(d.day, last)).isoformat()


def create_schedule(con, actor, ent, name, memo, lines, frequency, start_date, end_date="", payee="",
                    reverse=False) -> int:
    require(actor, "preparer")
    name = (name or "").strip()[:80]
    if not name or not (memo or "").strip():
        raise BooksError("a recurring entry needs a name and a memo")
    if frequency not in FREQUENCIES:
        raise BooksError("frequency must be monthly, quarterly or yearly")
    date(start_date, "first date")
    if end_date and date(end_date, "end date") < start_date:
        raise BooksError("the end date is before the first date")
    core._parse_lines(con, ent, lines, False)  # fail now, not on the first run
    if con.execute("SELECT 1 FROM schedules WHERE entity_id=? AND lower(name)=lower(?) AND active=1",
                   (ent["id"], name)).fetchone():
        raise BooksError("a recurring entry with that name already exists")
    sid = con.execute(
        "INSERT INTO schedules(entity_id,name,memo,payee,lines,frequency,start_date,end_date,reverse,created_by)"
        " VALUES(?,?,?,?,?,?,?,?,?,?)",
        (ent["id"], name, memo.strip(), (payee or "").strip(), json.dumps(lines), frequency, start_date,
         end_date or None, int(bool(reverse)), actor["id"])).lastrowid
    audit(con, actor, ent["id"], "schedule.create", f"schedule:{sid}", name=name, frequency=frequency,
          start=start_date, lines=lines)
    return sid


def schedules(con, ent) -> list[dict]:
    out = []
    for r in con.execute("SELECT * FROM schedules WHERE entity_id=? ORDER BY active DESC, name", (ent["id"],)):
        s = dict(r)
        s["lines"] = json.loads(s["lines"])
        nxt = occurrence(s["start_date"], s["runs"] * FREQUENCIES[s["frequency"]])
        s["next_date"] = None if not s["active"] or (s["end_date"] and nxt > s["end_date"]) else nxt
        s["due"] = bool(s["next_date"] and s["next_date"] <= core.today())
        s["amount_cents"] = sum(cents(x.get("debit") or 0) for x in s["lines"])
        out.append(s)
    return out


def stop_schedule(con, actor, ent, schedule_id) -> None:
    require(actor, "preparer")
    if not con.execute("UPDATE schedules SET active=0 WHERE id=? AND entity_id=? AND active=1",
                       (schedule_id, ent["id"])).rowcount:
        raise BooksError("unknown or already stopped recurring entry", 404)
    audit(con, actor, ent["id"], "schedule.stop", f"schedule:{schedule_id}")


def run_due(con, actor, ent) -> dict:
    """Submit every entry that has come due. Whoever runs this is the preparer."""
    require(actor, "preparer")
    created, problems = [], []
    for s in schedules(con, ent):
        runs = s["runs"]
        while s["active"] and len(created) < 200:
            when = occurrence(s["start_date"], runs * FREQUENCIES[s["frequency"]])
            if when > core.today() or (s["end_date"] and when > s["end_date"]):
                break
            try:
                eid = core.create_entry(con, actor, ent, when, s["memo"], s["lines"], payee=s["payee"],
                                        entry_type="recurring", submit=True,
                                        reverse_on=_next_month(when) if s["reverse"] else None)
            except BooksError as exc:
                problems.append(f"{s['name']} ({when}): {exc}")
                break
            con.execute("INSERT OR IGNORE INTO contributors VALUES(?,?)", (eid, s["created_by"]))
            runs += 1
            con.execute("UPDATE schedules SET runs=? WHERE id=?", (runs, s["id"]))
            created.append(eid)
    return {"created": created, "problems": problems}


def _next_month(d: str) -> str:
    return (dt.date.fromisoformat(d).replace(day=1) + dt.timedelta(days=32)).replace(day=1).isoformat()


# ---- supporting files --------------------------------------------------------------
FILE_TYPES = ("pdf", "png", "jpg", "jpeg", "xlsx", "xls", "csv", "txt", "docx", "eml", "msg")
MAX_FILE = 10_000_000


def attach(con, actor, ent, entry_id, name, data) -> int:
    require(actor, "preparer")
    e = core.entry_row(con, entry_id)
    if e["entity_id"] != ent["id"]:
        raise BooksError("unknown entry", 404)
    if e["status"] == "void":
        raise BooksError("that entry is void")
    name = re.sub(r"[^\w .()-]", "_", str(name or "").replace("\\", "/").split("/")[-1]).strip(" .")[-120:]
    if name.rsplit(".", 1)[-1].lower() not in FILE_TYPES or "." not in name:
        raise BooksError("attach one of: " + ", ".join(FILE_TYPES))
    try:
        raw = base64.b64decode(data or "", validate=True)
    except ValueError:
        raise BooksError("the file did not upload correctly")
    if not raw or len(raw) > MAX_FILE:
        raise BooksError("the file must be under 10 MB and not empty")
    digest = hashlib.sha256(raw).hexdigest()
    aid = con.execute("INSERT INTO attachments(entry_id,name,size,sha256,data,uploaded_by,uploaded_at)"
                      " VALUES(?,?,?,?,?,?,?)", (entry_id, name, len(raw), digest, raw, actor["id"], core.now())).lastrowid
    if e["status"] == "pending":  # new evidence: any first approval has to be given again
        con.execute("UPDATE entries SET first_approver=NULL WHERE id=?", (entry_id,))
    audit(con, actor, ent["id"], "entry.attach", f"entry:{e['doc_num']}", file=name, sha256=digest)
    return aid


def _attachment(con, ent, attachment_id) -> dict:
    row = con.execute("SELECT a.*, e.status, e.doc_num FROM attachments a JOIN entries e ON e.id=a.entry_id"
                      " WHERE a.id=? AND e.entity_id=?", (attachment_id, ent["id"])).fetchone()
    if not row:
        raise BooksError("unknown file", 404)
    return dict(row)


def download(con, ent, attachment_id) -> tuple[str, bytes]:
    a = _attachment(con, ent, attachment_id)
    if hashlib.sha256(a["data"]).hexdigest() != a["sha256"]:
        raise BooksError("the stored file does not match its recorded fingerprint", 409)
    return a["name"], a["data"]


def detach(con, actor, ent, attachment_id) -> None:
    require(actor, "preparer")
    a = _attachment(con, ent, attachment_id)
    if a["status"] != "draft" or a["uploaded_by"] != actor["id"]:
        raise BooksError("you can remove only your own file, and only while the entry is a draft", 403)
    con.execute("DELETE FROM attachments WHERE id=?", (attachment_id,))
    audit(con, actor, ent["id"], "entry.detach", f"entry:{a['doc_num']}", file=a["name"], sha256=a["sha256"])


# ---- budgets -------------------------------------------------------------------------
def set_budget(con, actor, ent, year, csv_text) -> int:
    """CSV: Account, then either one annual Amount or twelve month columns (Jan..Dec).
    Each account listed replaces that account's budget for the year."""
    require(actor, "approver")
    require_human(actor, "setting a budget")
    if not re.fullmatch(r"20\d\d", str(year or "")):
        raise BooksError("give a four-digit year")
    rows = [r for r in csv.reader(io.StringIO((csv_text or "").lstrip("\ufeff").strip())) if any(c.strip() for c in r)]
    if rows and rows[0][0].strip().lower() == "account":
        rows = rows[1:]
    if not rows:
        raise BooksError("enter at least one line: account, amount")
    seen = set()
    for n, r in enumerate(rows, 1):
        a = core.account(con, ent, r[0].strip())
        if a["type"] not in ("revenue", "expense"):
            raise BooksError(f"line {n}: budgets cover revenue and expense accounts")
        if a["id"] in seen:
            raise BooksError(f"line {n}: account {a['number']} is listed twice")
        seen.add(a["id"])
        values = [c.strip() for c in r[1:]]
        if len(values) == 1:
            total = cents(values[0], f"line {n} amount")
            sign, total = (-1 if total < 0 else 1), abs(total)
            months = [sign * (total // 12 + (1 if i < total % 12 else 0)) for i in range(12)]
        elif len(values) == 12:
            months = [cents(v or 0, f"line {n} month {i + 1}") for i, v in enumerate(values)]
        else:
            raise BooksError(f"line {n}: give one annual amount or twelve monthly amounts (quote amounts with commas)")
        con.execute("DELETE FROM budgets WHERE account_id=? AND substr(month,1,4)=?", (a["id"], str(year)))
        con.executemany("INSERT INTO budgets(account_id,month,amount_cents) VALUES(?,?,?)",
                        [(a["id"], f"{year}-{i + 1:02d}", v) for i, v in enumerate(months) if v])
    audit(con, actor, ent["id"], "budget.set", f"budget:{year}", accounts=len(seen),
          sha256=hashlib.sha256((csv_text or "").encode()).hexdigest())
    return len(seen)


# ---- credit memos ----------------------------------------------------------------------
def create_credit(con, actor, ent, kind, document_id, credit_date, amount, account_ref, memo="") -> int:
    """Reduce an open invoice or bill without money moving. Recorded against that one document."""
    if kind not in ("invoice", "bill"):
        raise BooksError("kind must be invoice or bill")
    require(actor, "preparer")
    t = con.execute("SELECT d.*, p.name AS party, e.status, e.reversed_by FROM documents d"
                    " JOIN parties p ON p.id=d.party_id JOIN entries e ON e.id=d.entry_id"
                    " WHERE d.id=? AND d.entity_id=? AND d.kind=?", (document_id, ent["id"], kind)).fetchone()
    if not t or t["status"] != "posted" or t["reversed_by"]:
        raise BooksError(f"that {kind} is not posted and open")
    modules._check_not_reversing(con, t)
    if date(credit_date) < t["doc_date"]:
        raise BooksError(f"the credit is dated before the {kind}")
    amt = cents(amount)
    avail = modules._available(con, t["id"])
    if amt <= 0 or amt > avail:
        raise BooksError(f"amount must be between $0.01 and the unclaimed balance of {money(avail)}")
    other = core.account(con, ent, account_ref)
    if other["subtype"] in ("bank", "accounts_receivable", "accounts_payable"):
        raise BooksError("choose the revenue or expense account the credit reduces, not a bank or control account")
    control = modules._control_of(con, t["entry_id"])
    dr, cr = (other["number"], control) if kind == "invoice" else (control, other["number"])
    value = f"{amt // 100}.{amt % 100:02d}"
    entry_id = core.create_entry(
        con, actor, ent, credit_date, memo or f"Credit against {kind} {t['number']}",
        [{"account": dr, "debit": value}, {"account": cr, "credit": value}],
        payee=t["party"], entry_type="credit_memo", allow_control=True, submit=True)
    pid = con.execute(
        "INSERT INTO documents(entity_id,kind,party_id,number,doc_date,total_cents,entry_id) VALUES(?,?,?,?,?,?,?)",
        (ent["id"], "receipt" if kind == "invoice" else "payment", t["party_id"],
         "CM-" + core.entry_row(con, entry_id)["doc_num"], credit_date, amt, entry_id)).lastrowid
    con.execute("INSERT INTO applications VALUES(?,?,?)", (pid, t["id"], amt))
    return entry_id


# ---- bank rules --------------------------------------------------------------------------
def add_rule(con, actor, ent, contains, account_ref, memo="") -> int:
    require(actor, "preparer")
    contains = (contains or "").strip()[:80]
    if len(contains) < 3:
        raise BooksError("the text to look for needs at least three characters")
    a = core.account(con, ent, account_ref)
    if a["subtype"] in ("accounts_receivable", "accounts_payable") or not a["active"]:
        raise BooksError("choose an active account that is not a control account")
    if con.execute("SELECT 1 FROM bank_rules WHERE entity_id=? AND lower(contains)=lower(?)",
                   (ent["id"], contains)).fetchone():
        raise BooksError("there is already a rule for that text")
    rid = con.execute("INSERT INTO bank_rules(entity_id,contains,account_id,memo) VALUES(?,?,?,?)",
                      (ent["id"], contains, a["id"], (memo or "").strip()[:200])).lastrowid
    con.execute("INSERT OR REPLACE INTO rule_authors VALUES(?,?)", (rid, actor["id"]))
    audit(con, actor, ent["id"], "rule.create", f"rule:{rid}", contains=contains, account=a["number"])
    return rid


def rules(con, ent) -> list[dict]:
    return [dict(r) for r in con.execute(
        "SELECT r.id,r.contains,r.memo,a.number,a.name FROM bank_rules r JOIN accounts a ON a.id=r.account_id"
        " WHERE r.entity_id=? ORDER BY r.contains", (ent["id"],))]


def delete_rule(con, actor, ent, rule_id) -> None:
    require(actor, "preparer")
    if not con.execute("DELETE FROM bank_rules WHERE id=? AND entity_id=?", (rule_id, ent["id"])).rowcount:
        raise BooksError("unknown rule", 404)
    audit(con, actor, ent["id"], "rule.delete", f"rule:{rule_id}")


def apply_rules(con, actor, ent, statement_id) -> dict:
    """Submit entries for unmatched lines that exactly one rule's account covers.
    Lines that could match an existing entry are left alone, to avoid booking them twice."""
    require(actor, "preparer")
    all_rules = rules(con, ent)
    created, skipped = [], 0
    for ln in modules.reconciliation(con, ent, statement_id)["lines"]:
        if ln["entry_id"]:
            continue
        hits = [r for r in all_rules if r["contains"].lower() in ln["description"].lower()]
        if ln["candidates"] or len({r["number"] for r in hits}) != 1:
            skipped += 1
            continue
        try:
            eid = modules.categorize_line(con, actor, ent, ln["id"], hits[0]["number"], hits[0]["memo"])
            con.executemany("INSERT OR IGNORE INTO contributors SELECT ?, user_id FROM rule_authors WHERE rule_id=?",
                            [(eid, r["id"]) for r in hits])
            created.append(eid)
        except BooksError:
            skipped += 1
    return {"created": created, "left": skipped}
