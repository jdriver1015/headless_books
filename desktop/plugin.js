/**
 * headless_books — native Hermes Desktop half (desktop/plugin.js).
 *
 * Plain ESM loaded uncompiled by Hermes Desktop (no JSX syntax: use jsx()/jsxs()
 * from react/jsx-runtime). Talks ONLY to the plugin's own backend
 * (dashboard/plugin_api.py, mounted at /api/plugins/headless_books/) via ctx.rest.
 * Styling uses the app's theme variables only (--ui-*), no hardcoded colours.
 *
 * Read-only v1: the tab renders COA / bank register / reconciliation / reports
 * and a preview->Post journal-entry gate. Post is enabled only after a full
 * preview is shown; the gate itself is enforced server-side in plugin_api.py.
 */
import * as sdk from '@hermes/plugin-sdk'
import { ROUTES_AREA, PALETTE_AREA, SIDEBAR_NAV_AREA, host, Button, ErrorState } from '@hermes/plugin-sdk'
import { useState, useEffect, useCallback } from 'react'
import { jsx as _jsx, jsxs, Fragment } from 'react/jsx-runtime'

// react/jsx-runtime takes the KEY as its third argument, not children. This
// wrapper lets call sites pass children there; without it every label is blank.
function jsx(type, props, children) {
  const { key, ...rest } = props || {}
  if (children !== undefined) rest.children = children
  return _jsx(type, rest, key)
}

const ID = 'headless_books'
const LABEL = 'Headless Books'
const ROUTE = '/headless_books'
const API = '/api/plugins/headless_books'

function money(cents) {
  if (cents == null) return '—'
  const v = Math.abs(cents) / 100
  return (cents < 0 ? '(' : '') + '$' + v.toLocaleString(undefined, { minimumFractionDigits: 2 }) + (cents < 0 ? ')' : '')
}

function Table(headers, rows, numCols) {
  const th = headers.map(function (h, i) {
    return jsx('th', { key: 'h' + i, className: numCols && numCols.includes(i) ? 'num' : '' }, h)
  })
  const trs = rows.map(function (r, ri) {
    const tds = r.map(function (c, ci) {
      const cls = numCols && numCols.includes(ci) ? 'num' : ''
      const content = c == null ? '—' : (typeof c === 'object' ? c : String(c))
      return jsx('td', { key: 'c' + ci, className: cls }, content)
    })
    return jsx('tr', { key: 'r' + ri, children: tds })
  })
  const thead = jsx('thead', { children: jsx('tr', { children: th }) })
  const tbody = jsx('tbody', { children: trs })
  return jsxs('table', { className: 'hb-table', children: [thead, tbody] })
}

function Pill(text, kind) {
  return jsx('span', { className: 'hb-pill ' + (kind || 'info') }, text)
}

function useApi(path) {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  useEffect(() => {
    let alive = true
    setError(null)
    Promise.resolve(path && ctxRest(path))
      .then(d => { if (alive) setData(d) })
      .catch(e => { if (alive) setError(String(e)) })
    return () => { alive = false }
  }, [path])
  return { data, error }
}

// ctx.rest is bound in register(); module-level holder so useApi can reach it.
let _rest = null
function ctxRest(path, opts) { return _rest ? _rest(path, opts) : Promise.reject(new Error('plugin API not bound')) }

function AccountsScreen() {
  const { data, error } = useApi('/accounts?entity=crcapital&as_of=2026-12-31')
  if (error) return jsx(ErrorState, { title: 'Could not load data', description: error })
  if (!data) return jsx('div', { className: 'hb-note' }, 'Loading chart of accounts…')
  return jsxs(Fragment, { children: [
    jsx('div', { className: 'hb-note' }, data.source + ' · ' + data.count + ' accounts · ' + data.note),
    Table(['Primary key', 'Name', 'Type', 'normal_side', 'contra', 'active', 'GL balance'],
      data.accounts.map(a => [jsx('span', { className: 'hb-key' }, a.key), a.name, a.type,
        a.normal_side, a.contra, a.active ? Pill('active', 'ok') : Pill('inactive', 'warn'), a.balance]), [6])
  ]})
}

function RegisterScreen() {
  const { data, error } = useApi('/register?bank_account_id=1&period=2026-08')
  if (error) return jsx(ErrorState, { title: 'Could not load data', description: error })
  if (!data) return jsx('div', { className: 'hb-note' }, 'Loading bank register…')
  return jsxs(Fragment, { children: [
    jsx('div', { className: 'hb-note' }, 'opening ' + data.opening + ' · closing ' + data.closing + (data.statement_note ? ' · ' + data.statement_note : '')),
    Table(['tx_date', 'ref', 'description', 'amount', 'running', 'cleared', 'source / drill-in'],
      data.rows.map(r => [r.tx_date, r.ref, r.description, r.amount, r.running,
        r.cleared == null ? Pill(r.source, 'warn') : Pill('cleared', 'ok'),
        jsx('span', { className: 'hb-key' }, r.drill)]), [3, 4])
  ]})
}

function ReconScreen() {
  const { data, error } = useApi('/reconciliation?entity=crcapital&period=2026-08')
  if (error) return jsx(ErrorState, { title: 'Could not load data', description: error })
  if (!data) return jsx('div', { className: 'hb-note' }, 'Loading reconciliation…')
  return jsxs(Fragment, { children: [
    jsx('div', { className: 'hb-note' }, 'what checked: ' + data.what_checked),
    Table(['ba id', 'name', 'opening', 'closing', 'book mvmt', 'computed', 'stored', 'assertion', 'status'],
      data.bank_accounts.map(o => [o.bank_account_id, o.name, o.opening_cents, o.closing_cents,
        o.book_movement_cents, o.statement_residual_cents, o.stored_residual_cents,
        o.residual_assertion, o.status || (o.has_rec ? '' : Pill('NO REC', 'bad'))]), [2, 3, 4, 5, 6]),
    jsxs('div', { className: 'hb-gate', children: [
      jsx('b', {}, 'Close gate: ' + data.close_gate),
      jsx('br', {}),
      data.close_allowed ? Pill('CLOSE ALLOWED', 'ok') : Pill('CLOSE BLOCKED — ' + data.blockers.length + ' issue(s)', 'bad'),
      ...data.blockers.map((b, i) => jsx('div', { className: 'hb-note', key: 'b' + i }, 'bank_account_id=' + b.bank_account_id + ': ' + b.reason)),
      data.missing_rec.length ? jsx('div', { className: 'hb-note' }, 'MISSING REC: ' + data.missing_rec.join(', ')) : null,
      data.residual_mismatch.length ? jsx('div', { className: 'hb-note' }, 'RESIDUAL MISMATCH: ' + data.residual_mismatch.join(', ')) : null
    ]})
  ]})
}

function ReportsScreen() {
  const { data, error } = useApi('/checks?entity=crcapital&period=2026-11')
  if (error) return jsx(ErrorState, { title: 'Could not load data', description: error })
  if (!data) return jsx('div', { className: 'hb-note' }, 'Loading checks…')
  return jsxs(Fragment, { children: [
    jsx('div', { className: 'hb-note' }, 'report.py bs/pl/gl/tb/t12 · xlsx default, PDF opt-in · QBO BS ignores report_date'),
    Table(['name', 'lhs_cents', 'rhs_cents', 'diff_cents', 'status'],
      data.checks.map(c => [c.name, c.lhs_cents, c.rhs_cents, c.diff_cents,
        Pill(c.status, c.diff_cents === 0 ? 'ok' : 'bad')]), [1, 2, 3]),
    jsx('div', { className: 'hb-note' }, 'all diff_cents = 0: ' + data.all_diff_zero)
  ]})
}

function EntryScreen() {
  const [preview, setPreview] = useState(null)
  const [status, setStatus] = useState('')
  const [approver, setApprover] = useState('')
  const [phrase, setPhrase] = useState('')
  const [token, setToken] = useState('')
  const doPreview = useCallback(() => {
    setStatus('')
    ctxRest('/preview', { method: 'POST', body: {
      entity: 'crcapital', tx_date: '2026-12-15', payee: 'Example payee', by: 'console',
      lines: [{ account_id: 8, debit_cents: 1200000, credit_cents: 0, memo: 'Partner capital allocation' },
              { account_id: 24, debit_cents: 0, credit_cents: 1200000, memo: 'Partner capital allocation' }]
    }}).then(d => { setPreview(d); setPhrase(d.preview.confirm_phrase) })
       .catch(e => setStatus('ERROR: ' + e))
  }, [])
  const doPost = useCallback(() => {
    if (!preview) return
    ctxRest('/post', { method: 'POST', body: {
      preview_id: preview.preview_id, confirm_phrase: phrase, approver, approver_token: token
    }}).then(r => setStatus('POSTED ' + r.doc_num + ' · backup: ' + r.backup_path))
       .catch(e => setStatus('REFUSED: ' + e))
  }, [preview, phrase, approver, token])
  return jsxs(Fragment, { children: [
    jsxs('div', { className: 'hb-gate', children: [
      jsx('b', {}, 'Gate (enforced in plugin_api.py):'),
      jsx('div', { className: 'hb-note' }, 'preview → Post re-checks payload hash, confirm phrase, approver ≠ maker, escalation rules, then post.py --execute via subprocess. Never raw SQLite writes.')
    ]}),
    jsx(Button, { onClick: doPreview }, 'Open full preview (example JE)'),
    preview ? jsxs('div', { children: [
      jsx('div', { className: 'hb-note' }, 'preview_id=' + preview.preview_id + ' · ' + (preview.post_enabled ? 'POST ENABLED' : 'post NOT enabled (default)')),
      jsxs('div', { className: 'hb-meta', children: [
        ['entity', preview.preview.entity + ' · ' + preview.preview.entity_id],
        ['tx_date', preview.preview.tx_date], ['doc_num (auto)', preview.preview.doc_num],
        ['entry_type', preview.preview.entry_type], ['source', preview.preview.source], ['payee', preview.preview.payee]
      ].map((kv, i) => jsxs('div', { key: 'm' + i, children: [
        jsx('div', { className: 'k' }, kv[0]), jsx('div', { className: 'v' }, kv[1])
      ]})) }),
      Table(['#', 'account (entity·account_id(qbo_id))', 'name', 'debit', 'credit', 'memo'],
        preview.preview.lines.map(l => [l.line_no, jsx('span', { className: 'hb-key' }, l.key), l.name, l.debit, l.credit, l.memo]), [3, 4]),
      jsx('div', { className: 'hb-note' }, 'net impact: debits ' + preview.preview.total_debits + ' / credits ' + preview.preview.total_credits + ' / diff ' + preview.preview.diff),
      preview.preview.escalation ? jsx('div', { className: 'hb-esc' }, '⚠ ESCALATE TO JIMMY — APPROVAL TOKEN REQUIRED. ' + preview.preview.escalation_reasons.join('; ')) : null,
      jsxs('div', { className: 'hb-bar', children: [
        jsx('input', { placeholder: 'approver (≠ maker)', value: approver, onChange: e => setApprover(e.target.value) }),
        jsx('input', { placeholder: 'confirm phrase', value: phrase, onChange: e => setPhrase(e.target.value) }),
        jsx('input', { type: 'password', placeholder: 'PHASE6_APPROVER_TOKEN (vault)', value: token, onChange: e => setToken(e.target.value) })
      ]}),
      jsx(Button, { onClick: doPost }, 'Post'),
      jsx('div', { className: 'hb-note' }, status)
    ]}) : null
  ]})
}

const SCREENS = {
  accounts: ['Chart of Accounts', AccountsScreen],
  register: ['Bank Register', RegisterScreen],
  recon: ['Reconciliation', ReconScreen],
  reports: ['Reports', ReportsScreen],
  entry: ['New Entry', EntryScreen]
}

function Page() {
  const [tab, setTab] = useState('accounts')
  const Comp = SCREENS[tab][1]
  return jsxs('div', { className: 'hb-root', children: [
    jsxs('div', { className: 'hb-head', children: [
      jsx('h2', {}, LABEL), Pill('v1 · read-only + preview→Post', 'info')
    ]}),
    jsx('div', { className: 'hb-banner' },
      'SYNTHETIC/test-fixture data from headless_books.db — not live client data. QBO is SoR for Westcreek until 2027-01-01. No QBO calls.'),
    jsxs('div', { className: 'hb-tabs', children: Object.keys(SCREENS).map(k =>
      jsx('button', { key: k, className: 'hb-tab' + (tab === k ? ' active' : ''), onClick: () => setTab(k) }, SCREENS[k][0])
    ) }),
    jsx('div', { className: 'hb-body' }, jsx(Comp, {})),
    jsx('style', {}, `
      .hb-root{color:var(--ui-text-primary);font-size:12px;padding:14px 16px}
      .hb-head{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
      .hb-head h2{font-size:15px;color:var(--ui-text-primary);margin:0}
      .hb-banner{background:var(--ui-bg-quaternary);border:1px solid var(--ui-stroke-secondary);border-radius:6px;padding:8px 11px;font-size:11px;margin:10px 0;color:var(--ui-text-secondary)}
      .hb-tabs{display:flex;gap:4px;flex-wrap:wrap;border-bottom:2px solid var(--ui-stroke-secondary);margin-top:12px}
      .hb-tab{background:var(--ui-bg-elevated);border:1px solid var(--ui-stroke-tertiary);border-bottom:none;border-radius:6px 6px 0 0;padding:8px 14px;font-size:12px;font-weight:600;color:var(--ui-text-primary);cursor:pointer}
      .hb-tab.active{background:var(--ui-purple);color:var(--ui-bg-elevated)}
      .hb-body{padding:14px 0}
      .hb-note{color:var(--ui-text-tertiary);font-size:11px;margin:8px 0}
      .hb-table{border-collapse:collapse;width:100%;font-size:11px}
      .hb-table th{background:var(--ui-bg-quaternary);color:var(--ui-text-secondary);text-align:left;padding:6px 8px;border-bottom:2px solid var(--ui-stroke-secondary)}
      .hb-table td{padding:5px 8px;border-bottom:1px solid var(--ui-stroke-tertiary)}
      .hb-table td.num,.hb-table th.num{text-align:right;font-variant-numeric:tabular-nums}
      .hb-key{font-family:var(--ui-font-mono);font-size:10px;color:var(--ui-purple);background:var(--ui-bg-quinary);padding:1px 5px;border-radius:3px;white-space:nowrap}
      .hb-pill{display:inline-block;padding:1px 8px;border-radius:10px;font-size:10px;font-weight:700;background:var(--ui-bg-quaternary);color:var(--ui-text-secondary)}
      .hb-pill.ok{color:var(--ui-green)}.hb-pill.bad{color:var(--ui-red)}.hb-pill.warn{color:var(--ui-yellow)}
      .hb-gate{background:var(--ui-bg-elevated);border:1px solid var(--ui-stroke-secondary);border-left:3px solid var(--ui-purple);border-radius:6px;padding:10px;margin-top:10px}
      .hb-gate b{color:var(--ui-purple)}
      .hb-esc{background:var(--ui-bg-quaternary);border:1px solid var(--ui-yellow);border-radius:6px;padding:9px;font-size:11px;margin:8px 0;color:var(--ui-yellow)}
      .hb-meta{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin:10px 0}
      .hb-meta div{background:var(--ui-bg-quaternary);border-radius:4px;padding:6px 9px;font-size:11px}
      .hb-meta .k{font-size:9px;text-transform:uppercase;color:var(--ui-text-tertiary)}
      .hb-meta .v{font-weight:700;color:var(--ui-purple)}
      .hb-bar{display:flex;gap:8px;flex-wrap:wrap;margin:10px 0}
      .hb-bar input{border:1px solid var(--ui-stroke-secondary);border-radius:4px;padding:4px 8px;background:var(--ui-bg-elevated);color:var(--ui-text-primary);font-size:11px}
    `)
  ]})
}

export default {
  id: ID,
  name: LABEL,
  description: 'COA / bank register / reconciliation / reports front end on headless_books.db, with a preview-to-Post gate.',
  register(ctx) {
    _rest = (path, opts) => ctx.rest(path, opts)
    ctx.registerMany([
      { id: 'page', area: ROUTES_AREA, data: { path: ROUTE }, render: () => jsx(Page, {}) },
      { id: 'open', area: PALETTE_AREA, data: {
          id: 'headless_books.open', label: LABEL,
          keywords: ['books', 'ledger', 'coa', 'reconciliation', 'accounting'],
          run: () => host.navigate(ROUTE)
        } },
      { id: 'nav', area: SIDEBAR_NAV_AREA, order: 60,
        data: { path: ROUTE, label: LABEL, codicon: 'book' } }
    ])
  }
}
