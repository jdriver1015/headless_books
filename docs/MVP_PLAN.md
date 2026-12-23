# Headless Books: MVP design and plan

> **Update 2026-12-22:** the product is now a standalone web app with its own ledger and an MCP server
> (`books/`, see the README), and on 2026-12-23 it replaced the Hermes plugin this plan describes. Kept for reference.

Written 2026-12-21.

## MVP definition

One company's books can be kept for a full month without QuickBooks:

1. Import a bank statement, categorize it, post it once, reconcile, close.
2. Enter manual journal entries and reverse mistakes.
3. Invoice customers, record bills, record payments both ways, see AR/AP aging.
4. Produce balance sheet, P&L, trial balance and general ledger.
5. Every write is previewed, approved by someone other than the maker, backed up, and traceable.

Not in MVP: bank feeds, payroll, sales-tax filing, multi-currency, emailing invoices, budgets.

**Assumption to confirm:** the code says QuickBooks Online is the system of record until
2027-01-01. The plan treats January 2027 as a **parallel run** (QBO stays authoritative), with
cutover after January ties out. Switching on January 1 is not realistic while the ledger
scripts are outside version control and untested with this plugin.

## Design

```
UI (one screen set)  ->  dashboard/plugin_api.py  ->  post.py / bank.py / ar.py / report.py  ->  SQLite
                         reads: mode=ro              the only writers
```

Rules:

- The plugin never writes SQLite itself.
- Every write: preview -> confirm phrase -> approver differs from maker -> escalation check ->
  backup -> ledger CLI. All enforced on the server.
- The plugin and every CLI call use the same database.
- Secrets travel in request bodies, never in URLs.
- No demo values pre-filled in forms that write.
- One interface to maintain. Today there are two, and neither is complete (see below).

### Current state of the two interfaces

| Screen | Web (`dashboard/dist/index.js`) | Desktop (`desktop/plugin.js`) |
|---|---|---|
| Dashboard | yes | no |
| Chart of accounts | no | yes (one company, fixed) |
| Bank register | no | yes (one account, fixed) |
| Import and categorize | yes | no |
| Reconciliation and close | check only | view only |
| Journal entry | no | example entry only |
| Sales and purchases | yes | no |
| Reports | yes | checks only |

Hermes Desktop loads only `desktop/plugin.js`. The web dashboard loads only `dashboard/dist/index.js`.

**Recommendation:** finish the web interface first (it has most screens), then bring the same
screens to Desktop. Reverse this order if Desktop is the only place the books will be used.
Note that `window.prompt`, used for approvals, does not work in Electron apps, so Desktop needs
real approval fields.

## Milestones

### M1. Runs inside Hermes
- [x] Web bundle registers its tab with the Hermes plugin registry
- [x] All API calls and report downloads use Hermes's authenticated fetch
- [x] Plugin API, manifest and bundle checked inside a real Hermes server with a throwaway database
- [ ] Tab opened and clicked through in the Hermes web UI (screens were tested against a stand-in
      plugin host; Hermes only gives sign-in links to a real terminal)

### M2. Safe to point at real data
- [x] Backups never overwrite each other and include uncommitted WAL pages
- [x] Approval token sent in the request body, not the URL
- [x] Dates default to today (several are fixed in 2026)
- [x] Demo amounts removed from forms
- [x] Report output and downloads confined to the deliverables folder
- [x] Ledger, backup and deliverables folders configurable

### M3. Ledger core under version control (needs the scripts)
- [ ] Add `post.py`, `bank.py`, `ar.py`, `report.py` and the schema to a **private** repo
- [ ] Contract tests: each CLI honors `HEADLESS_BOOKS_DB`, accepts the arguments the plugin sends
- [ ] Confirm `ar.py` handles fractional quantities; drop the plugin workaround if so
- [ ] Unique document numbers assigned at post time, not at preview time

### M4. Banking cycle complete
- [ ] A statement line can be posted only once (today it can be categorized and posted again)
- [ ] Debit/credit side follows the sign of the bank line instead of being picked
- [ ] Account list is loaded before the categorize table is drawn
- [ ] Close period from the screen, with preview and approval
- [ ] Chart of accounts, bank register, journal entry and reversal screens

### M5. Real identities
- [ ] Maker and approver come from the signed-in user, not typed text
- [ ] Audit view: who previewed, approved and posted

### M6. Cutover
- [ ] Opening balances loaded from QBO as of 2026-12-31, trial balance ties to the cent
- [ ] January parallel run; month-end reports compared with QBO
- [ ] Restore from backup rehearsed
- [ ] Go / no-go

## Open questions

1. Where do the ledger scripts and `headless_books.db` live? M3, M4 and M6 depend on them.
2. Desktop, web, or both?
3. Who is the second approver?
4. Should this repository be private? It is public today and describes the approval controls.
