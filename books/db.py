"""SQLite schema and connections. Money is integer cents everywhere.

The database itself enforces the two rules that must never depend on app code:
posted entries cannot be edited or deleted, and the audit log is append-only.
"""
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS entities(
  id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
  review_cents INTEGER NOT NULL DEFAULT 1000000,   -- re-enter password at or above
  dual_cents INTEGER NOT NULL DEFAULT 10000000,    -- two approvers at or above
  next_doc INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
  kind TEXT NOT NULL CHECK(kind IN ('human','agent')),
  role TEXT NOT NULL CHECK(role IN ('viewer','preparer','approver','admin')),
  limit_cents INTEGER, password TEXT, active INTEGER NOT NULL DEFAULT 1,
  failed INTEGER NOT NULL DEFAULT 0, locked_until TEXT,
  CHECK(kind='human' OR role IN ('viewer','preparer')));
CREATE TABLE IF NOT EXISTS tokens(
  hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
  kind TEXT NOT NULL CHECK(kind IN ('session','api')), label TEXT,
  created_at TEXT NOT NULL, expires_at TEXT);
CREATE TABLE IF NOT EXISTS accounts(
  id INTEGER PRIMARY KEY, entity_id INTEGER NOT NULL REFERENCES entities(id),
  number TEXT NOT NULL, name TEXT NOT NULL,
  type TEXT NOT NULL CHECK(type IN ('asset','liability','equity','revenue','expense')),
  subtype TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
  UNIQUE(entity_id, number));
CREATE TABLE IF NOT EXISTS entries(
  id INTEGER PRIMARY KEY, entity_id INTEGER NOT NULL REFERENCES entities(id),
  doc_num TEXT NOT NULL, tx_date TEXT NOT NULL,
  entry_type TEXT NOT NULL, payee TEXT NOT NULL DEFAULT '', memo TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('draft','pending','posted','void')),
  total_cents INTEGER NOT NULL,
  created_by INTEGER NOT NULL REFERENCES users(id), created_at TEXT NOT NULL,
  submitted_by INTEGER REFERENCES users(id), submitted_at TEXT,
  first_approver INTEGER REFERENCES users(id),
  approved_by INTEGER REFERENCES users(id), posted_at TEXT,
  reversal_of INTEGER REFERENCES entries(id), reversed_by INTEGER REFERENCES entries(id),
  reject_reason TEXT, UNIQUE(entity_id, doc_num));
CREATE TABLE IF NOT EXISTS lines(
  id INTEGER PRIMARY KEY, entry_id INTEGER NOT NULL REFERENCES entries(id),
  account_id INTEGER NOT NULL REFERENCES accounts(id),
  debit_cents INTEGER NOT NULL DEFAULT 0, credit_cents INTEGER NOT NULL DEFAULT 0,
  memo TEXT NOT NULL DEFAULT '',
  CHECK(debit_cents>=0 AND credit_cents>=0 AND (debit_cents=0) <> (credit_cents=0)));
CREATE INDEX IF NOT EXISTS ix_lines_entry ON lines(entry_id);
CREATE INDEX IF NOT EXISTS ix_lines_account ON lines(account_id);
CREATE TABLE IF NOT EXISTS periods(
  entity_id INTEGER NOT NULL REFERENCES entities(id), month TEXT NOT NULL,
  closed_by INTEGER NOT NULL REFERENCES users(id), closed_at TEXT NOT NULL,
  PRIMARY KEY(entity_id, month));
CREATE TABLE IF NOT EXISTS parties(
  id INTEGER PRIMARY KEY, entity_id INTEGER NOT NULL REFERENCES entities(id),
  kind TEXT NOT NULL CHECK(kind IN ('customer','vendor')), name TEXT NOT NULL,
  email TEXT NOT NULL DEFAULT '', UNIQUE(entity_id, kind, name));
CREATE TABLE IF NOT EXISTS documents(
  id INTEGER PRIMARY KEY, entity_id INTEGER NOT NULL REFERENCES entities(id),
  kind TEXT NOT NULL CHECK(kind IN ('invoice','bill','receipt','payment')),
  party_id INTEGER NOT NULL REFERENCES parties(id), number TEXT NOT NULL,
  doc_date TEXT NOT NULL, due_date TEXT, total_cents INTEGER NOT NULL CHECK(total_cents>0),
  entry_id INTEGER NOT NULL REFERENCES entries(id));
CREATE TABLE IF NOT EXISTS applications(
  payment_id INTEGER NOT NULL REFERENCES documents(id),
  target_id INTEGER NOT NULL REFERENCES documents(id),
  amount_cents INTEGER NOT NULL CHECK(amount_cents>0));
CREATE TABLE IF NOT EXISTS bank_accounts(
  id INTEGER PRIMARY KEY, entity_id INTEGER NOT NULL REFERENCES entities(id),
  account_id INTEGER NOT NULL UNIQUE REFERENCES accounts(id),
  institution TEXT NOT NULL, mask TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS statements(
  id INTEGER PRIMARY KEY, bank_account_id INTEGER NOT NULL REFERENCES bank_accounts(id),
  period_start TEXT NOT NULL, period_end TEXT NOT NULL,
  opening_cents INTEGER NOT NULL, closing_cents INTEGER NOT NULL,
  imported_by INTEGER NOT NULL REFERENCES users(id), imported_at TEXT NOT NULL,
  reconciled_by INTEGER REFERENCES users(id), reconciled_at TEXT);
CREATE TABLE IF NOT EXISTS statement_lines(
  id INTEGER PRIMARY KEY, statement_id INTEGER NOT NULL REFERENCES statements(id),
  tx_date TEXT NOT NULL, description TEXT NOT NULL, amount_cents INTEGER NOT NULL,
  entry_id INTEGER REFERENCES entries(id));
-- A bank line may be made up of several entries (one deposit for many receipts).
CREATE TABLE IF NOT EXISTS statement_matches(
  line_id INTEGER NOT NULL REFERENCES statement_lines(id), entry_id INTEGER NOT NULL REFERENCES entries(id),
  PRIMARY KEY(line_id, entry_id));
CREATE TABLE IF NOT EXISTS audit(
  id INTEGER PRIMARY KEY, at TEXT NOT NULL, user_id INTEGER, username TEXT NOT NULL,
  entity_id INTEGER, action TEXT NOT NULL, object TEXT NOT NULL, detail TEXT NOT NULL,
  prev_hash TEXT NOT NULL, hash TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS import_batches(
  id INTEGER PRIMARY KEY, entity_id INTEGER NOT NULL REFERENCES entities(id), as_of TEXT NOT NULL,
  created_by INTEGER NOT NULL REFERENCES users(id), created_at TEXT NOT NULL, summary TEXT NOT NULL,
  first_approver INTEGER REFERENCES users(id), approved_by INTEGER REFERENCES users(id), approved_at TEXT,
  rejected_at TEXT, reject_reason TEXT);
CREATE TABLE IF NOT EXISTS batch_entries(
  batch_id INTEGER NOT NULL REFERENCES import_batches(id),
  entry_id INTEGER NOT NULL UNIQUE REFERENCES entries(id));

CREATE TABLE IF NOT EXISTS schedules(
  id INTEGER PRIMARY KEY, entity_id INTEGER NOT NULL REFERENCES entities(id), name TEXT NOT NULL,
  memo TEXT NOT NULL, payee TEXT NOT NULL DEFAULT '', lines TEXT NOT NULL, frequency TEXT NOT NULL,
  start_date TEXT NOT NULL, end_date TEXT, reverse INTEGER NOT NULL DEFAULT 0, runs INTEGER NOT NULL DEFAULT 0,
  active INTEGER NOT NULL DEFAULT 1, created_by INTEGER NOT NULL REFERENCES users(id));
CREATE TABLE IF NOT EXISTS auto_reversals(
  entry_id INTEGER PRIMARY KEY REFERENCES entries(id), reverse_on TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS attachments(
  id INTEGER PRIMARY KEY, entry_id INTEGER NOT NULL REFERENCES entries(id), name TEXT NOT NULL,
  size INTEGER NOT NULL, sha256 TEXT NOT NULL, data BLOB NOT NULL,
  uploaded_by INTEGER NOT NULL REFERENCES users(id), uploaded_at TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS attachment_no_update BEFORE UPDATE ON attachments
  BEGIN SELECT RAISE(ABORT,'files are never altered'); END;
CREATE TRIGGER IF NOT EXISTS attachment_no_delete BEFORE DELETE ON attachments
  WHEN (SELECT status FROM entries WHERE id=OLD.entry_id) <> 'draft'
  BEGIN SELECT RAISE(ABORT,'files can be removed only from a draft'); END;
CREATE TABLE IF NOT EXISTS budgets(
  account_id INTEGER NOT NULL REFERENCES accounts(id), month TEXT NOT NULL, amount_cents INTEGER NOT NULL,
  PRIMARY KEY(account_id, month));
CREATE TABLE IF NOT EXISTS bank_rules(
  id INTEGER PRIMARY KEY, entity_id INTEGER NOT NULL REFERENCES entities(id), contains TEXT NOT NULL,
  account_id INTEGER NOT NULL REFERENCES accounts(id), memo TEXT NOT NULL DEFAULT '');

-- People who shaped an entry without typing it, and people who control an agent. Neither may approve.
CREATE TABLE IF NOT EXISTS contributors(entry_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
  PRIMARY KEY(entry_id, user_id));
CREATE TABLE IF NOT EXISTS agent_owners(agent_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
  PRIMARY KEY(agent_id, user_id));
CREATE TABLE IF NOT EXISTS rule_authors(rule_id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL);

CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit
  BEGIN SELECT RAISE(ABORT,'the audit log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit
  BEGIN SELECT RAISE(ABORT,'the audit log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS entry_no_delete BEFORE DELETE ON entries
  BEGIN SELECT RAISE(ABORT,'entries are never deleted; void or reverse them'); END;
-- A posted entry may change only once: to record which entry reversed it.
CREATE TRIGGER IF NOT EXISTS entry_immutable BEFORE UPDATE ON entries
  WHEN OLD.status IN ('posted','void') AND NOT (
    OLD.status='posted' AND NEW.status='posted' AND OLD.reversed_by IS NULL
    AND NEW.tx_date=OLD.tx_date AND NEW.total_cents=OLD.total_cents AND NEW.memo=OLD.memo
    AND NEW.payee=OLD.payee AND NEW.doc_num=OLD.doc_num AND NEW.entity_id=OLD.entity_id
    AND NEW.entry_type=OLD.entry_type AND NEW.approved_by=OLD.approved_by)
  BEGIN SELECT RAISE(ABORT,'posted entries are immutable'); END;
CREATE TRIGGER IF NOT EXISTS line_no_insert BEFORE INSERT ON lines
  WHEN (SELECT status FROM entries WHERE id=NEW.entry_id) <> 'draft'
  BEGIN SELECT RAISE(ABORT,'lines can only be written to a draft'); END;
CREATE TRIGGER IF NOT EXISTS line_no_update BEFORE UPDATE ON lines
  BEGIN SELECT RAISE(ABORT,'lines are replaced, not edited'); END;
CREATE TRIGGER IF NOT EXISTS line_no_delete BEFORE DELETE ON lines
  WHEN (SELECT status FROM entries WHERE id=OLD.entry_id) <> 'draft'
  BEGIN SELECT RAISE(ABORT,'posted or pending lines cannot be deleted'); END;
"""


def db_path() -> Path:
    return Path(os.environ.get("BOOKS_DB") or Path.home() / ".headless_books" / "books.db")


def connect() -> sqlite3.Connection:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=15, isolation_level=None, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con


def init() -> None:
    con = connect()
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript(SCHEMA)
        # Databases from before multi-entry matching kept one entry on the line itself.
        con.execute("BEGIN IMMEDIATE")
        con.execute("INSERT OR IGNORE INTO statement_matches SELECT id, entry_id FROM statement_lines"
                    " WHERE entry_id IS NOT NULL")
        con.execute("UPDATE statement_lines SET entry_id=NULL WHERE entry_id IS NOT NULL")
        con.execute("COMMIT")
    finally:
        con.close()


@contextmanager
def session(write: bool = False):
    """One connection per unit of work; writes are all-or-nothing."""
    con = connect()
    try:
        con.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield con
        con.execute("COMMIT")
    except BaseException as exc:
        if con.in_transaction:
            con.execute("ROLLBACK")
        after = getattr(exc, "after_rollback", None)
        if after:  # e.g. recording a wrong password, which must survive the rollback
            con.execute("BEGIN IMMEDIATE")
            after(con)
            con.execute("COMMIT")
        raise
    finally:
        con.close()
