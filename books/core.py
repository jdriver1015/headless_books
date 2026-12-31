"""Ledger rules: identity, chart of accounts, journal entries, approvals, periods, audit.

Every function takes an open connection and the acting principal, so the web API
and the MCP server go through exactly the same controls.
"""
import datetime as dt
import hashlib
import hmac
import json
import os
import re
import secrets
from decimal import Decimal, InvalidOperation

SUBTYPES = {
    "asset": ["bank", "accounts_receivable", "current_asset", "fixed_asset",
              "accumulated_depreciation", "other_asset"],
    "liability": ["accounts_payable", "current_liability", "long_term_liability"],
    "equity": ["equity", "retained_earnings"],
    "revenue": ["revenue", "other_income"],
    "expense": ["cost_of_revenue", "operating_expense", "other_expense"],
}
RANK = {"viewer": 0, "preparer": 1, "approver": 2, "admin": 3}


class BooksError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def today() -> str:
    return dt.date.today().isoformat()


def date(value, label="date") -> str:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise BooksError(f"{label} must be YYYY-MM-DD")
    try:
        dt.date.fromisoformat(value)
    except ValueError:
        raise BooksError(f"{label} is not a real date: {value}")
    return value


def cents(value, label="amount") -> int:
    """Parse a dollar amount ('1,250.00', 1250, '(45.10)') without float rounding."""
    if isinstance(value, bool) or value is None:
        raise BooksError(f"{label} is required")
    text = str(value).strip().replace(",", "").replace("$", "")
    if text.startswith("(") and text.endswith(")"):
        text = "-" + text[1:-1]
    try:
        d = Decimal(text)
    except InvalidOperation:
        raise BooksError(f"{label} is not a number: {value!r}")
    if not d.is_finite() or abs(d) > Decimal("1e12") or d != d.quantize(Decimal("0.01")):
        raise BooksError(f"{label} must be a dollar amount with at most two decimals")
    return int(d * 100)


def money(c: int) -> str:
    text = f"${abs(c) / 100:,.2f}"
    return f"({text})" if c < 0 else text


def require(user, role: str) -> None:
    if RANK[user["role"]] < RANK[role]:
        raise BooksError(f"this needs the {role} role; you are {user['role']}", 403)
    if user.get("locked") and RANK[role] > RANK["preparer"]:
        raise password_needed("enter your password to do this")


def password_needed(message: str) -> BooksError:
    exc = BooksError(message, 403)
    exc.need_password = True  # the screens ask for it and send the request again
    return exc


def require_human(user, what: str) -> None:
    if user["kind"] != "human":
        raise BooksError(f"{what} must be done by a person in the web app, not an agent", 403)


# ---- audit --------------------------------------------------------------------
def audit(con, user, entity_id, action, obj, **detail) -> None:
    last = con.execute("SELECT hash FROM audit ORDER BY id DESC LIMIT 1").fetchone()
    prev = last["hash"] if last else ""
    row = [now(), user["id"] if user else None, user["username"] if user else "system",
           entity_id, action, obj, json.dumps(detail, sort_keys=True)]
    digest = hashlib.sha256(json.dumps([prev] + row).encode()).hexdigest()
    con.execute("INSERT INTO audit(at,user_id,username,entity_id,action,object,detail,prev_hash,hash)"
                " VALUES(?,?,?,?,?,?,?,?,?)", row + [prev, digest])


def verify_audit(con) -> dict:
    prev, count = "", 0
    for r in con.execute("SELECT * FROM audit ORDER BY id"):
        row = [r["at"], r["user_id"], r["username"], r["entity_id"], r["action"], r["object"], r["detail"]]
        if r["prev_hash"] != prev or r["hash"] != hashlib.sha256(json.dumps([prev] + row).encode()).hexdigest():
            return {"ok": False, "count": count, "broken_at": r["id"]}
        prev, count = r["hash"], count + 1
    return {"ok": True, "count": count, "broken_at": None}


# ---- identity -----------------------------------------------------------------
def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    key = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return salt.hex() + ":" + key.hex()


def check_password(password: str, stored: str | None) -> bool:
    if not stored or not password:
        return False
    salt = bytes.fromhex(stored.split(":")[0])
    return hmac.compare_digest(hash_password(password, salt), stored)


def create_user(con, actor, username, name, role, kind="human", password=None, limit=None) -> int:
    if actor is not None:
        require(actor, "admin")
        require_human(actor, "managing users")
    username = (username or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9._-]{2,40}", username):
        raise BooksError("username: 2-40 letters, digits, dot, dash or underscore")
    if role not in RANK or kind not in ("human", "agent"):
        raise BooksError("unknown role or kind")
    if kind == "agent" and RANK[role] > RANK["preparer"]:
        raise BooksError("agents can be viewers or preparers only")
    if kind == "human" and len(password or "") < 10:
        raise BooksError("password must be at least 10 characters")
    if con.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
        raise BooksError("that username already exists")
    limit_cents = None if limit in (None, "") else cents(limit, "approval limit")
    uid = con.execute(
        "INSERT INTO users(username,name,kind,role,limit_cents,password) VALUES(?,?,?,?,?,?)",
        (username, name or username, kind, role, limit_cents,
         hash_password(password) if kind == "human" else None)).lastrowid
    if kind == "agent" and actor is not None:
        con.execute("INSERT OR IGNORE INTO agent_owners VALUES(?,?)", (uid, actor["id"]))
    audit(con, actor, None, "user.create", f"user:{username}", role=role, kind=kind, limit=limit_cents)
    return uid


def update_user(con, actor, user_id, role=None, limit=None, active=None, password=None) -> None:
    require(actor, "admin")
    require_human(actor, "managing users")
    u = con.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    if not u:
        raise BooksError("unknown user", 404)
    if u["id"] == actor["id"] and (role not in (None, "admin") or active is False):
        raise BooksError("you cannot remove your own admin access")
    changes = {}
    if role is not None:
        if role not in RANK or (u["kind"] == "agent" and RANK[role] > 1):
            raise BooksError("that role is not allowed for this user")
        changes["role"] = role
    if limit is not None:
        changes["limit_cents"] = None if limit == "" else cents(limit, "approval limit")
    if active is not None:
        changes["active"] = int(bool(active))
    if password is not None:
        if len(password) < 10:
            raise BooksError("password must be at least 10 characters")
        changes.update(password=hash_password(password), failed=0, locked_until=None)
    if changes:
        con.execute(f"UPDATE users SET {','.join(k + '=?' for k in changes)} WHERE id=?",
                    [*changes.values(), user_id])
        con.execute("DELETE FROM tokens WHERE user_id=? AND kind='session'", (user_id,))
        audit(con, actor, None, "user.update", f"user:{u['username']}",
              changed={k: v for k, v in changes.items() if k != "password"}, password_reset="password" in changes)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def issue_token(con, user_id, kind, label="", hours=None) -> str:
    token = ("hb_" if kind == "api" else "") + secrets.token_urlsafe(32)
    expires = None if hours is None else (
        dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=hours)).isoformat(timespec="seconds")
    con.execute("INSERT INTO tokens VALUES(?,?,?,?,?,?)",
                (_token_hash(token), user_id, kind, label, now(), expires))
    return token


def principal(con, token: str | None, kind: str) -> dict:
    row = token and con.execute(
        "SELECT u.id,u.username,u.name,u.kind,u.role,u.limit_cents,t.expires_at,t.label FROM tokens t"
        " JOIN users u ON u.id=t.user_id WHERE t.hash=? AND t.kind=? AND u.active=1",
        (_token_hash(token), kind)).fetchone()
    if not row or (row["expires_at"] and row["expires_at"] < now()):
        raise BooksError("sign in required", 401)
    user = dict(row)
    # Signed in automatically by the Hermes tab, so nothing yet shows a person is at the keyboard.
    user["tab"] = kind == "session" and user.pop("label") == "tab"
    return user


def _session(con, user_id, label="") -> str:
    return issue_token(con, user_id, "session", label, hours=float(os.environ.get("BOOKS_SESSION_HOURS", 10)))


def tab_login(con) -> str | None:
    """A session without a password for the only person on these books, or None if there is no such person.

    It can read, draft and submit. Anything needing the approver or admin role still asks for the password.
    """
    people = con.execute("SELECT * FROM users WHERE kind='human' AND active=1").fetchall()
    if len(people) != 1:
        return None
    audit(con, dict(people[0]), None, "login.tab", f"user:{people[0]['username']}")
    return _session(con, people[0]["id"], "tab")


def login(con, username: str, password: str) -> tuple[str | None, str]:
    """Returns (session token, error). Failures must still commit the lockout counter."""
    password = password if isinstance(password, str) else ""
    u = con.execute("SELECT * FROM users WHERE username=? AND kind='human' AND active=1",
                    (str(username or "").strip().lower(),)).fetchone()
    if u and u["locked_until"] and u["locked_until"] > now():
        return None, "too many failed attempts; try again in 15 minutes"
    if not u or not check_password(password, u["password"]):
        if u:
            failed = u["failed"] + 1
            until = None
            if failed >= 5:
                until = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=15)).isoformat(timespec="seconds")
                failed = 0
            con.execute("UPDATE users SET failed=?, locked_until=? WHERE id=?", (failed, until, u["id"]))
            audit(con, dict(u), None, "login.failed", f"user:{u['username']}", locked=bool(until))
        return None, "wrong username or password"
    con.execute("UPDATE users SET failed=0, locked_until=NULL WHERE id=?", (u["id"],))
    audit(con, dict(u), None, "login", f"user:{u['username']}")
    return _session(con, u["id"]), ""


# ---- entities and accounts ----------------------------------------------------
def entity(con, code) -> dict:
    row = con.execute("SELECT * FROM entities WHERE code=?", (code,)).fetchone()
    if not row:
        raise BooksError(f"unknown company: {code}", 404)
    return dict(row)


DEFAULT_CHART = [
    ("1000", "Operating Cash", "asset", "bank"),
    ("1200", "Accounts Receivable", "asset", "accounts_receivable"),
    ("1300", "Prepaid Expenses", "asset", "current_asset"),
    ("1500", "Property and Equipment", "asset", "fixed_asset"),
    ("1590", "Accumulated Depreciation", "asset", "accumulated_depreciation"),
    ("2000", "Accounts Payable", "liability", "accounts_payable"),
    ("2100", "Accrued Liabilities", "liability", "current_liability"),
    ("2500", "Long-Term Debt", "liability", "long_term_liability"),
    ("3000", "Owner Equity", "equity", "equity"),
    ("3900", "Retained Earnings", "equity", "retained_earnings"),
    ("4000", "Operating Revenue", "revenue", "revenue"),
    ("4900", "Other Income", "revenue", "other_income"),
    ("5000", "Cost of Revenue", "expense", "cost_of_revenue"),
    ("6000", "Utilities", "expense", "operating_expense"),
    ("6100", "Repairs and Maintenance", "expense", "operating_expense"),
    ("6200", "Insurance", "expense", "operating_expense"),
    ("6300", "Payroll", "expense", "operating_expense"),
    ("6400", "Professional Fees", "expense", "operating_expense"),
    ("6500", "Depreciation", "expense", "operating_expense"),
    ("8000", "Interest Expense", "expense", "other_expense"),
]


def create_entity(con, actor, code, name, default_chart=True) -> None:
    require(actor, "admin")
    require_human(actor, "adding a company")
    code = (code or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9_-]{2,30}", code) or not (name or "").strip():
        raise BooksError("company needs a short code (letters and digits) and a name")
    if con.execute("SELECT 1 FROM entities WHERE code=?", (code,)).fetchone():
        raise BooksError("that company code already exists")
    eid = con.execute("INSERT INTO entities(code,name) VALUES(?,?)", (code, name.strip())).lastrowid
    if default_chart:
        con.executemany("INSERT INTO accounts(entity_id,number,name,type,subtype) VALUES(?,?,?,?,?)",
                        [(eid, *a) for a in DEFAULT_CHART])
    audit(con, actor, eid, "entity.create", f"entity:{code}", name=name)


def set_thresholds(con, actor, ent, review, dual) -> None:
    require(actor, "admin")
    require_human(actor, "changing approval thresholds")
    r, d = cents(review, "review threshold"), cents(dual, "dual-approval threshold")
    if r < 0 or d < r:
        raise BooksError("thresholds must be positive, and dual approval at or above review")
    con.execute("UPDATE entities SET review_cents=?, dual_cents=? WHERE id=?", (r, d, ent["id"]))
    audit(con, actor, ent["id"], "entity.thresholds", f"entity:{ent['code']}",
          before=[ent["review_cents"], ent["dual_cents"]], after=[r, d])


def account(con, ent, ref) -> dict:
    """Look an account up by number (preferred) or exact name."""
    row = con.execute("SELECT * FROM accounts WHERE entity_id=? AND (number=? OR lower(name)=lower(?))"
                      " ORDER BY number=? DESC", (ent["id"], str(ref), str(ref), str(ref))).fetchone()
    if not row:
        raise BooksError(f"unknown account: {ref}", 404)
    return dict(row)


def create_account(con, actor, ent, number, name, type, subtype) -> None:
    require(actor, "approver")
    require_human(actor, "changing the chart of accounts")
    number, name = (number or "").strip(), (name or "").strip()
    if not number or not name or subtype not in SUBTYPES.get(type, []):
        raise BooksError("account needs a number, a name and a matching type and subtype")
    if con.execute("SELECT 1 FROM accounts WHERE entity_id=? AND (number=? OR lower(name)=lower(?))",
                   (ent["id"], number, name)).fetchone():
        raise BooksError("an account with that number or name already exists")
    con.execute("INSERT INTO accounts(entity_id,number,name,type,subtype) VALUES(?,?,?,?,?)",
                (ent["id"], number, name, type, subtype))
    audit(con, actor, ent["id"], "account.create", f"account:{number}", name=name, type=type, subtype=subtype)


def set_account_active(con, actor, ent, ref, active) -> None:
    require(actor, "approver")
    require_human(actor, "changing the chart of accounts")
    a = account(con, ent, ref)
    if not active:
        bal = con.execute("SELECT COALESCE(SUM(l.debit_cents-l.credit_cents),0) FROM lines l JOIN entries e"
                          " ON e.id=l.entry_id WHERE l.account_id=? AND e.status='posted'", (a["id"],)).fetchone()[0]
        if bal and a["type"] in ("asset", "liability", "equity"):
            raise BooksError(f"account still has a balance of {money(bal)}")
    con.execute("UPDATE accounts SET active=? WHERE id=?", (int(bool(active)), a["id"]))
    audit(con, actor, ent["id"], "account.active", f"account:{a['number']}", active=bool(active))


# ---- periods ------------------------------------------------------------------
def closed_through(con, entity_id) -> str:
    return con.execute("SELECT COALESCE(MAX(month),'') FROM periods WHERE entity_id=?", (entity_id,)).fetchone()[0]


def check_open(con, entity_id, tx_date) -> None:
    last = closed_through(con, entity_id)
    if tx_date[:7] <= last:
        raise BooksError(f"the books are closed through {last}; use a later date")


def close_period(con, actor, ent, month) -> None:
    require(actor, "approver")
    require_human(actor, "closing a period")
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month or ""):
        raise BooksError("month must be YYYY-MM")
    if month >= today()[:7]:
        raise BooksError("you can close a month only after it has ended")
    if month <= closed_through(con, ent["id"]):
        raise BooksError("that month is already closed")
    n = con.execute("SELECT COUNT(*) FROM entries WHERE entity_id=? AND status IN ('draft','pending')"
                    " AND substr(tx_date,1,7)<=?", (ent["id"], month)).fetchone()[0]
    if n:
        raise BooksError(f"{n} draft or pending entries are dated on or before {month}; post or void them first")
    from . import extras  # imported here because extras builds on core
    due = [s["name"] for s in extras.schedules(con, ent) if s["next_date"] and s["next_date"][:7] <= month]
    if due:
        raise BooksError(f"recurring entries are still due on or before {month}: {', '.join(due)}."
                         " Submit or stop them first")
    con.execute("INSERT INTO periods VALUES(?,?,?,?)", (ent["id"], month, actor["id"], now()))
    audit(con, actor, ent["id"], "period.close", f"period:{month}")


def reopen_period(con, actor, ent, month, reason) -> None:
    require(actor, "admin")
    require_human(actor, "reopening a period")
    if not (reason or "").strip():
        raise BooksError("a reason is required to reopen a period")
    if month != closed_through(con, ent["id"]) or not month:
        raise BooksError("only the most recently closed month can be reopened")
    con.execute("DELETE FROM periods WHERE entity_id=? AND month=?", (ent["id"], month))
    audit(con, actor, ent["id"], "period.reopen", f"period:{month}", reason=reason.strip())


# ---- journal entries ----------------------------------------------------------
def _parse_lines(con, ent, lines, allow_control) -> list[tuple]:
    if not isinstance(lines, list) or len(lines) < 2:
        raise BooksError("an entry needs at least two lines")
    out = []
    for i, ln in enumerate(lines, 1):
        a = account(con, ent, ln.get("account"))
        if not a["active"]:
            raise BooksError(f"line {i}: account {a['number']} is inactive")
        if not allow_control and a["subtype"] in ("accounts_receivable", "accounts_payable"):
            raise BooksError(f"line {i}: {a['name']} is a control account; use invoices, bills and payments")
        dr = cents(ln.get("debit") or 0, f"line {i} debit")
        cr = cents(ln.get("credit") or 0, f"line {i} credit")
        if dr < 0 or cr < 0 or (dr == 0) == (cr == 0):
            raise BooksError(f"line {i}: enter a positive debit or a positive credit, not both")
        out.append((a["id"], dr, cr, str(ln.get("memo") or "")[:200]))
    dr, cr = sum(x[1] for x in out), sum(x[2] for x in out)
    if dr != cr:
        raise BooksError(f"entry is out of balance: debits {money(dr)}, credits {money(cr)}")
    return out


def entry_row(con, entry_id) -> dict:
    row = con.execute("SELECT * FROM entries WHERE id=?", (entry_id,)).fetchone()
    if not row:
        raise BooksError("unknown entry", 404)
    return dict(row)


def create_entry(con, actor, ent, tx_date, memo, lines, payee="", entry_type="journal",
                 submit=False, reversal_of=None, allow_control=False, reverse_on=None) -> int:
    require(actor, "preparer")
    date(tx_date)
    check_open(con, ent["id"], tx_date)
    if not (memo or "").strip():
        raise BooksError("a memo explaining the entry is required")
    if entry_type == "opening":
        require(actor, "approver")
    parsed = _parse_lines(con, ent, lines, allow_control or entry_type == "opening")
    if reverse_on and date(reverse_on, "reversal date") <= tx_date:
        raise BooksError("the automatic reversal must be dated after the entry")
    total = sum(x[1] for x in parsed)
    n = con.execute("SELECT next_doc FROM entities WHERE id=?", (ent["id"],)).fetchone()[0]
    con.execute("UPDATE entities SET next_doc=? WHERE id=?", (n + 1, ent["id"]))
    eid = con.execute(
        "INSERT INTO entries(entity_id,doc_num,tx_date,entry_type,payee,memo,status,total_cents,"
        "created_by,created_at,reversal_of) VALUES(?,?,?,?,?,?,'draft',?,?,?,?)",
        (ent["id"], f"{n:06d}", tx_date, entry_type, (payee or "").strip()[:120], memo.strip()[:500],
         total, actor["id"], now(), reversal_of)).lastrowid
    con.executemany("INSERT INTO lines(entry_id,account_id,debit_cents,credit_cents,memo) VALUES(?,?,?,?,?)",
                    [(eid, *x) for x in parsed])
    audit(con, actor, ent["id"], "entry.create", f"entry:{n:06d}", total=total, type=entry_type,
          lines=[list(x[:3]) for x in parsed])
    if reverse_on:
        con.execute("INSERT INTO auto_reversals VALUES(?,?)", (eid, reverse_on))
    if submit:
        submit_entry(con, actor, eid)
    return eid


def submit_entry(con, actor, entry_id) -> None:
    require(actor, "preparer")
    e = entry_row(con, entry_id)
    if e["status"] != "draft":
        raise BooksError(f"only a draft can be submitted (this one is {e['status']})", 409)
    check_open(con, e["entity_id"], e["tx_date"])
    con.execute("UPDATE entries SET status='pending', submitted_by=?, submitted_at=?, reject_reason=NULL,"
                " first_approver=NULL WHERE id=?", (actor["id"], now(), entry_id))
    audit(con, actor, e["entity_id"], "entry.submit", f"entry:{e['doc_num']}")


def confirm_phrase(e) -> str:
    return f"I approve entry {e['doc_num']} for {money(e['total_cents'])}."


def warnings_for(con, e) -> list[str]:
    out = []
    dup = con.execute("SELECT doc_num FROM entries WHERE entity_id=? AND id<>? AND status IN ('posted','pending')"
                      " AND tx_date=? AND total_cents=? AND payee=?",
                      (e["entity_id"], e["id"], e["tx_date"], e["total_cents"], e["payee"])).fetchone()
    if dup:
        out.append(f"Possible duplicate of entry {dup['doc_num']}: same date, amount and payee.")
    if e["tx_date"] > today():
        out.append("The entry is dated in the future.")
    if (dt.date.today() - dt.date.fromisoformat(e["tx_date"])).days > 60:
        out.append("The entry is dated more than 60 days ago.")
    if e["total_cents"] % 100000 == 0 and e["total_cents"] >= 1000000:
        out.append("Large round amount.")
    return out


def approval_rules(con, e) -> dict:
    ent = dict(con.execute("SELECT * FROM entities WHERE id=?", (e["entity_id"],)).fetchone())
    return {"password_required": e["total_cents"] >= ent["review_cents"],
            "approvals_required": 2 if e["total_cents"] >= ent["dual_cents"] else 1,
            "confirm_phrase": confirm_phrase(e)}


def in_open_import(con, entry_id) -> bool:
    """True while an imported entry is waiting; those are decided as a whole batch."""
    return bool(con.execute("SELECT 1 FROM batch_entries x JOIN import_batches b ON b.id=x.batch_id"
                            " WHERE x.entry_id=? AND b.approved_at IS NULL AND b.rejected_at IS NULL",
                            (entry_id,)).fetchone())


def _count_failure(con, user_id, action) -> None:
    u = dict(con.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone())
    failed, until = u["failed"] + 1, u["locked_until"]
    if failed >= 5:
        until = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=15)).isoformat(timespec="seconds")
        failed = 0
    con.execute("UPDATE users SET failed=?, locked_until=? WHERE id=?", (failed, until, user_id))
    audit(con, u, None, action, f"user:{u['username']}", locked=failed == 0)


def confirm_password(con, actor, password, message) -> None:
    """Re-check a signed-in person's password, sharing the sign-in lockout."""
    u = con.execute("SELECT password, locked_until FROM users WHERE id=?", (actor["id"],)).fetchone()
    if u["locked_until"] and u["locked_until"] > now():
        raise BooksError("too many failed attempts; try again in 15 minutes", 403)
    if not check_password(password, u["password"]):
        exc = BooksError(message, 403)
        if password:
            exc.after_rollback = lambda c: _count_failure(c, actor["id"], "password.failed")
        raise exc


def approve_block(con, actor, e) -> str:
    """Why this person may not approve this entry, or '' if they may."""
    if e["status"] != "pending":
        return f"the entry is {e['status']}, not awaiting approval"
    if in_open_import(con, e["id"]):
        return "it is part of a QuickBooks import; approve the import as a whole"
    if actor["kind"] != "human":
        return "only a person can approve"
    if RANK[actor["role"]] < RANK["approver"]:
        return "you do not have the approver role"
    if actor["id"] in (e["created_by"], e["submitted_by"]):
        return "you prepared this entry, so someone else must approve it"
    hands = {e["created_by"], e["submitted_by"]} | {r[0] for r in con.execute(
        "SELECT user_id FROM contributors WHERE entry_id=?", (e["id"],))}
    if actor["id"] in hands:
        return "you set up the schedule or rule behind this entry, so someone else must approve it"
    owned = {r[0] for r in con.execute("SELECT agent_id FROM agent_owners WHERE user_id=?", (actor["id"],))}
    if owned & hands:
        return "you control the agent that prepared this entry, so someone else must approve it"
    if actor["id"] == e["first_approver"]:
        return "you already approved it; a second approver is needed"
    if actor["limit_cents"] is not None and e["total_cents"] > actor["limit_cents"]:
        return f"the amount is above your approval limit of {money(actor['limit_cents'])}"
    return ""


def approve_entry(con, actor, entry_id, confirm, password=None) -> str:
    """Returns the new status: 'posted', or 'pending' while a second approval is needed."""
    e = entry_row(con, entry_id)
    why = approve_block(con, actor, e)
    if why:
        raise BooksError(why, 403 if e["status"] == "pending" else 409)
    rules = approval_rules(con, e)
    if (confirm or "").strip() != rules["confirm_phrase"]:
        raise BooksError("the confirmation does not match: " + rules["confirm_phrase"])
    if rules["password_required"] or actor.get("locked"):
        confirm_password(con, actor, password, "this amount needs your password; it was missing or wrong")
    if con.execute("SELECT 1 FROM applications a JOIN documents p ON p.id=a.payment_id JOIN documents t"
                   " ON t.id=a.target_id JOIN entries te ON te.id=t.entry_id WHERE p.entry_id=?"
                   " AND te.reversed_by IS NOT NULL", (entry_id,)).fetchone():
        raise BooksError("the invoice or bill this pays has been reversed; reject this entry", 409)
    check_open(con, e["entity_id"], e["tx_date"])
    for r in con.execute("SELECT a.number, a.active, l.debit_cents, l.credit_cents FROM lines l"
                         " JOIN accounts a ON a.id=l.account_id WHERE l.entry_id=?", (entry_id,)):
        if not r["active"]:
            raise BooksError(f"account {r['number']} is now inactive; reject the entry")
    if rules["approvals_required"] == 2 and not e["first_approver"]:
        con.execute("UPDATE entries SET first_approver=? WHERE id=?", (actor["id"], entry_id))
        audit(con, actor, e["entity_id"], "entry.first_approval", f"entry:{e['doc_num']}")
        return "pending"
    con.execute("UPDATE entries SET status='posted', approved_by=?, posted_at=? WHERE id=?",
                (actor["id"], now(), entry_id))
    if e["reversal_of"]:
        con.execute("UPDATE entries SET reversed_by=? WHERE id=?", (entry_id, e["reversal_of"]))
    audit(con, actor, e["entity_id"], "entry.post", f"entry:{e['doc_num']}", total=e["total_cents"])
    due = con.execute("SELECT reverse_on FROM auto_reversals WHERE entry_id=?", (entry_id,)).fetchone()
    if due:
        # The preparer's requested reversal now goes into the queue for approval.
        maker = dict(con.execute("SELECT * FROM users WHERE id=?", (e["created_by"],)).fetchone())
        mirror = reverse_entry(con, {**maker, "role": "preparer"}, entry_id, due["reverse_on"], "automatic reversal")
        con.execute("INSERT OR IGNORE INTO contributors SELECT ?, user_id FROM contributors WHERE entry_id=?",
                    (mirror, entry_id))
    return "posted"


def reject_entry(con, actor, entry_id, reason) -> None:
    require(actor, "approver")
    require_human(actor, "rejecting an entry")
    e = entry_row(con, entry_id)
    if e["status"] != "pending":
        raise BooksError("only a pending entry can be rejected", 409)
    if in_open_import(con, entry_id):
        raise BooksError("this is part of a QuickBooks import; reject the import as a whole", 409)
    if not (reason or "").strip():
        raise BooksError("give a reason so the preparer can fix it")
    con.execute("UPDATE entries SET status='draft', reject_reason=?, first_approver=NULL WHERE id=?",
                (reason.strip()[:500], entry_id))
    audit(con, actor, e["entity_id"], "entry.reject", f"entry:{e['doc_num']}", reason=reason.strip())


def void_entry(con, actor, entry_id) -> None:
    require(actor, "preparer")
    e = entry_row(con, entry_id)
    if e["status"] != "draft":
        raise BooksError("only a draft can be voided; reverse a posted entry instead", 409)
    if actor["id"] != e["created_by"]:
        if RANK[actor["role"]] < RANK["approver"]:
            raise BooksError("you can void only your own drafts", 403)
        require(actor, "approver")  # someone else's draft: this asks for the password in the Hermes tab
    con.execute("DELETE FROM statement_matches WHERE line_id IN"
                " (SELECT line_id FROM statement_matches WHERE entry_id=?)", (entry_id,))
    con.execute("UPDATE entries SET status='void' WHERE id=?", (entry_id,))
    audit(con, actor, e["entity_id"], "entry.void", f"entry:{e['doc_num']}")


def reverse_entry(con, actor, entry_id, tx_date, reason) -> int:
    """Create the mirror-image entry. It goes through the same approval as any other."""
    require(actor, "preparer")
    e = entry_row(con, entry_id)
    if e["status"] != "posted":
        raise BooksError("only a posted entry can be reversed", 409)
    if e["reversed_by"] or con.execute("SELECT 1 FROM entries WHERE reversal_of=? AND status<>'void'",
                                       (entry_id,)).fetchone():
        raise BooksError("this entry is already reversed or has a reversal waiting", 409)
    if e["reversal_of"]:
        raise BooksError("a reversal cannot itself be reversed; enter a new entry")
    if not (reason or "").strip():
        raise BooksError("a reason is required to reverse an entry")
    doc = con.execute("SELECT * FROM documents WHERE entry_id=?", (entry_id,)).fetchone()
    if doc and con.execute("SELECT 1 FROM applications a JOIN documents p ON p.id=a.payment_id"
                           " JOIN entries pe ON pe.id=p.entry_id WHERE a.target_id=?"
                           " AND pe.status<>'void' AND pe.reversed_by IS NULL", (doc["id"],)).fetchone():
        raise BooksError("payments are applied to this document; reverse them first")
    if doc and con.execute("SELECT COUNT(DISTINCT account_id) FROM lines WHERE entry_id=?",
                           (entry_id,)).fetchone()[0] == 1:
        raise BooksError("this document came over from QuickBooks with its history; use a credit instead", 409)
    lines = [{"account": r["number"], "debit": r["credit_cents"] / 100, "credit": r["debit_cents"] / 100}
             for r in con.execute("SELECT a.number, l.debit_cents, l.credit_cents FROM lines l"
                                  " JOIN accounts a ON a.id=l.account_id WHERE l.entry_id=?", (entry_id,))]
    ent = dict(con.execute("SELECT * FROM entities WHERE id=?", (e["entity_id"],)).fetchone())
    if date(tx_date) < e["tx_date"]:
        raise BooksError("a reversal cannot be dated before the entry it reverses")
    return create_entry(con, actor, ent, tx_date, f"Reversal of {e['doc_num']}: {reason.strip()}", lines,
                        payee=e["payee"], entry_type="reversal", submit=True, reversal_of=entry_id,
                        allow_control=True)


def get_entry(con, actor, entry_id) -> dict:
    e = entry_row(con, entry_id)
    names = {r["id"]: r["name"] for r in con.execute("SELECT id,name FROM users")}
    for k in ("created_by", "submitted_by", "first_approver", "approved_by"):
        e[k + "_name"] = names.get(e[k])
    e["lines"] = [dict(r) for r in con.execute(
        "SELECT a.number, a.name, l.debit_cents, l.credit_cents, l.memo FROM lines l JOIN accounts a"
        " ON a.id=l.account_id WHERE l.entry_id=? ORDER BY l.id", (entry_id,))]
    e["entity"] = con.execute("SELECT code FROM entities WHERE id=?", (e["entity_id"],)).fetchone()[0]
    e["warnings"] = warnings_for(con, e)
    due = con.execute("SELECT reverse_on FROM auto_reversals WHERE entry_id=?", (entry_id,)).fetchone()
    e["reverse_on"] = due["reverse_on"] if due else None
    e["attachments"] = [dict(r) for r in con.execute(
        "SELECT a.id,a.name,a.size,a.sha256,a.uploaded_by,a.uploaded_at,u.name AS uploaded_by_name FROM attachments a"
        " JOIN users u ON u.id=a.uploaded_by WHERE a.entry_id=? ORDER BY a.id", (entry_id,))]
    e["rules"] = approval_rules(con, e)
    if actor.get("tab"):
        e["rules"]["password_required"] = True
    e["approve_block"] = approve_block(con, actor, e)
    e["history"] = [dict(r) for r in con.execute(
        "SELECT at, username, action, detail FROM audit WHERE entity_id=? AND object=? ORDER BY id",
        (e["entity_id"], f"entry:{e['doc_num']}"))]
    return e


def list_entries(con, ent, status=None, limit=200) -> list[dict]:
    sql = ("SELECT e.id,e.doc_num,e.tx_date,e.entry_type,e.payee,e.memo,e.status,e.total_cents,"
           "e.reversed_by,e.reversal_of,e.reject_reason,e.first_approver,u.name AS created_by_name"
           " FROM entries e JOIN users u ON u.id=e.created_by WHERE e.entity_id=?")
    args = [ent["id"]]
    if status:
        sql += " AND e.status=?"
        args.append(status)
    return [dict(r) for r in con.execute(sql + " ORDER BY e.id DESC LIMIT ?", args + [min(int(limit), 1000)])]
