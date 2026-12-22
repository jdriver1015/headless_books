/* headless_books — web-dashboard tab entry (dashboard/manifest.json `entry`).
 * Plain JS, no build step. Renders the 4 screens + preview->Post gate against
 * the plugin API at /api/plugins/headless_books/. Theme vars injected by Hermes
 * (--foreground, --muted-foreground, --accent, --border, --card) drive all color.
 * Read-only v1: Post is enabled only after a full preview is shown. */
(function () {
  'use strict';
  var API = '/api/plugins/headless_books';
  var root = document.getElementById('headless_books_root') || document.body;

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function get(path) {
    return fetch(API + path).then(function (r) {
      if (!r.ok) return r.json().then(function (j) { throw new Error(j.detail || r.statusText); });
      return r.json();
    });
  }
  function post(path, body) {
    return fetch(API + path, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {})
    }).then(function (r) {
      return r.json().then(function (j) {
        if (!r.ok) throw new Error(j.detail || r.statusText);
        return j;
      });
    });
  }
  function money(c) { return c == null ? '—' : ((c < 0 ? '(' : '') + '$' + Math.abs(c / 100).toLocaleString(undefined, { minimumFractionDigits: 2 }) + (c < 0 ? ')' : '')); }

  var SCREENS = ['accounts', 'register', 'reconciliation', 'reports', 'entry'];
  var state = { screen: 'accounts' };

  function table(headers, rows, numCols) {
    var t = el('table');
    var thead = el('thead'); var htr = el('tr');
    headers.forEach(function (h) { htr.appendChild(el('th', numCols && numCols.indexOf(headers.indexOf(h)) >= 0 ? 'num' : '', h)); });
    thead.appendChild(htr); t.appendChild(thead);
    var tb = el('tbody');
    rows.forEach(function (r) {
      var tr = el('tr');
      r.forEach(function (c, i) {
        var td = el('td', numCols && numCols.indexOf(i) >= 0 ? 'num' : '');
        if (c && c.nodeType) td.appendChild(c); else td.textContent = c == null ? '—' : String(c);
        tr.appendChild(td);
      });
      tb.appendChild(tr);
    });
    t.appendChild(tb);
    return t;
  }
  function pill(txt, kind) { return el('span', 'pill ' + (kind || 'info'), txt); }
  function banner(txt) { var b = el('div', 'banner', txt); return b; }

  function renderShell() {
    root.innerHTML = '';
    var head = el('div', 'hb-head');
    head.appendChild(el('h2', '', 'Headless Books'));
    head.appendChild(pill('v1 · read-only + preview→Post', 'info'));
    root.appendChild(head);
    root.appendChild(banner('SYNTHETIC/test-fixture data from headless_books.db — not live client data. QBO is SoR for Westcreek until 2027-01-01. No QBO calls.'));
    var nav = el('div', 'hb-tabs');
    SCREENS.forEach(function (s) {
      var b = el('button', 'hb-tab' + (state.screen === s ? ' active' : ''),
                 ({ accounts: 'Chart of Accounts', register: 'Bank Register', reconciliation: 'Reconciliation', reports: 'Reports', entry: 'New Entry' })[s]);
      b.onclick = function () { state.screen = s; renderShell(); };
      nav.appendChild(b);
    });
    root.appendChild(nav);
    var body = el('div', 'hb-body');
    root.appendChild(body);
    return body;
  }

  function renderAccounts(body) {
    body.appendChild(el('p', 'sub', 'Primary key entity · account_id (qbo_id). Balance = SUM(debit)−SUM(credit) over posted, non-reversal je_lines up to as-of, per normal_side.'));
    get('/accounts?entity=crcapital&as_of=2026-12-31').then(function (d) {
      body.appendChild(el('p', 'note', d.source + ' · ' + d.count + ' accounts · ' + d.note));
      var rows = d.accounts.map(function (a) {
        return [el('span', 'key', a.key), a.name, a.type, a.normal_side, a.contra,
                a.active ? pill('active', 'ok') : pill('inactive', 'warn'), a.balance];
      });
      body.appendChild(table(['Primary key', 'Name', 'Type', 'normal_side', 'contra', 'active', 'GL balance'], rows, [6]));
    }).catch(function (e) { body.appendChild(banner('ERROR: ' + e.message)); });
  }

  function renderRegister(body) {
    body.appendChild(el('p', 'sub', 'statement_lines (bank view) + posted je_lines (book view), running balance, cleared flag, drill-in.'));
    get('/register?bank_account_id=1&period=2026-08').then(function (d) {
      body.appendChild(el('p', 'note', 'bank_account ' + JSON.stringify(d.bank_account) + ' · opening ' + d.opening + ' · closing ' + d.closing + (d.statement_note ? ' · ' + d.statement_note : '')));
      var rows = d.rows.map(function (r) {
        return [r.tx_date, r.ref, r.description, r.amount, r.running,
                r.cleared == null ? pill(r.source, 'warn') : pill('cleared', 'ok'),
                el('span', 'key', r.drill)];
      });
      body.appendChild(table(['tx_date', 'ref', 'description', 'amount', 'running', 'cleared', 'source / drill-in'], rows, [3, 4]));
    }).catch(function (e) { body.appendChild(banner('ERROR: ' + e.message)); });
  }

  function renderRec(body) {
    body.appendChild(el('p', 'sub', 'Zero residual required before a period may be closed. Missing recs named explicitly.'));
    get('/reconciliation?entity=crcapital&period=2026-08').then(function (d) {
      body.appendChild(el('p', 'note', 'what checked: ' + d.what_checked));
      var rows = d.bank_accounts.map(function (o) {
        return [o.bank_account_id, o.name, o.opening_cents, o.closing_cents,
                o.book_movement_cents, o.computed_residual_cents,
                o.stored_residual_cents, o.residual_assertion,
                o.status || (o.has_rec ? '' : pill('NO REC', 'bad'))];
      });
      body.appendChild(table(['ba id', 'name', 'opening', 'closing', 'book mvmt', 'computed residual', 'stored residual', 'assertion', 'status'], rows, [2, 3, 4, 5, 6]));
      var g = el('div', 'gate');
      g.appendChild(el('b', '', 'Close gate: ' + d.close_gate));
      g.appendChild(document.createElement('br'));
      if (d.close_allowed) g.appendChild(pill('CLOSE ALLOWED', 'ok'));
      else {
        g.appendChild(pill('CLOSE BLOCKED — ' + d.blockers.length + ' issue(s)', 'bad'));
        d.blockers.forEach(function (b) { g.appendChild(el('div', 'note', 'bank_account_id=' + b.bank_account_id + ': ' + b.reason)); });
      }
      if (d.missing_rec.length) g.appendChild(el('div', 'note', 'MISSING REC: ' + d.missing_rec.join(', ')));
      if (d.residual_mismatch.length) g.appendChild(el('div', 'note', 'RESIDUAL MISMATCH: ' + d.residual_mismatch.join(', ')));
      var cb = el('button', 'btn', 'Close period');
      cb.disabled = !d.close_allowed;
      cb.onclick = function () { post('/close?entity=crcapital&period=2026-08').then(function (r) { banner('close_exit=' + r.close_exit + ': ' + r.output); }); };
      g.appendChild(cb);
      body.appendChild(g);
    }).catch(function (e) { body.appendChild(banner('ERROR: ' + e.message)); });
  }

  function renderReports(body) {
    body.appendChild(el('p', 'sub', 'report.py bs/pl/gl/tb/t12 (xlsx default, PDF opt-in) + checks CHECK rows with diff_cents/status.'));
    Promise.all([get('/reports?entity=crcapital&year=2026&month=11'), get('/checks?entity=crcapital&period=2026-11')]).then(function (rs) {
      var rep = rs[0], chk = rs[1];
      body.appendChild(el('p', 'note', rep.generator + ' · default ' + rep.default_format + ' · PDF opt-in: ' + rep.pdf_opt_in + ' · ' + rep.note));
      var rows = chk.checks.map(function (c) { return [c.name, c.lhs_cents, c.rhs_cents, c.diff_cents, pill(c.status, c.diff_cents === 0 ? 'ok' : 'bad')]; });
      body.appendChild(table(['name', 'lhs_cents', 'rhs_cents', 'diff_cents', 'status'], rows, [1, 2, 3]));
      body.appendChild(el('p', 'note', 'all diff_cents = 0: ' + chk.all_diff_zero));
    }).catch(function (e) { body.appendChild(banner('ERROR: ' + e.message)); });
  }

  function renderEntry(body) {
    body.appendChild(el('p', 'sub', 'Every entry opens a full preview. Only then is Post enabled.'));
    var g = el('div', 'gate');
    g.appendChild(el('b', '', 'Gate (enforced in plugin_api.py): preview → Post re-checks payload hash, confirm phrase, approver ≠ maker, escalation rules, then post.py --execute via subprocess.'));
    body.appendChild(g);
    var btn = el('button', 'btn', 'Open full preview (example JE)');
    body.appendChild(btn);
    var out = el('div');
    body.appendChild(out);
    btn.onclick = function () {
      out.innerHTML = '';
      var example = {
        entity: 'crcapital', tx_date: '2026-12-15', payee: 'Saville Dodgen', by: 'console',
        lines: [{ account_id: 8, debit_cents: 1200000, credit_cents: 0, memo: 'Partner capital allocation' },
                { account_id: 24, debit_cents: 0, credit_cents: 1200000, memo: 'Partner capital allocation' }]
      };
      post('/preview', example).then(function (d) {
        var p = d.preview;
        out.appendChild(el('div', 'note', 'preview_id=' + d.preview_id + ' · ' + (d.post_enabled ? 'POST ENABLED' : 'post NOT enabled (default)')));
        var meta = el('div', 'meta');
        [['entity', p.entity + ' · ' + p.entity_id], ['tx_date', p.tx_date], ['doc_num (auto)', p.doc_num],
         ['entry_type', p.entry_type], ['source', p.source], ['payee', p.payee]].forEach(function (kv) {
          var d2 = el('div'); d2.appendChild(el('div', 'k', kv[0])); d2.appendChild(el('div', 'v', kv[1])); meta.appendChild(d2);
        });
        out.appendChild(meta);
        var rows = p.lines.map(function (l) { return [l.line_no, el('span', 'key', l.key), l.name, l.debit, l.credit, l.memo]; });
        out.appendChild(table(['#', 'account (entity·account_id(qbo_id))', 'name', 'debit', 'credit', 'memo'], rows, [3, 4]));
        out.appendChild(el('div', 'note', 'net impact: debits ' + p.total_debits + ' / credits ' + p.total_credits + ' / diff ' + p.diff));
        if (p.escalation) out.appendChild(el('div', 'esc', '⚠ ESCALATE TO JIMMY — APPROVAL TOKEN REQUIRED. ' + p.escalation_reasons.join('; ')));
        var f = el('div', 'bar');
        var approver = el('input'); approver.placeholder = 'approver (≠ maker)';
        var phrase = el('input'); phrase.placeholder = p.confirm_phrase; phrase.value = p.confirm_phrase;
        var token = el('input'); token.type = 'password'; token.placeholder = 'PHASE6_APPROVER_TOKEN (vault)';
        f.appendChild(approver); f.appendChild(phrase); f.appendChild(token);
        out.appendChild(f);
        var pb = el('button', 'btn danger', 'Post');
        var st = el('div', 'note');
        pb.onclick = function () {
          post('/post', { preview_id: d.preview_id, confirm_phrase: phrase.value, approver: approver.value, approver_token: token.value })
            .then(function (r) { st.textContent = 'POSTED ' + r.doc_num + ' · backup: ' + r.backup_path + ' · ' + r.post_output; })
            .catch(function (e) { st.textContent = 'REFUSED: ' + e.message; });
        };
        out.appendChild(pb); out.appendChild(st);
      }).catch(function (e) { out.appendChild(banner('ERROR: ' + e.message)); });
    };
  }

  function render() {
    var body = renderShell();
    ({ accounts: renderAccounts, register: renderRegister, reconciliation: renderRec,
       reports: renderReports, entry: renderEntry })[state.screen](body);
  }

  // Scoped styles using ONLY Hermes theme vars (injected by the frame).
  var st = document.createElement('style');
  st.textContent = [
    '.hb-root,.hb-body{color:var(--foreground)}',
    '.hb-head{display:flex;align-items:center;gap:10px;flex-wrap:wrap}',
    '.hb-head h2{font-size:15px;color:var(--accent);margin:0}',
    '.banner,.esc{background:color-mix(in srgb,var(--accent) 10%,transparent);border:1px solid var(--accent);border-radius:6px;padding:8px 11px;font-size:11px;margin:10px 0}',
    '.esc{border-left:3px solid var(--accent)}',
    '.hb-tabs{display:flex;gap:4px;flex-wrap:wrap;border-bottom:2px solid var(--accent);margin-top:12px}',
    '.hb-tab{background:var(--card);border:1px solid var(--border);border-bottom:none;border-radius:6px 6px 0 0;padding:8px 14px;font-size:12px;font-weight:600;color:var(--foreground);cursor:pointer}',
    '.hb-tab.active{background:var(--accent);color:var(--card)}',
    '.hb-body{padding:14px 0}',
    '.sub{color:var(--muted-foreground);font-size:12px}',
    '.note{color:var(--muted-foreground);font-size:11px;margin:8px 0}',
    'table{border-collapse:collapse;width:100%;font-size:11px}',
    'th{background:var(--card);color:var(--accent);text-align:left;padding:6px 8px;border-bottom:2px solid var(--accent)}',
    'td{padding:5px 8px;border-bottom:1px solid var(--border)}',
    'td.num,th.num{text-align:right;font-variant-numeric:tabular-nums}',
    '.key{font-family:ui-monospace,monospace;font-size:10px;color:var(--accent);background:color-mix(in srgb,var(--accent) 10%,transparent);padding:1px 5px;border-radius:3px;white-space:nowrap}',
    '.pill{display:inline-block;padding:1px 8px;border-radius:10px;font-size:10px;font-weight:700;background:color-mix(in srgb,var(--accent) 15%,transparent);color:var(--accent)}',
    '.pill.ok{color:var(--foreground)}.pill.bad,.pill.warn{border:1px solid var(--accent)}',
    '.gate{background:var(--card);border:1px solid var(--border);border-left:3px solid var(--accent);border-radius:6px;padding:10px;margin-top:10px}',
    '.gate b{color:var(--accent)}',
    '.meta{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin:10px 0}',
    '.meta div{background:var(--card);border-radius:4px;padding:6px 9px;font-size:11px}',
    '.meta .k{font-size:9px;text-transform:uppercase;color:var(--muted-foreground)}',
    '.meta .v{font-weight:700;color:var(--accent)}',
    '.bar{display:flex;gap:8px;flex-wrap:wrap;margin:10px 0}',
    '.bar input{border:1px solid var(--border);border-radius:4px;padding:4px 8px;background:var(--card);color:var(--foreground);font-size:11px}',
    '.btn{background:var(--accent);color:var(--card);border:none;border-radius:5px;padding:7px 13px;font-size:12px;font-weight:700;cursor:pointer}',
    '.btn:disabled{opacity:.5;cursor:not-allowed}.btn.danger{border:1px solid var(--accent)}'
  ].join('\n');
  root.appendChild(st);
  render();
})();
