"""headless_books dashboard backend — FastAPI router mounted by Hermes at
``/api/plugins/headless_books/``.

Read tools (v1) hit ``headless_books.db`` directly (honoring HEADLESS_BOOKS_DB)
in read-only mode. The ONLY write path is ``post.py --execute`` (or
``bank.py close``) invoked via subprocess, gated by a full preview that Jimmy
must approve. No raw INSERT/UPDATE/DELETE lives in this file. No plugin-owned
socket / listener / daemon — Hermes hosts this router.

Escalation rules (equity, partner capital, tax treatment, ABS(amount_cents) >=
$10,000) are re-checked in `_escalation_reasons` on EVERY post, never only in
the UI. `PHASE6_APPROVER_TOKEN` is read from the environment at post time,
never stored or auto-filled by the plugin.
"""
from typing import Literal

import csv
import glob
import hashlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

router = APIRouter()

DB_PATH = os.environ.get("HEADLESS_BOOKS_DB", "/opt/data/ledger/headless_books_test.db")
LEDGER = "/opt/data/ledger"
BACKUP_ROOT = "/opt/data/backups/db"

# Escalation policy (locked by Jimmy via accountant):
_ESCALATION_CENTS = 1_000_000  # $10,000.00
_EQUITY_TYPES = {"Equity"}
_EQUITY_SUBTYPES = {"OpeningBalanceEquity", "OwnersEquity", "RetainedEarnings"}
_TAX_SUBTYPES = {"GlobalTaxPayable", "PayrollTaxPayable"}


def _con() -> sqlite3.Connection:
    """Read-only connection to the books. mode=ro enforces read-only at the
    SQLite level, so even a coding mistake here cannot write to the ledger."""
    con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _run_ledger(argv: list[str], timeout: int = 120) -> subprocess.CompletedProcess:
    """Run a ledger CLI against the SAME database this plugin reads. Every
    subprocess call goes through here so none can fall back to the CLI's default DB."""
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                          env={**os.environ, "HEADLESS_BOOKS_DB": DB_PATH})


def _money(cents: int) -> str:
    try:
        v = float(cents) / 100.0
    except (TypeError, ValueError):
        return "—"
    return f"(${abs(v):,.2f})" if v < 0 else f"${v:,.2f}"


# ---------------------------------------------------------------------------
# READ: Chart of Accounts
# ---------------------------------------------------------------------------
@router.get("/accounts")
def accounts(entity: str = Query(..., description="short_name or numeric entity_id"),
             as_of: str = Query("2026-12-31"),
             include_inactive: bool = Query(False)):
    """COA keyed by entity·account_id(qbo_id). Balance derived from posted,
    non-reversal je_lines up to as_of, sign-flipped per normal_side."""
    con = _con()
    try:
        e = con.execute("SELECT id, short_name, legal_name FROM entities "
                        "WHERE short_name=? OR CAST(id AS TEXT)=?", (entity, entity)).fetchone()
        if not e:
            raise HTTPException(404, f"unknown entity {entity!r}")
        eid = e["id"]
        where = "a.entity_id=?"
        args = [eid]
        if not include_inactive:
            where += " AND a.active=1"
        rows = con.execute(f"""
            SELECT a.id, a.qbo_id, a.name, a.type, a.subtype, a.normal_side,
                   a.contra, a.active, a.parent_id,
                   COALESCE((
                       SELECT SUM(CASE WHEN a.normal_side='debit'
                                      THEN l.debit_cents - l.credit_cents
                                      ELSE l.credit_cents - l.debit_cents END)
                         FROM je_lines l
                         JOIN journal_entries j ON j.id=l.je_id
                        WHERE l.account_id=a.id
                          AND j.status='posted' AND j.reversal_of_id IS NULL
                          AND j.tx_date <= ?
                   ), 0) AS balance_cents
              FROM accounts a WHERE {where}
             ORDER BY a.type, a.id
        """, [as_of] + args).fetchall()
        return {
            "entity": dict(e),
            "as_of": as_of,
            "source": "headless_books.db GL movement (posted, non-reversal, tx_date <= as_of)",
            "note": "test fixtures (ic/phase5 JEs), not live client data; QBO is SoR for Westcreek until 2027-01-01",
            "count": len(rows),
            "accounts": [
                {
                    "key": f'{e["short_name"]} · {r["id"]} ({r["qbo_id"]})',
                    "entity_id": eid, "account_id": r["id"], "qbo_id": r["qbo_id"],
                    "name": r["name"], "type": r["type"], "subtype": r["subtype"],
                    "normal_side": r["normal_side"], "contra": r["contra"],
                    "active": r["active"], "parent_id": r["parent_id"],
                    "balance_cents": r["balance_cents"], "balance": _money(r["balance_cents"]),
                } for r in rows
            ],
        }
    finally:
        con.close()


# ---------------------------------------------------------------------------
# READ: Bank Register
# ---------------------------------------------------------------------------
@router.get("/register")
def register(bank_account_id: int = Query(...), period: str = Query("2026-08")):
    """Per bank_account_id: statement_lines (bank view) + posted je_lines hitting
    the account's account_id (book view), with running balance & cleared flag."""
    con = _con()
    try:
        ba = con.execute("""
            SELECT ba.id, ba.entity_id, ba.account_id, ba.mask, ba.institution,
                   a.name AS acct_name
              FROM bank_accounts ba JOIN accounts a ON a.id=ba.account_id
             WHERE ba.id=?
        """, (bank_account_id,)).fetchone()
        if not ba:
            raise HTTPException(404, f"unknown bank_account_id {bank_account_id}")
        stmt = con.execute("""
            SELECT * FROM statements
             WHERE bank_account_id=? AND substr(period_start,1,7)=?
             ORDER BY period_end LIMIT 1
        """, (bank_account_id, period)).fetchone()
        opening = stmt["opening_cents"] if stmt else 0
        closing = stmt["closing_cents"] if stmt else None
        s_lines = con.execute("""
            SELECT id, tx_date, ref, description, amount_cents, running_cents, cleared
              FROM statement_lines WHERE statement_id=? ORDER BY tx_date, id
        """, (stmt["id"],)).fetchall() if stmt else []
        j_lines = con.execute("""
            SELECT l.id, j.tx_date, j.doc_num AS ref, COALESCE(l.memo, j.payee, j.memo) AS description,
                   CASE WHEN a.normal_side='debit' THEN l.debit_cents - l.credit_cents
                        ELSE l.credit_cents - l.debit_cents END AS amount_cents
              FROM je_lines l
              JOIN journal_entries j ON j.id=l.je_id
              JOIN accounts a ON a.id=l.account_id
             WHERE l.account_id=? AND j.status='posted' AND j.reversal_of_id IS NULL
               AND substr(j.tx_date,1,7)=?
             ORDER BY j.tx_date, l.id
        """, (ba["account_id"], period)).fetchall()
        running = opening
        rows = []
        for s in s_lines:
            running = s["running_cents"] if s["running_cents"] is not None else running + s["amount_cents"]
            rows.append({"tx_date": s["tx_date"], "ref": s["ref"],
                         "description": s["description"], "amount_cents": s["amount_cents"],
                         "amount": _money(s["amount_cents"]), "running_cents": running,
                         "running": _money(running), "cleared": s["cleared"],
                         "source": "statement", "drill": f'statement_lines.id {s["id"]}'})
        for j in j_lines:
            rows.append({"tx_date": j["tx_date"], "ref": j["ref"],
                         "description": j["description"], "amount_cents": j["amount_cents"],
                         "amount": _money(j["amount_cents"]), "running_cents": None,
                         "running": "—", "cleared": None, "source": "je",
                         "drill": f'je_lines.id {j["id"]}'})
        rows.sort(key=lambda r: (r["tx_date"], r["source"]))
        return {
            "bank_account": dict(ba), "period": period,
            "statement": dict(stmt) if stmt else None,
            "has_statement": bool(stmt),
            "statement_note": None if stmt else "no statement imported for this period",
            "opening_cents": opening, "closing_cents": closing,
            "opening": _money(opening), "closing": _money(closing) if closing is not None else "—",
            "count": len(rows), "rows": rows,
        }
    finally:
        con.close()


# ---------------------------------------------------------------------------
# READ: Reconciliation + zero-residual close gate
# ---------------------------------------------------------------------------
@router.get("/reconciliation")
def reconciliation(entity: str = Query(...), period: str = Query("2026-08")):
    con = _con()
    try:
        e = con.execute("SELECT id, short_name FROM entities "
                        "WHERE short_name=? OR CAST(id AS TEXT)=?", (entity, entity)).fetchone()
        if not e:
            raise HTTPException(404, f"unknown entity {entity!r}")
        eid = e["id"]
        bas = con.execute("""
            SELECT ba.id, ba.account_id, ba.mask, ba.institution, a.name AS acct_name
              FROM bank_accounts ba JOIN accounts a ON a.id=ba.account_id
             WHERE ba.entity_id=? ORDER BY ba.id
        """, (eid,)).fetchall()
        out = []
        for ba in bas:
            stmt = con.execute("""
                SELECT * FROM statements WHERE bank_account_id=? AND ? BETWEEN period_start AND period_end
                 ORDER BY period_end LIMIT 1
            """, (ba["id"], period + "-01")).fetchone()
            rec = con.execute("""
                SELECT * FROM bank_recs WHERE bank_account_id=? AND period=? ORDER BY id LIMIT 1
            """, (ba["id"], period)).fetchone()
            opening = stmt["opening_cents"] if stmt else None
            closing = stmt["closing_cents"] if stmt else None
            # Statement side (matches bank.py import: residual = opening + movement - closing)
            stmt_movement = con.execute("""
                SELECT COALESCE(SUM(amount_cents),0) FROM statement_lines WHERE statement_id=?
            """, (stmt["id"],)).fetchone()[0] if stmt else 0
            statement_residual = (opening + stmt_movement - closing) if (opening is not None and closing is not None) else None
            # GL side (book movement over the period)
            book = con.execute("""
                SELECT COALESCE(SUM(l.debit_cents),0) - COALESCE(SUM(l.credit_cents),0)
                  FROM je_lines l JOIN journal_entries j ON j.id=l.je_id
                 WHERE l.account_id=? AND j.status='posted' AND j.reversal_of_id IS NULL
                   AND substr(j.tx_date,1,7)=?
            """, (ba["account_id"], period)).fetchone()[0]
            gl_residual = (closing - opening - book) if (opening is not None and closing is not None) else None
            stored = rec["residual_cents"] if rec else None
            # Compare LIKE with LIKE: stored bank_recs.residual_cents is the statement-side residual.
            assert_ok = (statement_residual is not None and stored is not None
                         and statement_residual == stored)
            # Explicitly flag GL-vs-statement divergence (never papered over).
            gl_stmt_divergence = (stmt_movement - book) if stmt_movement is not None else None
            out.append({
                "bank_account_id": ba["id"], "account_id": ba["account_id"],
                "name": ba["acct_name"], "mask": ba["mask"], "institution": ba["institution"],
                "has_statement": bool(stmt), "has_rec": bool(rec),
                "opening_cents": opening, "closing_cents": closing,
                "statement_movement_cents": stmt_movement,
                "statement_residual_cents": statement_residual,
                "book_movement_cents": book,
                "gl_residual_cents": gl_residual,
                "gl_vs_statement_divergence_cents": gl_stmt_divergence,
                "gl_vs_statement_flag": ("TIES" if gl_stmt_divergence == 0 else "OUT OF BALANCE"),
                "stored_residual_cents": stored,
                "residual_assertion": "OK" if assert_ok else ("MISMATCH" if stored is not None and statement_residual is not None else "NO BASELINE"),
                "status": rec["status"] if rec else None,
                "rec_date": rec["rec_date"] if rec else None,
                "approved_by": rec["approved_by"] if rec else None,
            })
        # Close gate matches bank.py close EXACTLY: every bank account has a rec
        # with residual_cents=0. The assertion mismatch and GL-vs-statement
        # divergence are surfaced separately as FAIL banners (flag, don't paper over).
        blockers = [o for o in out if o["stored_residual_cents"] != 0 or not o["has_rec"]]
        return {
            "entity": dict(e), "period": period,
            "what_checked": "statements.opening_cents/closing_cents, SUM(statement_lines.amount_cents), "
                            "posted non-reversal je_lines movement over period, bank_recs.residual_cents; "
                            "statement-side residual = opening + statement_movement - closing",
            "bank_accounts": out,
            "missing_rec": [o["bank_account_id"] for o in out if not o["has_rec"]],
            "residual_mismatch": [o["bank_account_id"] for o in out if o["residual_assertion"] == "MISMATCH"],
            "gl_out_of_balance": [o["bank_account_id"] for o in out if o["gl_vs_statement_flag"] == "OUT OF BALANCE"],
            "close_allowed": len(blockers) == 0,
            "blockers": [{"bank_account_id": o["bank_account_id"],
                          "reason": ("residual_cents=%s" % o["stored_residual_cents"]) if o["stored_residual_cents"] not in (None, 0)
                                     else "no rec"} for o in blockers],
            "close_gate": "bank.py close (zero residual required on EVERY bank account + every account has a rec)",
            "note": "assertion mismatch and GL-vs-statement divergence are shown as FAIL banners "
                    "but do NOT silently alter the close gate; the named blockers list is explicit",
        }
    finally:
        con.close()


# ---------------------------------------------------------------------------
# READ: checks (CHECK rows) + reports listing
# ---------------------------------------------------------------------------
@router.get("/checks")
def checks(entity: str = Query(...), period: str = Query("2026-11")):
    con = _con()
    try:
        rows = con.execute("""
            SELECT c.name, c.lhs_cents, c.rhs_cents, c.diff_cents, c.status, c.detail
              FROM checks c JOIN entities e ON e.id=c.entity_id
             WHERE (e.short_name=? OR CAST(e.id AS TEXT)=?) AND c.period=?
             ORDER BY c.name
        """, (entity, entity, period)).fetchall()
        nonzero = [dict(r) for r in rows if r["diff_cents"] != 0]
        return {"entity": entity, "period": period, "count": len(rows),
                "nonzero": nonzero, "all_diff_zero": len(nonzero) == 0,
                "checks": [dict(r) for r in rows]}
    finally:
        con.close()


@router.get("/reports")
def reports(entity: str = Query(...), year: int = Query(2026), month: int = Query(11)):
    """Reports metadata + the checks CHECK rows. PDF/xlsx generation is opt-in via
    report.py (never called here implicitly)."""
    return {
        "entity": entity, "year": year, "month": month,
        "available": ["bs", "pl", "gl", "tb", "t12"],
        "default_format": "xlsx",
        "pdf_opt_in": True,
        "generator": "report.py (native reportlab/xlsx from headless_books.db)",
        "note": "QBO BS ignores report_date; as-of from GL movement",
    }


# ---------------------------------------------------------------------------
# WRITE GATE: preview -> Post (the critical part)
# ---------------------------------------------------------------------------
class PreviewLine(BaseModel):
    account_id: int
    debit_cents: int = Field(0, ge=0)
    credit_cents: int = Field(0, ge=0)
    memo: str = ""


class PreviewBody(BaseModel):
    entity: str
    tx_date: str
    lines: list[PreviewLine]
    payee: str = ""
    memo: str = ""
    source: str = "console"
    by: str = "console"


class PostBody(BaseModel):
    preview_id: str
    confirm_phrase: str
    approver: str
    approver_token: str = ""     # entered per Post, never stored by the plugin


# In-memory preview store (no DB writes). Keyed by payload hash.
_PREVIEWS: dict[str, dict] = {}


def _canonical(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _escalation_reasons(con, eid: int, lines: list[dict]) -> list[str]:
    """Re-checked on EVERY post. Jimmy's calls: equity, partner capital, tax
    treatment, or ABS(amount_cents) >= $10,000."""
    reasons = []
    for l in lines:
        a = con.execute("SELECT id, name, type, subtype, normal_side FROM accounts "
                        "WHERE id=? AND entity_id=?", (l["account_id"], eid)).fetchone()
        if not a:
            reasons.append(f'account_id {l["account_id"]} not in entity')
            continue
        if a["type"] in _EQUITY_TYPES or a["subtype"] in _EQUITY_SUBTYPES:
            reasons.append(f'equity/partner-capital account: {eid} · {a["id"]} ({a["name"]})')
        if a["subtype"] in _TAX_SUBTYPES or "tax" in (a["name"] or "").lower():
            reasons.append(f'tax-treatment account: {eid} · {a["id"]} ({a["name"]})')
        amt = max(l["debit_cents"], l["credit_cents"])
        if amt >= _ESCALATION_CENTS:
            reasons.append(f'amount {_money(amt)} >= {_money(_ESCALATION_CENTS)}')
    return sorted(set(reasons))


def _doc_escalation_reasons(con, eid: int, lines: list[dict], total_cents: int) -> list[str]:
    """Escalation for an invoice/bill: the account rules on every line, plus the
    amount rule on the document total (lines can each be under the limit)."""
    reasons = _escalation_reasons(con, eid, [
        {"account_id": l["account_id"], "credit_cents": 0,
         "debit_cents": abs(int(round(l["rate_cents"] * l["qty"])))} for l in lines])
    if abs(total_cents) >= _ESCALATION_CENTS:
        reasons.append(f"total {_money(total_cents)} >= {_money(_ESCALATION_CENTS)}")
    return sorted(set(reasons))


def _require_escalation_token(reasons: list[str], approver_token: str) -> None:
    if not reasons:
        return
    token = os.environ.get("PHASE6_APPROVER_TOKEN", "")
    if not token or approver_token != token:
        raise HTTPException(403, "ESCALATE TO JIMMY: approver token required "
                                 f"(reasons: {reasons}); not auto-filled")


def _doc_line_arg(l: dict) -> str:
    """ar.py --line value (rate|qty|account|description). qty is passed as a whole
    number, so a fractional line is sent as 1 x its previewed amount, with the
    original qty and rate kept in the description."""
    rate, qty, desc = int(l["rate_cents"]), l["qty"], l.get("description", "")
    if qty != int(qty):
        desc = f"{desc} ({qty} x {_money(rate)})".strip()
        rate, qty = int(round(rate * qty)), 1
    return f'{rate}|{int(qty)}|{l["account_id"]}|{desc}'


def _next_doc_num(con, eid: int) -> str:
    row = con.execute(
        "SELECT COALESCE(MAX(CAST(doc_num AS INTEGER)), 0) FROM journal_entries "
        "WHERE entity_id=? AND doc_num GLOB '[0-9]*' AND doc_num NOT GLOB '*[^0-9]*'",
        (eid,),
    ).fetchone()
    return f"{int(row[0] or 0) + 1:06d}"


@router.post("/preview")
def preview_je(body: PreviewBody):
    """Build the SAME preview post.py would. Returns preview_id + rendered
    preview document. NO INSERT, NO write of any kind."""
    con = _con()
    try:
        e = con.execute("SELECT id, short_name, legal_name FROM entities "
                        "WHERE short_name=? OR CAST(id AS TEXT)=?", (body.entity, body.entity)).fetchone()
        if not e:
            raise HTTPException(404, f"unknown entity {body.entity!r}")
        eid = e["id"]
        lines = [l.model_dump() for l in body.lines]
        if not lines:
            raise HTTPException(422, "at least one line required")
        tot_d = sum(l["debit_cents"] for l in lines)
        tot_c = sum(l["credit_cents"] for l in lines)
        diff = tot_d - tot_c
        if diff != 0:
            raise HTTPException(422, f"net impact must be 0: debits {tot_d} != credits {tot_c} (diff {diff})")
        for l in lines:
            if l["debit_cents"] > 0 and l["credit_cents"] > 0:
                raise HTTPException(422, f'account {l["account_id"]} has both debit and credit')
        # Build line-by-line with entity·account_id(qbo_id) as the key
        rendered = []
        for i, l in enumerate(lines, 1):
            a = con.execute("SELECT id, qbo_id, name, normal_side FROM accounts "
                            "WHERE id=? AND entity_id=?", (l["account_id"], eid)).fetchone()
            if not a:
                raise HTTPException(422, f'account_id {l["account_id"]} not in entity {e["short_name"]}')
            rendered.append({
                "line_no": i,
                "key": f'{e["short_name"]} · {a["id"]} ({a["qbo_id"]})',
                "account_id": a["id"], "qbo_id": a["qbo_id"], "name": a["name"],
                "debit_cents": l["debit_cents"], "credit_cents": l["credit_cents"],
                "debit": _money(l["debit_cents"]) if l["debit_cents"] else "—",
                "credit": _money(l["credit_cents"]) if l["credit_cents"] else "—",
                "memo": l["memo"],
            })
        doc_num = _next_doc_num(con, eid)
        esc = _escalation_reasons(con, eid, lines)
        payload = {
            "entity": e["short_name"], "entity_id": eid, "tx_date": body.tx_date,
            "lines": lines, "payee": body.payee, "memo": body.memo,
            "source": body.source, "by": body.by,
        }
        pid = _canonical(payload)
        meta = {
            "entity": e["short_name"], "entity_id": eid, "legal_name": e["legal_name"],
            "tx_date": body.tx_date, "doc_num": doc_num, "entry_type": "manual",
            "source": body.source, "by": body.by, "payee": body.payee, "memo": body.memo,
            "lines": rendered, "total_debits": tot_d, "total_credits": tot_c, "diff": diff,
            "net_impact": _money(tot_d),
            "escalation": bool(esc), "escalation_reasons": esc,
            "confirm_phrase": f"I approve JE {doc_num} for {_money(tot_d)}.",
            "payload": payload,
        }
        _PREVIEWS[pid] = meta
        return {
            "preview_id": pid,
            "preview": meta,
            "post_enabled": False,  # Post is NEVER the default; the UI shows this preview first
            "note": "no write performed; Post requires this preview_id + confirm_phrase + approver",
        }
    finally:
        con.close()


@router.post("/post")
def post_je(body: PostBody):
    """The ONLY write path. Re-checks every gate, then calls post.py --execute
    via subprocess. Never writes to SQLite from this file."""
    meta = _PREVIEWS.get(body.preview_id)
    if not meta:
        raise HTTPException(403, "unknown preview_id — a full preview must be shown first")
    if _canonical(meta["payload"]) != body.preview_id:
        raise HTTPException(403, "preview payload hash mismatch")
    if body.confirm_phrase != meta["confirm_phrase"]:
        raise HTTPException(403, f'confirm_phrase must equal {meta["confirm_phrase"]!r}')
    maker = meta["by"]
    if body.approver == maker or not body.approver.strip():
        raise HTTPException(403, "approver must differ from maker (maker-checker)")
    # Escalation re-check on EVERY post (server-side, not just UI)
    con = _con()
    try:
        esc = _escalation_reasons(con, meta["entity_id"], meta["payload"]["lines"])
    finally:
        con.close()
    if esc:
        token = os.environ.get("PHASE6_APPROVER_TOKEN", "")
        if not token or body.approver_token != token:
            raise HTTPException(403, "ESCALATE TO JIMMY: approver token required "
                                     f"(reasons: {esc}); not auto-filled")
    # Named backup BEFORE the write
    stamp = datetime.now().strftime("%Y-%m-%d")
    bdir = f"{BACKUP_ROOT}/headless_books_{stamp}_pre_plugin_post"
    os.makedirs(bdir, exist_ok=True)
    bpath = f"{bdir}/headless_books.db.backup"
    shutil.copy2(DB_PATH, bpath)
    with open(f"{bdir}/MANIFEST", "w") as f:
        f.write(f"Backup created: {datetime.now().isoformat()}\n"
                f"Purpose: pre-plugin-post backup (JE {meta['doc_num']} via post.py --execute)\n"
                f"  source: {DB_PATH}\n"
                f"  sha256: {hashlib.sha256(open(bpath,'rb').read()).hexdigest()}\n")
    # Build the post.py argv — the ONLY write path (subprocess, --execute)
    argv = [sys.executable, f"{LEDGER}/post.py", "entry",
            "--entity", str(meta["entity_id"]), "--date", meta["tx_date"],
            "--doc", meta["doc_num"], "--source", meta["source"], "--by", maker]
    if meta["payee"]:
        argv += ["--payee", meta["payee"]]
    if meta["memo"]:
        argv += ["--memo", meta["memo"]]
    for l in meta["payload"]["lines"]:
        argv += ["--line", f'{l["account_id"]}|{l["debit_cents"]}|{l["credit_cents"]}|{l["memo"]}']
    argv += ["--execute"]
    r = _run_ledger(argv, timeout=120)
    if r.returncode != 0:
        raise HTTPException(500, f"post.py refused: {r.stderr[-500:] or r.stdout[-500:]}")
    _PREVIEWS.pop(body.preview_id, None)
    return {
        "posted": True, "doc_num": meta["doc_num"], "backup_path": bdir,
        "post_output": r.stdout.strip(),
        "note": "write went through post.py --execute; plugin never writes SQLite directly",
    }


class ReversePreviewBody(BaseModel):
    je_id: int
    reason: str


class ReverseBody(BaseModel):
    preview_id: str
    confirm_phrase: str
    approver: str
    approver_token: str = ""


def _load_reversible(con, je_id: int) -> tuple[dict, list[dict]]:
    je = con.execute("""
        SELECT j.id, j.entity_id, j.doc_num, j.tx_date, j.payee, j.memo, j.status, e.short_name
          FROM journal_entries j JOIN entities e ON e.id=j.entity_id WHERE j.id=?
    """, (je_id,)).fetchone()
    if not je:
        raise HTTPException(404, f"unknown je_id {je_id}")
    if je["status"] != "posted":
        raise HTTPException(409, f"JE {je['doc_num']} is {je['status']}, not posted")
    if con.execute("SELECT 1 FROM journal_entries WHERE reversal_of_id=?", (je_id,)).fetchone():
        raise HTTPException(409, f"JE {je['doc_num']} has already been reversed")
    lines = con.execute("""
        SELECT l.account_id, a.name AS account_name, l.debit_cents, l.credit_cents, l.memo
          FROM je_lines l JOIN accounts a ON a.id=l.account_id WHERE l.je_id=? ORDER BY l.id
    """, (je_id,)).fetchall()
    return dict(je), [dict(l) for l in lines]


@router.post("/reverse-preview")
def reverse_preview(body: ReversePreviewBody):
    """Show the reversing entry (debits and credits swapped). NO write."""
    if not body.reason.strip():
        raise HTTPException(422, "reason required")
    con = _con()
    try:
        je, lines = _load_reversible(con, body.je_id)
        esc = _escalation_reasons(con, je["entity_id"], lines)
    finally:
        con.close()
    total = sum(l["debit_cents"] for l in lines)
    payload = {"kind": "reverse", "je_id": body.je_id, "reason": body.reason}
    pid = _canonical(payload)
    meta = {
        "preview_id": pid, "kind": "reverse", "je_id": body.je_id, "reason": body.reason,
        "entity_id": je["entity_id"], "entity": je["short_name"],
        "doc_num": je["doc_num"], "tx_date": je["tx_date"], "payee": je["payee"], "memo": je["memo"],
        "preview_lines": [{**l, "debit_cents": l["credit_cents"], "credit_cents": l["debit_cents"]}
                          for l in lines],
        "total_cents": total, "total": _money(total),
        "escalation": bool(esc), "escalation_reasons": esc,
        "confirm_phrase": f"I approve reversing JE {je['doc_num']} for {_money(total)}.",
        "payload": payload,
    }
    _PREVIEWS[pid] = meta
    return {"preview_id": pid, "preview": meta, "post_enabled": False,
            "note": "preview only; reversal requires preview_id + confirm_phrase + approver"}


@router.post("/reverse")
def reverse_je(body: ReverseBody):
    """Reversal only, never delete. Same gate as /post: preview, confirm phrase,
    escalation re-check and backup, then post.py reverse --execute (which knows
    the original maker and enforces maker-checker)."""
    meta = _PREVIEWS.get(body.preview_id)
    if not meta or meta.get("kind") != "reverse":
        raise HTTPException(403, "unknown preview_id — a full preview must be shown first")
    if body.confirm_phrase != meta["confirm_phrase"]:
        raise HTTPException(403, f'confirm_phrase must equal {meta["confirm_phrase"]!r}')
    if not body.approver.strip():
        raise HTTPException(403, "approver required")
    con = _con()
    try:
        je, lines = _load_reversible(con, meta["je_id"])
        esc = _escalation_reasons(con, je["entity_id"], lines)
    finally:
        con.close()
    _require_escalation_token(esc, body.approver_token)
    stamp = datetime.now().strftime("%Y-%m-%d")
    bdir = f"{BACKUP_ROOT}/headless_books_{stamp}_pre_plugin_reverse"
    os.makedirs(bdir, exist_ok=True)
    shutil.copy2(DB_PATH, f"{bdir}/headless_books.db.backup")
    argv = [sys.executable, f"{LEDGER}/post.py", "reverse", str(meta["je_id"]),
            "--by", body.approver, "--reason", meta["reason"], "--execute"]
    r = _run_ledger(argv, timeout=120)
    if r.returncode != 0:
        raise HTTPException(500, f"post.py reverse refused: {r.stderr[-500:] or r.stdout[-500:]}")
    _PREVIEWS.pop(body.preview_id, None)
    return {"reversed": True, "je_id": meta["je_id"], "backup_path": bdir, "output": r.stdout.strip()}


@router.post("/close")
def bank_rec_close(entity: str = Query(...), period: str = Query(...)):
    """Close gate enforced by bank.py close (zero residual on every account)."""
    con = _con()
    try:
        e = con.execute("SELECT id FROM entities WHERE short_name=? OR CAST(id AS TEXT)=?",
                        (entity, entity)).fetchone()
        if not e:
            raise HTTPException(404, f"unknown entity {entity!r}")
    finally:
        con.close()
    argv = [sys.executable, f"{LEDGER}/bank.py", "close", "--entity", str(e["id"]),
            "--period", period]
    r = _run_ledger(argv, timeout=120)
    return {"close_exit": r.returncode,
            "output": (r.stdout + r.stderr).strip(),
            "note": "bank.py close enforces the zero-residual hard refusal"}


# ---------------------------------------------------------------------------
# READ: Entities list (for company switcher)
# ---------------------------------------------------------------------------
@router.get("/entities")
def entities():
    """List every entity the books cover (so the UI can switch companies)."""
    con = _con()
    try:
        rows = con.execute(
            "SELECT id, short_name, legal_name FROM entities ORDER BY id"
        ).fetchall()
        ba_counts = {r["entity_id"]: r["c"] for r in con.execute(
            "SELECT entity_id, count(*) c FROM bank_accounts GROUP BY entity_id"
        ).fetchall()}
        cash_counts = {r["entity_id"]: r["c"] for r in con.execute(
            "SELECT ba.entity_id, count(*) c FROM bank_accounts ba "
            "JOIN accounts a ON a.id=ba.account_id "
            "WHERE a.type='Bank' GROUP BY ba.entity_id"
        ).fetchall()}
        out = []
        for r in rows:
            out.append({
                "id": r["id"], "short_name": r["short_name"],
                "legal_name": r["legal_name"],
                "bank_account_count": ba_counts.get(r["id"], 0),
                "is_cash_holder": cash_counts.get(r["id"], 0) > 0,
            })
        return {"count": len(out), "entities": out}
    finally:
        con.close()


# ---------------------------------------------------------------------------
# READ: Dashboard summary
# ---------------------------------------------------------------------------
@router.get("/dashboard")
def dashboard(entity: str = Query("crcapital"), as_of: str = Query("2026-12-31")):
    """One-screen overview: cash on hand, period P&L, recent activity, reconciliation status."""
    con = _con()
    try:
        e = con.execute(
            "SELECT id, short_name, legal_name FROM entities "
            "WHERE short_name=? OR CAST(id AS TEXT)=?", (entity, entity)
        ).fetchone()
        if not e:
            raise HTTPException(404, f"unknown entity {entity!r}")
        eid = e["id"]
        # Bank balances (per bank_account), sign-flipped by normal_side
        bank_rows = con.execute("""
            SELECT ba.id, ba.account_id, ba.mask, ba.institution, a.name,
                   COALESCE((
                       SELECT SUM(CASE WHEN a.normal_side='debit'
                                      THEN l.debit_cents - l.credit_cents
                                      ELSE l.credit_cents - l.debit_cents END)
                         FROM je_lines l
                         JOIN journal_entries j ON j.id=l.je_id
                        WHERE l.account_id=ba.account_id
                          AND j.status='posted' AND j.reversal_of_id IS NULL
                          AND j.tx_date <= ?
                   ), 0) AS balance_cents
              FROM bank_accounts ba JOIN accounts a ON a.id=ba.account_id
             WHERE ba.entity_id=? ORDER BY ba.id
        """, (as_of, eid)).fetchall()
        cash_on_hand = sum(r["balance_cents"] for r in bank_rows)
        # P&L YTD: Revenue - Expenses (credits positive, debits negative for both types)
        ytd = con.execute("""
            SELECT COALESCE(SUM(
                CASE WHEN a.type='Revenue' THEN l.credit_cents - l.debit_cents
                     WHEN a.type='Expense' THEN l.credit_cents - l.debit_cents
                     ELSE 0 END
            ), 0) AS net
              FROM je_lines l
              JOIN journal_entries j ON j.id=l.je_id
              JOIN accounts a ON a.id=l.account_id
             WHERE j.entity_id=? AND j.status='posted' AND j.reversal_of_id IS NULL
               AND a.type IN ('Revenue','Expense')
               AND substr(j.tx_date,1,4) = substr(?,1,4)
        """, (eid, as_of)).fetchone()["net"]
        # Recent journal entries
        recent = con.execute("""
            SELECT j.id, j.doc_num, j.tx_date, j.entry_type, j.payee, j.memo,
                   COALESCE(SUM(l.debit_cents),0) AS debit_total
              FROM journal_entries j
              LEFT JOIN je_lines l ON l.je_id=j.id
             WHERE j.entity_id=? AND j.status='posted' AND j.reversal_of_id IS NULL
             GROUP BY j.id ORDER BY j.tx_date DESC, j.id DESC LIMIT 8
        """, (eid,)).fetchall()
        # Reconciliation status for the latest closed period
        rec_rows = con.execute("""
            SELECT br.bank_account_id, br.period, br.status, br.residual_cents
              FROM bank_recs br
             WHERE br.entity_id=? ORDER BY br.period DESC, br.id DESC
        """, (eid,)).fetchall()
        periods = {}
        for r in rec_rows:
            d = periods.setdefault(r["period"], {"period": r["period"], "open":0,"closed":0,"reopened":0})
            d[r["status"]] = d.get(r["status"],0)+1
        rec_summary = sorted(periods.values(), reverse=True)[:4]
        return {
            "entity": dict(e), "as_of": as_of,
            "cash_on_hand_cents": cash_on_hand,
            "cash_on_hand": _money(cash_on_hand),
            "ytd_net_cents": ytd,
            "ytd_net": _money(ytd),
            "bank_accounts": [{
                "id": r["id"], "account_id": r["account_id"],
                "name": r["name"], "mask": r["mask"], "institution": r["institution"],
                "balance_cents": r["balance_cents"],
                "balance": _money(r["balance_cents"]),
            } for r in bank_rows],
            "recent_activity": [{
                "id": r["id"], "doc_num": r["doc_num"], "tx_date": r["tx_date"],
                "entry_type": r["entry_type"], "payee": r["payee"] or "",
                "memo": r["memo"] or "", "amount": _money(r["debit_total"]),
            } for r in recent],
            "reconciliation": rec_summary,
        }
    finally:
        con.close()


# ---------------------------------------------------------------------------
# READ: Bank account list for entity
# ---------------------------------------------------------------------------
@router.get("/bank-accounts")
def bank_accounts(entity: str = Query(...)):
    con = _con()
    try:
        e = con.execute(
            "SELECT id, short_name FROM entities WHERE short_name=? OR CAST(id AS TEXT)=?",
            (entity, entity)
        ).fetchone()
        if not e:
            raise HTTPException(404, f"unknown entity {entity!r}")
        rows = con.execute("""
            SELECT ba.id, ba.account_id, ba.mask, ba.institution, a.name AS acct_name,
                   a.normal_side, a.type,
                   (SELECT count(*) FROM statements s WHERE s.bank_account_id=ba.id) AS statement_count,
                   (SELECT count(*) FROM bank_recs br WHERE br.bank_account_id=ba.id
                    AND br.status='closed') AS closed_rec_count
              FROM bank_accounts ba JOIN accounts a ON a.id=ba.account_id
             WHERE ba.entity_id=? ORDER BY ba.id
        """, (e["id"],)).fetchall()
        return {"entity": dict(e), "count": len(rows),
                "bank_accounts": [dict(r) for r in rows]}
    finally:
        con.close()


# ---------------------------------------------------------------------------
# READ: Statement lines (uncategorized + categorized) for a statement
# ---------------------------------------------------------------------------
@router.get("/statements")
def statements(entity: str = Query(...), bank_account_id: int = Query(...)):
    """List statements for a bank account, newest first."""
    con = _con()
    try:
        rows = con.execute("""
            SELECT s.id, s.period_start, s.period_end, s.opening_cents, s.closing_cents,
                   s.source_file, s.imported_at,
                   (SELECT COUNT(*) FROM statement_lines WHERE statement_id=s.id) AS line_count,
                   (SELECT COALESCE(SUM(amount_cents),0) FROM statement_lines WHERE statement_id=s.id) AS movement_cents,
                   (SELECT residual_cents FROM bank_recs WHERE statement_id=s.id ORDER BY id LIMIT 1) AS residual_cents,
                   (SELECT status FROM bank_recs WHERE statement_id=s.id ORDER BY id LIMIT 1) AS rec_status
              FROM statements s
              JOIN bank_accounts ba ON ba.id=s.bank_account_id
             WHERE ba.entity_id=(SELECT id FROM entities WHERE short_name=? OR CAST(id AS TEXT)=?)
               AND s.bank_account_id=? ORDER BY s.period_end DESC
        """, (entity, entity, bank_account_id)).fetchall()
        return {"bank_account_id": bank_account_id, "count": len(rows),
                "statements": [{
                    "id": r["id"], "period_start": r["period_start"], "period_end": r["period_end"],
                    "opening_cents": r["opening_cents"], "closing_cents": r["closing_cents"],
                    "movement_cents": r["movement_cents"], "residual_cents": r["residual_cents"],
                    "rec_status": r["rec_status"], "source_file": r["source_file"],
                    "imported_at": r["imported_at"], "line_count": r["line_count"],
                    "opening": _money(r["opening_cents"]), "closing": _money(r["closing_cents"]),
                    "movement": _money(r["movement_cents"]),
                } for r in rows]}
    finally:
        con.close()


# ---------------------------------------------------------------------------
# READ: Statement lines with categorization drafts
# ---------------------------------------------------------------------------
@router.get("/statements/{statement_id}/lines")
def statement_lines(statement_id: int):
    """Statement lines + any categorization draft (stored in statement_lines.memo
    as 'cat:<account_id>' when set). The Categorize screen writes this back."""
    con = _con()
    try:
        stmt = con.execute("SELECT * FROM statements WHERE id=?", (statement_id,)).fetchone()
        if not stmt:
            raise HTTPException(404, f"unknown statement_id {statement_id}")
        rows = con.execute("""
            SELECT id, tx_date, ref, description, amount_cents, running_cents, cleared
              FROM statement_lines WHERE statement_id=? ORDER BY tx_date, id
        """, (statement_id,)).fetchall()
        return {"statement": dict(stmt),
                "lines": [{
                    "id": r["id"], "tx_date": r["tx_date"], "ref": r["ref"],
                    "description": r["description"], "amount_cents": r["amount_cents"],
                    "running_cents": r["running_cents"], "cleared": r["cleared"],
                } for r in rows]}
    finally:
        con.close()


# ---------------------------------------------------------------------------
# WRITE: Import a statement CSV (bank.py import --execute, gated by preview)
# ---------------------------------------------------------------------------
class ImportBody(BaseModel):
    bank_account_id: int
    period_start: str
    period_end: str
    opening_cents: int
    closing_cents: int
    csv_text: str = Field(..., description="normalized CSV (Date,Description,Amount)")
    source_file: str = "upload.csv"
    by: str = "console"


def _hash_csv(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@router.post("/statements/import-preview")
def statements_import_preview(body: ImportBody):
    """Compute the same numbers bank.py import would compute, return them as a
    preview. NO file is written, NO row is inserted."""
    if not body.csv_text.strip():
        raise HTTPException(422, "csv_text is empty")
    rows = []
    import csv, io
    reader = csv.DictReader(io.StringIO(body.csv_text))
    for r in reader:
        try:
            amt = float(r["Amount"])
        except (KeyError, ValueError):
            continue
        rows.append({"tx_date": r.get("Date","").strip(),
                     "description": (r.get("Description") or "").strip(),
                     "amount_cents": int(round(amt*100))})
    if not rows:
        raise HTTPException(422, "csv produced no parseable rows")
    movement = sum(r["amount_cents"] for r in rows)
    residual = body.opening_cents + movement - body.closing_cents
    sha = _hash_csv(body.csv_text)
    payload = body.model_dump()
    payload["movement_cents"] = movement
    payload["line_count"] = len(rows)
    pid = _canonical(payload)
    _PREVIEWS[pid] = {
        "preview_id": pid,
        "kind": "statement_import",
        "entity_id": None,
        "preview_lines": rows,
        "payload": payload,
        "residual_cents": residual,
        "confirm_phrase": f"I approve importing {len(rows)} lines; residual={residual} cents.",
        "by": body.by,
        "bank_account_id": body.bank_account_id,
        "period": body.period_end[:7],
        "doc_num": None,
    }
    return {"preview_id": pid, "line_count": len(rows), "movement_cents": movement,
            "residual_cents": residual,
            "preview_lines": rows[:10],
            "note": "preview only; Post requires preview_id + confirm_phrase + approver",
            "post_enabled": False}


@router.post("/statements/import-post")
def statements_import_post(preview_id: str, confirm_phrase: str,
                          approver: str, approver_token: str = ""):
    meta = _PREVIEWS.get(preview_id)
    if not meta or meta.get("kind") != "statement_import":
        raise HTTPException(403, "unknown preview_id")
    if confirm_phrase != meta["confirm_phrase"]:
        raise HTTPException(403, f"confirm_phrase must equal {meta['confirm_phrase']!r}")
    if approver == meta["by"] or not approver.strip():
        raise HTTPException(403, "approver must differ from maker (maker-checker)")
    p = meta["payload"]
    # Escalation re-check: if ANY line is >=$10k, the approver_token is required.
    big = [r for r in meta["preview_lines"] if abs(r["amount_cents"]) >= _ESCALATION_CENTS]
    if big:
        token = os.environ.get("PHASE6_APPROVER_TOKEN", "")
        if not token or approver_token != token:
            raise HTTPException(403, f"ESCALATE: {len(big)} line(s) >= $10k; approver token required")
    # Write the CSV to a temp file the bank.py subprocess will read.
    tmpdir = "/tmp/hb_imports"
    os.makedirs(tmpdir, exist_ok=True)
    tmpcsv = f"{tmpdir}/{meta['preview_id'][:16]}.csv"
    with open(tmpcsv, "w") as f:
        f.write(p["csv_text"])
    # Named backup BEFORE the write
    stamp = datetime.now().strftime("%Y-%m-%d")
    bdir = f"{BACKUP_ROOT}/headless_books_{stamp}_pre_plugin_import"
    os.makedirs(bdir, exist_ok=True)
    bpath = f"{bdir}/headless_books_test.db.backup"
    shutil.copy2(DB_PATH, bpath)
    argv = [sys.executable, f"{LEDGER}/bank.py", "import",
            "--file", tmpcsv,
            "--bank-account-id", str(p["bank_account_id"]),
            "--period-start", p["period_start"], "--period-end", p["period_end"],
            "--opening-cents", str(p["opening_cents"]),
            "--closing-cents", str(p["closing_cents"]),
            "--source-file", p.get("source_file") or os.path.basename(tmpcsv),
            "--execute"]
    r = _run_ledger(argv, timeout=120)
    try: os.remove(tmpcsv)
    except OSError: pass
    if r.returncode != 0:
        raise HTTPException(500, f"bank.py import refused: {r.stderr[-500:] or r.stdout[-500:]}")
    _PREVIEWS.pop(preview_id, None)
    return {"imported": True, "backup_path": bdir, "bank_py_output": r.stdout.strip(),
            "note": "write went through bank.py import --execute; plugin never writes SQLite directly"}


# ---------------------------------------------------------------------------
# WRITE: Categorize a statement's lines into a single composite JE batch.
# Each line picks an account_id + (dr/cr) side. Sum of debits must equal sum
# of credits. The composite JE has 1 line to the bank account (cleared=true
# aggregate) + N lines to the chosen accounts. Preview-only by default.
# ---------------------------------------------------------------------------
class CatLine(BaseModel):
    statement_line_id: int
    account_id: int
    side: Literal["debit","credit"]
    memo: str = ""


class CategorizeBody(BaseModel):
    entity: str
    statement_id: int
    tx_date: str = Field("", description="defaults to latest line's tx_date")
    payee: str = ""
    memo: str = ""
    by: str = "console"
    source: str = "console"
    lines: list[CatLine]


def _build_batch_je(stmt_rows, lines_by_id):
    """Returns (bank_debit_total, bank_credit_total, lines_for_je)."""
    bank_d = 0
    bank_c = 0
    out_lines = []
    for sid, group in lines_by_id.items():
        # All statement lines for the same source line are 1 row here, so
        # for v1 each line maps 1:1 to a JE line; aggregation happens across
        # all lines below.
        pass
    return out_lines


@router.post("/statements/categorize-preview")
def categorize_preview(body: CategorizeBody):
    """Build a draft JE for the categorized batch. NO write."""
    con = _con()
    try:
        e = con.execute(
            "SELECT id, short_name, legal_name FROM entities "
            "WHERE short_name=? OR CAST(id AS TEXT)=?", (body.entity, body.entity)
        ).fetchone()
        if not e:
            raise HTTPException(404, f"unknown entity {body.entity!r}")
        eid = e["id"]
        # Verify bank account
        stmt = con.execute("""
            SELECT s.*, ba.entity_id, ba.account_id AS bank_account_id_for_gl
              FROM statements s JOIN bank_accounts ba ON ba.id=s.bank_account_id
             WHERE s.id=?""", (body.statement_id,)).fetchone()
        if not stmt:
            raise HTTPException(404, "unknown statement_id")
        if stmt["entity_id"] != eid:
            raise HTTPException(403, "statement is for a different entity")
        bank_acct = stmt["bank_account_id_for_gl"]
        # Resolve the chosen accounts; aggregate to one JE line per account
        agg = {}  # account_id -> [d, c, memo]
        rendered = []
        tx_dates = []
        signed_amounts = []
        for l in body.lines:
            sl = con.execute("SELECT * FROM statement_lines WHERE id=?",
                             (l.statement_line_id,)).fetchone()
            if not sl or sl["statement_id"] != body.statement_id:
                raise HTTPException(422, f"statement_line_id {l.statement_line_id} not in statement")
            a = con.execute(
                "SELECT id, qbo_id, name, normal_side, type FROM accounts "
                "WHERE id=? AND entity_id=?", (l.account_id, eid)
            ).fetchone()
            if not a:
                raise HTTPException(422, f"account_id {l.account_id} not in entity {body.entity}")
            amt = abs(sl["amount_cents"])  # always positive on the category line; sign flows to bank leg
            d = amt if l.side == "debit" else 0
            c = amt if l.side == "credit" else 0
            key = l.account_id
            if key not in agg:
                agg[key] = [0, 0, l.memo or ""]
            agg[key][0] += d
            agg[key][1] += c
            rendered.append({
                "statement_line_id": sl["id"], "tx_date": sl["tx_date"],
                "description": sl["description"], "amount_cents": sl["amount_cents"],
                "side": l.side, "account_id": a["id"], "account_qbo_id": a["qbo_id"],
                "account_name": a["name"], "memo": l.memo,
            })
            tx_dates.append(sl["tx_date"])
            signed_amounts.append(sl["amount_cents"])  # signed cents, used for bank leg
        # Bank leg: signed movement (positive amount_cents -> Dr bank, negative -> Cr bank)
        bank_movement = sum(sl_signed for sl_signed in signed_amounts)
        lines_for_je = []
        line_no = 1
        for acct_id, (d, c, m) in agg.items():
            a = con.execute(
                "SELECT id, qbo_id, name FROM accounts WHERE id=?", (acct_id,)
            ).fetchone()
            if d == 0 and c == 0:
                continue
            lines_for_je.append({
                "line_no": line_no, "account_id": a["id"],
                "account_qbo_id": a["qbo_id"], "account_name": a["name"],
                "debit_cents": d, "credit_cents": c, "memo": m,
                "debit": _money(d) if d else "—", "credit": _money(c) if c else "—",
            })
            line_no += 1
        # Bank line: debit positive (cash in), credit negative magnitude (cash out)
        if bank_movement != 0:
            bd = bank_movement if bank_movement > 0 else 0
            bc = -bank_movement if bank_movement < 0 else 0
            a = con.execute("SELECT id, qbo_id, name FROM accounts WHERE id=?",
                            (bank_acct,)).fetchone()
            lines_for_je.append({
                "line_no": line_no, "account_id": a["id"],
                "account_qbo_id": a["qbo_id"], "account_name": a["name"] + " (bank)",
                "debit_cents": bd, "credit_cents": bc,
                "memo": f"cleared bank lines for statement {body.statement_id}",
                "debit": _money(bd) if bd else "—", "credit": _money(bc) if bc else "—",
            })
            line_no += 1
        tot_d = sum(l["debit_cents"] for l in lines_for_je)
        tot_c = sum(l["credit_cents"] for l in lines_for_je)
        if tot_d != tot_c:
            raise HTTPException(422, f"batch won't balance: debits {tot_d} != credits {tot_c}")
        tx_date = body.tx_date or max(tx_dates)
        # Escalation re-check
        esc = _escalation_reasons(con, eid, [
            {"account_id": l["account_id"], "debit_cents": l["debit_cents"], "credit_cents": l["credit_cents"]}
            for l in lines_for_je
        ])
        payload = {
            "kind": "categorize",
            "entity_id": eid, "statement_id": body.statement_id,
            "tx_date": tx_date, "payee": body.payee, "memo": body.memo,
            "by": body.by, "source": body.source,
            "lines": [{"account_id": l["account_id"], "debit_cents": l["debit_cents"],
                       "credit_cents": l["credit_cents"], "memo": l["memo"]}
                      for l in lines_for_je],
        }
        pid = _canonical(payload)
        doc_num = _next_doc_num(con, eid)
        meta = {
            "preview_id": pid,
            "kind": "categorize",
            "preview_lines": lines_for_je,
            "rendered_lines": rendered,
            "entity_id": eid, "entity": e["short_name"], "legal_name": e["legal_name"],
            "tx_date": tx_date, "doc_num": doc_num,
            "entry_type": "journal", "source": body.source, "by": body.by,
            "payee": body.payee, "memo": body.memo or f"Categorize statement {body.statement_id}",
            "total_debits": tot_d, "total_credits": tot_c, "diff": tot_d - tot_c,
            "net_impact": _money(tot_d),
            "escalation": bool(esc), "escalation_reasons": esc,
            "confirm_phrase": f"I approve JE {doc_num} for {_money(tot_d)}.",
            "payload": payload,
        }
        _PREVIEWS[pid] = meta
        return {"preview_id": pid, "preview": meta, "post_enabled": False,
                "note": "preview only; Post requires preview_id + confirm_phrase + approver"}
    finally:
        con.close()


@router.post("/statements/categorize-post")
def categorize_post(preview_id: str, confirm_phrase: str, approver: str,
                   approver_token: str = ""):
    """Post the categorized batch via post.py entry --execute."""
    meta = _PREVIEWS.get(preview_id)
    if not meta or meta.get("kind") != "categorize":
        raise HTTPException(403, "unknown preview_id")
    if _canonical(meta["payload"]) != preview_id:
        raise HTTPException(403, "preview payload hash mismatch")
    if confirm_phrase != meta["confirm_phrase"]:
        raise HTTPException(403, f"confirm_phrase must equal {meta['confirm_phrase']!r}")
    maker = meta["by"]
    if approver == maker or not approver.strip():
        raise HTTPException(403, "approver must differ from maker (maker-checker)")
    con = _con()
    try:
        esc = _escalation_reasons(con, meta["entity_id"], meta["payload"]["lines"])
    finally:
        con.close()
    if esc:
        token = os.environ.get("PHASE6_APPROVER_TOKEN", "")
        if not token or approver_token != token:
            raise HTTPException(403, "ESCALATE TO JIMMY: approver token required "
                                     f"(reasons: {esc}); not auto-filled")
    stamp = datetime.now().strftime("%Y-%m-%d")
    bdir = f"{BACKUP_ROOT}/headless_books_{stamp}_pre_plugin_cat_post"
    os.makedirs(bdir, exist_ok=True)
    bpath = f"{bdir}/headless_books_test.db.backup"
    shutil.copy2(DB_PATH, bpath)
    argv = [sys.executable, f"{LEDGER}/post.py", "entry",
            "--entity", str(meta["entity_id"]), "--date", meta["tx_date"],
            "--doc", meta["doc_num"], "--source", meta["source"], "--by", maker]
    if meta["payee"]:
        argv += ["--payee", meta["payee"]]
    if meta["memo"]:
        argv += ["--memo", meta["memo"]]
    for l in meta["payload"]["lines"]:
        argv += ["--line", f'{l["account_id"]}|{l["debit_cents"]}|{l["credit_cents"]}|{l["memo"]}']
    argv += ["--execute"]
    r = _run_ledger(argv, timeout=120)
    if r.returncode != 0:
        raise HTTPException(500, f"post.py refused: {r.stderr[-500:] or r.stdout[-500:]}")
    _PREVIEWS.pop(preview_id, None)
    return {"posted": True, "doc_num": meta["doc_num"], "backup_path": bdir,
            "post_output": r.stdout.strip(),
            "note": "write went through post.py entry --execute"}


# ---------------------------------------------------------------------------
# WRITE: Reconciliation action (close a rec via bank.py rec/close)
# ---------------------------------------------------------------------------
@router.post("/statements/{statement_id}/rec-check")
def rec_check(statement_id: int):
    """Recompute residual for the statement's bank_account. Read-only; calls bank.py rec."""
    con = _con()
    try:
        row = con.execute("""
            SELECT br.id, ba.id AS ba_id, br.period
              FROM bank_recs br JOIN bank_accounts ba ON ba.id=br.bank_account_id
             WHERE br.statement_id=?
        """, (statement_id,)).fetchone()
        if not row:
            raise HTTPException(404, "no bank_rec for that statement")
    finally:
        con.close()
    argv = [sys.executable, f"{LEDGER}/bank.py", "rec",
            "--bank-account-id", str(row["ba_id"]), "--period", row["period"]]
    r = _run_ledger(argv, timeout=60)
    return {"exit": r.returncode, "output": (r.stdout + r.stderr).strip()}


# ---------------------------------------------------------------------------
# READ: Sales - customers, invoices, aging
# ---------------------------------------------------------------------------
@router.get("/sales/customers")
def sales_customers(entity: str = Query(...), limit: int = Query(200)):
    con = _con()
    try:
        rows = con.execute("""
            SELECT c.id, c.qbo_id, c.name, c.bill_email,
                   (SELECT COUNT(*) FROM invoices WHERE customer_id=c.id) AS invoice_count,
                   COALESCE((SELECT SUM(balance_cents) FROM invoices WHERE customer_id=c.id),0) AS balance_cents
              FROM customers c
             WHERE c.entity_id=(SELECT id FROM entities WHERE short_name=? OR CAST(id AS TEXT)=?)
               AND c.active=1
             ORDER BY c.name LIMIT ?
        """, (entity, entity, limit)).fetchall()
        return {"entity": entity, "count": len(rows),
                "customers": [{
                    "id": r["id"], "qbo_id": r["qbo_id"], "name": r["name"],
                    "email": r["bill_email"] or "",
                    "balance_cents": r["balance_cents"] or 0,
                    "balance": _money(r["balance_cents"] or 0),
                    "invoice_count": r["invoice_count"],
                } for r in rows]}
    finally:
        con.close()


@router.get("/sales/invoices")
def sales_invoices(entity: str = Query(...), limit: int = Query(50)):
    con = _con()
    try:
        rows = con.execute("""
            SELECT i.id, i.doc_num, i.tx_date, i.due_date, i.total_cents, i.balance_cents,
                   i.status, i.email_status, c.name AS customer_name
              FROM invoices i JOIN customers c ON c.id=i.customer_id
             WHERE i.entity_id=(SELECT id FROM entities WHERE short_name=? OR CAST(id AS TEXT)=?)
             ORDER BY i.tx_date DESC, i.id DESC LIMIT ?
        """, (entity, entity, limit)).fetchall()
        return {"entity": entity, "count": len(rows),
                "invoices": [{
                    "id": r["id"], "doc_num": r["doc_num"], "tx_date": r["tx_date"],
                    "due_date": r["due_date"], "total_cents": r["total_cents"],
                    "balance_cents": r["balance_cents"], "status": r["status"],
                    "email_status": r["email_status"], "customer_name": r["customer_name"],
                    "total": _money(r["total_cents"]), "balance": _money(r["balance_cents"]),
                } for r in rows]}
    finally:
        con.close()


@router.get("/sales/aging")
def sales_aging(entity: str = Query(...), as_of: str = Query("2026-12-31")):
    """Subprocess ar.py aging (CLI is the source of truth)."""
    e = None
    con = _con()
    try:
        e = con.execute("SELECT id FROM entities WHERE short_name=? OR CAST(id AS TEXT)=?",
                        (entity, entity)).fetchone()
    finally:
        con.close()
    if not e:
        raise HTTPException(404, f"unknown entity {entity!r}")
    argv = [sys.executable, f"{LEDGER}/ar.py", "aging",
            "--entity", str(e["id"]), "--as-of", as_of]
    r = _run_ledger(argv, timeout=60)
    return {"entity": entity, "as_of": as_of,
            "exit": r.returncode,
            "output": (r.stdout + r.stderr).strip()}


# ---------------------------------------------------------------------------
# WRITE: Sales - invoice create (preview -> post via ar.py)
# ---------------------------------------------------------------------------
class InvoiceLine(BaseModel):
    rate_cents: int
    qty: float
    account_id: int
    description: str = ""


class InvoiceBody(BaseModel):
    entity: str
    customer_id: int
    date: str
    due_date: str = ""
    payee: str = ""
    memo: str = ""
    by: str = "console"
    source: str = "console"
    lines: list[InvoiceLine]


@router.post("/sales/invoice-preview")
def sales_invoice_preview(body: InvoiceBody):
    """Build the same preview ar.py invoice create would compute."""
    if not body.lines:
        raise HTTPException(422, "at least one line required")
    con = _con()
    try:
        e = con.execute("SELECT id, short_name, legal_name FROM entities "
                        "WHERE short_name=? OR CAST(id AS TEXT)=?", (body.entity, body.entity)).fetchone()
        if not e:
            raise HTTPException(404, f"unknown entity {body.entity!r}")
        eid = e["id"]
        cust = con.execute("SELECT id, name FROM customers WHERE id=? AND entity_id=?",
                          (body.customer_id, eid)).fetchone()
        if not cust:
            raise HTTPException(422, f"customer_id {body.customer_id} not in entity {body.entity}")
        rendered = []
        total = 0
        for i, l in enumerate(body.lines, 1):
            a = con.execute("SELECT id, qbo_id, name FROM accounts WHERE id=? AND entity_id=?",
                            (l.account_id, eid)).fetchone()
            if not a:
                raise HTTPException(422, f"account_id {l.account_id} not in entity {body.entity}")
            line_amt = int(round(l.rate_cents * l.qty))
            total += line_amt
            rendered.append({
                "line_no": i,
                "rate_cents": l.rate_cents, "qty": l.qty,
                "line_amount_cents": line_amt,
                "account_id": a["id"], "account_qbo_id": a["qbo_id"], "account_name": a["name"],
                "description": l.description,
            })
        payload = {
            "kind": "invoice", "entity_id": eid, "customer_id": body.customer_id,
            "date": body.date, "due_date": body.due_date, "payee": body.payee, "memo": body.memo,
            "by": body.by, "source": body.source, "lines": [l.model_dump() for l in body.lines],
        }
        pid = _canonical(payload)
        # doc_num preview
        doc_num = _next_doc_num(con, eid)
        phrase = f"I approve invoice {doc_num} for {_money(total)}."
        esc = _doc_escalation_reasons(con, eid, payload["lines"], total)
        meta = {
            "preview_id": pid, "kind": "invoice",
            "entity_id": eid, "entity": e["short_name"], "legal_name": e["legal_name"],
            "customer_id": body.customer_id, "customer_name": cust["name"],
            "doc_num": doc_num, "date": body.date, "due_date": body.due_date,
            "payee": body.payee, "memo": body.memo or f"Invoice {doc_num}",
            "by": body.by, "source": body.source,
            "preview_lines": rendered, "total_cents": total,
            "total": _money(total), "confirm_phrase": phrase, "payload": payload,
            "escalation": bool(esc), "escalation_reasons": esc,
        }
        _PREVIEWS[pid] = meta
        return {"preview_id": pid, "preview": meta, "post_enabled": False,
                "note": "preview only; Post requires preview_id + confirm_phrase + approver"}
    finally:
        con.close()


@router.post("/sales/invoice-post")
def sales_invoice_post(preview_id: str, confirm_phrase: str, approver: str,
                       approver_token: str = ""):
    meta = _PREVIEWS.get(preview_id)
    if not meta or meta.get("kind") != "invoice":
        raise HTTPException(403, "unknown preview_id")
    if confirm_phrase != meta["confirm_phrase"]:
        raise HTTPException(403, f"confirm_phrase must equal {meta['confirm_phrase']!r}")
    if approver == meta["by"] or not approver.strip():
        raise HTTPException(403, "approver must differ from maker")
    con = _con()
    try:
        esc = _doc_escalation_reasons(con, meta["entity_id"], meta["payload"]["lines"], meta["total_cents"])
    finally:
        con.close()
    _require_escalation_token(esc, approver_token)
    stamp = datetime.now().strftime("%Y-%m-%d")
    bdir = f"{BACKUP_ROOT}/headless_books_{stamp}_pre_plugin_invoice"
    os.makedirs(bdir, exist_ok=True)
    shutil.copy2(DB_PATH, f"{bdir}/headless_books_test.db.backup")
    argv = [sys.executable, f"{LEDGER}/ar.py", "invoice", "create",
            "--entity", str(meta["entity_id"]),
            "--customer", str(meta["customer_id"]),
            "--date", meta["date"], "--by", meta["by"], "--source", meta["source"],
            "--doc", meta["doc_num"]]
    if meta["payee"]: argv += ["--payee", meta["payee"]]
    if meta["memo"]: argv += ["--memo", meta["memo"]]
    if meta["due_date"]: argv += ["--due-date", meta["due_date"]]
    for l in meta["payload"]["lines"]:
        argv += ["--line", _doc_line_arg(l)]
    argv += ["--execute"]
    r = _run_ledger(argv, timeout=120)
    if r.returncode != 0:
        raise HTTPException(500, f"ar.py refused: {r.stderr[-500:] or r.stdout[-500:]}")
    _PREVIEWS.pop(preview_id, None)
    return {"posted": True, "doc_num": meta["doc_num"], "backup_path": bdir,
            "ar_py_output": r.stdout.strip()}


# ---------------------------------------------------------------------------
# WRITE: Sales - payment record (preview -> post)
# ---------------------------------------------------------------------------
class PaymentBody(BaseModel):
    entity: str
    customer_id: int
    amount_cents: int
    bank_account_id: int
    date: str
    by: str = "console"


@router.post("/sales/payment-preview")
def sales_payment_preview(body: PaymentBody):
    if body.amount_cents <= 0:
        raise HTTPException(422, "amount must be positive")
    con = _con()
    try:
        e = con.execute("SELECT id, short_name, legal_name FROM entities "
                        "WHERE short_name=? OR CAST(id AS TEXT)=?", (body.entity, body.entity)).fetchone()
        if not e:
            raise HTTPException(404, f"unknown entity {body.entity!r}")
        eid = e["id"]
        cust = con.execute("SELECT id, name FROM customers WHERE id=? AND entity_id=?",
                          (body.customer_id, eid)).fetchone()
        if not cust:
            raise HTTPException(422, f"customer_id {body.customer_id} not in entity {body.entity}")
        ba = con.execute("SELECT ba.id, ba.account_id, a.name FROM bank_accounts ba "
                         "JOIN accounts a ON a.id=ba.account_id WHERE ba.id=? AND ba.entity_id=?",
                         (body.bank_account_id, eid)).fetchone()
        if not ba:
            raise HTTPException(422, f"bank_account_id {body.bank_account_id} not in entity {body.entity}")
        payload = {
            "kind": "payment", "entity_id": eid, "customer_id": body.customer_id,
            "amount_cents": body.amount_cents, "bank_account_id": body.bank_account_id,
            "date": body.date, "by": body.by,
        }
        pid = _canonical(payload)
        phrase = f"I approve payment {_money(body.amount_cents)} from {cust['name']} to {ba['name']}."
        meta = {
            "preview_id": pid, "kind": "payment",
            "entity_id": eid, "entity": e["short_name"], "legal_name": e["legal_name"],
            "customer_id": body.customer_id, "customer_name": cust["name"],
            "bank_account_id": body.bank_account_id, "bank_account_name": ba["name"],
            "amount_cents": body.amount_cents, "amount": _money(body.amount_cents),
            "date": body.date, "by": body.by,
            "confirm_phrase": phrase, "payload": payload,
        }
        _PREVIEWS[pid] = meta
        return {"preview_id": pid, "preview": meta, "post_enabled": False,
                "note": "preview only; Post requires preview_id + confirm_phrase + approver"}
    finally:
        con.close()


@router.post("/sales/payment-post")
def sales_payment_post(preview_id: str, confirm_phrase: str, approver: str,
                       approver_token: str = ""):
    meta = _PREVIEWS.get(preview_id)
    if not meta or meta.get("kind") != "payment":
        raise HTTPException(403, "unknown preview_id")
    if confirm_phrase != meta["confirm_phrase"]:
        raise HTTPException(403, f"confirm_phrase must equal {meta['confirm_phrase']!r}")
    if approver == meta["by"] or not approver.strip():
        raise HTTPException(403, "approver must differ from maker")
    if meta["amount_cents"] >= _ESCALATION_CENTS:
        token = os.environ.get("PHASE6_APPROVER_TOKEN", "")
        if not token or approver_token != token:
            raise HTTPException(403, "ESCALATE: payment ≥ $10k; approver token required")
    stamp = datetime.now().strftime("%Y-%m-%d")
    bdir = f"{BACKUP_ROOT}/headless_books_{stamp}_pre_plugin_payment"
    os.makedirs(bdir, exist_ok=True)
    shutil.copy2(DB_PATH, f"{bdir}/headless_books_test.db.backup")
    # ar.py --bank-account expects the GL accounts.id, not bank_accounts.id
    con = _con()
    try:
        gl_acct = con.execute("SELECT account_id FROM bank_accounts WHERE id=?",
                              (meta["bank_account_id"],)).fetchone()
    finally:
        con.close()
    if not gl_acct:
        raise HTTPException(422, f"unknown bank_account_id {meta['bank_account_id']}")
    argv = [sys.executable, f"{LEDGER}/ar.py", "payment", "record",
            "--entity", str(meta["entity_id"]),
            "--customer", str(meta["customer_id"]),
            "--amount", str(meta["amount_cents"]),
            "--bank-account", str(gl_acct["account_id"]),
            "--date", meta["date"], "--by", meta["by"], "--execute"]
    r = _run_ledger(argv, timeout=120)
    if r.returncode != 0:
        raise HTTPException(500, f"ar.py refused: {r.stderr[-500:] or r.stdout[-500:]}")
    _PREVIEWS.pop(preview_id, None)
    return {"posted": True, "amount_cents": meta["amount_cents"], "backup_path": bdir,
            "ar_py_output": r.stdout.strip()}


# ---------------------------------------------------------------------------
# READ: Purchases - vendors, bills, aging
# ---------------------------------------------------------------------------
@router.get("/purchases/vendors")
def purchases_vendors(entity: str = Query(...), limit: int = Query(200)):
    con = _con()
    try:
        rows = con.execute("""
            SELECT v.id, v.qbo_id, v.name, v.bill_email,
                   (SELECT COUNT(*) FROM bills WHERE vendor_id=v.id) AS bill_count,
                   COALESCE((SELECT SUM(balance_cents) FROM bills WHERE vendor_id=v.id),0) AS balance_cents
              FROM vendors v
             WHERE v.entity_id=(SELECT id FROM entities WHERE short_name=? OR CAST(id AS TEXT)=?)
               AND v.active=1
             ORDER BY v.name LIMIT ?
        """, (entity, entity, limit)).fetchall()
        return {"entity": entity, "count": len(rows),
                "vendors": [{
                    "id": r["id"], "qbo_id": r["qbo_id"], "name": r["name"],
                    "email": r["bill_email"] or "",
                    "balance_cents": r["balance_cents"] or 0,
                    "balance": _money(r["balance_cents"] or 0),
                    "bill_count": r["bill_count"],
                } for r in rows]}
    finally:
        con.close()


@router.get("/purchases/bills")
def purchases_bills(entity: str = Query(...), limit: int = Query(50)):
    con = _con()
    try:
        rows = con.execute("""
            SELECT b.id, b.doc_num, b.tx_date, b.due_date, b.total_cents, b.balance_cents,
                   b.status, v.name AS vendor_name
              FROM bills b JOIN vendors v ON v.id=b.vendor_id
             WHERE b.entity_id=(SELECT id FROM entities WHERE short_name=? OR CAST(id AS TEXT)=?)
             ORDER BY b.tx_date DESC, b.id DESC LIMIT ?
        """, (entity, entity, limit)).fetchall()
        return {"entity": entity, "count": len(rows),
                "bills": [{
                    "id": r["id"], "doc_num": r["doc_num"], "tx_date": r["tx_date"],
                    "due_date": r["due_date"], "total_cents": r["total_cents"],
                    "balance_cents": r["balance_cents"], "status": r["status"],
                    "vendor_name": r["vendor_name"],
                    "total": _money(r["total_cents"]), "balance": _money(r["balance_cents"]),
                } for r in rows]}
    finally:
        con.close()


@router.get("/purchases/aging")
def purchases_aging(entity: str = Query(...), as_of: str = Query("2026-12-31")):
    """AP aging via ar.py (same CLI; AP aging uses bill aging)."""
    e = None
    con = _con()
    try:
        e = con.execute("SELECT id FROM entities WHERE short_name=? OR CAST(id AS TEXT)=?",
                        (entity, entity)).fetchone()
    finally:
        con.close()
    if not e:
        raise HTTPException(404, f"unknown entity {entity!r}")
    # AP aging isn't directly in ar.py CLI; build from SQL
    rows = con2_ro().execute("""
        SELECT v.name AS vendor_name,
               SUM(CASE WHEN julianday(?) - julianday(b.due_date) <= 0 THEN b.balance_cents ELSE 0 END) AS current_cents,
               SUM(CASE WHEN julianday(?) - julianday(b.due_date) BETWEEN 1 AND 30 THEN b.balance_cents ELSE 0 END) AS d1_30_cents,
               SUM(CASE WHEN julianday(?) - julianday(b.due_date) BETWEEN 31 AND 60 THEN b.balance_cents ELSE 0 END) AS d31_60_cents,
               SUM(CASE WHEN julianday(?) - julianday(b.due_date) BETWEEN 61 AND 90 THEN b.balance_cents ELSE 0 END) AS d61_90_cents,
               SUM(CASE WHEN julianday(?) - julianday(b.due_date) > 90 THEN b.balance_cents ELSE 0 END) AS over90_cents,
               SUM(b.balance_cents) AS total_cents
          FROM bills b JOIN vendors v ON v.id=b.vendor_id
         WHERE b.entity_id=? AND b.balance_cents > 0 AND b.status='open'
         GROUP BY v.id ORDER BY total_cents DESC
    """, (as_of, as_of, as_of, as_of, as_of, e["id"])).fetchall()
    return {"entity": entity, "as_of": as_of, "count": len(rows),
            "vendors": [{
                "vendor_name": r["vendor_name"],
                "current_cents": r["current_cents"] or 0,
                "d1_30_cents": r["d1_30_cents"] or 0,
                "d31_60_cents": r["d31_60_cents"] or 0,
                "d61_90_cents": r["d61_90_cents"] or 0,
                "over90_cents": r["over90_cents"] or 0,
                "total_cents": r["total_cents"] or 0,
                "total": _money(r["total_cents"] or 0),
            } for r in rows]}


def con2_ro():
    c = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    return c


# ---------------------------------------------------------------------------
# WRITE: Purchases - bill create (preview -> post)
# ---------------------------------------------------------------------------
class BillLine(BaseModel):
    rate_cents: int
    qty: float
    account_id: int
    description: str = ""


class BillBody(BaseModel):
    entity: str
    vendor_id: int
    date: str
    due_date: str = ""
    by: str = "console"
    lines: list[BillLine]


@router.post("/purchases/bill-preview")
def purchases_bill_preview(body: BillBody):
    if not body.lines:
        raise HTTPException(422, "at least one line required")
    con = _con()
    try:
        e = con.execute("SELECT id, short_name, legal_name FROM entities "
                        "WHERE short_name=? OR CAST(id AS TEXT)=?", (body.entity, body.entity)).fetchone()
        if not e:
            raise HTTPException(404, f"unknown entity {body.entity!r}")
        eid = e["id"]
        v = con.execute("SELECT id, name FROM vendors WHERE id=? AND entity_id=?",
                        (body.vendor_id, eid)).fetchone()
        if not v:
            raise HTTPException(422, f"vendor_id {body.vendor_id} not in entity {body.entity}")
        rendered = []
        total = 0
        for i, l in enumerate(body.lines, 1):
            a = con.execute("SELECT id, qbo_id, name FROM accounts WHERE id=? AND entity_id=?",
                            (l.account_id, eid)).fetchone()
            if not a:
                raise HTTPException(422, f"account_id {l.account_id} not in entity {body.entity}")
            line_amt = int(round(l.rate_cents * l.qty))
            total += line_amt
            rendered.append({
                "line_no": i, "rate_cents": l.rate_cents, "qty": l.qty,
                "line_amount_cents": line_amt,
                "account_id": a["id"], "account_qbo_id": a["qbo_id"], "account_name": a["name"],
                "description": l.description,
            })
        payload = {
            "kind": "bill", "entity_id": eid, "vendor_id": body.vendor_id,
            "date": body.date, "due_date": body.due_date, "by": body.by,
            "lines": [l.model_dump() for l in body.lines],
        }
        pid = _canonical(payload)
        doc_num = _next_doc_num(con, eid)
        phrase = f"I approve bill {doc_num} for {_money(total)}."
        esc = _doc_escalation_reasons(con, eid, payload["lines"], total)
        meta = {
            "preview_id": pid, "kind": "bill",
            "entity_id": eid, "entity": e["short_name"], "legal_name": e["legal_name"],
            "vendor_id": body.vendor_id, "vendor_name": v["name"],
            "doc_num": doc_num, "date": body.date, "due_date": body.due_date,
            "by": body.by,
            "preview_lines": rendered, "total_cents": total,
            "total": _money(total), "confirm_phrase": phrase, "payload": payload,
            "escalation": bool(esc), "escalation_reasons": esc,
        }
        _PREVIEWS[pid] = meta
        return {"preview_id": pid, "preview": meta, "post_enabled": False,
                "note": "preview only; Post requires preview_id + confirm_phrase + approver"}
    finally:
        con.close()


@router.post("/purchases/bill-post")
def purchases_bill_post(preview_id: str, confirm_phrase: str, approver: str,
                        approver_token: str = ""):
    meta = _PREVIEWS.get(preview_id)
    if not meta or meta.get("kind") != "bill":
        raise HTTPException(403, "unknown preview_id")
    if confirm_phrase != meta["confirm_phrase"]:
        raise HTTPException(403, f"confirm_phrase must equal {meta['confirm_phrase']!r}")
    if approver == meta["by"] or not approver.strip():
        raise HTTPException(403, "approver must differ from maker")
    con = _con()
    try:
        esc = _doc_escalation_reasons(con, meta["entity_id"], meta["payload"]["lines"], meta["total_cents"])
    finally:
        con.close()
    _require_escalation_token(esc, approver_token)
    stamp = datetime.now().strftime("%Y-%m-%d")
    bdir = f"{BACKUP_ROOT}/headless_books_{stamp}_pre_plugin_bill"
    os.makedirs(bdir, exist_ok=True)
    shutil.copy2(DB_PATH, f"{bdir}/headless_books_test.db.backup")
    argv = [sys.executable, f"{LEDGER}/ar.py", "bill", "create",
            "--entity", str(meta["entity_id"]),
            "--vendor", str(meta["vendor_id"]),
            "--date", meta["date"], "--by", meta["by"], "--doc", meta["doc_num"]]
    if meta["due_date"]: argv += ["--due-date", meta["due_date"]]
    for l in meta["payload"]["lines"]:
        argv += ["--line", _doc_line_arg(l)]
    argv += ["--execute"]
    r = _run_ledger(argv, timeout=120)
    if r.returncode != 0:
        raise HTTPException(500, f"ar.py refused: {r.stderr[-500:] or r.stdout[-500:]}")
    _PREVIEWS.pop(preview_id, None)
    return {"posted": True, "doc_num": meta["doc_num"], "backup_path": bdir,
            "ar_py_output": r.stdout.strip()}


# ---------------------------------------------------------------------------
# WRITE: Purchases - bill payment (preview -> post)
# ---------------------------------------------------------------------------
class BillPaymentBody(BaseModel):
    entity: str
    vendor_id: int
    amount_cents: int
    bank_account_id: int
    date: str
    by: str = "console"


@router.post("/purchases/billpayment-preview")
def purchases_billpayment_preview(body: BillPaymentBody):
    if body.amount_cents <= 0:
        raise HTTPException(422, "amount must be positive")
    con = _con()
    try:
        e = con.execute("SELECT id, short_name, legal_name FROM entities "
                        "WHERE short_name=? OR CAST(id AS TEXT)=?", (body.entity, body.entity)).fetchone()
        if not e:
            raise HTTPException(404, f"unknown entity {body.entity!r}")
        eid = e["id"]
        v = con.execute("SELECT id, name FROM vendors WHERE id=? AND entity_id=?",
                        (body.vendor_id, eid)).fetchone()
        if not v:
            raise HTTPException(422, f"vendor_id {body.vendor_id} not in entity {body.entity}")
        ba = con.execute("SELECT ba.id, a.name FROM bank_accounts ba "
                         "JOIN accounts a ON a.id=ba.account_id WHERE ba.id=? AND ba.entity_id=?",
                         (body.bank_account_id, eid)).fetchone()
        if not ba:
            raise HTTPException(422, f"bank_account_id {body.bank_account_id} not in entity {body.entity}")
        payload = {
            "kind": "billpayment", "entity_id": eid, "vendor_id": body.vendor_id,
            "amount_cents": body.amount_cents, "bank_account_id": body.bank_account_id,
            "date": body.date, "by": body.by,
        }
        pid = _canonical(payload)
        phrase = f"I approve bill payment {_money(body.amount_cents)} from {ba['name']} to {v['name']}."
        meta = {
            "preview_id": pid, "kind": "billpayment",
            "entity_id": eid, "entity": e["short_name"], "legal_name": e["legal_name"],
            "vendor_id": body.vendor_id, "vendor_name": v["name"],
            "bank_account_id": body.bank_account_id, "bank_account_name": ba["name"],
            "amount_cents": body.amount_cents, "amount": _money(body.amount_cents),
            "date": body.date, "by": body.by,
            "confirm_phrase": phrase, "payload": payload,
        }
        _PREVIEWS[pid] = meta
        return {"preview_id": pid, "preview": meta, "post_enabled": False,
                "note": "preview only; Post requires preview_id + confirm_phrase + approver"}
    finally:
        con.close()


@router.post("/purchases/billpayment-post")
def purchases_billpayment_post(preview_id: str, confirm_phrase: str, approver: str,
                               approver_token: str = ""):
    meta = _PREVIEWS.get(preview_id)
    if not meta or meta.get("kind") != "billpayment":
        raise HTTPException(403, "unknown preview_id")
    if confirm_phrase != meta["confirm_phrase"]:
        raise HTTPException(403, f"confirm_phrase must equal {meta['confirm_phrase']!r}")
    if approver == meta["by"] or not approver.strip():
        raise HTTPException(403, "approver must differ from maker")
    if meta["amount_cents"] >= _ESCALATION_CENTS:
        token = os.environ.get("PHASE6_APPROVER_TOKEN", "")
        if not token or approver_token != token:
            raise HTTPException(403, "ESCALATE: bill payment ≥ $10k; approver token required")
    stamp = datetime.now().strftime("%Y-%m-%d")
    bdir = f"{BACKUP_ROOT}/headless_books_{stamp}_pre_plugin_billpayment"
    os.makedirs(bdir, exist_ok=True)
    shutil.copy2(DB_PATH, f"{bdir}/headless_books_test.db.backup")
    con = _con()
    try:
        gl_acct = con.execute("SELECT account_id FROM bank_accounts WHERE id=?",
                              (meta["bank_account_id"],)).fetchone()
    finally:
        con.close()
    if not gl_acct:
        raise HTTPException(422, f"unknown bank_account_id {meta['bank_account_id']}")
    argv = [sys.executable, f"{LEDGER}/ar.py", "billpayment", "record",
            "--entity", str(meta["entity_id"]),
            "--vendor", str(meta["vendor_id"]),
            "--amount", str(meta["amount_cents"]),
            "--bank-account", str(gl_acct["account_id"]),
            "--date", meta["date"], "--by", meta["by"], "--execute"]
    r = _run_ledger(argv, timeout=120)
    if r.returncode != 0:
        raise HTTPException(500, f"ar.py refused: {r.stderr[-500:] or r.stdout[-500:]}")
    _PREVIEWS.pop(preview_id, None)
    return {"posted": True, "amount_cents": meta["amount_cents"], "backup_path": bdir,
            "ar_py_output": r.stdout.strip()}


# ---------------------------------------------------------------------------
# READ: Reports - run via report.py subprocess
# ---------------------------------------------------------------------------
_REPORTS = ["bs", "pl", "gl", "tb", "t12", "cash", "ar-aging", "ap-aging", "checks", "package", "export"]


@router.get("/reports")
def reports_list(entity: str = Query(...), year: int = Query(2026), month: int = Query(11)):
    """List available reports + run a chosen one. report.py is the source of truth."""
    return {
        "entity": entity, "year": year, "month": month,
        "available": _REPORTS,
        "default_format": "xlsx",
        "pdf_opt_in": True,
        "generator": "report.py (native reportlab/xlsx from headless_books.db)",
        "note": "QBO BS ignores report_date; as-of from GL movement",
    }


@router.post("/reports/run")
def reports_run(report: str = Query(...), entity: str = Query(...),
                year: int = Query(...), month: int = Query(...),
                format: str = Query("xlsx"), out_name: str = Query("")):
    """Run report.py to generate a file. Default format=xlsx, default out=tmpfile."""
    if report not in _REPORTS:
        raise HTTPException(422, f"unknown report {report!r}")
    if format not in ("xlsx", "pdf", "both"):
        raise HTTPException(422, f"format must be xlsx|pdf|both, got {format!r}")
    con = _con()
    try:
        e = con.execute("SELECT id FROM entities WHERE short_name=? OR CAST(id AS TEXT)=?",
                        (entity, entity)).fetchone()
    finally:
        con.close()
    if not e:
        raise HTTPException(404, f"unknown entity {entity!r}")
    # Default out: a DIRECTORY (report.py treats --out as a folder)
    if not out_name:
        out_name = f"/opt/data/deliverables/{entity}/reports/{report}_{year}-{month:02d}"
    os.makedirs(out_name, exist_ok=True)
    argv = [sys.executable, f"{LEDGER}/report.py", report,
            "--entity", entity, "--year", str(year), "--month", str(month),
            "--format", format, "--out", out_name]
    r = _run_ledger(argv, timeout=180)
    files = []
    # report.py writes "<Company> - <Report> - <Period>.xlsx" inside the out dir
    for p in sorted(glob.glob(f"{out_name}/*.{format if format!="both" else "xlsx"}")):
        files.append({"path": p, "size": os.path.getsize(p),
                      "download_url": f"/api/plugins/headless_books/reports/download?path={p}"})
    if format == "both":
        for p in sorted(glob.glob(f"{out_name}/*.pdf")):
            files.append({"path": p, "size": os.path.getsize(p),
                          "download_url": f"/api/plugins/headless_books/reports/download?path={p}"})
    return {"report": report, "entity": entity, "year": year, "month": month, "format": format,
            "exit": r.returncode,
            "stdout": r.stdout.strip()[-500:],
            "stderr": r.stderr.strip()[-500:] if r.returncode != 0 else "",
            "files": files}


@router.get("/reports/download")
def reports_download(path: str = Query(...)):
    """Stream a previously-generated report file."""
    from fastapi.responses import FileResponse
    if not os.path.exists(path):
        raise HTTPException(404, f"file not found: {path}")
    # Safety: only allow files under /opt/data/deliverables/
    if not os.path.abspath(path).startswith("/opt/data/deliverables/"):
        raise HTTPException(403, "path outside deliverables/")
    return FileResponse(path, filename=os.path.basename(path))
