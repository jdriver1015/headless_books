# headless_books

A double-entry ledger with approval controls, standard financial reports, a web app and an MCP server.

It runs on its own, and it is also a Hermes plugin.

## Use it in Hermes

Install the plugin and restart Hermes so it loads the plugin's two libraries (openpyxl and reportlab, used
for Excel and PDF files):

    hermes plugins install jdriver1015/headless_books
Then open the **Headless Books** tab and create your books and login on the first screen.
That also creates the agent user the tools sign in as, called `hermes`. In a terminal you can instead run:

    hermes books init yourname --company acme --company-name "Acme LLC"
    hermes books agent hermes

- **Ask Hermes.** It gets `books_...` tools to read reports, draft and submit entries, invoices, bills and
  payments, and reconcile. There is no tool to approve, post, close or manage users.
- **Work in Hermes Desktop.** The **Headless Books** tab has every screen, drawn in Hermes' own theme, over the
  connection Hermes already has. While one person uses the books there is no sign-in screen: the tab signs you
  in, and asks for your password for anything that needs the approver or admin role, such as approving,
  rejecting, closing a month or adding a user. With two or more people, each signs in. The password is how the
  app knows a person, not the agent, approved. Anyone who can use your Hermes can read and draft in your books.
- **Or in a browser.** In the Hermes web dashboard the tab starts the web app on your computer (port 8765, or
  `HEADLESS_BOOKS_PORT`) and links to it.

### On a cloud or remote agent

The Hermes Desktop tab works the same way, once the agent and your computer both have the plugin. For a
browser, where the Hermes dashboard requires sign-in, the plugin serves the web app at
`https://<your agent>/api/plugins/headless_books/app/`. Sign in to the agent's web page first. The first
visit creates your login; type the password there, never in a chat.

The books are kept in Hermes' data folder (`headless_books/books.db`), or wherever `BOOKS_DB` says. Books
made earlier in `~/.headless_books` on your own computer stay there. Check that the folder survives a
restart of your host before relying on it, and copy backups off the machine (`hermes books backup <path>`).

Inside Hermes the app has no `/mcp` endpoint; the tools do not need it.

Hermes can run commands on the machine that holds the books, so the approval controls guard against
mistakes, not against an agent asked to work around them. Keep approver passwords out of its chats and
memory. If the approvals must hold up to an auditor, run the app on a machine the agent cannot reach.

### With the books on their own server

Set `BOOKS_URL` and `BOOKS_AGENT_KEY` for the agent and the plugin keeps nothing on its machine: its tools
and its Hermes Desktop tab call that server. The agent cannot reach the database, so approvals hold even
against it, as long as approvers sign in on the server's own site: what they type in the Hermes tab, password
included, passes through the agent's machine. [deploy/README.md](deploy/README.md) has the steps.

## Run it on its own

Requires Python 3.11 or later.

    python -m pip install -r requirements.txt
    python -m books init yourname --company acme --company-name "Acme LLC"
    python -m books serve

Open http://127.0.0.1:8765/. Add a second person under Admin before entering anything: nobody can approve
their own entry. To look around with invented data instead, point `BOOKS_DB` at a new file and run
`python -m books demo` (it prints the sample sign-ins).

The database is `~/.headless_books/books.db` unless `BOOKS_DB` is set.

## Connect an agent over MCP

Create an agent and its key (or use Admin in the web app). The key is shown once.

    python -m books agent assistant              # can prepare and submit
    python -m books agent reporter --read-only   # can only read

HTTP, while `serve` is running: endpoint `http://127.0.0.1:8765/mcp`, header `Authorization: Bearer <key>`.

    claude mcp add --transport http books http://127.0.0.1:8765/mcp --header "Authorization: Bearer <key>"

Stdio, for clients that start the server themselves:

    {"mcpServers": {"books": {"command": "python", "args": ["-m", "books", "mcp"],
      "env": {"BOOKS_TOKEN": "<key>", "PYTHONPATH": "/path/to/headless_books"}}}}

Agents can read every report, draft and submit entries, invoices, bills and payments, import statements and
match bank lines. No MCP tool approves, posts, rejects, closes a period, reconciles or manages users.

## Controls

- Balanced entries only, in integer cents, each with a memo.
- Draft, then submitted, then approved by a different person. Only approval posts.
- Approval needs a typed confirmation; from $10,000 also the approver's password; from $100,000 two
  approvers. Thresholds are per company, and each approver can have a limit.
- Posted entries cannot be edited or deleted (enforced by database triggers). Corrections are reversals,
  which need approval too.
- Receivables and payables accounts change only through invoices, bills and payments.
- Duplicate vendor invoice numbers and overpayments are blocked; likely duplicate entries are flagged.
- Bank statements import only if they tie out, and reconciliation closes only at a zero difference, by
  someone other than the importer.
- Month close locks the period; only an admin can reopen, with a reason.
- A hash-chained, append-only audit log (`python -m books verify`).
- Sign-in lockout after five failures; disabling a user or revoking a key takes effect immediately.

## Reports

Trial balance, balance sheet, income statement (with prior period or prior year), trailing 12 months, cash
flow (indirect), general ledger, journal, A/R and A/P aging, bank reconciliation, unposted entries, audit
trail. Each shows its tie-out checks and exports to Excel, CSV and PDF.

## Month-to-month work

- **Recurring entries:** start a journal entry and choose **Make recurring**. Due entries are submitted when
  someone presses **Submit due entries** (or an agent runs it); nothing runs on a timer. Whoever submits them is
  the preparer, so a different person approves.
- **Accruals:** give an entry a reversal date. Once it posts, the reversal is queued for approval.
- **Supporting files:** attach up to 10 MB per file to any entry. They can be removed only while it is a draft.
- **Credits:** **Credit** on an open invoice or bill reduces it without money moving.
- **Batched deposits:** **Match several** ties one bank line to any entries that add up to it, including a
  fee netted against receipts.
- **Bank rules:** code statement lines by their description. Rules only submit entries, and skip lines that
  might match something already booked.
- **Budgets:** by account and month, with a Budget vs Actual report.
- **Combined statements:** balance sheet and income statement with a column per company. Intercompany
  balances are not eliminated.

## Bring a company over from QuickBooks Online

Create the company, then open **QuickBooks import** (approver or admin). Export each report to Excel or CSV,
accrual basis:

| Report | Needed |
| --- | --- |
| Account List (with account numbers if you use them) | always |
| Trial Balance as of the cutover date | always |
| Journal, all dates | to bring history; without it only balances come over |
| A/R Aging Detail, A/P Aging Detail, as of the cutover date | when those accounts have a balance |
| Customer list, Vendor list | optional |

**Check files** runs the whole import and saves nothing. It is refused unless it reproduces the QuickBooks trial
balance to the cent and the agings equal the receivable and payable accounts. **Import for approval** stages one
batch that another person approves or rejects as a whole. Agents cannot import.

- The company must have no entries. Its starter accounts are replaced by the QuickBooks chart.
- Use a month-end you have reconciled, and after it has passed. For a January 1 switch, import December 31 in January.
- Uncleared checks and deposits at cutover can be matched to their history entries. A balances-only import has no
  entries to match them to, so bring history if any are outstanding. Any still uncleared after the first statement
  will keep that reconciliation from reaching zero.
- Unapplied customer or vendor credits must be applied in QuickBooks first.
- The fiscal year is assumed to be the calendar year.

## Who cannot approve

Besides the preparer: whoever set up the recurring entry or bank rule behind it, and whoever created an agent or
issued its key, for that agent's entries. Admins are still trusted, since they manage users and passwords.

## Try it with a practice company

```
python tests/simulation.py practice
```

builds two months of invented activity for a sample apartment property, checks the reports against its own
figures, and leaves a partial December bank file to import by hand. Then set `BOOKS_DB=practice/books.db` and
serve. Users `alex`, `priya`, `kim` and `sam`, password `test-only-password`.

## Before using it for real books

- There is no importer for the earlier ledger. The QuickBooks importer has not yet been run on a real export.
- It listens on this computer only. To share it, put it behind an HTTPS reverse proxy and set
  `BOOKS_HOSTS=books.example.com` and `BOOKS_SECURE_COOKIE=1`. There is no multi-factor sign-in.
- Back up with `python -m books backup <new-file>`. Anyone who can write to the database file can get around
  the controls, so restrict access to it.
- The first statement imported for a bank account assumes earlier activity is within its opening balance.
- A rejected QuickBooks import leaves the imported chart of accounts in place.
- Not built: standalone customer or vendor credits, sales tax, multiple currencies, intercompany
  eliminations, payment sending (payments are records only).

## Tests

    python -m pytest -q

The web page and the Hermes Desktop tab share their screens, `books/web/ui.js` and `books/web/style.css`. After
changing those or `desktop/tab.js` or `tab.css`, run `python desktop/build.py` to remake `desktop/plugin.js`.
