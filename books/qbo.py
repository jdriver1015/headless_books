"""Bring a company over from QuickBooks Online using its exported reports.

Nothing posts on import. Everything arrives as one batch that a second person approves,
and the import is refused unless it reproduces the QuickBooks trial balance to the cent.
"""
import base64
import csv
import datetime as dt
import io
import json
import re
import zipfile

from . import core
from .core import BooksError, audit, cents, money, require, require_human

FILES = {"accounts": "Account List", "trial_balance": "Trial Balance", "journal": "Journal",
         "customers": "Customer list", "vendors": "Vendor list",
         "ar_detail": "A/R Aging Detail", "ap_detail": "A/P Aging Detail"}

TYPES = {
    "bank": ("asset", "bank"), "accounts receivable": ("asset", "accounts_receivable"),
    "other current asset": ("asset", "current_asset"), "fixed asset": ("asset", "fixed_asset"),
    "other asset": ("asset", "other_asset"), "accounts payable": ("liability", "accounts_payable"),
    "credit card": ("liability", "current_liability"), "other current liability": ("liability", "current_liability"),
    "long term liability": ("liability", "long_term_liability"), "equity": ("equity", "equity"),
    "income": ("revenue", "revenue"), "other income": ("revenue", "other_income"),
    "cost of goods sold": ("expense", "cost_of_revenue"), "expense": ("expense", "operating_expense"),
    "other expense": ("expense", "other_expense"),
}
NUMBER_BASE = {"asset": 1000, "liability": 2000, "equity": 3000, "revenue": 4000, "expense": 6000}


# ---- reading files --------------------------------------------------------------
def _grid(upload) -> list[list]:
    """upload = {name, data(base64)} for a .csv or .xlsx export."""
    try:
        raw = base64.b64decode(upload.get("data") or "", validate=True)
    except ValueError:
        raise BooksError("a file did not upload correctly")
    if not raw or len(raw) > 20_000_000:
        raise BooksError("each file must be under 20 MB and not empty")
    name = str(upload.get("name") or "").lower()
    if name.endswith(".xlsx"):
        try:
            unpacked = sum(i.file_size for i in zipfile.ZipFile(io.BytesIO(raw)).infolist())
        except zipfile.BadZipFile:
            unpacked = 0
        if unpacked > 200_000_000:
            raise BooksError(f"{upload.get('name')} is too large once unpacked")
        try:
            from openpyxl import load_workbook
        except ImportError:
            raise BooksError("Excel files need the openpyxl library; export the file as CSV instead")
        try:
            sheet = load_workbook(io.BytesIO(raw), read_only=True).worksheets[0]
            rows = []
            for r in sheet.iter_rows(values_only=True, max_col=60):
                rows.append(list(r))
                if len(rows) > 200_000:
                    break
        except Exception:
            raise BooksError(f"{upload.get('name')} is not a readable Excel file")
    elif name.endswith(".csv"):
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("cp1252", errors="replace")
        rows = list(csv.reader(io.StringIO(text)))
    else:
        raise BooksError("export from QuickBooks as Excel (.xlsx) or CSV")
    if len(rows) > 200_000:
        raise BooksError(f"{upload.get('name')} has more than 200,000 rows")
    return [[_cell(c) for c in r] for r in rows]


def _cell(value):
    if isinstance(value, str):
        value = value.replace("\xa0", " ").strip()
        literal = re.fullmatch(r"=\s*(-?\d+(?:\.\d+)?)", value)  # QuickBooks writes amounts as =123.45
        if literal:
            return float(literal.group(1))
    return "" if value is None else value


def _norm(text) -> str:
    return re.sub(r"\s+", " ", str(text).strip().lower().rstrip("."))


def _table(grid, label, wanted: dict) -> list[dict]:
    """Find the header row (reports start with title lines) and return rows keyed by our names.

    wanted = {key: (aliases, required)}; an alias of "" means an unlabelled first column."""
    seen = []
    for n, row in enumerate(grid[:25]):
        heads = [_norm(c) for c in row]
        found = {}
        for key, (aliases, _req) in wanted.items():
            for alias in aliases:
                if alias == "" and heads and heads[0] == "":
                    found[key] = 0
                    break
                if alias and alias in heads:
                    found[key] = heads.index(alias)
                    break
        if all(k in found for k, (_a, req) in wanted.items() if req):
            return [{"_row": i + 1, **{k: (r[c] if c < len(r) else "") for k, c in found.items()}}
                    for i, r in enumerate(grid) if i > n and any(str(c) != "" for c in r)]
        seen = max(seen, [h for h in heads if h], key=len)
    need = ", ".join(a[0] or "account name" for a, req in wanted.values() if req)
    raise BooksError(f"{label}: could not find the columns ({need}). Columns seen: {', '.join(seen) or 'none'}")


def _amount(value, label) -> int:
    if value == "":
        return 0
    if isinstance(value, float):
        value = f"{value:.2f}"
    return cents(value, label)


def _date(value, label) -> str:
    if isinstance(value, (dt.datetime, dt.date)):
        return value.strftime("%Y-%m-%d")
    for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%m/%d/%y"):
        try:
            return dt.datetime.strptime(str(value).strip(), fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    raise BooksError(f"{label}: not a date: {value!r}")


def _is_total(text) -> bool:
    return _norm(text) == "total" or _norm(text).startswith("total for ")


# ---- accounts -------------------------------------------------------------------
def _account_type(raw, detail, name):
    key = _norm(raw).replace("-", " ").replace(" (a/r)", "").replace(" (a/p)", "").replace("(a/r)", "").replace("(a/p)", "")
    key = key.strip()
    if key not in TYPES and key.endswith("ies"):
        key = key[:-3] + "y"
    if key not in TYPES and key.endswith("s"):
        key = key[:-1]
    if key not in TYPES:
        raise BooksError(f"account {name}: unknown QuickBooks type {raw!r}")
    kind, subtype = TYPES[key]
    squashed = re.sub(r"[^a-z]", "", f"{detail}".lower())
    if "accumulateddepreciation" in squashed or "accumulatedamortization" in squashed:
        subtype = "accumulated_depreciation"
    if kind == "equity" and ("retainedearnings" in squashed or _norm(name).endswith("retained earnings")):
        subtype = "retained_earnings"
    return kind, subtype


class Chart:
    """Resolve the names QuickBooks prints ("6000 Utilities:Water") to our accounts."""

    def __init__(self):
        self.by_key = {}

    def add(self, account, number, full_name):
        for key in (full_name, f"{number} {full_name}" if number else "", number):
            if key:
                self.by_key[_norm(key)] = account

    def find(self, text):
        key = _norm(text)
        if key in self.by_key:
            return self.by_key[key]
        # "1000 Cash:1010 Operating" -> "Cash:Operating"
        stripped = ":".join(re.sub(r"^\d+(\.\d+)?\s+", "", part) for part in key.split(":"))
        return self.by_key.get(stripped)


def _import_accounts(con, actor, ent, grid) -> Chart:
    rows = _table(grid, FILES["accounts"], {
        "name": (["full name", "account", "account name", "name"], True),
        "type": (["type", "account type"], True), "detail": (["detail type"], False),
        "number": (["account #", "account number", "number", "account no"], False)})
    existing = {r["number"]: dict(r) for r in con.execute("SELECT * FROM accounts WHERE entity_id=?", (ent["id"],))}
    by_name = {_norm(a["name"]): a for a in existing.values()}
    parsed, taken = [], set()
    for r in rows:
        name = str(r["name"])
        if not name or not str(r["type"]) or _is_total(name):
            continue
        number = r.get("number", "")
        number = str(int(number)) if isinstance(number, float) and number.is_integer() else str(number)
        kind, subtype = _account_type(r["type"], r.get("detail", ""), name)
        if _norm(name) in [_norm(p[0]) for p in parsed] or (number and number in taken):
            raise BooksError(f"{FILES['accounts']}: {number or name} appears twice")
        taken.add(number)
        parsed.append((name, number, kind, subtype))
    if not parsed:
        raise BooksError(f"{FILES['accounts']}: no accounts found")
    chart, kept = Chart(), set()
    for name, number, kind, subtype in parsed:
        old = by_name.get(_norm(name)) or existing.get(number)
        if old and old["number"] in kept:
            old = None
        use = number
        if not use:
            use = old["number"] if old else None
        if not use:
            use = str(NUMBER_BASE[kind])
            while use in taken or use in existing:
                use = str(int(use) + 1)
        taken.add(use)
        if old:
            if use != old["number"] and use in existing:
                use = old["number"]
            con.execute("UPDATE accounts SET number=?, name=?, type=?, subtype=?, active=1 WHERE id=?",
                        (use, name, kind, subtype, old["id"]))
            account_id = old["id"]
        else:
            account_id = con.execute("INSERT INTO accounts(entity_id,number,name,type,subtype) VALUES(?,?,?,?,?)",
                                     (ent["id"], use, name, kind, subtype)).lastrowid
        kept.add(use)
        chart.add({"id": account_id, "number": use, "name": name, "type": kind, "subtype": subtype}, number, name)
    # The books are empty, so starter accounts QuickBooks does not have are removed.
    for a in existing.values():
        row = con.execute("SELECT number FROM accounts WHERE id=?", (a["id"],)).fetchone()
        if row["number"] in kept:
            continue
        used = con.execute("SELECT 1 FROM lines WHERE account_id=? UNION SELECT 1 FROM bank_accounts WHERE account_id=?",
                           (a["id"], a["id"])).fetchone()
        if used:
            con.execute("UPDATE accounts SET active=0 WHERE id=?", (a["id"],))
        else:
            con.execute("DELETE FROM accounts WHERE id=?", (a["id"],))
    audit(con, actor, ent["id"], "import.accounts", f"entity:{ent['code']}", count=len(parsed))
    return chart


# ---- other files ----------------------------------------------------------------
def _trial_balance(grid, chart) -> dict:
    """number -> debit less credit."""
    rows = _table(grid, FILES["trial_balance"], {
        "name": (["account", "account name", "full name", ""], True),
        "debit": (["debit"], True), "credit": (["credit"], True)})
    out, unknown = {}, []
    for r in rows:
        name = str(r["name"])
        if not name or _is_total(name):
            continue
        value = _amount(r["debit"], f"trial balance row {r['_row']}") - _amount(r["credit"], f"trial balance row {r['_row']}")
        account = chart.find(name)
        if account:
            out[account["number"]] = out.get(account["number"], 0) + value
        elif value:
            unknown.append(name)
    if unknown:
        raise BooksError("trial balance accounts missing from the Account List: " + ", ".join(unknown[:10]))
    if not out:
        raise BooksError("the trial balance has no amounts")
    if sum(out.values()):
        raise BooksError(f"the trial balance does not balance (off by {money(sum(out.values()))})")
    return out


def _journal(grid, chart, as_of) -> tuple[list, int]:
    rows = _table(grid, FILES["journal"], {
        "date": (["date", "transaction date"], True), "type": (["transaction type", "type"], False),
        "num": (["num", "no", "number"], False), "name": (["name"], False),
        "memo": (["memo/description", "memo", "description"], False),
        "account": (["account", "account name", "account full name", "full name"], True),
        "debit": (["debit"], True), "credit": (["credit"], True)})
    transactions, current, later = [], None, 0
    for r in rows:
        account_name, has_date = str(r["account"]), r["date"] != "" and not _is_total(r["date"])
        if has_date and re.search(r"\d+[/-]\d+", str(r["date"])):
            current = {"row": r["_row"], "date": _date(r["date"], f"journal row {r['_row']}"),
                       "type": str(r.get("type", "")), "num": str(r.get("num", "")), "name": str(r.get("name", "")),
                       "memo": str(r.get("memo", "")), "lines": []}
            transactions.append(current)
        elif has_date or _is_total(r["date"]):
            current = None if _is_total(r["date"]) else current
        if not account_name:
            continue
        value = _amount(r["debit"], f"journal row {r['_row']}") - _amount(r["credit"], f"journal row {r['_row']}")
        if not value:
            continue
        if current is None:
            raise BooksError(f"journal row {r['_row']}: a line has no transaction date above it")
        account = chart.find(account_name)
        if not account:
            raise BooksError(f"journal row {r['_row']}: account {account_name!r} is not in the Account List")
        current["lines"].append((account["number"], value, str(r.get("memo", ""))))
    out = []
    for t in transactions:
        if not t["lines"]:
            continue  # voided transactions carry no amounts
        if t["date"] > as_of:
            later += 1
            continue
        if sum(x[1] for x in t["lines"]):
            raise BooksError(f"journal row {t['row']}: the transaction dated {t['date']} does not balance")
        out.append(t)
    return sorted(out, key=lambda t: t["date"]), later


def _open_items(grid, label, party_aliases, as_of) -> list[dict]:
    rows = _table(grid, label, {
        "date": (["date", "transaction date"], True), "type": (["transaction type", "type"], False),
        "num": (["num", "no", "number"], False), "party": (party_aliases + ["name"], True),
        "due": (["due date"], False), "open": (["open balance"], True)})
    out, credits = [], []
    for r in rows:
        if not re.search(r"\d+[/-]\d+", str(r["date"])) or not str(r["party"]):
            continue
        value = _amount(r["open"], f"{label} row {r['_row']}")
        if value < 0:
            credits.append(f"{r['party']} {money(value)}")
            continue
        if not value:
            continue
        date = _date(r["date"], f"{label} row {r['_row']}")
        if date > as_of:
            raise BooksError(f"{label} row {r['_row']}: dated after the cutover date")
        due = _date(r["due"], f"{label} row {r['_row']}") if r.get("due", "") != "" else date
        num = r.get("num", "")
        num = str(int(num)) if isinstance(num, float) and num.is_integer() else str(num)
        out.append({"party": str(r["party"]), "date": date, "due": max(due, date), "number": num, "open": value})
    if credits:
        raise BooksError(f"{label} has unapplied credits, which cannot be carried over. Apply them in QuickBooks"
                         " and export again: " + "; ".join(credits[:8]))
    return out


def _party_id(con, ent, kind, name, email="") -> int:
    row = con.execute("SELECT id FROM parties WHERE entity_id=? AND kind=? AND lower(name)=lower(?)",
                      (ent["id"], kind, name)).fetchone()
    if row:
        return row["id"]
    return con.execute("INSERT INTO parties(entity_id,kind,name,email) VALUES(?,?,?,?)",
                       (ent["id"], kind, name, email)).lastrowid


def _import_parties(con, ent, grid, kind) -> int:
    rows = _table(grid, FILES[kind + "s"], {
        "name": ([kind, f"{kind} full name", f"{kind} display name", "display name", "full name", "name"], True),
        "email": (["email", "email address"], False)})
    count = 0
    for r in rows:
        name = str(r["name"])
        if name and not _is_total(name) and not re.match(r"^\w+day, ", name):
            _party_id(con, ent, kind, name[:200], str(r.get("email", ""))[:200])
            count += 1
    return count


# ---- the import -------------------------------------------------------------------
def _line(number, value, memo=""):
    side = "debit" if value > 0 else "credit"
    return {"account": number, side: f"{abs(value) // 100}.{abs(value) % 100:02d}", "memo": memo[:200]}


def run_import(con, actor, ent, as_of, files: dict) -> dict:
    """Stage the whole company as one batch awaiting approval. The caller rolls back for a preview."""
    require(actor, "approver")
    require_human(actor, "importing")
    core.date(as_of, "cutover date")
    if as_of > core.today():
        raise BooksError("the cutover date is in the future")
    files = {k: v for k, v in (files or {}).items() if k in FILES and v}
    for key in ("accounts", "trial_balance"):
        if key not in files:
            raise BooksError(f"the {FILES[key]} file is required")
    if con.execute("SELECT 1 FROM entries WHERE entity_id=? AND status<>'void'", (ent["id"],)).fetchone():
        raise BooksError("this company already has entries; import into an empty company")
    for table in ("bank_rules", "schedules"):
        if con.execute(f"SELECT 1 FROM {table} WHERE entity_id=?", (ent["id"],)).fetchone():
            raise BooksError("import before setting up bank rules, recurring entries or budgets")
    if con.execute("SELECT 1 FROM budgets b JOIN accounts a ON a.id=b.account_id WHERE a.entity_id=?",
                   (ent["id"],)).fetchone():
        raise BooksError("import before setting up bank rules, recurring entries or budgets")
    if core.closed_through(con, ent["id"]):
        raise BooksError("this company has a closed period")

    chart = _import_accounts(con, actor, ent, _grid(files["accounts"]))
    target = _trial_balance(_grid(files["trial_balance"]), chart)
    accounts = {a["number"]: a for a in chart.by_key.values()}
    warnings, entry_ids = [], []
    parties = {k: _import_parties(con, ent, _grid(files[k + "s"]), k)
               for k in ("customer", "vendor") if k + "s" in files}

    items = {}
    for key, kind, subtype, sign, aliases in (
            ("ar_detail", "invoice", "accounts_receivable", 1, ["customer", "customer full name", "customer display name"]),
            ("ap_detail", "bill", "accounts_payable", -1, ["vendor", "vendor display name", "vendor full name"])):
        controls = [n for n, a in accounts.items() if a["subtype"] == subtype]
        with_balance = [n for n in controls if target.get(n)]
        if len(with_balance) > 1:
            raise BooksError(f"more than one {subtype.replace('_', ' ')} account has a balance; combine them first")
        control_total = sign * sum(target.get(n, 0) for n in controls)
        found = _open_items(_grid(files[key]), FILES[key], aliases, as_of) if key in files else []
        total = sum(x["open"] for x in found)
        if total != control_total:
            raise BooksError(f"{FILES[key]} totals {money(total)} but the trial balance shows {money(control_total)}."
                             + ("" if key in files else f" Add the {FILES[key]} file."))
        if found:
            items[kind] = (with_balance[0], sign, found)

    def stage(date, memo, lines, payee="", entry_type="opening"):
        eid = core.create_entry(con, actor, ent, date, memo, lines, payee=payee, entry_type=entry_type,
                                submit=True, allow_control=True)
        entry_ids.append(eid)
        return eid

    history = "journal" in files
    if history:
        transactions, later = _journal(_grid(files["journal"]), chart, as_of)
        if not transactions:
            raise BooksError("the journal has no transactions on or before the cutover date")
        if later:
            warnings.append(f"{later} journal transactions after {as_of} were left out.")
        for t in transactions:
            label = f"QuickBooks {t['type'] or 'transaction'}{' #' + t['num'] if t['num'] else ''}"
            stage(t["date"], f"{label}: {t['memo']}" if t["memo"] else label,
                  [_line(n, v, m) for n, v, m in t["lines"]], payee=t["name"], entry_type="import")

    clearing = None
    if not history:
        if items:
            number = "3950"
            while con.execute("SELECT 1 FROM accounts WHERE entity_id=? AND number=?", (ent["id"], number)).fetchone():
                number = str(int(number) + 1)
            con.execute("INSERT INTO accounts(entity_id,number,name,type,subtype) VALUES(?,?,?,'equity','equity')",
                        (ent["id"], number, "Import Clearing"))
            clearing = number
        lines = [_line(n, v) for n, v in sorted(target.items())
                 if v and accounts[n]["subtype"] not in ("accounts_receivable", "accounts_payable")]
        for control, sign, found in items.values():
            lines.append(_line(clearing, sign * sum(x["open"] for x in found), "Open items listed separately"))
        lines = [x for x in lines if x.get("debit", x.get("credit")) != "0.00"]
        stage(as_of, f"Opening balances from QuickBooks as of {as_of}", lines)

    open_counts = {}
    for kind, (control, sign, found) in items.items():
        party_kind = "customer" if kind == "invoice" else "vendor"
        other = control if history else clearing
        for x in found:
            amount = sign * x["open"]
            eid = stage(as_of, f"Open {kind} {x['number']} carried over from QuickBooks".replace("  ", " "),
                        [_line(control, amount), _line(other, -amount)], payee=x["party"])
            con.execute("INSERT INTO documents(entity_id,kind,party_id,number,doc_date,due_date,total_cents,entry_id)"
                        " VALUES(?,?,?,?,?,?,?,?)",
                        (ent["id"], kind, _party_id(con, ent, party_kind, x["party"]),
                         x["number"] or "QB-" + core.entry_row(con, eid)["doc_num"], x["date"], x["due"], x["open"], eid))
        open_counts[kind] = len(found)

    proof = _proof(con, ent, accounts, target, entry_ids, as_of)
    differences = [p for p in proof if p["difference_cents"]]
    if differences:
        raise BooksError("the import does not reproduce the QuickBooks trial balance. "
                         + "; ".join(f"{p['number']} {p['name']} off by {money(p['difference_cents'])}"
                                     for p in differences[:8])
                         + (". Check that the journal covers all dates through the cutover." if history else ""))
    if not history:
        warnings.append("No journal file: balances come over as of the cutover date, without transaction history.")
    summary = {"accounts": len(accounts), "entries": len(entry_ids), "parties": parties, "open_items": open_counts,
               "mode": "history" if history else "balances", "warnings": warnings, "proof": proof}
    batch = con.execute("INSERT INTO import_batches(entity_id,as_of,created_by,created_at,summary) VALUES(?,?,?,?,?)",
                        (ent["id"], as_of, actor["id"], core.now(), json.dumps(summary))).lastrowid
    con.executemany("INSERT INTO batch_entries(batch_id,entry_id) VALUES(?,?)", [(batch, e) for e in entry_ids])
    audit(con, actor, ent["id"], "import.stage", f"import:{batch}", entries=len(entry_ids), as_of=as_of,
          files={k: str(v.get("name"))[:100] for k, v in files.items()})
    return {"batch_id": batch, "as_of": as_of, **summary}


def _proof(con, ent, accounts, target, entry_ids, as_of) -> list[dict]:
    """Compare staged balances to the trial balance the way QuickBooks presents it."""
    year_start = as_of[:4] + "-01-01"
    ids = set(entry_ids)
    total, this_year = {}, {}
    for r in con.execute("SELECT e.id, e.tx_date, a.number, l.debit_cents-l.credit_cents AS v FROM lines l"
                         " JOIN entries e ON e.id=l.entry_id JOIN accounts a ON a.id=l.account_id WHERE e.entity_id=?",
                         (ent["id"],)):
        if r["id"] in ids:
            total[r["number"]] = total.get(r["number"], 0) + r["v"]
            if r["tx_date"] >= year_start:
                this_year[r["number"]] = this_year.get(r["number"], 0) + r["v"]
    income = [n for n, a in accounts.items() if a["type"] in ("revenue", "expense")]
    prior_earnings = sum(total.get(n, 0) - this_year.get(n, 0) for n in income)  # debit less credit
    retained = next((n for n, a in sorted(accounts.items()) if a["subtype"] == "retained_earnings"), None)
    if prior_earnings and not retained:
        raise BooksError("the history has prior-year results but the Account List has no Retained Earnings account")
    out = []
    for n, a in sorted(accounts.items()):
        ours = this_year.get(n, 0) if n in income else total.get(n, 0) + (prior_earnings if n == retained else 0)
        theirs = target.get(n, 0)
        if ours or theirs:
            out.append({"number": n, "name": a["name"], "quickbooks_cents": theirs, "imported_cents": ours,
                        "difference_cents": ours - theirs})
    return out


# ---- approval of a batch -----------------------------------------------------------
def batches(con, ent, actor) -> list[dict]:
    out = []
    for r in con.execute("SELECT b.*, u.name AS imported_by FROM import_batches b JOIN users u ON u.id=b.created_by"
                         " WHERE b.entity_id=? ORDER BY b.id DESC", (ent["id"],)):
        b = dict(r)
        b["summary"] = json.loads(b["summary"])
        b["status"] = "posted" if b["approved_at"] else "rejected" if b["rejected_at"] else "pending"
        b["confirm_phrase"] = _phrase(ent, b)
        b["approve_block"] = _block(con, ent, actor, b)
        out.append(b)
    return out


def _phrase(ent, b) -> str:
    return f"I approve importing {b['summary']['entries']} entries into {ent['code']} as of {b['as_of']}."


def _batch(con, ent, batch_id) -> dict:
    r = con.execute("SELECT * FROM import_batches WHERE id=? AND entity_id=?", (batch_id, ent["id"])).fetchone()
    if not r:
        raise BooksError("unknown import", 404)
    b = dict(r)
    b["summary"] = json.loads(b["summary"])
    return b


def _largest(con, batch_id) -> int:
    return con.execute("SELECT MAX(e.total_cents) FROM batch_entries x JOIN entries e ON e.id=x.entry_id"
                       " WHERE x.batch_id=?", (batch_id,)).fetchone()[0] or 0


def _block(con, ent, actor, b) -> str:
    if b["approved_at"] or b["rejected_at"]:
        return "this import is already decided"
    if actor["kind"] != "human" or core.RANK[actor["role"]] < core.RANK["approver"]:
        return "only a person with the approver role can approve"
    if actor["id"] == b["created_by"]:
        return "you ran this import, so someone else must approve it"
    if actor["id"] == b["first_approver"]:
        return "you already approved it; a second approver is needed"
    if actor["limit_cents"] is not None and _largest(con, b["id"]) > actor["limit_cents"]:
        return "it contains entries above your approval limit"
    return ""


def approve_batch(con, actor, ent, batch_id, confirm, password) -> str:
    b = _batch(con, ent, batch_id)
    why = _block(con, ent, actor, b)
    if why:
        raise BooksError(why, 403)
    if (confirm or "").strip() != _phrase(ent, b):
        raise BooksError("the confirmation does not match: " + _phrase(ent, b))
    core.confirm_password(con, actor, password, "approving an import needs your password; it was missing or wrong")
    if _largest(con, batch_id) >= ent["dual_cents"] and not b["first_approver"]:
        con.execute("UPDATE import_batches SET first_approver=? WHERE id=?", (actor["id"], batch_id))
        audit(con, actor, ent["id"], "import.first_approval", f"import:{batch_id}")
        return "pending"
    at = core.now()
    for e in con.execute("SELECT e.* FROM batch_entries x JOIN entries e ON e.id=x.entry_id WHERE x.batch_id=?"
                         " AND e.status='pending'", (batch_id,)).fetchall():
        core.check_open(con, ent["id"], e["tx_date"])
        con.execute("UPDATE entries SET status='posted', approved_by=?, posted_at=? WHERE id=?",
                    (actor["id"], at, e["id"]))
        audit(con, actor, ent["id"], "entry.post", f"entry:{e['doc_num']}", total=e["total_cents"], import_batch=batch_id)
    con.execute("UPDATE import_batches SET approved_by=?, approved_at=? WHERE id=?", (actor["id"], at, batch_id))
    audit(con, actor, ent["id"], "import.approve", f"import:{batch_id}")
    return "posted"


def reject_batch(con, actor, ent, batch_id, reason) -> None:
    require(actor, "approver")
    require_human(actor, "rejecting an import")
    b = _batch(con, ent, batch_id)
    if b["approved_at"] or b["rejected_at"]:
        raise BooksError("this import is already decided", 409)
    if not (reason or "").strip():
        raise BooksError("give a reason")
    # Pending documents cannot have been paid, so remove them rather than list them as void.
    con.execute("DELETE FROM documents WHERE entry_id IN (SELECT entry_id FROM batch_entries WHERE batch_id=?)",
                (batch_id,))
    for e in con.execute("SELECT e.id FROM batch_entries x JOIN entries e ON e.id=x.entry_id WHERE x.batch_id=?",
                         (batch_id,)).fetchall():
        con.execute("UPDATE entries SET status='draft' WHERE id=? AND status='pending'", (e["id"],))
        con.execute("UPDATE entries SET status='void' WHERE id=? AND status='draft'", (e["id"],))
    con.execute("UPDATE import_batches SET rejected_at=?, reject_reason=? WHERE id=?",
                (core.now(), reason.strip()[:500], batch_id))
    audit(con, actor, ent["id"], "import.reject", f"import:{batch_id}", reason=reason.strip())
