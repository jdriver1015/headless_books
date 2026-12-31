// Made by desktop/build.py. Do not edit.
/**
 * Headless Books: the Hermes Desktop tab. Plain ESM, loaded uncompiled, so no JSX.
 *
 * Hermes loads one file, so desktop/build.py puts this, the screens (books/web/ui.js) and their styles
 * (books/web/style.css) together as plugin.js. Edit those three, not plugin.js, then run it.
 */
import { ROUTES_AREA, PALETTE_AREA, SIDEBAR_NAV_AREA, host as hermes, Button, useValue } from '@hermes/plugin-sdk'
import { useState, useEffect, useRef } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const LABEL = 'Headless Books'
const ROUTE = '/headless_books'

/* The Headless Books screens. The web page (app.js) and the Hermes Desktop tab (desktop/tab.js) both use them.
   All text goes in through textContent, never innerHTML.
   root: the element to fill. host: how to reach the books from here, which is:
     request(path, body, password) -> {status, data}, a POST when there is a body; automatic() if signed in unasked      download(path) saves a file
     route() and go(route), such as '#/journal'      get(name) and set(name, value) remember a choice
     server: the address agents connect to, if any      print: optional */
'use strict';
function booksUI(root, host) {
  const view = document.createElement('div'); // redrawn for each page; messages and side panels sit beside it
  view.className = 'view';
  root.append(view);
  let me = null, company = host.get('company');
  const picked = {}; // the account or statement a report was opened for

  function h(tag, props, ...kids) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(props || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k.startsWith('on')) node.addEventListener(k.slice(2), v);
      else if (k === 'class') node.className = v;
      else if (k in node && k !== 'list') node[k] = v;
      else node.setAttribute(k, v);
    }
    for (const kid of kids.flat(Infinity)) if (kid !== null && kid !== undefined && kid !== false) node.append(kid.nodeType ? kid : String(kid));
    return node;
  }
  const DATE = /^\d{4}-\d{2}-\d{2}$/;
  const money = (c) => c === null || c === undefined ? '' : (c < 0 ? '(' : '') + '$' + (Math.abs(c) / 100).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + (c < 0 ? ')' : '');
  const can = (role) => ({ viewer: 0, preparer: 1, approver: 2, admin: 3 })[me.user.role] >= ({ viewer: 0, preparer: 1, approver: 2, admin: 3 })[role];
  const go = (hash) => { if (host.route() === hash) render(); else host.go(hash); };
  const lastMonthEnd = () => { const d = new Date(me.today + 'T00:00:00Z'); d.setUTCDate(0); return d.toISOString().slice(0, 10); };

  function toast(message, bad) {
    const t = h('div', { class: 'toast' + (bad ? ' bad' : ''), role: 'status' }, message);
    root.append(t);
    setTimeout(() => t.remove(), bad ? 7000 : 3500);
  }
  async function api(path, body, password) {
    const { status, data } = await host.request(path, body, password);
    if (data.need_password) {
      const typed = await askPassword(data.detail);
      if (typed) return api(path, body, typed);
      throw new Error('Nothing was changed.');
    }
    if (status === 401 && path !== '/login') { me = null; signedOut(); }
    if (status >= 400) throw Object.assign(new Error(typeof data.detail === 'string' ? data.detail : 'Request failed (' + status + ')'), { status });
    return data;
  }
  const co = (path, body) => api('/e/' + company + path, body);
  const download = async (path) => { try { await host.download('/e/' + company + path); } catch (e) { toast(e.message, true); } };
  const fileLink = (a, cls) => h('a', { href: '#', class: cls, onclick: (e) => { e.preventDefault(); download('/files/' + a.id); } }, a.name);
  async function act(fn, message) {
    try { const out = await fn(); if (message) toast(message); render(); return out; } catch (e) { toast(e.message, true); }
  }

  // ---- building blocks -------------------------------------------------------
  function head(title, sub, ...actions) {
    return h('div', { class: 'head' }, h('div', null, h('h1', null, title), sub && h('div', { class: 'sub' }, sub)), h('div', { class: 'row noprint' }, actions));
  }
  const btn = (text, onclick, cls) => h('button', { type: 'button', class: 'btn' + (cls ? ' ' + cls : ''), onclick }, text);
  const card = (...kids) => h('section', { class: 'card' }, kids);
  function table(columns, rows, opts = {}) {
    if (!rows.length) return h('div', { class: 'empty' }, opts.empty || 'Nothing here yet.');
    return h('table', null,
      h('thead', null, h('tr', null, columns.map((c) => h('th', { class: c.money ? 'r' : null }, c.label)))),
      h('tbody', null, rows.map((r) => h('tr', { class: (r.style || '') + (opts.click && opts.click(r) ? ' click' : ''), onclick: opts.click && opts.click(r), tabIndex: opts.click && opts.click(r) ? 0 : null, onkeydown: opts.click && opts.click(r) ? (e) => { if (e.key === 'Enter') opts.click(r)(); } : null },
        columns.map((c) => h('td', { class: c.money ? 'r' : DATE.test(r[c.key]) ? 'nowrap' : null }, c.render ? c.render(r) : c.money ? money(r[c.key]) : (r[c.key] ?? '')))))));
  }
  const STATE = { posted: 'good', paid: 'good', open: 'wait', pending: 'wait', draft: '', void: '', reversed: '' };
  const pill = (text, cls) => h('span', { class: 'pill ' + (cls ?? STATE[text] ?? '') }, text);
  function field(label, props, options) {
    const input = options ? h('select', props, options.map(([v, t]) => h('option', { value: v }, t))) : h(props.rows ? 'textarea' : 'input', props);
    if (options && props.value !== undefined) input.value = props.value;
    return { input, node: h('label', { class: props.grow ? 'grow' : null }, label, input) };
  }
  function drawer(title, content, actionLabel, onAction) {
    const scrim = h('div', { class: 'scrim' });
    const close = () => scrim.remove();
    const error = h('div', { class: 'note bad', role: 'alert', hidden: true });
    const go_ = btn(actionLabel, async () => {
      go_.disabled = true; error.hidden = true;
      try { await onAction(); close(); render(); }
      catch (e) { error.textContent = e.message; error.hidden = false; go_.disabled = false; }
    });
    scrim.append(h('div', { class: 'drawer', role: 'dialog', 'aria-modal': 'true', 'aria-label': title }, h('h1', null, title), content, error, h('div', { class: 'actions' }, btn('Cancel', close, 'plain'), go_)));
    root.append(scrim);
    scrim.querySelector('input,select,textarea')?.focus();
  }
  /* Asked when the Hermes tab signed you in by itself and you do something only an approver or admin may. */
  function askPassword(why) {
    return new Promise((done) => {
      const password = field('Your password', { type: 'password', autocomplete: 'current-password' });
      const finish = (value) => { scrim.remove(); done(value); };
      const scrim = h('div', { class: 'scrim' }, h('form', { class: 'drawer', role: 'dialog', 'aria-modal': 'true', 'aria-label': 'Password', onsubmit: (e) => { e.preventDefault(); finish(password.input.value); } },
        h('h1', null, 'Your password'), h('div', { class: 'note' }, why.charAt(0).toUpperCase() + why.slice(1) + '.'), password.node,
        h('div', { class: 'actions' }, btn('Cancel', () => finish(null), 'plain'), h('button', { type: 'submit', class: 'btn' }, 'Continue'))));
      root.append(scrim);
      password.input.focus();
    });
  }
  /* Small form in a side panel. fields: [name, label, props, options] */
  function form(title, fields, action, submit, extra) {
    const made = fields.map(([name, label, props, options]) => [name, field(label, props || {}, options)]);
    drawer(title, [...made.map((m) => m[1].node), extra], action, () => submit(Object.fromEntries(made.map(([n, f]) => [n, f.input.type === 'checkbox' ? f.input.checked : f.input.value]))));
  }
  const accountOptions = (accounts, filter, blank = 'Choose account') => [['', blank], ...accounts.filter((a) => a.active && (!filter || filter(a))).map((a) => [a.number, a.number + '  ' + a.name])];

  const encodeFile = (file) => new Promise((done, fail) => { const r = new FileReader(); r.onload = () => done({ name: file.name, data: r.result.split(',')[1] || '' }); r.onerror = () => fail(new Error('Could not read ' + file.name)); r.readAsDataURL(file); });
  function filesCard(e) {
    const input = h('input', { type: 'file', 'aria-label': 'Add a supporting file', onchange: async () => {
      if (!input.files[0]) return;
      await act(async () => co(`/entries/${e.id}/files/add`, await encodeFile(input.files[0])), 'File attached');
    } });
    return card(h('h2', null, 'Supporting files'),
      table([{ label: 'File', render: (a) => fileLink(a) }, { label: 'Added by', render: (a) => a.uploaded_by_name + (e.posted_at && a.uploaded_at > e.posted_at ? ' (after posting)' : '') }, { label: 'Size', render: (a) => Math.ceil(a.size / 1024) + ' KB' },
        { label: '', render: (a) => e.status === 'draft' && a.uploaded_by === me.user.id ? btn('Remove', () => act(() => co(`/files/${a.id}/remove`, {}), 'Removed'), 'small plain') : '' }], e.attachments, { empty: 'No files attached.' }),
      can('preparer') && e.status !== 'void' && h('div', { class: 'row noprint' }, input));
  }

  // ---- sign in and shell -------------------------------------------------------
  function showLogin() {
    const user = field('Username', { autocomplete: 'username' }), pass = field('Password', { type: 'password', autocomplete: 'current-password' });
    const form_ = h('form', { class: 'card login', onsubmit: async (e) => {
      e.preventDefault();
      try { await api('/login', { username: user.input.value, password: pass.input.value }); await start(); } catch (err) { toast(err.message, true); }
    } }, h('div', { class: 'brand' }, h('span', { class: 'mark' }, 'HB'), 'Headless Books'), user.node, pass.node, h('button', { type: 'submit', class: 'btn' }, 'Sign in'));
    view.replaceChildren(form_);
    user.input.focus();
  }
  function showSetup() {
    const company_ = field('Company name', { required: true }), code = field('Short company code', { required: true, pattern: '[a-z0-9_\\-]{2,30}', placeholder: 'acme' });
    const user = field('Your username', { required: true, autocomplete: 'username' });
    const pass = field('Password (10+ characters)', { type: 'password', required: true, minLength: 10, autocomplete: 'new-password' });
    const again = field('Password again', { type: 'password', required: true, autocomplete: 'new-password' });
    const form_ = h('form', { class: 'card login', onsubmit: async (e) => {
      e.preventDefault();
      if (pass.input.value !== again.input.value) return toast('The passwords differ.', true);
      try {
        await api('/setup', { username: user.input.value, password: pass.input.value, company: code.input.value, company_name: company_.input.value });
        await api('/login', { username: user.input.value, password: pass.input.value });
        await start();
      } catch (err) { toast(err.message, true); }
    } }, h('div', { class: 'brand' }, h('span', { class: 'mark' }, 'HB'), 'Headless Books'), h('div', { class: 'muted' }, 'Create your books and your administrator login. Type the password here yourself, not in a chat with the agent.'),
      company_.node, code.node, user.node, pass.node, again.node, h('button', { type: 'submit', class: 'btn' }, 'Create'));
    view.replaceChildren(form_);
    company_.input.focus();
  }
  async function signedOut() {
    const setup = await api('/setup').catch(() => ({}));
    if (setup.needed) showSetup(); else showLogin();
  }
  async function start() {
    try { me = await api('/me'); } catch (e) {
      if (e.status !== 401) view.replaceChildren(h('div', { class: 'card login' }, h('div', { class: 'note bad', role: 'alert' }, e.message), btn('Try again', start)));
      return; // on a 401 the sign-in form is already showing
    }
    if (!me.entities.some((e) => e.code === company)) company = me.entities[0]?.code;
    render();
  }

  const NAV = [['dashboard', 'Dashboard'], ['approvals', 'Approvals'], ['journal', 'Journal entries'], ['recurring', 'Recurring'], ['accounts', 'Chart of accounts'], ['banking', 'Banking'], ['sales', 'Sales'], ['purchases', 'Purchases'], ['reports', 'Reports'], ['budgets', 'Budgets'], ['close', 'Period close'], ['import', 'QuickBooks import'], ['admin', 'Admin']];
  let renderSeq = 0;
  async function render() {
    if (!me) return;
    const seq = ++renderSeq;
    const [page = 'dashboard', arg] = host.route().replace(/^#\/?/, '').split('/');
    const main = h('main', null);
    const select = h('select', { onchange: (e) => { company = e.target.value; host.set('company', company); me && go('#/dashboard'); } }, me.entities.map((e) => h('option', { value: e.code }, e.name)));
    select.value = company;
    const badge = h('span', { class: 'badge', hidden: true });
    const side = h('nav', { class: 'side', 'aria-label': 'Main' },
      h('div', { class: 'brand' }, h('span', { class: 'mark' }, 'HB'), 'Headless Books'),
      h('label', { class: 'company' }, 'Company', select),
      NAV.filter(([k]) => (k !== 'admin' || can('admin')) && (k !== 'import' || can('approver'))).map(([k, t]) => h('a', { href: '#/' + k, class: (page === k || (page === 'entry' && k === 'journal') || (page === 'statement' && k === 'banking')) ? 'active' : null }, t, k === 'approvals' ? badge : null)),
      h('div', { class: 'who' }, me.user.name + ' (' + me.user.role + ')', h('br'), !host.automatic?.() && h('a', { href: '#', onclick: async (e) => { e.preventDefault(); await api('/logout', {}); me = null; showLogin(); } }, 'Sign out')));
    main.append(h('div', { class: 'muted' }, 'Loading…'));
    view.replaceChildren(h('div', { class: 'shell' }, side, main));
    if (!company) { main.replaceChildren(head('No company yet', 'Add one under Admin.')); if (page !== 'admin') return; }
    try {
      if (company) co('/entries?status=pending').then((p) => { badge.textContent = p.length; badge.hidden = !p.length; });
      const content = await (PAGES[page] || PAGES.dashboard)(arg);
      if (seq === renderSeq) main.replaceChildren(...[content].flat(Infinity).filter(Boolean));
    } catch (e) { if (seq === renderSeq) main.replaceChildren(h('div', { class: 'note bad' }, e.message)); }
  }

  // ---- pages -------------------------------------------------------------------
  const openEntry = (r) => () => go('#/entry/' + r.id);
  const entryColumns = [{ label: 'Entry', key: 'doc_num' }, { label: 'Date', key: 'tx_date' }, { label: 'Type', key: 'entry_type' }, { label: 'Payee', key: 'payee' }, { label: 'Memo', key: 'memo' }, { label: 'Prepared by', key: 'created_by_name' }, { label: 'Status', render: (r) => pill(r.reversed_by ? 'reversed' : r.first_approver && r.status === 'pending' ? '1 of 2 approvals' : r.status, r.first_approver && r.status === 'pending' ? 'wait' : undefined) }, { label: 'Amount', key: 'total_cents', money: true }];

  const PAGES = {
    async dashboard() {
      const d = await co('/dashboard');
      const kpi = (k, v, note, href) => h('a', { class: 'kpi', href }, h('div', { class: 'k' }, k), h('div', { class: 'v' }, v), h('div', { class: 'muted' }, note));
      const todo = [
        d.pending && [d.pending + ' entries await approval', '#/approvals'], d.drafts && [d.drafts + ' drafts not yet submitted', '#/journal/draft'],
        d.unreconciled && [d.unreconciled + ' bank statements not reconciled', '#/banking'], d.overdue_bills && [d.overdue_bills + ' bills are past due', '#/purchases'],
      ].filter(Boolean);
      return [head('Dashboard', d.closed_through ? 'Books closed through ' + d.closed_through : 'No period closed yet', can('preparer') && btn('New journal entry', () => go('#/journal/new'))),
        h('div', { class: 'kpis' }, kpi('Cash', money(d.cash_cents), d.banks.length + ' bank accounts', '#/banking'), kpi('Net income, year to date', money(d.net_income_cents), 'Posted entries', '#/reports/income_statement'), kpi('Receivables', money(d.ar_cents), d.ar_count + ' open invoices', '#/sales'), kpi('Payables', money(d.ap_cents), d.ap_count + ' open bills', '#/purchases')),
        card(h('h2', null, 'Needs attention'), todo.length ? todo.map(([t, href]) => h('div', { class: 'note' }, h('a', { href }, t))) : h('div', { class: 'empty' }, 'All clear.')),
        card(h('h2', null, 'Recently posted'), table(entryColumns, d.recent, { click: openEntry }))];
    },

    async approvals() {
      const rows = await co('/entries?status=pending');
      const waiting = can('approver') ? (await co('/imports')).filter((b) => b.status === 'pending') : [];
      return [head('Approvals', 'Entries waiting for someone other than the preparer'),
        waiting.map((b) => h('div', { class: 'note warn' }, h('a', { href: '#/import' }, `A QuickBooks import of ${b.summary.entries} entries is waiting. It is approved as a whole.`))),
        card(table(entryColumns, rows, { click: openEntry, empty: 'Nothing is waiting.' }))];
    },

    async journal(arg) {
      if (arg === 'new') return newEntry();
      const rows = await co('/entries' + (arg ? '?status=' + arg : ''));
      return [head('Journal entries', 'Every change to the books', can('preparer') && btn('New entry', () => go('#/journal/new'))),
        h('div', { class: 'row card' }, [['', 'All'], ['draft', 'Drafts'], ['pending', 'Pending'], ['posted', 'Posted'], ['void', 'Void']].map(([k, t]) => btn(t, () => go('#/journal' + (k ? '/' + k : '')), 'small' + ((arg || '') === k ? '' : ' plain')))),
        card(table(entryColumns, rows, { click: openEntry }))];
    },

    async entry(id) {
      const e = await co('/entries/' + id);
      const actions = [];
      if (e.status === 'draft' && can('preparer')) actions.push(btn('Submit for approval', () => act(() => co(`/entries/${id}/submit`, {}), 'Submitted')), btn('Void', () => confirmVoid(id), 'plain'));
      if (e.status === 'pending' && can('approver')) actions.push(btn('Reject', () => form('Reject entry ' + e.doc_num, [['reason', 'Reason', { rows: 3 }]], 'Reject', (v) => co(`/entries/${id}/reject`, v)), 'plain'));
      if (e.status === 'pending' && !e.approve_block) actions.push(btn('Approve', () => approvePanel(e)));
      if (e.status === 'posted' && !e.reversed_by && !e.reversal_of && can('preparer')) actions.push(btn('Reverse', () => form('Reverse entry ' + e.doc_num, [['date', 'Reversal date', { type: 'date', value: me.today }], ['reason', 'Reason', { rows: 3 }]], 'Submit reversal', (v) => co(`/entries/${id}/reverse`, v)), 'plain'));
      return [head('Entry ' + e.doc_num, e.memo, actions),
        e.reject_reason && h('div', { class: 'note bad' }, 'Rejected: ' + e.reject_reason),
        e.status === 'pending' && e.approve_block && h('div', { class: 'note' }, 'You cannot approve this: ' + e.approve_block + '.'),
        e.status !== 'posted' && e.status !== 'void' && e.warnings.map((w) => h('div', { class: 'note warn' }, w)),
        e.status === 'pending' && h('div', { class: 'note' }, `Needs ${e.rules.approvals_required} approval(s)` + (e.rules.password_required ? ' with password re-entry.' : '.') + (e.first_approver_name ? ' First approval: ' + e.first_approver_name + '.' : '')),
        card(h('div', { class: 'row' }, pill(e.reversed_by ? 'reversed' : e.status), h('span', null, e.tx_date), h('span', null, e.entry_type), e.payee && h('span', null, e.payee),
          e.reversed_by && h('a', { href: '#/entry/' + e.reversed_by }, 'See reversing entry'), e.reversal_of && h('a', { href: '#/entry/' + e.reversal_of }, 'See original entry'))),
        e.reverse_on && e.status !== 'posted' && h('div', { class: 'note' }, 'Once posted, a reversal dated ' + e.reverse_on + ' is queued for approval.'),
        card(table([{ label: 'Account', render: (l) => l.number + '  ' + l.name }, { label: 'Line memo', key: 'memo' }, { label: 'Debit', money: true, render: (l) => l.debit_cents ? money(l.debit_cents) : '' }, { label: 'Credit', money: true, render: (l) => l.credit_cents ? money(l.credit_cents) : '' }],
          [...e.lines, { number: '', name: 'Total', debit_cents: e.total_cents, credit_cents: e.total_cents, style: 'total' }])),
        filesCard(e),
        card(h('h2', null, 'History'), table([{ label: 'When (UTC)', render: (r) => r.at.replace('T', ' ').slice(0, 19) }, { label: 'Who', key: 'username' }, { label: 'Action', key: 'action' }], e.history))];
    },

    async recurring() {
      const rows = await co('/schedules');
      const run = () => act(async () => {
        const r = await co('/schedules/run', {});
        if (r.problems.length) toast(r.problems.join('; '), true);
        else toast(r.created.length ? r.created.length + ' entries submitted for approval' : 'Nothing is due');
      });
      return [head('Recurring', 'Due entries are submitted for approval, never posted on their own. To add one, start a new journal entry and choose Make recurring.',
        can('preparer') && btn('New entry', () => go('#/journal/new'), 'plain'), can('preparer') && rows.some((r) => r.due) && btn('Submit due entries', run)),
        card(table([{ label: 'Name', key: 'name' }, { label: 'How often', key: 'frequency' }, { label: 'Next date', render: (r) => r.next_date || 'none' }, { label: 'Status', render: (r) => r.due ? pill('due', 'wait') : r.active && r.next_date ? pill('scheduled', 'good') : pill(r.active ? 'finished' : 'stopped', '') }, { label: 'Reverses', render: (r) => r.reverse ? 'next month' : '' }, { label: 'Amount', key: 'amount_cents', money: true },
          { label: '', render: (r) => r.active && can('preparer') ? btn('Stop', () => act(() => co(`/schedules/${r.id}/stop`, {}), 'Stopped'), 'small plain') : '' }], rows, { empty: 'No recurring entries yet.' }))];
    },

    async budgets() {
      const year = field('Year', { value: me.today.slice(0, 4), inputMode: 'numeric' });
      const text = field('One account per line: number, then an annual amount or twelve monthly amounts', { rows: 10, placeholder: '6000, 24000\n4000, 15000, 15000, 15500, 15500, 16000, 16000, 16500, 16500, 17000, 17000, 17500, 17500' });
      const save = () => act(() => co('/budget', { year: year.input.value, csv: text.input.value }), 'Budget saved');
      return [head('Budgets', 'Each account you list replaces its budget for that year', btn('Budget vs actual', () => go('#/reports/budget_vs_actual'), 'plain')),
        can('approver') ? card(year.node, text.node, h('div', { class: 'row' }, btn('Save budget', save))) : card(h('div', { class: 'empty' }, 'Setting a budget needs the approver role.'))];
    },

    async accounts() {
      const rows = await co('/accounts');
      const add = () => form('New account', [['number', 'Number'], ['name', 'Name'], ['kind', 'Type', {}, Object.entries(me.subtypes).flatMap(([t, s]) => s.map((x) => [t + ':' + x, t + ': ' + x.replaceAll('_', ' ')]))]], 'Add account',
        (v) => co('/accounts', { number: v.number, name: v.name, type: v.kind.split(':')[0], subtype: v.kind.split(':')[1] }));
      return [head('Chart of accounts', 'Select an account to see its ledger', can('approver') && btn('New account', add)),
        card(table([{ label: 'Number', key: 'number' }, { label: 'Name', key: 'name' }, { label: 'Type', key: 'type' }, { label: 'Detail', render: (a) => a.subtype.replaceAll('_', ' ') },
          { label: 'Status', render: (a) => can('approver') ? h('button', { class: 'btn small plain', onclick: (ev) => { ev.stopPropagation(); act(() => co(`/accounts/${encodeURIComponent(a.number)}/active`, { active: !a.active })); } }, a.active ? 'Deactivate' : 'Reactivate') : pill(a.active ? 'active' : 'inactive') },
          { label: 'Balance', money: true, render: (a) => money(['asset', 'expense'].includes(a.type) ? a.balance_cents : -a.balance_cents) }], rows, { click: (a) => () => { picked.account = a.number; go('#/reports/general_ledger'); } }))];
    },

    async banking() {
      const [b, accounts, rules] = await Promise.all([co('/banking'), co('/accounts'), co('/rules')]);
      const addRule = () => form('New bank rule', [['contains', 'When the description contains'], ['account', 'Code it to', {}, accountOptions(accounts, (a) => !a.subtype.startsWith('accounts_'))], ['memo', 'Memo (optional)']], 'Add rule', (v) => co('/rules', v));
      const addBank = () => form('Set up a bank account', [['account', 'Ledger account', {}, accountOptions(accounts, (a) => a.subtype === 'bank')], ['institution', 'Bank'], ['mask', 'Last four digits', { maxLength: 4 }]], 'Add', (v) => co('/bank-accounts', v));
      const importer = () => {
        const file = h('input', { type: 'file', accept: '.csv,text/csv' });
        let text;
        form('Import a bank statement', [['bank_account_id', 'Bank account', {}, b.accounts.map((a) => [a.id, a.name + ' ' + a.mask])], ['period_start', 'Period start', { type: 'date' }], ['period_end', 'Period end', { type: 'date', value: lastMonthEnd() }], ['opening', 'Opening balance', { inputMode: 'decimal' }], ['closing', 'Closing balance', { inputMode: 'decimal' }], ['csv', 'CSV (Date, Description, Amount)', { rows: 6 }]], 'Import',
          (v) => co('/statements', { ...v, bank_account_id: +v.bank_account_id, csv: text || v.csv }), h('label', null, 'Or choose a file', file));
        file.addEventListener('change', async () => { text = await file.files[0]?.text(); });
      };
      return [head('Banking', 'Import, match and reconcile', can('approver') && btn('Add bank account', addBank, 'plain'), can('preparer') && b.accounts.length && btn('Import statement', importer)),
        h('div', { class: 'kpis' }, b.accounts.map((a) => h('div', { class: 'kpi' }, h('div', { class: 'k' }, a.institution + ' ' + a.mask), h('div', { class: 'v' }, money(a.balance_cents)), h('div', { class: 'muted' }, a.number + ' ' + a.name + ', book balance')))),
        card(h('h2', null, 'Statements'), table([{ label: 'Account', key: 'account' }, { label: 'Period', render: (s) => s.period_start + ' to ' + s.period_end }, { label: 'Lines', key: 'line_count' }, { label: 'Without entry', key: 'unmatched' }, { label: 'Status', render: (s) => s.reconciled_at ? pill('reconciled', 'good') : pill('open', 'wait') }, { label: 'Closing', key: 'closing_cents', money: true }], b.statements, { click: (s) => () => go('#/statement/' + s.id) })),
        card(h('div', { class: 'row' }, h('h2', null, 'Bank rules'), can('preparer') && btn('New rule', addRule, 'small plain')),
          table([{ label: 'Description contains', key: 'contains' }, { label: 'Account', render: (r) => r.number + '  ' + r.name }, { label: 'Memo', key: 'memo' }, { label: '', render: (r) => can('preparer') ? btn('Delete', () => act(() => co(`/rules/${r.id}/delete`, {}), 'Deleted'), 'small plain') : '' }], rules, { empty: 'No rules yet. A rule suggests the account for matching statement lines.' }))];
    },

    async statement(id) {
      const [r, accounts] = await Promise.all([co('/statements/' + id), co('/accounts')]);
      const open = !r.reconciled_at && can('preparer');
      const match = (ln, ids) => co(`/statement-lines/${ln.id}/match`, { entry_id: ids });
      const several = (ln) => {
        const sign = Math.sign(ln.amount_cents);
        const rows = [...r.unclaimed].sort((a, b) => (Math.sign(b.amount_cents) === sign) - (Math.sign(a.amount_cents) === sign) || a.tx_date.localeCompare(b.tx_date));
        const total = h('div', { class: 'note warn', role: 'status' });
        const boxes = rows.map((e) => h('input', { type: 'checkbox', value: e.id, 'aria-label': 'Include entry ' + e.doc_num, onchange: () => sum() }));
        const sum = () => {
          const picked = rows.filter((_, i) => boxes[i].checked), t = picked.reduce((a, e) => a + e.amount_cents, 0), left = ln.amount_cents - t;
          total.textContent = `${picked.length} chosen, ${money(t)} of ${money(ln.amount_cents)}. ` + (left ? `${money(left)} left.` : 'Adds up.');
          total.className = 'note' + (left ? ' warn' : '');
        };
        sum();
        drawer(`Match ${money(ln.amount_cents)} on ${ln.tx_date}`, [h('div', { class: 'muted' }, ln.description), total,
          table([{ label: '', render: (e) => boxes[rows.indexOf(e)] }, { label: 'Entry', key: 'doc_num' }, { label: 'Date', key: 'tx_date' }, { label: 'Payee', render: (e) => e.payee || e.memo }, { label: 'Amount', key: 'amount_cents', money: true }], rows, { empty: 'No unmatched entries on or before the statement date.' })],
          'Match', () => match(ln, rows.filter((_, i) => boxes[i].checked).map((e) => e.id)));
      };
      const cell = (ln) => {
        if (ln.matches.length) return h('div', { class: 'row' }, ln.matches.map((m) => h('a', { href: '#/entry/' + m.entry_id }, 'Entry ' + m.doc_num)), pill(ln.cleared ? 'cleared' : ln.matches.some((m) => m.status !== 'posted') ? 'pending' : 'does not add up', ln.cleared ? 'good' : 'wait'), open && btn('Unmatch', () => act(() => match(ln, null)), 'small plain'));
        if (!open) return pill(ln.cleared ? 'cleared' : 'no entry', ln.cleared ? 'good' : 'bad');
        const many = r.unclaimed.length > 1 && btn('Match several', () => several(ln), 'small plain');
        if (ln.candidates.length) {
          const label = (c) => `${c.doc_num} ${c.payee || 'no payee'} (${c.tx_date})`;
          const one = (id) => act(() => match(ln, id), 'Matched');
          if (ln.candidates.length === 1) return h('div', { class: 'row' }, btn('Match ' + label(ln.candidates[0]), () => one(ln.candidates[0].id), 'small plain'), many);
          const pick = h('select', { 'aria-label': 'Entry to match to ' + ln.description }, ln.candidates.map((c) => h('option', { value: c.id }, label(c))));
          return h('div', { class: 'row' }, pick, btn('Match', () => one(+pick.value), 'small'), many);
        }
        const select = h('select', { 'aria-label': 'Account for ' + ln.description }, accountOptions(accounts, (a) => a.number !== r.number && !a.subtype.startsWith('accounts_')).map(([v, t]) => h('option', { value: v }, t)));
        return h('div', { class: 'row' }, select, btn('Submit', () => act(() => co(`/statement-lines/${ln.id}/categorize`, { account: select.value }), 'Entry submitted for approval'), 'small'), many);
      };
      return [head(r.account + ' statement', `${r.period_start} to ${r.period_end}`,
        btn('Reconciliation report', () => { picked.statement = id; go('#/reports/bank_reconciliation'); }, 'plain'),
        !r.reconciled_at && can('approver') && btn('Remove statement', () => drawer('Remove this statement?', h('div', null, 'The imported lines and their matches are removed. Journal entries stay.'), 'Remove', async () => { await co(`/statements/${id}/delete`, {}); go('#/banking'); }), 'plain'),
        !r.reconciled_at && can('approver') && h('button', { class: 'btn', disabled: !r.can_close, onclick: () => act(() => co(`/statements/${id}/close`, {}), 'Reconciled') }, 'Close reconciliation')),
        open && r.lines.some((l) => !l.matches.length) && h('div', { class: 'row noprint' }, btn('Apply bank rules', () => act(async () => { const out = await co(`/statements/${id}/apply-rules`, {}); toast(`Entries submitted: ${out.created.length}. Lines left for you: ${out.left}.`); }), 'plain')),
        r.reconciled_at && h('div', { class: 'note' }, 'Reconciled ' + r.reconciled_at.slice(0, 10) + '.'),
        h('div', { class: 'kpis' }, [['Statement closing', r.closing_cents], ['Book balance', r.book_cents], ['Outstanding', r.outstanding_cents], ['Difference', r.difference_cents]].map(([k, v]) => h('div', { class: 'kpi' }, h('div', { class: 'k' }, k), h('div', { class: 'v' }, money(v))))),
        card(table([{ label: 'Date', key: 'tx_date' }, { label: 'Description', key: 'description' }, { label: 'Amount', key: 'amount_cents', money: true }, { label: 'Books', render: cell }], r.lines))];
    },

    sales: () => subledger('customer', 'invoice', 'receipt', 'Sales', 'Invoice'),
    purchases: () => subledger('vendor', 'bill', 'payment', 'Purchases', 'Bill'),

    async reports(name) {
      if (!name) return [head('Reports', 'Built from posted entries. Export to Excel, CSV or PDF.'), h('div', { class: 'kpis' }, me.reports.map((r) => h('a', { class: 'kpi', href: '#/reports/' + r.name }, r.title)))];
      const spec = me.reports.find((r) => r.name === name);
      if (!spec) return head('Unknown report');
      const [accounts, banking] = await Promise.all([co('/accounts'), co('/banking')]);
      const fields = {}, out = h('div');
      const make = {
        as_of: () => field('As of', { type: 'date', value: me.today }), compare_as_of: () => field('Compare with (optional)', { type: 'date' }),
        start: () => field('From', { type: 'date', value: me.today.slice(0, 4) + '-01-01' }), end: () => field('To', { type: 'date', value: me.today }),
        compare: () => field('Compare', {}, [['', 'None'], ['prior_period', 'Prior period'], ['prior_year', 'Prior year']]),
        account: () => field('Account', { value: picked.account || '' }, [['', 'All accounts'], ...accounts.map((a) => [a.number, a.number + '  ' + a.name])]),
        statement: () => field('Statement', { value: picked.statement || undefined }, banking.statements.map((s) => [s.id, s.account + ', ' + s.period_end])),
      };
      spec.params.forEach((p) => { fields[p] = make[p](); });
      const query = () => new URLSearchParams(Object.entries(fields).map(([k, f]) => [k, f.input.value]).filter((x) => x[1])).toString();
      const run = async () => {
        try {
          const r = await co(`/reports/${name}?${query()}`);
          out.replaceChildren(card(h('h2', null, r.company + ' · ' + r.title), h('div', { class: 'sub' }, r.subtitle),
            r.checks.map((c) => h('span', { class: 'pill ' + (c.ok ? 'good' : 'bad') }, (c.ok ? '✓ ' : '✗ ') + c.label)),
            table(r.columns.map((c) => ({ key: c.key, label: c.label, money: c.type === 'money' })), r.rows, { empty: 'No activity for this selection.', click: (row) => row.entry ? () => go('#/entry/' + row.entry) : row.account && name !== 'general_ledger' ? () => { picked.account = row.account; go('#/reports/general_ledger'); } : null })));
        } catch (e) { out.replaceChildren(h('div', { class: 'note bad' }, e.message)); }
      };
      const save = (fmt) => () => download(`/reports/${name}?format=${fmt}&${query()}`);
      await run();
      return [head(spec.title, null, btn('Excel', save('xlsx'), 'plain'), btn('CSV', save('csv'), 'plain'), btn('PDF', save('pdf'), 'plain'), host.print && btn('Print', host.print, 'plain')),
        spec.params.length ? h('div', { class: 'card row noprint' }, spec.params.map((p) => fields[p].node), btn('Run', run)) : null, out];
    },

    async close() {
      const rows = await co('/periods');
      const month = field('Month to close', { type: 'month', value: lastMonthEnd().slice(0, 7) });
      return [head('Period close', 'A closed month accepts no new, changed or reversing entries'),
        can('approver') && h('div', { class: 'card row' }, month.node, btn('Close month', () => act(() => co('/periods/close', { month: month.input.value }), 'Month closed'))),
        card(table([{ label: 'Month', key: 'month' }, { label: 'Closed by', key: 'closed_by' }, { label: 'When (UTC)', render: (r) => r.closed_at.replace('T', ' ').slice(0, 19) },
          { label: '', render: (r) => can('admin') && r === rows[0] ? btn('Reopen', () => form('Reopen ' + r.month, [['reason', 'Reason (recorded in the audit log)', { rows: 3 }]], 'Reopen', (v) => co('/periods/reopen', { month: r.month, ...v })), 'small plain') : '' }], rows, { empty: 'No months closed yet.' }))];
    },

    async import() {
      const batches = await co('/imports');
      const spec = [['accounts', 'Account List', 'required'], ['trial_balance', 'Trial Balance as of the cutover date', 'required'], ['journal', 'Journal, all dates', 'optional: brings history'], ['ar_detail', 'A/R Aging Detail', 'needed if receivables have a balance'], ['ap_detail', 'A/P Aging Detail', 'needed if payables have a balance'], ['customers', 'Customer list', 'optional'], ['vendors', 'Vendor list', 'optional']];
      const asOf = field('Cutover date', { type: 'date', value: lastMonthEnd() });
      const inputs = spec.map(([key, label, hint]) => [key, label, hint, h('input', { type: 'file', accept: '.xlsx,.csv', 'aria-label': label, onchange: () => { start_.disabled = true; out.replaceChildren(); } })]);
      const out = h('div');
      const encode = (file) => new Promise((done, fail) => { const r = new FileReader(); r.onload = () => done({ name: file.name, data: r.result.split(',')[1] || '' }); r.onerror = () => fail(new Error('Could not read ' + file.name)); r.readAsDataURL(file); });
      const send = async (preview) => {
        const files = {};
        for (const [key, , , input] of inputs) if (input.files[0]) files[key] = await encode(input.files[0]);
        return co('/imports', { as_of: asOf.input.value, files, preview });
      };
      const check = async () => {
        out.replaceChildren(h('div', { class: 'muted' }, 'Checking…'));
        try {
          const r = await send(true);
          start_.disabled = false;
          out.replaceChildren(card(h('h2', null, 'Ties to the QuickBooks trial balance'),
            h('div', { class: 'muted' }, `${r.accounts} accounts, ${r.entries} entries, ${r.open_items.invoice || 0} open invoices, ${r.open_items.bill || 0} open bills. Nothing has been saved yet.`),
            r.warnings.map((w) => h('div', { class: 'note warn' }, w)),
            table([{ label: 'Account', render: (p) => p.number + '  ' + p.name }, { label: 'QuickBooks', key: 'quickbooks_cents', money: true }, { label: 'Imported', key: 'imported_cents', money: true }, { label: 'Difference', key: 'difference_cents', money: true }], r.proof)));
        } catch (e) { start_.disabled = true; out.replaceChildren(h('div', { class: 'note bad', role: 'alert' }, e.message)); }
      };
      const start_ = btn('Import for approval', async () => {
        start_.disabled = true;
        try { await send(false); toast('Imported. Another approver now has to approve it.'); render(); } catch (e) { toast(e.message, true); }
      });
      start_.disabled = true;
      const decide = (b) => {
        const confirm = field('Confirmation', { autocomplete: 'off' }), password = field('Your password', { type: 'password', autocomplete: 'current-password' });
        drawer('Approve import', [h('div', { class: 'muted' }, `Run by ${b.imported_by}. ${b.summary.entries} entries as of ${b.as_of}.`),
          table([{ label: 'Account', render: (p) => p.name }, { label: 'Balance', key: 'imported_cents', money: true }], b.summary.proof),
          h('div', { class: 'muted' }, 'Type this to confirm:'), h('div', { class: 'phrase' }, b.confirm_phrase), confirm.node, password.node], 'Approve', async () => {
          const r = await co(`/imports/${b.id}/approve`, { confirm: confirm.input.value, password: password.input.value });
          toast(r.status === 'posted' ? 'Import posted' : 'First approval recorded; a second approver is needed');
        });
      };
      const open = batches.some((b) => b.status !== 'rejected');
      return [head('QuickBooks import', 'Export each report from QuickBooks Online to Excel. Use accrual basis.'),
        batches.map((b) => card(h('div', { class: 'row' }, h('h2', null, `Import of ${b.summary.entries} entries as of ${b.as_of}`), pill(b.status, b.status === 'posted' ? 'good' : b.status === 'pending' ? 'wait' : '')),
          h('div', { class: 'muted' }, `Run by ${b.imported_by}.` + (b.reject_reason ? ' Rejected: ' + b.reject_reason : '')),
          b.status === 'pending' && b.approve_block && h('div', { class: 'note' }, 'You cannot approve this: ' + b.approve_block + '.'),
          b.status === 'pending' && h('div', { class: 'row' }, !b.approve_block && btn('Review and approve', () => decide(b)), btn('Reject', () => form('Reject import', [['reason', 'Reason', { rows: 3 }]], 'Reject', (v) => co(`/imports/${b.id}/reject`, v)), 'plain')))),
        !open && card(h('h2', null, 'Files'), asOf.node, table([{ label: 'QuickBooks report', render: (r) => r[1] }, { label: '', render: (r) => h('span', { class: 'muted' }, r[2]) }, { label: 'File', render: (r) => r[3] }], inputs),
          h('div', { class: 'row' }, btn('Check files', check, 'plain'), start_)),
        out];
    },

    async admin() {
      const d = await api('/users');
      const current = me.entities.find((e) => e.code === company);
      const roles = [['viewer', 'Viewer'], ['preparer', 'Preparer'], ['approver', 'Approver'], ['admin', 'Admin']];
      const addUser = () => form('New user', [['username', 'Username'], ['name', 'Full name'], ['kind', 'Kind', {}, [['human', 'Person'], ['agent', 'AI agent (MCP)']]], ['role', 'Role (agents: viewer or preparer)', { value: 'preparer' }, roles], ['password', 'Password (people only, 10+ characters)', { type: 'password', autocomplete: 'new-password' }], ['limit', 'Approval limit, blank for none', { inputMode: 'decimal' }]], 'Create user', (v) => api('/users', v));
      const edit = (u) => form('Edit ' + u.username, [['role', 'Role', { value: u.role }, roles], ['limit', 'Approval limit, blank for none', { value: u.limit_cents === null ? '' : u.limit_cents / 100 }], ['active', 'Status', { value: String(u.active) }, [['1', 'Active'], ['0', 'Disabled']]]], 'Save', (v) => api('/users/' + u.id, { role: v.role, limit: v.limit, active: v.active === '1' }));
      const newKey = async (u) => {
        try {
          const { key } = await api(`/users/${u.id}/keys`, { label: 'mcp' });
          drawer('API key for ' + u.username, [h('div', { class: 'note warn' }, 'Copy it now. It is not shown again.'), h('div', { class: 'phrase' }, key), host.server && h('div', { class: 'muted' }, 'MCP endpoint: ' + host.server + '/mcp  (header Authorization: Bearer <key>)')], 'Done', async () => {});
        } catch (e) { toast(e.message, true); }
      };
      const addCompany = () => form('New company', [['code', 'Short code'], ['name', 'Legal name']], 'Create', async (v) => { await api('/entities', v); me = await api('/me'); company = v.code; });
      const thresholds = () => form('Approval thresholds', [['review', 'Password re-entry at or above', { value: current.review_cents / 100 }], ['dual', 'Two approvers at or above', { value: current.dual_cents / 100 }]], 'Save', async (v) => { await co('/thresholds', v); me = await api('/me'); });
      return [head('Admin', 'Users, keys and controls', btn('New company', addCompany, 'plain'), btn('New user', addUser)),
        current && card(h('div', { class: 'row' }, h('div', null, h('h2', null, 'Controls for ' + current.name), h('div', { class: 'muted' }, `Password re-entry from ${money(current.review_cents)}. Two approvers from ${money(current.dual_cents)}. Preparers never approve their own entries.`)), btn('Change', thresholds, 'small plain'))),
        card(h('h2', null, 'Users'), table([{ label: 'Username', key: 'username' }, { label: 'Name', key: 'name' }, { label: 'Kind', key: 'kind' }, { label: 'Role', key: 'role' }, { label: 'Status', render: (u) => pill(u.active ? 'active' : 'disabled', u.active ? 'good' : '') }, { label: 'Approval limit', money: true, key: 'limit_cents' },
          { label: '', render: (u) => h('div', { class: 'row' }, btn('Edit', () => edit(u), 'small plain'), u.kind === 'agent' && btn('New key', () => newKey(u), 'small plain')) }], d.users)),
        card(h('h2', null, 'Agent API keys'), table([{ label: 'Agent', key: 'username' }, { label: 'Label', key: 'label' }, { label: 'Created (UTC)', render: (k) => k.created_at.replace('T', ' ').slice(0, 19) }, { label: '', render: (k) => btn('Revoke', () => act(() => api(`/keys/${k.id}/revoke`, {}), 'Key revoked'), 'small plain') }], d.keys, { empty: 'No keys issued.' }))];
    },
  };

  function approvePanel(e) {
    const confirm = field('Confirmation', { autocomplete: 'off' }), password = field('Your password', { type: 'password', autocomplete: 'current-password' });
    drawer('Approve entry ' + e.doc_num, [e.warnings.map((w) => h('div', { class: 'note warn' }, w)),
      table([{ label: 'Account', render: (l) => l.name }, { label: 'Debit', money: true, render: (l) => l.debit_cents ? money(l.debit_cents) : '' }, { label: 'Credit', money: true, render: (l) => l.credit_cents ? money(l.credit_cents) : '' }], e.lines),
      e.attachments.length ? h('div', null, 'Supporting files: ', e.attachments.map((a) => fileLink(a, 'file'))) : h('div', { class: 'note warn' }, 'No supporting file is attached.'),
      e.reverse_on ? h('div', { class: 'note' }, 'A reversal dated ' + e.reverse_on + ' will be queued for approval.') : null,
      h('div', { class: 'muted' }, 'Type this to confirm:'), h('div', { class: 'phrase' }, e.rules.confirm_phrase), confirm.node, e.rules.password_required ? password.node : null],
    'Approve', async () => {
      const out = await co(`/entries/${e.id}/approve`, { confirm: confirm.input.value, password: password.input.value });
      toast(out.status === 'posted' ? 'Posted ' + e.doc_num : 'First approval recorded; a second approver is needed');
    });
  }
  function confirmVoid(id) {
    drawer('Void this draft?', h('div', null, 'It stays in the journal as void and cannot be restored.'), 'Void draft', () => co(`/entries/${id}/void`, {}));
  }

  async function newEntry() {
    const accounts = await co('/accounts');
    const date = field('Date', { type: 'date', value: me.today }), payee = field('Payee (optional)', {}), memo = field('Memo', { grow: true, placeholder: 'Why this entry exists' });
    const opening = h('input', { type: 'checkbox' });
    const reverseOn = field('Reverse automatically on (optional)', { type: 'date' });
    const body = h('tbody'), totals = h('div', { class: 'note' });
    const lines = [];
    const cents = (v) => Math.round(parseFloat(String(v).replace(/[$,]/g, '') || 0) * 100) || 0;
    const update = () => {
      const dr = lines.reduce((s, l) => s + cents(l.debit.value), 0), cr = lines.reduce((s, l) => s + cents(l.credit.value), 0);
      totals.textContent = `Debits ${money(dr)}   Credits ${money(cr)}   ` + (dr === cr && dr ? 'Balanced' : 'Out of balance by ' + money(dr - cr));
      totals.className = 'note' + (dr === cr && dr ? '' : ' warn');
    };
    const addLine = () => {
      const l = { account: h('select', { 'aria-label': 'Account' }, accountOptions(accounts, (a) => !a.subtype.startsWith('accounts_')).map(([v, t]) => h('option', { value: v }, t))),
        memo: h('input', { 'aria-label': 'Line memo' }), debit: h('input', { 'aria-label': 'Debit', inputMode: 'decimal', oninput: update }), credit: h('input', { 'aria-label': 'Credit', inputMode: 'decimal', oninput: update }) };
      lines.push(l);
      body.append(h('tr', null, h('td', null, l.account), h('td', null, l.memo), h('td', null, l.debit), h('td', null, l.credit)));
    };
    addLine(); addLine(); update();
    const filled = () => lines.filter((l) => l.account.value || l.debit.value || l.credit.value).map((l) => ({ account: l.account.value, memo: l.memo.value, debit: l.debit.value, credit: l.credit.value }));
    const recur = () => form('Make this a recurring entry', [['name', 'Name'], ['frequency', 'How often', {}, [['monthly', 'Monthly'], ['quarterly', 'Quarterly'], ['yearly', 'Yearly']]], ['start_date', 'First date', { type: 'date', value: date.input.value }], ['end_date', 'Last date (optional)', { type: 'date' }], ['reverse', 'Reverse on the first of the next month', { type: 'checkbox' }]], 'Save',
      async (v) => { await co('/schedules', { ...v, memo: memo.input.value, payee: payee.input.value, lines: filled() }); toast('Saved under Recurring'); go('#/recurring'); });
    const save = async (submit) => {
      try {
        const out = await co('/entries', { date: date.input.value, payee: payee.input.value, memo: memo.input.value, submit, opening: opening.checked,
          reverse_on: reverseOn.input.value, lines: filled() });
        toast(submit ? 'Submitted for approval' : 'Draft saved'); go('#/entry/' + out.id);
      } catch (e) { toast(e.message, true); }
    };
    return [head('New journal entry', 'Posts only after approval. Receivables and payables go through Sales and Purchases.', btn('Make recurring', recur, 'plain'), btn('Save draft', () => save(false), 'plain'), btn('Submit for approval', () => save(true))),
      h('div', { class: 'card row' }, date.node, payee.node, memo.node, reverseOn.node, can('approver') && h('label', null, 'Opening balances', opening)),
      card(h('table', null, h('thead', null, h('tr', null, ['Account', 'Line memo', 'Debit', 'Credit'].map((t) => h('th', null, t)))), body), h('div', { class: 'row' }, btn('Add line', addLine, 'small plain')), totals)];
  }

  async function subledger(partyKind, docKind, payKind, title, noun) {
    const [docs, parties, accounts] = await Promise.all([co('/documents?kind=' + docKind), co('/parties?kind=' + partyKind), co('/accounts')]);
    const addParty = () => form('New ' + partyKind, [['name', 'Name'], ['email', 'Email (optional)', { type: 'email' }]], 'Add', (v) => co('/parties', { kind: partyKind, ...v }));
    const income = (a) => docKind === 'invoice' ? a.type === 'revenue' : a.type === 'expense' || ['fixed_asset', 'current_asset', 'other_asset'].includes(a.subtype);
    const addDoc = () => form('New ' + docKind, [['party', partyKind[0].toUpperCase() + partyKind.slice(1), {}, parties.map((p) => [p.id, p.name])], ['number', docKind === 'bill' ? "Vendor's invoice number" : 'Invoice number (blank to assign)'], ['date', 'Date', { type: 'date', value: me.today }], ['due_date', 'Due date', { type: 'date', value: me.today }], ['account', docKind === 'bill' ? 'Expense or asset account' : 'Revenue account', {}, accountOptions(accounts, income)], ['amount', 'Amount', { inputMode: 'decimal' }], ['memo', 'Memo (optional)']], 'Submit for approval',
      (v) => co('/documents', { kind: docKind, party: +v.party, number: v.number, date: v.date, due_date: v.due_date, memo: v.memo, lines: [{ account: v.account, amount: v.amount }] }));
    const pay = (d) => form((payKind === 'receipt' ? 'Receive payment for ' : 'Record payment of ') + d.number, [['amount', 'Amount', { value: d.balance_cents / 100, inputMode: 'decimal' }], ['date', 'Date', { type: 'date', value: me.today }], ['bank_account', 'Bank account', {}, accountOptions(accounts, (a) => a.subtype === 'bank', 'Choose bank account')]], 'Submit for approval',
      (v) => co('/payments', { kind: payKind, document_id: d.id, ...v }), h('div', { class: 'muted' }, 'This records the books only. It does not move money.'));
    const credit = (d) => form('Credit against ' + d.number, [['amount', 'Amount', { value: d.balance_cents / 100, inputMode: 'decimal' }], ['date', 'Date', { type: 'date', value: me.today }], ['account', 'Account the credit reduces', {}, accountOptions(accounts, income)], ['memo', 'Reason']], 'Submit for approval',
      (v) => co('/credits', { kind: docKind, document_id: d.id, ...v }));
    const openTotal = docs.filter((d) => d.state === 'open').reduce((s, d) => s + d.balance_cents, 0);
    return [head(title, money(openTotal) + ' open', btn('Aging report', () => go('#/reports/' + (docKind === 'invoice' ? 'ar_aging' : 'ap_aging')), 'plain'), can('preparer') && btn('New ' + partyKind, addParty, 'plain'), can('preparer') && parties.length && btn('New ' + docKind, addDoc)),
      card(h('h2', null, noun + 's'), table([{ label: 'Number', key: 'number' }, { label: partyKind, key: 'party' }, { label: 'Date', key: 'doc_date' }, { label: 'Due', key: 'due_date' }, { label: 'Status', render: (d) => pill(d.state === 'open' && d.due_date < me.today ? 'past due' : d.state, d.state === 'open' && d.due_date < me.today ? 'bad' : undefined) }, { label: 'Total', key: 'total_cents', money: true }, { label: 'Balance', key: 'balance_cents', money: true },
        { label: '', render: (d) => d.state === 'open' && can('preparer') ? h('div', { class: 'row' }, h('button', { class: 'btn small plain', onclick: (ev) => { ev.stopPropagation(); pay(d); } }, payKind === 'receipt' ? 'Receive' : 'Pay'), h('button', { class: 'btn small plain', onclick: (ev) => { ev.stopPropagation(); credit(d); } }, 'Credit')) : '' }], [...docs].reverse(), { click: (d) => () => go('#/entry/' + d.entry_id) })),
      card(h('h2', null, partyKind[0].toUpperCase() + partyKind.slice(1) + 's'), table([{ label: 'Name', key: 'name' }, { label: 'Email', key: 'email' }], parties))];
  }

  const routed = () => { root.querySelector('.scrim')?.remove(); render(); };
  // Fresh figures when the screen comes back into view, unless something is half typed.
  const refresh = () => { if (me && !root.querySelector('.scrim') && host.route() !== '#/journal/new') render(); };
  return { start, routed, refresh };
}


const CSS = "@scope (.headless-books) {\n:scope{--ink:#111827;--muted:#5b6472;--line:#e8eaef;--edge:#d5d9e2;--bg:#f7f8fa;--card:#fff;--accent:#4f46e5;--on:#fff;--soft:#eef2ff;--good:#067647;--goodbg:#e7f6ee;--bad:#b42318;--badbg:#fdecea;--warn:#8a5a00;--warnbg:#fff4db}\n*{box-sizing:border-box}\n:scope{margin:0;background:var(--bg);color:var(--ink);font:14px/1.45 Inter,system-ui,\"Segoe UI\",sans-serif}\na{color:var(--accent);text-decoration:none}\nh1{margin:0;font-size:24px;letter-spacing:-.01em}\nh2{margin:0 0 10px;font-size:15px}\n.shell{display:flex;flex-wrap:wrap;min-height:100vh}\n.side{flex:0 0 224px;background:var(--card);border-right:1px solid var(--line);padding:20px 12px;display:flex;flex-direction:column;gap:2px}\n.brand{display:flex;align-items:center;gap:10px;margin:0 8px 18px;font-weight:600}\n.mark{width:30px;height:30px;border-radius:8px;background:var(--accent);color:var(--on);display:flex;align-items:center;justify-content:center;font-size:12px}\n.side a{display:flex;justify-content:space-between;align-items:center;min-height:38px;padding:0 12px;border-radius:8px;color:var(--muted);font-weight:500}\n.side a:hover{background:var(--bg);color:var(--ink)}\n.side a.active{background:var(--soft);color:var(--accent);font-weight:600}\n.side .company{margin:0 4px 14px;font-size:12px;color:var(--muted);font-weight:600}\n.side .company select{width:100%}\n.who{margin-top:auto;padding:14px 8px 0;border-top:1px solid var(--line);font-size:12px;color:var(--muted)}\n.badge{background:var(--accent);color:var(--on);border-radius:999px;padding:0 8px;font-size:11px;line-height:18px}\nmain{flex:999 1 560px;min-width:0;padding:28px 32px}\n.head{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:flex-end;gap:12px;margin-bottom:20px}\n.sub{color:var(--muted);font-size:13px;margin-top:4px}\n.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:18px 20px;margin-bottom:16px;overflow-x:auto}\n.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(165px,1fr));gap:16px;margin-bottom:16px}\n.kpi{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:18px;color:var(--ink)}\n.k{font-size:11px;font-weight:600;color:var(--muted);text-transform:uppercase;letter-spacing:.08em}\n.v{font-size:24px;font-weight:600;margin-top:6px;letter-spacing:-.02em;font-variant-numeric:tabular-nums}\ntable{width:100%;border-collapse:collapse;font-size:13px}\nth{text-align:left;padding:9px 10px;border-bottom:1px solid var(--line);color:var(--muted);font-size:11px;text-transform:uppercase;letter-spacing:.07em;white-space:nowrap}\ntd{padding:10px;border-bottom:1px solid var(--line);font-variant-numeric:tabular-nums;vertical-align:middle}\ntr:last-child td{border-bottom:0}\ntr.click{cursor:pointer}\ntr.click:hover td{background:var(--soft)}\nth.r,td.r{text-align:right;white-space:nowrap}\ntr.section td{font-weight:600;padding-top:16px}\ntr.subtotal td{font-weight:600}\ntr.total td{font-weight:700;border-top:2px solid var(--ink)}\n.btn{display:inline-flex;align-items:center;min-height:38px;padding:0 15px;border-radius:8px;border:1px solid var(--accent);background:var(--accent);color:var(--on);font:600 13px/1 inherit;font-family:inherit;cursor:pointer}\n.btn:hover{filter:brightness(1.07)}\n.btn:disabled{opacity:.45;cursor:not-allowed}\n.btn.plain{background:var(--card);color:var(--ink);border-color:var(--edge)}\n.btn.small{min-height:30px;padding:0 10px}\n.row{display:flex;flex-wrap:wrap;gap:10px;align-items:flex-end}\ninput,select,textarea{min-height:38px;padding:0 10px;border-radius:8px;border:1px solid var(--edge);background:var(--card);color:var(--ink);font-family:inherit;font-size:13px;max-width:100%}\ntextarea{width:100%;padding:10px;min-height:96px}\ninput:focus,select:focus,textarea:focus,.btn:focus-visible,a:focus-visible{outline:2px solid var(--accent);outline-offset:1px}\nlabel{display:flex;flex-direction:column;gap:5px;font-size:12px;font-weight:600;color:var(--muted)}\nlabel.grow{flex:1 1 220px}\ntd input,td select{width:100%}\n.pill{display:inline-block;padding:3px 10px;border-radius:999px;font-size:11px;font-weight:600;background:var(--line);white-space:nowrap}\n.pill.good{background:var(--goodbg);color:var(--good)}\n.pill.bad{background:var(--badbg);color:var(--bad)}\n.pill.wait{background:var(--soft);color:var(--accent)}\n.note{border-radius:8px;padding:10px 14px;margin-bottom:10px;background:var(--soft);font-size:13px}\n.note.warn{background:var(--warnbg);color:var(--warn)}\n.note.bad{background:var(--badbg);color:var(--bad)}\n.toast{position:fixed;top:18px;right:18px;z-index:30;max-width:420px;padding:12px 16px;border-radius:8px;box-shadow:0 8px 24px rgba(17,24,39,.18);background:var(--goodbg);color:var(--good)}\n.toast.bad{background:var(--badbg);color:var(--bad)}\n.scrim{position:fixed;inset:0;z-index:20;background:rgba(17,24,39,.4);display:flex;justify-content:flex-end}\n.drawer{width:520px;max-width:100%;height:100%;overflow:auto;background:var(--card);padding:28px;display:flex;flex-direction:column;gap:14px}\n.drawer h1{font-size:21px}\n.drawer input,.drawer select{width:100%}\n.drawer .actions{margin-top:auto;display:flex;justify-content:flex-end;gap:8px}\n.phrase{font-family:ui-monospace,Consolas,monospace;font-size:12px;background:var(--bg);border-radius:6px;padding:9px 11px;user-select:all}\n.login{max-width:360px;margin:12vh auto;display:flex;flex-direction:column;gap:14px}\n.empty{text-align:center;color:var(--muted);padding:30px}\n.muted{color:var(--muted);font-size:12px}\n@media print{.side,.noprint,.toast{display:none}main{padding:0}.card{border:0;padding:0}:scope{background:#fff}}\ntd.nowrap{white-space:nowrap}\n@container (max-width:760px){.side{flex:1 1 100%;flex-direction:row;flex-wrap:wrap;align-items:center;border-right:0;border-bottom:1px solid var(--line);padding:12px}.side .brand{margin:0 8px 0 0}.side .company{margin:0;flex:1 1 160px}.side a{min-height:34px;padding:0 10px;gap:6px}.who{margin:0;border:0;padding:4px 8px}main{flex-basis:100%;padding:18px 14px}}\na.file { margin-right: 12px; }\n/* Added to books/web/style.css inside Hermes: its theme colors, and a layout that fills the tab, not the window. */\n:scope {\n  --ink: var(--ui-text-primary); --muted: var(--ui-text-secondary); --line: var(--ui-stroke-tertiary); --edge: var(--ui-stroke-secondary);\n  --bg: transparent; --card: var(--ui-bg-elevated); --accent: var(--ui-accent); --on: var(--dt-primary-foreground);\n  --soft: color-mix(in srgb, var(--ui-accent) 12%, transparent);\n  --good: var(--ui-green); --goodbg: color-mix(in srgb, var(--ui-green) 14%, var(--ui-bg-elevated));\n  --bad: var(--ui-red); --badbg: color-mix(in srgb, var(--ui-red) 14%, var(--ui-bg-elevated));\n  --warn: var(--ui-status-warning); --warnbg: color-mix(in srgb, var(--ui-status-warning) 14%, var(--ui-bg-elevated));\n  position: relative; height: 100%; overflow: auto; container-type: inline-size; font-family: inherit;\n}\n.btn { background: var(--dt-primary); border-color: var(--dt-primary); }\n.badge, .mark { background: var(--dt-primary); }\n.side { background: transparent; }\n.view { height: 100%; }\n.shell { min-height: 100%; }\n.toast, .scrim { position: absolute; }\n@container (min-width: 760.01px) {\n  .shell { height: 100%; flex-wrap: nowrap; }\n  .side, main { overflow: auto; }\n}\n}\n"

let ctx = null

// Each agent has its own books, so its own screen and sign-in. They live only as long as this window: the
// sign-in is never stored, and a half-typed entry is still there after a look at another tab.
const screens = new Map()

function screen(agent, server) {
  if (screens.has(agent)) return screens.get(agent)
  const root = document.createElement('div')
  root.className = 'headless-books'
  let session = null
  let route = '#/dashboard'
  let automatic = false
  const post = (path, options) => ctx.rest(path, { method: 'POST', timeoutMs: 120000, ...options })
    .catch(e => { throw new Error('Hermes could not reach your books. If you were saving something, check whether it arrived before trying again. (' + String((e && e.message) || e) + ')') })
  const send = async (path, body, password, retried) => {
    const answer = await post('/call', { body: { path, body, password, session } })
    if (answer.session) { session = answer.session; automatic = false }
    if (path === '/logout') session = null
    if (answer.status !== 401 || path === '/login') return answer
    session = null
    if (retried) return answer
    // No sign-in screen when these books have one person; otherwise the answer stands and it is shown.
    const own = await post('/tab-session')
    if (!own.session) return answer
    session = own.session
    automatic = true
    return send(path, body, password, true)
  }
  const go = next => { route = next; ui.routed() }
  const ui = booksUI(root, {
    request: send,
    async download(path) {
      const { status, data, file } = await send(path)
      if (!file) throw new Error(typeof data.detail === 'string' ? data.detail : 'Download failed (' + status + ')')
      const bytes = Uint8Array.from(atob(file.data), c => c.charCodeAt(0))
      const link = document.createElement('a')
      link.href = URL.createObjectURL(new Blob([bytes], { type: file.type }))
      link.download = file.name
      link.click()
      setTimeout(() => URL.revokeObjectURL(link.href), 60000)
    },
    automatic: () => automatic,
    route: () => route,
    go,
    get: name => ctx.storage.get(name + ':' + agent, null),
    set: (name, value) => ctx.storage.set(name + ':' + agent, value),
    server
  })
  // Hermes uses the address bar's # for its own pages, so links between the screens stay in here.
  const follow = event => {
    const link = event.target.closest('a')
    if (!link || event.defaultPrevented) return
    event.preventDefault()
    if (event.type === 'click') go(link.getAttribute('href'))
  }
  root.addEventListener('click', follow)
  root.addEventListener('auxclick', follow)
  const made = { root, ui }
  screens.set(agent, made)
  ui.start()
  return made
}

function Books({ agent, server }) {
  const place = useRef(null)
  useEffect(() => {
    const seen = screens.has(agent)
    const { root, ui } = screen(agent, server)
    place.current.replaceChildren(root)
    if (seen) ui.refresh()
  }, [agent])
  return jsxs('div', { style: { height: '100%', minHeight: 0 }, children: [
    jsx('style', { children: CSS }),
    jsx('div', { ref: place, style: { height: '100%' } })
  ] })
}

const TROUBLE = {
  absent: 'The agent this window is connected to does not have Headless Books. Install the plugin on that agent, or switch to an agent that has it, then check again. If you just installed it, restart Hermes.',
  old: 'The agent this window is connected to has an older Headless Books that cannot show these screens. Update the plugin on that agent, then check again.'
}

function Check({ agent }) {
  const [found, setFound] = useState(null)
  const check = () => {
    setFound(null)
    ctx.rest('/status')
      .then(status => setFound(status.native ? { server: status.hosted ? null : status.url.replace(/\/$/, '') } : { trouble: TROUBLE.old }))
      .catch(e => {
        const text = String((e && e.message) || e)
        setFound({ trouble: /\b404\b/.test(text) ? TROUBLE.absent : text })
      })
  }
  useEffect(check, [])

  if (found && !found.trouble) return jsx(Books, { agent, server: found.server })
  return jsxs('div', { style: { padding: '24px', maxWidth: '620px', display: 'grid', gap: '12px', justifyItems: 'start' }, children: [
    jsx('h1', { style: { fontSize: '18px', fontWeight: 600 }, children: LABEL }),
    jsx('p', { role: found ? 'alert' : 'status', style: { color: 'var(--ui-text-secondary)' }, children: found ? found.trouble : 'Opening your books…' }),
    found ? jsx(Button, { onClick: check, children: 'Check again' }) : null
  ] })
}

function Page() {
  const agent = useValue(hermes.state.connectionId) + '/' + useValue(hermes.state.gatewayProfile)
  return jsx(Check, { agent }, agent)
}

export default {
  id: 'headless_books',
  name: LABEL,
  register(context) {
    ctx = context
    ctx.registerMany([
      { id: 'page', area: ROUTES_AREA, data: { path: ROUTE }, render: () => jsx(Page, {}) },
      { id: 'open', area: PALETTE_AREA, data: {
          id: 'headless_books.open', label: LABEL, keywords: ['books', 'ledger', 'accounting'],
          run: () => hermes.navigate(ROUTE)
        } },
      { id: 'nav', area: SIDEBAR_NAV_AREA, order: 60, data: { path: ROUTE, label: LABEL, codicon: 'book' } }
    ])
  }
}
