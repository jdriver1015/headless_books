"""Standard financial reports, built only from posted entries.

Every report has the same shape so one renderer serves the web, CSV, Excel, PDF and MCP:
{title, subtitle, columns:[{key,label,type}], rows:[{..., style, account}], checks:[{label,ok}]}
Amounts are integer cents.
"""
import datetime as dt
import json

from . import core, modules
from .core import BooksError, money

NAMES = {
    "trial_balance": "Trial Balance", "balance_sheet": "Balance Sheet", "income_statement": "Income Statement",
    "monthly_income": "Trailing 12 Months", "cash_flow": "Statement of Cash Flows",
    "general_ledger": "General Ledger", "journal": "Journal", "ar_aging": "A/R Aging",
    "ap_aging": "A/P Aging", "bank_reconciliation": "Bank Reconciliation",
    "unposted": "Unposted Entries", "audit_trail": "Audit Trail", "budget_vs_actual": "Budget vs Actual",
    "combined_balance_sheet": "Combined Balance Sheet", "combined_income_statement": "Combined Income Statement",
}
NEEDS = {
    "trial_balance": ["as_of"], "balance_sheet": ["as_of", "compare_as_of"],
    "income_statement": ["start", "end", "compare"], "monthly_income": ["end"], "cash_flow": ["start", "end"],
    "general_ledger": ["start", "end", "account"], "journal": ["start", "end"], "ar_aging": ["as_of"],
    "ap_aging": ["as_of"], "bank_reconciliation": ["statement"], "unposted": [], "audit_trail": ["start", "end"],
    "budget_vs_actual": ["start", "end"], "combined_balance_sheet": ["as_of"],
    "combined_income_statement": ["start", "end"],
}


def col(key, label, type="money"):
    return {"key": key, "label": label, "type": type}


def row(style="", **cells):
    return {"style": style, **cells}


def _balances(con, ent, start=None, end="9999-12-31") -> dict:
    """account_id -> debits minus credits of posted lines in the date range."""
    sql = ("SELECT l.account_id, SUM(l.debit_cents-l.credit_cents) FROM lines l JOIN entries e ON e.id=l.entry_id"
           " WHERE e.entity_id=? AND e.status='posted' AND e.tx_date<=?")
    args = [ent["id"], end]
    if start:
        sql += " AND e.tx_date>=?"
        args.append(start)
    return {r[0]: r[1] for r in con.execute(sql + " GROUP BY l.account_id", args)}


def _accounts(con, ent) -> list[dict]:
    return [dict(r) for r in con.execute("SELECT * FROM accounts WHERE entity_id=? ORDER BY number", (ent["id"],))]


def _day(d, days=-1) -> str:
    return (dt.date.fromisoformat(d) + dt.timedelta(days=days)).isoformat()


def _year_back(d) -> str:
    x = dt.date.fromisoformat(d)
    try:
        return x.replace(year=x.year - 1).isoformat()
    except ValueError:
        return x.replace(year=x.year - 1, day=28).isoformat()


def _closed_balances(con, ent, accounts, as_of):
    """Balances with prior years closed: income accounts show this year only, and earlier results sit
    in retained earnings. Returns (balances, prior-year result not yet placed in any account)."""
    bal = dict(_balances(con, ent, end=as_of))
    prior = _balances(con, ent, end=f"{int(as_of[:4]) - 1}-12-31")
    carried = 0  # debits less credits
    for a in accounts:
        if a["type"] in ("revenue", "expense") and prior.get(a["id"]):
            bal[a["id"]] = bal.get(a["id"], 0) - prior[a["id"]]
            carried += prior[a["id"]]
    retained = next((a["id"] for a in accounts if a["subtype"] == "retained_earnings"), None)
    if retained and carried:
        bal[retained] = bal.get(retained, 0) + carried
        carried = 0
    return bal, carried


def trial_balance(con, ent, as_of):
    accounts = _accounts(con, ent)
    bal, carried = _closed_balances(con, ent, accounts, as_of)
    rows, dr, cr = [], 0, 0
    if carried:
        dr, cr = max(carried, 0), max(-carried, 0)
        rows.append(row(number="", name="Prior years' earnings", debit=dr or None, credit=cr or None))
    for a in accounts:
        v = bal.get(a["id"], 0)
        if not v:
            continue
        dr, cr = dr + max(v, 0), cr + max(-v, 0)
        rows.append(row(number=a["number"], name=a["name"], debit=max(v, 0) or None, credit=max(-v, 0) or None,
                        account=a["number"]))
    rows.append(row("total", name="Total", debit=dr, credit=cr))
    return dict(subtitle=f"As of {as_of}", rows=rows,
                columns=[col("number", "Account", "text"), col("name", "Name", "text"),
                         col("debit", "Debit"), col("credit", "Credit")],
                checks=[{"label": "Debits equal credits", "ok": dr == cr}])


def _snapshot(con, ent, accounts, as_of):
    """(balances, prior years' earnings, current year earnings) at a date."""
    bal = _balances(con, ent, end=as_of)
    prior = _balances(con, ent, end=f"{int(as_of[:4]) - 1}-12-31")
    income = [a["id"] for a in accounts if a["type"] in ("revenue", "expense")]
    total_ni = -sum(bal.get(i, 0) for i in income)
    prior_ni = -sum(prior.get(i, 0) for i in income)
    return bal, prior_ni, total_ni - prior_ni


def balance_sheet(con, ent, as_of, compare_as_of=None):
    dates = [as_of] + ([compare_as_of] if compare_as_of else [])
    accounts = _accounts(con, ent)
    keys = [f"v{i}" for i in range(len(dates))]
    rows, balanced = _balance_rows(accounts, [_snapshot(con, ent, accounts, d) for d in dates], keys)
    return dict(subtitle=f"As of {as_of}", rows=rows,
                columns=[col("name", "Account", "text")] + [col(k, d) for k, d in zip(keys, dates)],
                checks=[{"label": "Assets equal liabilities plus equity", "ok": balanced}])


def _balance_rows(accounts, snaps, keys):
    rows = []

    def section(title, types, sign, extra=()):
        totals = [0] * len(snaps)
        rows.append(row("section", name=title))
        for a in accounts:
            if a["type"] not in types:
                continue
            vals = [sign * s[0].get(a["id"], 0) for s in snaps]
            if not any(vals):
                continue
            totals = [t + v for t, v in zip(totals, vals)]
            rows.append(row(name=a["name"], account=a["number"], **dict(zip(keys, vals))))
        for label, vals in extra:
            if any(vals):
                totals = [t + v for t, v in zip(totals, vals)]
                rows.append(row(name=label, **dict(zip(keys, vals))))
        rows.append(row("subtotal", name=f"Total {title.lower()}", **dict(zip(keys, totals))))
        return totals

    assets = section("Assets", ("asset",), 1)
    liabs = section("Liabilities", ("liability",), -1)
    equity = section("Equity", ("equity",), -1,
                     [("Prior years' earnings", [s[1] for s in snaps]), ("Current year earnings", [s[2] for s in snaps])])
    both = [a + b for a, b in zip(liabs, equity)]
    rows.append(row("total", name="Total liabilities and equity", **dict(zip(keys, both))))
    return rows, assets == both


def budget_vs_actual(con, ent, start, end):
    """Whole months. Variance is favourable when positive: more revenue or less expense than budget."""
    first, last = start[:7], end[:7]
    actual = _balances(con, ent, f"{first}-01", f"{last}-31")
    budget = {r[0]: r[1] for r in con.execute(
        "SELECT b.account_id, SUM(b.amount_cents) FROM budgets b JOIN accounts a ON a.id=b.account_id"
        " WHERE a.entity_id=? AND b.month BETWEEN ? AND ? GROUP BY b.account_id", (ent["id"], first, last))}
    rows, net_a, net_b = [], 0, 0
    for title, kind, sign in (("Revenue", "revenue", -1), ("Expenses", "expense", 1)):
        members, total_a, total_b = [], 0, 0
        for a in _accounts(con, ent):
            if a["type"] != kind:
                continue
            x, y = sign * actual.get(a["id"], 0), budget.get(a["id"], 0)
            if not x and not y:
                continue
            total_a, total_b = total_a + x, total_b + y
            members.append(row(name=a["name"], account=a["number"], actual=x, budget=y, variance=-sign * (x - y)))
        rows += [row("section", name=title), *members,
                 row("subtotal", name=f"Total {title.lower()}", actual=total_a, budget=total_b,
                     variance=-sign * (total_a - total_b))]
        net_a, net_b = net_a - sign * total_a, net_b - sign * total_b
    rows.append(row("total", name="Net income", actual=net_a, budget=net_b, variance=net_a - net_b))
    return dict(subtitle=f"{first} to {last}. Positive variance is favourable.", rows=rows, checks=[],
                columns=[col("name", "Account", "text"), col("actual", "Actual"), col("budget", "Budget"),
                         col("variance", "Variance")])


def _combined(con):
    """Every company's accounts merged on number, name and subtype."""
    companies = [dict(r) for r in con.execute("SELECT * FROM entities ORDER BY name")]
    merged, keyed = {}, []
    for c in companies:
        mapping = {}
        for a in _accounts(con, c):
            k = (a["number"], a["name"].lower(), a["subtype"])
            merged.setdefault(k, {**a, "id": k, "number": None if not a["number"] else a["number"]})
            mapping[a["id"]] = k
        keyed.append(mapping)
    accounts = [merged[k] for k in sorted(merged)]
    for a in accounts:
        a["number"] = None  # a combined line has no single ledger to open
    return companies, keyed, accounts


def _rekey(balances, mapping):
    return {mapping[i]: v for i, v in balances.items()}


def _with_total(sets):
    total = {}
    for s in sets:
        for k, v in s.items():
            total[k] = total.get(k, 0) + v
    return sets + [total]


def _company_columns(companies):
    keys = [f"v{i}" for i in range(len(companies) + 1)]
    return keys, [col("name", "Account", "text")] + [
        col(k, label) for k, label in zip(keys, [c["name"] for c in companies] + ["Combined"])]


def combined_balance_sheet(con, ent, as_of):
    companies, keyed, accounts = _combined(con)
    snaps = []
    for c, mapping in zip(companies, keyed):
        bal, prior, current = _snapshot(con, c, _accounts(con, c), as_of)
        snaps.append((_rekey(bal, mapping), prior, current))
    snaps.append((_with_total([s[0] for s in snaps])[-1], sum(s[1] for s in snaps), sum(s[2] for s in snaps)))
    keys, columns = _company_columns(companies)
    rows, balanced = _balance_rows(accounts, snaps, keys)
    return dict(subtitle=f"As of {as_of}. Intercompany balances are not eliminated.", rows=rows, columns=columns,
                company="All companies", checks=[{"label": "Assets equal liabilities plus equity", "ok": balanced}])


def combined_income_statement(con, ent, start, end):
    companies, keyed, accounts = _combined(con)
    sets = [_rekey(_balances(con, c, start, end), m) for c, m in zip(companies, keyed)]
    keys, columns = _company_columns(companies)
    return dict(subtitle=f"{start} to {end}. Intercompany activity is not eliminated.",
                rows=_income_rows(accounts, _with_total(sets), keys), columns=columns, company="All companies",
                checks=[])


def _income_rows(accounts, sets, keys):
    rows = []

    def section(title, subtypes, sign):
        totals = [0] * len(sets)
        members = []
        for a in accounts:
            if a["subtype"] in subtypes:
                vals = [sign * s.get(a["id"], 0) for s in sets]
                if any(vals):
                    members.append(row(name=a["name"], account=a["number"], **dict(zip(keys, vals))))
                    totals = [t + v for t, v in zip(totals, vals)]
        if members:
            rows.append(row("section", name=title))
            rows.extend(members)
            rows.append(row("subtotal", name=f"Total {title.lower()}", **dict(zip(keys, totals))))
        return totals

    def line(style, name, vals):
        rows.append(row(style, name=name, **dict(zip(keys, vals))))

    revenue = section("Revenue", ("revenue",), -1)
    cogs = section("Cost of revenue", ("cost_of_revenue",), 1)
    gross = [r - c for r, c in zip(revenue, cogs)]
    if any(cogs):
        line("subtotal", "Gross profit", gross)
    opex = section("Operating expenses", ("operating_expense",), 1)
    operating = [g - o for g, o in zip(gross, opex)]
    line("subtotal", "Operating income", operating)
    other_in = section("Other income", ("other_income",), -1)
    other_out = section("Other expense", ("other_expense",), 1)
    line("total", "Net income", [o + i - x for o, i, x in zip(operating, other_in, other_out)])
    return rows


def _month_end(d: dt.date) -> bool:
    return (d + dt.timedelta(days=1)).day == 1


def _shift(d: dt.date, months: int) -> dt.date:
    """Move by whole months; a month-end stays a month-end."""
    y, m = divmod(d.year * 12 + d.month - 1 + months, 12)
    first_next = dt.date(y + (m + 1) // 12, (m + 1) % 12 + 1, 1)
    last = (first_next - dt.timedelta(days=1)).day
    return dt.date(y, m + 1, last if _month_end(d) else min(d.day, last))


def income_statement(con, ent, start, end, compare=None):
    sets, cols = [_balances(con, ent, start, end)], [col("v0", f"{start} to {end}")]
    first, last = dt.date.fromisoformat(start), dt.date.fromisoformat(end)
    if compare == "prior_period":
        pe = _day(start)
        if first.day == 1 and _month_end(last):
            ps = _shift(first, -((last.year - first.year) * 12 + last.month - first.month + 1)).isoformat()
        else:
            ps = _day(pe, -(last - first).days)
    elif compare == "prior_year":
        ps, pe = _shift(first, -12).isoformat(), _shift(last, -12).isoformat()
    else:
        ps = None
    if ps:
        sets.append(_balances(con, ent, ps, pe))
        cols.append(col("v1", f"{ps} to {pe}"))
    rows = _income_rows(_accounts(con, ent), sets, [f"v{i}" for i in range(len(sets))])
    if ps:
        for r in rows:
            if "v0" in r:
                r["change"] = r["v0"] - r["v1"]
        cols.append(col("change", "Change"))
    return dict(subtitle=f"{start} to {end}", rows=rows, columns=[col("name", "Account", "text")] + cols, checks=[])


def monthly_income(con, ent, end):
    y, m = int(end[:4]), int(end[5:7])
    months = []
    for back in range(11, -1, -1):
        yy, mm = divmod(y * 12 + m - 1 - back, 12)
        months.append(f"{yy:04d}-{mm + 1:02d}")
    sets = [_balances(con, ent, f"{mo}-01", min(f"{mo}-31", end)) for mo in months]
    total = {}
    for s in sets:
        for k, v in s.items():
            total[k] = total.get(k, 0) + v
    keys = [f"v{i}" for i in range(13)]
    rows = _income_rows(_accounts(con, ent), sets + [total], keys)
    return dict(subtitle=f"Through {end}", rows=rows, checks=[],
                columns=[col("name", "Account", "text")] + [col(k, mo) for k, mo in zip(keys, months + ["Total"])])


def cash_flow(con, ent, start, end):
    """Indirect method. Opening-balance entries are part of beginning cash, not a flow."""
    accounts = _accounts(con, ent)
    opening_adj = {r[0]: r[1] for r in con.execute(
        "SELECT l.account_id, SUM(l.debit_cents-l.credit_cents) FROM lines l JOIN entries e ON e.id=l.entry_id"
        " WHERE e.entity_id=? AND e.status='posted' AND e.tx_date BETWEEN ? AND ? AND (e.entry_type='opening'"
        "  OR e.reversal_of IN (SELECT id FROM entries WHERE entry_type='opening'))"
        " GROUP BY l.account_id", (ent["id"], start, end))}
    move = _balances(con, ent, start, end)
    move = {k: v - opening_adj.get(k, 0) for k, v in move.items()}
    before = _balances(con, ent, end=_day(start))
    ni = -sum(move.get(a["id"], 0) for a in accounts if a["type"] in ("revenue", "expense"))
    groups = {"Operating activities": ("accounts_receivable", "current_asset", "accumulated_depreciation",
                                       "accounts_payable", "current_liability"),
              "Investing activities": ("fixed_asset", "other_asset"),
              "Financing activities": ("long_term_liability", "equity", "retained_earnings")}
    rows, net = [], 0
    for title, subtypes in groups.items():
        rows.append(row("section", name=title))
        sub = 0
        if title.startswith("Operating"):
            rows.append(row(name="Net income", v0=ni))
            sub = ni
        for a in accounts:
            if a["subtype"] in subtypes and move.get(a["id"]):
                v = -move[a["id"]]
                sub += v
                rows.append(row(name=f"Change in {a['name']}", v0=v, account=a["number"]))
        rows.append(row("subtotal", name=f"Net cash from {title.lower()}", v0=sub))
        net += sub
    banks = [a["id"] for a in accounts if a["subtype"] == "bank"]
    beginning = sum(before.get(i, 0) + opening_adj.get(i, 0) for i in banks)
    ending = sum(_balances(con, ent, end=end).get(i, 0) for i in banks)
    rows += [row("subtotal", name="Net change in cash", v0=net), row(name="Cash at beginning", v0=beginning),
             row("total", name="Cash at end", v0=ending)]
    return dict(subtitle=f"{start} to {end}", rows=rows,
                columns=[col("name", "Activity", "text"), col("v0", "Amount")],
                checks=[{"label": "Ending cash ties to the bank accounts", "ok": beginning + net == ending}])


def general_ledger(con, ent, start, end, account=None):
    accounts = _accounts(con, ent)
    if account:
        wanted = core.account(con, ent, account)["id"]
        accounts = [a for a in accounts if a["id"] == wanted]
    before, _ = _closed_balances(con, ent, _accounts(con, ent), _day(start))
    if start.endswith("-01-01"):  # a new year: income accounts begin at zero
        before, _ = _closed_balances(con, ent, _accounts(con, ent), start[:4] + "-01-01")
        for k, v in _balances(con, ent, start, start).items():
            before[k] = before.get(k, 0) - v
    rows = []
    for a in accounts:
        lines = con.execute(
            "SELECT e.id,e.doc_num,e.tx_date,e.payee,e.memo,l.debit_cents,l.credit_cents FROM lines l JOIN entries e"
            " ON e.id=l.entry_id WHERE l.account_id=? AND e.status='posted' AND e.tx_date BETWEEN ? AND ?"
            " ORDER BY e.tx_date,e.id,l.id", (a["id"], start, end)).fetchall()
        running = before.get(a["id"], 0)
        if not lines and not running and not account:
            continue
        rows.append(row("section", date=f"{a['number']}  {a['name']}", account=a["number"]))
        rows.append(row(date=start, memo="Beginning balance", balance=running))
        for x in lines:
            running += x["debit_cents"] - x["credit_cents"]
            rows.append(row(date=x["tx_date"], doc=x["doc_num"], payee=x["payee"], memo=x["memo"], entry=x["id"],
                            debit=x["debit_cents"] or None, credit=x["credit_cents"] or None, balance=running))
        rows.append(row("subtotal", memo="Ending balance", balance=running))
    return dict(subtitle=f"{start} to {end} (balance is debits less credits)", rows=rows, checks=[],
                columns=[col("date", "Date", "text"), col("doc", "Entry", "text"), col("payee", "Payee", "text"),
                         col("memo", "Memo", "text"), col("debit", "Debit"), col("credit", "Credit"),
                         col("balance", "Balance")])


def journal(con, ent, start, end):
    rows, dr, cr = [], 0, 0
    for e in con.execute("SELECT e.*, u.name AS maker, v.name AS checker FROM entries e"
                         " JOIN users u ON u.id=e.created_by LEFT JOIN users v ON v.id=e.approved_by"
                         " WHERE e.entity_id=? AND e.status='posted' AND e.tx_date BETWEEN ? AND ?"
                         " ORDER BY e.tx_date,e.id", (ent["id"], start, end)):
        rows.append(row("section", date=f"{e['doc_num']}  {e['tx_date']}  {e['memo']}  "
                        f"(prepared {e['maker']}, approved {e['checker']})", entry=e["id"]))
        for x in con.execute("SELECT a.number,a.name,l.debit_cents,l.credit_cents FROM lines l JOIN accounts a"
                             " ON a.id=l.account_id WHERE l.entry_id=? ORDER BY l.id", (e["id"],)):
            dr, cr = dr + x["debit_cents"], cr + x["credit_cents"]
            rows.append(row(number=x["number"], name=x["name"], debit=x["debit_cents"] or None,
                            credit=x["credit_cents"] or None))
    rows.append(row("total", name="Total", debit=dr, credit=cr))
    return dict(subtitle=f"{start} to {end}", rows=rows, checks=[{"label": "Debits equal credits", "ok": dr == cr}],
                columns=[col("date", "Entry", "text"), col("number", "Account", "text"), col("name", "Name", "text"),
                         col("debit", "Debit"), col("credit", "Credit")])


def _aging(con, ent, kind, as_of):
    buckets = ["current", "d30", "d60", "d90", "over"]
    parties, totals = {}, dict.fromkeys(buckets + ["total"], 0)
    detail = modules.documents(con, ent, kind, as_of=as_of, open_only=True)
    for d in detail:
        late = (dt.date.fromisoformat(as_of) - dt.date.fromisoformat(d["due_date"])).days
        b = "current" if late <= 0 else "d30" if late <= 30 else "d60" if late <= 60 else "d90" if late <= 90 else "over"
        p = parties.setdefault(d["party"], dict.fromkeys(buckets + ["total"], 0))
        for k in (b, "total"):
            p[k] += d["balance_cents"]
            totals[k] += d["balance_cents"]
    rows = []
    for name in sorted(parties):
        rows.append(row("section", name=name, **parties[name]))
        rows += [row(name=f"  {d['number']}, due {d['due_date']}", total=d["balance_cents"])
                 for d in detail if d["party"] == name]
    rows.append(row("total", name="Total", **totals))
    subtype = "accounts_receivable" if kind == "invoice" else "accounts_payable"
    bal = _balances(con, ent, end=as_of)
    control = sum(bal.get(a["id"], 0) for a in _accounts(con, ent) if a["subtype"] == subtype)
    control = control if kind == "invoice" else -control
    return dict(subtitle=f"As of {as_of}, by days past due", rows=rows,
                columns=[col("name", "Name", "text"), col("current", "Current"), col("d30", "1-30"),
                         col("d60", "31-60"), col("d90", "61-90"), col("over", "Over 90"), col("total", "Total")],
                checks=[{"label": f"Agrees to the control account ({money(control)})", "ok": control == totals["total"]}])


def ar_aging(con, ent, as_of):
    return _aging(con, ent, "invoice", as_of)


def ap_aging(con, ent, as_of):
    return _aging(con, ent, "bill", as_of)


def bank_reconciliation(con, ent, statement):
    r = modules.reconciliation(con, ent, int(statement))
    rows = [row("subtotal", name="Statement closing balance", amount=r["closing_cents"]),
            row("section", name="Outstanding items (in the books, not yet on the bank)")]
    rows += [row(name=f"{o['tx_date']}  {o['doc_num']}  {o['payee'] or o['memo']}", amount=o["amount_cents"])
             for o in r["outstanding"]]
    rows += [row("subtotal", name="Total outstanding", amount=r["outstanding_cents"]),
             row("subtotal", name="Adjusted bank balance", amount=r["closing_cents"] + r["outstanding_cents"]),
             row("total", name="Book balance", amount=r["book_cents"]),
             row("section", name="Statement lines")]
    rows += [row(name=f"{ln['tx_date']}  {ln['description']}  "
                 f"[{', '.join(m['doc_num'] for m in ln['matches']) if ln['cleared'] else 'NOT CLEARED'}]", amount=ln["amount_cents"])
             for ln in r["lines"]]
    state = f"reconciled {r['reconciled_at'][:10]}" if r["reconciled_at"] else "not yet closed"
    return dict(subtitle=f"{r['account']}, {r['period_start']} to {r['period_end']}, {state}", rows=rows,
                columns=[col("name", "Item", "text"), col("amount", "Amount")],
                checks=[{"label": f"Difference is {money(r['difference_cents'])}", "ok": r["difference_cents"] == 0},
                        {"label": f"{r['uncleared']} statement lines not cleared", "ok": not r["uncleared"]}])


def unposted(con, ent):
    rows = [row(doc=e["doc_num"], date=e["tx_date"], status=e["status"], memo=e["memo"], by=e["created_by_name"],
                amount=e["total_cents"], entry=e["id"])
            for e in core.list_entries(con, ent, limit=1000) if e["status"] in ("draft", "pending")]
    return dict(subtitle="Drafts and entries awaiting approval", rows=rows, checks=[],
                columns=[col("doc", "Entry", "text"), col("date", "Date", "text"), col("status", "Status", "text"),
                         col("memo", "Memo", "text"), col("by", "Prepared by", "text"), col("amount", "Amount")])


def audit_trail(con, ent, start, end):
    rows = []
    for a in con.execute("SELECT * FROM audit WHERE (entity_id=? OR entity_id IS NULL) AND date(at,'localtime')"
                         " BETWEEN ? AND ? ORDER BY id DESC LIMIT 5000", (ent["id"], start, end)):
        detail = ", ".join(f"{k}={v}" for k, v in json.loads(a["detail"]).items() if k != "lines")
        rows.append(row(at=a["at"].replace("T", " ")[:19], user=a["username"], action=a["action"],
                        object=a["object"], detail=detail))
    v = core.verify_audit(con)
    return dict(subtitle=f"{start} to {end}, by local date (times are UTC)", rows=rows,
                columns=[col("at", "When", "text"), col("user", "User", "text"), col("action", "Action", "text"),
                         col("object", "Object", "text"), col("detail", "Detail", "text")],
                checks=[{"label": f"Audit chain intact across {v['count']} records", "ok": v["ok"]}])


def run(con, ent, name, params: dict) -> dict:
    if name not in NAMES:
        raise BooksError(f"unknown report; choose one of: {', '.join(NAMES)}", 404)
    today = core.today()
    defaults = {"as_of": today, "start": today[:4] + "-01-01", "end": today}
    args = {}
    for key in NEEDS[name]:
        value = params.get(key) or defaults.get(key)
        if key in ("as_of", "start", "end", "compare_as_of") and value:
            value = core.date(value, key)
        if key == "statement" and not str(value or "").isdigit():
            raise BooksError("choose a statement (its numeric id)")
        args[key] = value
    if args.get("start") and args["start"] > args["end"]:
        raise BooksError("the start date is after the end date")
    out = globals()[name](con, ent, **args)
    return {"name": name, "title": NAMES[name], "company": ent["name"], **out}  # combined reports rename it
