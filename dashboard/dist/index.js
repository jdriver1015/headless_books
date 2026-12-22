/* headless_books — modern accounting dashboard.
 * Plain JS, no build step. Renders against /api/plugins/headless_books/.
 * Layout: header + sidebar + main. Routes: dashboard, banking, statements, statement, sales, purchases, reports.
 * Theme: self-contained tokens on .hb-root (see the style block). */
(function () {
  'use strict';
  var API = '/api/plugins/headless_books';
  var root = null;  // the element we render into; null while the tab is not shown
  var SDK = window.__HERMES_PLUGIN_SDK__;
  var PLUGINS = window.__HERMES_PLUGINS__;
  // Hermes rejects /api/ calls without its session token; authedFetch adds it.
  function request(url, init) {
    return SDK && SDK.authedFetch ? SDK.authedFetch(url, init) : fetch(url, init);
  }
  function today() {
    var d = new Date();
    return d.getFullYear() + '-' + ('0' + (d.getMonth() + 1)).slice(-2) + '-' + ('0' + d.getDate()).slice(-2);
  }
  // Post gate fields go in the body so the approver token never lands in a URL.
  function gate(previewId, phrase, approver, token) {
    return { method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ preview_id: previewId, confirm_phrase: phrase, approver: approver, approver_token: token }) };
  }

  // ---- state ----------------------------------------------------------------
  var state = {
    route: 'dashboard',
    entity: 'crcapital',
    bankAccountId: null,
    statementId: null,
    entityList: [],
    bankAccounts: [],
    statements: [],
    lines: [],
    catMap: {},     // statement_line_id -> { account_id, side, memo }
  };

  // ---- helpers --------------------------------------------------------------
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined && text !== null) e.textContent = text;
    return e;
  }
  function money(cents) {
    if (cents === null || cents === undefined) return '—';
    var v = cents / 100;
    if (v < 0) return '($' + Math.abs(v).toLocaleString('en-US', {minimumFractionDigits:2, maximumFractionDigits:2}) + ')';
    return '$' + v.toLocaleString('en-US', {minimumFractionDigits:2, maximumFractionDigits:2});
  }
  function api(path) {
    var url = API + path;
    if (state.entity && url.indexOf('entity=') === -1) {
      url += (url.indexOf('?')>=0 ? '&' : '?') + 'entity=' + state.entity;
    }
    return request(url).then(function (r) {
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return r.json();
    });
  }
  function showError(msg) {
    var b = el('div', 'hb-banner hb-error', '⚠ ' + msg);
    if (!root) return;
    root.appendChild(b);
    setTimeout(function(){ b.remove(); }, 8000);
  }
  function showOk(msg) {
    var b = el('div', 'hb-banner hb-ok', '✓ ' + msg);
    if (!root) return;
    root.appendChild(b);
    setTimeout(function(){ b.remove(); }, 5000);
  }

  // ---- style ---------------------------------------------------------------
  var st = el('style');
  st.textContent = [
    '.hb-root{--ink:#111827;--muted:#5b6472;--line:#e8eaef;--edge:#d5d9e2;--bg:#f7f8fa;--card:#fff;--accent:#4f46e5;--soft:#eef2ff;--good:#067647;--goodbg:#e7f6ee;--bad:#b42318;--badbg:#fdecea;font:14px/1.45 Inter,system-ui,"Segoe UI",sans-serif;color:var(--ink);text-align:left;text-transform:none;letter-spacing:normal}',
    '.hb-root *{box-sizing:border-box}',
    '.hb-shell{display:flex;flex-wrap:wrap;min-height:80vh;background:var(--bg)}',
    '.hb-side{flex:0 0 220px;background:var(--card);border-right:1px solid var(--line);padding:20px 12px;display:flex;flex-direction:column;gap:2px}',
    '.hb-brand{display:flex;align-items:center;gap:10px;margin:0 8px 22px;font-weight:600}',
    '.hb-mark{width:30px;height:30px;border-radius:8px;background:var(--accent);color:#fff;display:flex;align-items:center;justify-content:center;font-size:12px}',
    '.hb-side a{display:flex;align-items:center;min-height:40px;padding:0 12px;border-radius:8px;color:var(--muted);font-weight:500;text-decoration:none;cursor:pointer}',
    '.hb-side a:hover{background:var(--bg);color:var(--ink)}',
    '.hb-side a.active{background:var(--soft);color:var(--accent);font-weight:600}',
    '.hb-company{display:block;margin:0 8px 16px;font-size:12px;font-weight:600;color:var(--muted)}',
    '.hb-company select{width:100%;margin:4px 0 0}',
    '.hb-main{flex:999 1 560px;min-width:0;padding:28px 32px}',
    '.hb-main h2{margin:0 0 4px;font-size:24px;font-weight:600;letter-spacing:-.01em;color:var(--ink)}',
    '.hb-main h2 ~ .hb-muted{margin-bottom:20px}',
    '.hb-card,.hb-kpi,.hb-preview{background:var(--card);border:1px solid var(--line);border-radius:12px}',
    '.hb-card{padding:18px 20px;margin-bottom:16px;overflow-x:auto}',
    '.hb-card h3,.hb-preview h4{margin:0 0 10px;font-size:15px;font-weight:600;color:var(--ink)}',
    '.hb-kpi-row{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:16px;margin-bottom:16px}',
    '.hb-kpi{padding:20px 22px}',
    '.hb-kpi .k{font-size:11px;font-weight:600;color:var(--muted);text-transform:uppercase;letter-spacing:.08em}',
    '.hb-kpi .v{font-size:30px;font-weight:600;margin-top:8px;letter-spacing:-.02em;font-variant-numeric:tabular-nums}',
    '.hb-columns{display:grid;grid-template-columns:repeat(auto-fit,minmax(360px,1fr));gap:16px;align-items:start}',
    '.hb-table{width:100%;border-collapse:collapse;font-size:13px}',
    '.hb-table th{text-align:left;padding:10px 12px;border-bottom:1px solid var(--line);color:var(--muted);font-size:11px;font-weight:600;text-transform:uppercase;letter-spacing:.08em}',
    '.hb-table td{padding:12px;border-bottom:1px solid var(--line);font-variant-numeric:tabular-nums}',
    '.hb-table tr:last-child td{border-bottom:0}',
    '.hb-table tr:hover td{background:var(--bg)}',
    '.hb-table th.r,.hb-table td.r{text-align:right;white-space:nowrap}',
    '.hb-lines th,.hb-lines td{padding-left:6px;padding-right:6px}',
    '.hb-lines td:first-child{white-space:nowrap}',
    '.hb-lines .hb-input{width:100%;min-width:100px}',
    '.hb-card:empty{display:none}',
    '.hb-btn{display:inline-flex;align-items:center;min-height:40px;padding:0 16px;margin:4px 8px 4px 0;border-radius:8px;border:1px solid var(--accent);background:var(--accent);color:#fff;font-family:inherit;font-weight:600;font-size:13px;cursor:pointer;text-decoration:none}',
    '.hb-btn:hover{filter:brightness(1.08)}',
    '.hb-btn:disabled{opacity:.45;cursor:not-allowed}',
    '.hb-btn.secondary{background:var(--card);color:var(--ink);border-color:var(--edge)}',
    '.hb-input{min-height:40px;max-width:100%;padding:0 12px;margin:2px 4px 2px 0;border-radius:8px;border:1px solid var(--edge);background:var(--card);color:var(--ink);font-family:inherit;font-size:13px}',
    'textarea.hb-input{display:block;width:100%;margin:2px 0;padding:10px 12px;min-height:88px}',
    '.hb-input:focus,.hb-btn:focus-visible,.hb-side a:focus-visible{outline:2px solid var(--accent);outline-offset:2px}',
    '.hb-form-row{margin:10px 0 4px;font-size:12px;font-weight:600;color:var(--muted)}',
    '.hb-banner{position:fixed;top:20px;right:20px;padding:12px 16px;border-radius:8px;font-size:13px;z-index:1100;max-width:420px;box-shadow:0 8px 24px rgba(17,24,39,.15)}',
    '.hb-banner.hb-error{background:var(--badbg);color:var(--bad)}',
    '.hb-banner.hb-ok{background:var(--goodbg);color:var(--good)}',
    '.hb-empty{text-align:center;padding:36px;color:var(--muted);font-size:13px}',
    '.hb-pill{display:inline-block;padding:3px 10px;border-radius:999px;font-size:11px;font-weight:600;background:var(--line);color:var(--ink);white-space:nowrap}',
    '.hb-pill.ok{background:var(--goodbg);color:var(--good)}.hb-pill.err{background:var(--badbg);color:var(--bad)}.hb-pill.warn{background:var(--soft);color:var(--accent)}',
    '.hb-preview{padding:20px;margin-top:16px;border-color:var(--accent)}',
    '.hb-account-card{cursor:pointer}.hb-account-card:hover{border-color:var(--accent)}',
    '.hb-muted{color:var(--muted);font-size:12px}',
    '.hb-back{display:inline-block;color:var(--accent);cursor:pointer;font-size:13px;font-weight:600;margin-bottom:12px}',
    '.hb-tabs-inline{display:flex;flex-wrap:wrap;margin-bottom:12px}',
    '.hb-steps{display:flex;flex-wrap:wrap;gap:24px;font-weight:600;font-size:13px}',
    '.hb-steps span{display:flex;align-items:center;gap:8px}',
    '.hb-steps b{width:24px;height:24px;border-radius:50%;background:var(--line);display:inline-flex;align-items:center;justify-content:center;font-size:12px}',
    '.hb-steps .on b{background:var(--accent);color:#fff}',
    '.hb-scrim{position:fixed;inset:0;background:rgba(17,24,39,.4);z-index:1000;display:flex;justify-content:flex-end}',
    '.hb-drawer{width:520px;max-width:100%;height:100%;overflow:auto;background:var(--card);padding:28px;display:flex;flex-direction:column;gap:14px}',
    '.hb-drawer h2{margin:0;font-size:22px}',
    '.hb-drawer label{display:flex;flex-direction:column;gap:6px;font-size:12px;font-weight:600}',
    '.hb-drawer .hb-input{width:100%;margin:0}',
    '.hb-alert{background:var(--soft);border-radius:8px;padding:12px 14px;font-size:13px}',
    '.hb-phrase{font-family:ui-monospace,Consolas,monospace;font-size:12px;background:var(--bg);border-radius:6px;padding:8px 10px;user-select:all}',
    '.hb-actions{margin-top:auto;display:flex;justify-content:flex-end}',
  ].join('\n');

  // ---- approval panel -------------------------------------------------------
  // One place to approve any write: approver, typed confirm phrase, token.
  function approve(o) {
    var scrim = el('div', 'hb-scrim');
    var box = el('div', 'hb-drawer'); box.setAttribute('role', 'dialog'); box.setAttribute('aria-modal', 'true'); box.setAttribute('aria-label', o.title);
    function close() { scrim.remove(); }
    box.appendChild(el('h2', null, o.title));
    if (o.reasons && o.reasons.length) {
      var al = el('div', 'hb-alert'); al.appendChild(el('b', null, 'Approver token required'));
      o.reasons.forEach(function (r) { al.appendChild(el('div', null, r)); });
      box.appendChild(al);
    }
    if (o.content) box.appendChild(o.content);
    function field(label, type) {
      var l = el('label', null, label); var i = el('input', 'hb-input'); i.type = type || 'text'; i.autocomplete = 'off';
      l.appendChild(i); box.appendChild(l); return i;
    }
    var approver = field('Approver (not the preparer)');
    box.appendChild(el('div', 'hb-muted', 'Type this to confirm:'));
    box.appendChild(el('div', 'hb-phrase', o.phrase));
    var phrase = field('Confirmation');
    var token = field('Approver token (if required)', 'password');
    var err = el('div', 'hb-banner-inline'); err.setAttribute('role', 'alert'); err.style.color = 'var(--bad)'; box.appendChild(err);
    var bar = el('div', 'hb-actions');
    var cancel = el('button', 'hb-btn secondary', 'Cancel'); cancel.onclick = close;
    var go = el('button', 'hb-btn', o.action || 'Post'); go.disabled = true;
    function check() { go.disabled = !(approver.value.trim() && phrase.value === o.phrase); }
    approver.oninput = check; phrase.oninput = check;
    go.onclick = function () {
      go.disabled = true; err.textContent = '';
      o.submit(approver.value.trim(), phrase.value, token.value).then(function (r) {
        return r.json().then(function (j) {
          if (r.status >= 400) { err.textContent = typeof j.detail === 'string' ? j.detail : JSON.stringify(j); check(); return; }
          close(); o.done(j);
        });
      }).catch(function (e) { err.textContent = e.message; check(); });
    };
    bar.appendChild(cancel); bar.appendChild(go); box.appendChild(bar);
    scrim.appendChild(box); root.appendChild(scrim); approver.focus();
  }
  function lineTable(head, rows) {
    var t = el('table', 'hb-table');
    var h = el('tr'); head.forEach(function (c, i) { h.appendChild(el('th', i ? 'r' : '', c)); }); t.appendChild(h);
    rows.forEach(function (row) { var tr = el('tr'); row.forEach(function (c, i) { tr.appendChild(el('td', i ? 'r' : '', c)); }); t.appendChild(tr); });
    return t;
  }

  // ---- shell ----------------------------------------------------------------
  function shell() {
    var wrap = el('div', 'hb-shell');
    var side = el('nav', 'hb-side'); side.setAttribute('aria-label', 'Books');
    var brand = el('div', 'hb-brand'); brand.appendChild(el('span', 'hb-mark', 'HB')); brand.appendChild(el('span', null, 'Headless Books'));
    side.appendChild(brand);
    var co = el('label', 'hb-company', 'Company');
    var sel = el('select', 'hb-input');
    state.entityList.forEach(function (e) {
      var o = el('option'); o.value = e.short_name; o.textContent = e.legal_name || e.short_name;
      if (e.short_name === state.entity) o.selected = true;
      sel.appendChild(o);
    });
    sel.onchange = function () { state.entity = sel.value; state.route = 'dashboard'; state.catMap = {}; render(); };
    co.appendChild(sel); side.appendChild(co);
    var section = state.route === 'statements' || state.route === 'statement' ? 'banking' : state.route;
    [['dashboard','Dashboard'],['banking','Banking'],['sales','Sales'],['purchases','Purchases'],['reports','Reports']].forEach(function (r) {
      var a = el('a', section === r[0] ? 'active' : '', r[1]);
      a.href = '#/' + r[0];
      a.onclick = function (e) { e.preventDefault(); state.route = r[0]; state.subRoute = null; render(); };
      side.appendChild(a);
    });
    wrap.appendChild(side);
    var main = el('main', 'hb-main'); main.id = 'hb-main';
    wrap.appendChild(main);
    root.appendChild(wrap);
    return main;
  }

  // ---- dashboard ------------------------------------------------------------
  function renderDashboard(main) {
    main.innerHTML = '';
    main.appendChild(el('div', 'hb-muted', 'Loading dashboard…'));
    api('/dashboard').then(function (d) {
      main.innerHTML = '';
      main.appendChild(el('h2', null, (d.entity.legal_name || d.entity.short_name)));
      main.appendChild(el('div', 'hb-muted', 'As of ' + d.as_of));

      var kpi = el('div', 'hb-kpi-row');
      kpi.appendChild(kpiCard('Cash on hand', d.cash_on_hand));
      kpi.appendChild(kpiCard('YTD net', d.ytd_net));
      kpi.appendChild(kpiCard('Bank accounts', String(d.bank_accounts.length)));
      main.appendChild(kpi);

      var grid = el('div', 'hb-columns');
      var banksCard = el('div', 'hb-card');
      banksCard.appendChild(el('h3', null, 'Bank accounts'));
      var bt = el('table', 'hb-table');
      bt.innerHTML = '<tr><th>Account</th><th>Institution</th><th class="r">Balance</th></tr>';
      d.bank_accounts.forEach(function (b) {
        var tr = el('tr');
        tr.appendChild(el('td', null, b.name + ' •' + (b.mask || '')));
        tr.appendChild(el('td', null, b.institution));
        tr.appendChild(el('td', 'r', b.balance));
        bt.appendChild(tr);
      });
      banksCard.appendChild(bt);
      grid.appendChild(banksCard);

      var recentCard = el('div', 'hb-card');
      recentCard.appendChild(el('h3', null, 'Recent activity'));
      if (!d.recent_activity.length) recentCard.appendChild(el('div', 'hb-empty', 'No activity yet.'));
      else {
        var rt = el('table', 'hb-table');
        rt.innerHTML = '<tr><th>Date</th><th>Doc</th><th>Type</th><th>Payee</th><th class="r">Amount</th></tr>';
        d.recent_activity.forEach(function (r) {
          var tr = el('tr');
          tr.appendChild(el('td', null, r.tx_date));
          tr.appendChild(el('td', null, r.doc_num));
          tr.appendChild(el('td', null, r.entry_type));
          tr.appendChild(el('td', null, r.payee));
          tr.appendChild(el('td', 'r', r.amount));
          rt.appendChild(tr);
        });
        recentCard.appendChild(rt);
      }
      grid.appendChild(recentCard);

      var recCard = el('div', 'hb-card');
      recCard.appendChild(el('h3', null, 'Reconciliation status'));
      if (!d.reconciliation.length) recCard.appendChild(el('div', 'hb-empty', 'No reconciliations yet.'));
      else {
        var rrt = el('table', 'hb-table');
        rrt.innerHTML = '<tr><th>Period</th><th class="r">Open</th><th class="r">Closed</th></tr>';
        d.reconciliation.forEach(function (r) {
          var tr = el('tr');
          tr.appendChild(el('td', null, r.period));
          tr.appendChild(el('td', 'r', String(r.open || 0)));
          tr.appendChild(el('td', 'r', String(r.closed || 0)));
          rrt.appendChild(tr);
        });
        recCard.appendChild(rrt);
      }
      grid.appendChild(recCard);

      main.appendChild(grid);
    }).catch(function (e) { main.innerHTML=''; main.appendChild(el('div', 'hb-empty', 'Failed: ' + e.message)); });
  }
  function kpiCard(k, v) {
    var c = el('div', 'hb-kpi');
    c.appendChild(el('div', 'k', k));
    c.appendChild(el('div', 'v', v));
    return c;
  }

  // ---- banking --------------------------------------------------------------
  function renderBanking(main) {
    main.innerHTML = '';
    main.appendChild(el('div', 'hb-muted', 'Loading bank accounts…'));
    api('/bank-accounts').then(function (d) {
      main.innerHTML = '';
      state.bankAccounts = d.bank_accounts;
      main.appendChild(el('h2', null, 'Banking'));
      main.appendChild(el('div', 'hb-muted', 'Import statements, categorize lines and reconcile.'));
      if (!d.bank_accounts.length) { main.appendChild(el('div', 'hb-empty', 'No bank accounts for this entity.')); return; }
      var grid = el('div', 'hb-kpi-row');
      d.bank_accounts.forEach(function (ba) {
        var card = el('div', 'hb-kpi hb-account-card');
        card.appendChild(el('div', 'k', ba.institution));
        card.appendChild(el('div', null, ba.acct_name + ' •' + (ba.mask || '')));
        card.appendChild(el('div', 'hb-muted', ba.statement_count + ' statement(s), ' + ba.closed_rec_count + ' closed rec'));
        card.onclick = function () { state.bankAccountId = ba.id; state.route = 'statements'; render(); };
        grid.appendChild(card);
      });
      main.appendChild(grid);

      var importCard = el('div', 'hb-card');
      importCard.appendChild(el('h3', null, 'Import statement (normalized CSV)'));
      var baSel = el('select', 'hb-input');
      d.bank_accounts.forEach(function (ba) {
        var o = el('option'); o.value = ba.id; o.textContent = ba.institution + ' • ' + ba.acct_name;
        baSel.appendChild(o);
      });
      var periodStart = el('input', 'hb-input'); periodStart.type='date'; periodStart.value=today().slice(0,8)+'01';
      var periodEnd = el('input', 'hb-input'); periodEnd.type='date'; periodEnd.value=today();
      var opening = el('input', 'hb-input'); opening.placeholder='opening_cents';
      var closing = el('input', 'hb-input'); closing.placeholder='closing_cents';
      var csvArea = el('textarea', 'hb-input'); csvArea.rows=6; csvArea.style.width='100%';
      csvArea.placeholder='Date,Description,Amount\nYYYY-MM-DD,Payee,-50.00\n...';
      var btn = el('button', 'hb-btn secondary', 'Preview import');
      btn.onclick = function () {
        previewImport(baSel.value, periodStart.value, periodEnd.value, opening.value, closing.value, csvArea.value);
      };
      importCard.appendChild(el('div', 'hb-form-row', 'Bank: ')); importCard.appendChild(baSel);
      importCard.appendChild(el('div', 'hb-form-row', 'Period: ')); importCard.appendChild(periodStart);
      importCard.appendChild(el('span', null, ' to ')); importCard.appendChild(periodEnd);
      importCard.appendChild(el('div', 'hb-form-row', 'Opening (cents): ')); importCard.appendChild(opening);
      importCard.appendChild(el('span', null, ' Closing (cents): ')); importCard.appendChild(closing);
      importCard.appendChild(el('div', 'hb-form-row', 'CSV:')); importCard.appendChild(csvArea);
      importCard.appendChild(btn);
      main.appendChild(importCard);
    });
  }

  function previewImport(bankId, pStart, pEnd, openC, closeC, csvText) {
    var body = {
      bank_account_id: parseInt(bankId, 10),
      period_start: pStart, period_end: pEnd,
      opening_cents: parseInt(openC, 10), closing_cents: parseInt(closeC, 10),
      csv_text: csvText, source_file: 'dashboard-import.csv',
    };
    request(API + '/statements/import-preview', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify(body),
    }).then(function (r){ return r.json().then(function (j){ return {status:r.status, body:j}; }); })
      .then(function (out) {
        if (out.status >= 400) { showError(JSON.stringify(out.body)); return; }
        showImportPreview(out.body);
      }).catch(function (e) { showError(e.message); });
  }

  function showImportPreview(p) {
    if (p.residual_cents !== 0) {
      showError('Out of balance by ' + money(p.residual_cents) + '. Check the opening and closing balances.');
      return;
    }
    approve({ title: 'Import ' + p.line_count + ' bank lines', action: 'Import',
      phrase: 'I approve importing ' + p.line_count + ' lines; residual=0 cents.',
      content: el('div', 'hb-muted', 'Net movement ' + money(p.movement_cents) + '. The statement ties out.'),
      submit: function (who, phrase, token) { return request(API + '/statements/import-post', gate(p.preview_id, phrase, who, token)); },
      done: function () { showOk('Imported.'); render(); } });
  }

  function renderStatements(main) {
    main.innerHTML = '';
    var back = el('a', 'hb-back', '← Back to Banking');
    back.onclick = function () { state.route = 'banking'; render(); };
    main.appendChild(back);
    main.appendChild(el('div', 'hb-muted', 'Loading statements…'));
    api('/statements?bank_account_id=' + state.bankAccountId).then(function (d) {
      main.innerHTML = '';
      var back2 = el('a', 'hb-back', '← Back to Banking');
      back2.onclick = function () { state.route = 'banking'; render(); };
      main.appendChild(back2);
      main.appendChild(el('h2', null, 'Statements'));
      state.statements = d.statements;
      if (!d.statements.length) { main.appendChild(el('div', 'hb-empty', 'No statements imported yet.')); return; }
      var t = el('table', 'hb-table');
      t.innerHTML = '<tr><th>Period</th><th>Source</th><th class="r">Opening</th><th class="r">Movement</th><th class="r">Closing</th><th class="r">Residual</th><th>Status</th></tr>';
      d.statements.forEach(function (s) {
        var tr = el('tr');
        tr.appendChild(el('td', null, s.period_start + ' → ' + s.period_end));
        tr.appendChild(el('td', null, s.source_file));
        tr.appendChild(el('td', 'r', s.opening));
        tr.appendChild(el('td', 'r', s.movement));
        tr.appendChild(el('td', 'r', s.closing));
        tr.appendChild(el('td', 'r', String(s.residual_cents)));
        var pill = el('span', 'hb-pill ' + (s.rec_status === 'closed' ? 'ok' : 'warn'), s.rec_status || 'open');
        tr.appendChild(el('td', null, '')).appendChild(pill);
        tr.style.cursor = 'pointer';
        tr.onclick = function () { state.statementId = s.id; state.route = 'statement'; render(); };
        t.appendChild(tr);
      });
      var card = el('div', 'hb-card'); card.appendChild(t); main.appendChild(card);
    }).catch(function (e) { showError('Could not load statements: ' + e.message); });
  }

  function renderStatement(main) {
    main.innerHTML = '';
    var back = el('a', 'hb-back', '← Back to Statements');
    back.onclick = function () { state.route = 'statements'; render(); };
    main.appendChild(back);
    main.appendChild(el('div', 'hb-muted', 'Loading…'));
    Promise.all([api('/statements/' + state.statementId + '/lines'), api('/accounts')]).then(function (rs) {
      var d = rs[0], accounts = rs[1].accounts;
      state.catMap = {};
      main.innerHTML = '';
      var back2 = el('a', 'hb-back', '← Back to Statements');
      back2.onclick = function () { state.route = 'statements'; render(); };
      main.appendChild(back2);
      state.lines = d.lines;
      var s = d.statement;
      var head = el('div', 'hb-card');
      head.appendChild(el('h3', null, 'Statement ' + s.id + ' · ' + s.period_start + ' → ' + s.period_end));
      head.appendChild(el('div', null, 'Source: ' + s.source_file));
      head.appendChild(el('div', null, 'Opening ' + money(s.opening_cents) + '  ·  Closing ' + money(s.closing_cents)));
      head.appendChild(el('div', null, 'Imported ' + s.imported_at));
      main.appendChild(head);
      var steps = el('div', 'hb-card hb-steps');
      ['Import','Categorize','Approve and post','Reconcile'].forEach(function (n, i) {
        var sp = el('span', i === 1 ? 'on' : ''); sp.appendChild(el('b', null, String(i + 1))); sp.appendChild(document.createTextNode(n)); steps.appendChild(sp);
      });
      main.appendChild(steps);

      var catCard = el('div', 'hb-card');
      catCard.appendChild(el('h3', null, 'Categorize lines'));
      catCard.appendChild(el('div', 'hb-muted', 'Choose an account for each line. Debit or credit follows the bank amount.'));
      var ready = el('b', null, '');
      function count() { ready.textContent = Object.keys(state.catMap).filter(function (k) { return state.catMap[k].account_id; }).length + ' of ' + d.lines.length + ' lines ready'; }
      var t = el('table', 'hb-table hb-lines');
      t.innerHTML = '<tr><th>Date</th><th>Description</th><th class="r">Amount</th><th>Account</th><th>Memo</th><th>Status</th></tr>';
      d.lines.forEach(function (ln) {
        var tr = el('tr');
        tr.appendChild(el('td', null, ln.tx_date));
        tr.appendChild(el('td', null, ln.description));
        tr.appendChild(el('td', 'r', money(ln.amount_cents)));
        var accSel = el('select', 'hb-input'); accSel.setAttribute('aria-label', 'Account for ' + ln.description);
        var blank = el('option'); blank.value=''; blank.textContent='Choose account'; accSel.appendChild(blank);
        accounts.forEach(function (a) {
          var o = el('option'); o.value = a.account_id; o.textContent = a.name + ' (' + a.type + ')';
          accSel.appendChild(o);
        });
        var memoInp = el('input', 'hb-input'); memoInp.placeholder = 'Memo'; memoInp.setAttribute('aria-label', 'Memo for ' + ln.description);
        var status = el('span', 'hb-pill warn', 'Needs account');
        function save() {
          state.catMap[ln.id] = { account_id: parseInt(accSel.value,10) || 0, side: ln.amount_cents < 0 ? 'debit' : 'credit', memo: memoInp.value };
          status.className = 'hb-pill ' + (accSel.value ? 'ok' : 'warn'); status.textContent = accSel.value ? 'Ready' : 'Needs account';
          count();
        }
        accSel.onchange = save; memoInp.oninput = save;
        [accSel, memoInp, status].forEach(function (node) { var td = el('td'); td.appendChild(node); tr.appendChild(td); });
        t.appendChild(tr);
      });
      catCard.appendChild(t);
      count(); var foot = el('div', 'hb-form-row'); foot.appendChild(ready); catCard.appendChild(foot);
      var prevBtn = el('button', 'hb-btn', 'Review and post');
      prevBtn.onclick = function () { previewCategorize(); };
      var resetBtn = el('button', 'hb-btn secondary', 'Reset');
      resetBtn.onclick = function () { state.catMap = {}; render(); };
      catCard.appendChild(prevBtn); catCard.appendChild(resetBtn);
      main.appendChild(catCard);

      var recBtn = el('button', 'hb-btn secondary', 'Check reconciliation');
      recBtn.onclick = function () { checkReconciliation(); };
      main.appendChild(recBtn);
      var recOut = el('div', 'hb-card'); recOut.id = 'rec-out';
      main.appendChild(recOut);
    });
  }

  function previewCategorize() {
    var lines = state.lines.map(function (ln) {
      var c = state.catMap[ln.id];
      if (!c || !c.account_id) return null;
      return { statement_line_id: ln.id, account_id: c.account_id, side: c.side, memo: c.memo || '' };
    }).filter(Boolean);
    if (!lines.length) { showError('Pick an account on at least one line.'); return; }
    request(API + '/statements/categorize-preview', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({entity: state.entity, statement_id: state.statementId, by: 'console', source: 'console', lines: lines}),
    }).then(function (r){ return r.json().then(function (j){ return {s:r.status, j:j}; }); })
      .then(function (out){
        if (out.s >= 400) { showError(JSON.stringify(out.j)); return; }
        showCategorizePreview(out.j);
      }).catch(function (e) { showError(e.message); });
  }

  function showCategorizePreview(p) {
    var v = p.preview;
    var rows = v.preview_lines.map(function (l) { return [l.account_name, l.debit, l.credit]; });
    rows.push(['Total', money(v.total_debits), money(v.total_credits)]);
    approve({ title: 'Post journal entry ' + v.doc_num, phrase: v.confirm_phrase, reasons: v.escalation ? v.escalation_reasons : [],
      content: lineTable(['Account','Debit','Credit'], rows),
      submit: function (who, phrase, token) { return request(API + '/statements/categorize-post', gate(p.preview_id, phrase, who, token)); },
      done: function (j) { showOk('Posted ' + j.doc_num); state.catMap = {}; render(); } });
  }

  function checkReconciliation() {
    request(API + '/statements/' + state.statementId + '/rec-check', {method:'POST'})
      .then(function (r){ return r.json(); })
      .then(function (j){
        var out = document.getElementById('rec-out');
        out.innerHTML = '';
        out.appendChild(el('h3', null, 'Reconciliation check'));
        var pre = el('pre'); pre.textContent = j.output || '(no output)';
        out.appendChild(pre);
        var pill = el('span', 'hb-pill ' + (j.exit === 0 ? 'ok' : 'err'), j.exit === 0 ? 'TIES' : 'OUT OF BALANCE');
        out.appendChild(pill);
      });
  }

  // ---- sales (AR): customers, invoices, payments, aging, create --------------
  function renderSales(main) {
    main.innerHTML = '';
    main.appendChild(el('h2', null, 'Sales'));
    main.appendChild(el('div', 'hb-muted', 'Customers, invoices and payments.'));
    var tabs = el('div', 'hb-tabs-inline');
    var active = state.subRoute || 'customers';
    [['customers','Customers'],['invoices','Invoices'],['aging','AR Aging'],['newinvoice','New Invoice'],['newpayment','Record Payment']].forEach(function (n) {
      var b = el('button', 'hb-btn ' + (active===n[0]?'':'secondary'));
      b.textContent = n[1];
      b.onclick = function () { state.subRoute = n[0]; render(); };
      tabs.appendChild(b);
    });
    main.appendChild(tabs);
    if (active === 'customers') return renderSalesCustomers(main);
    if (active === 'invoices') return renderSalesInvoices(main);
    if (active === 'aging') return renderSalesAging(main);
    if (active === 'newinvoice') return renderSalesNewInvoice(main);
    if (active === 'newpayment') return renderSalesNewPayment(main);
  }
  function renderSalesCustomers(main) {
    api('/sales/customers?entity=' + state.entity + '&limit=200').then(function (d) {
      var card = el('div', 'hb-card');
      card.appendChild(el('h3', null, 'Customers (' + d.count + ')'));
      var t = el('table', 'hb-table');
      t.innerHTML = '<tr><th>Name</th><th>Email</th><th class="r">Open Balance</th><th class="r">Invoices</th></tr>';
      d.customers.forEach(function (c) {
        var tr = el('tr');
        tr.appendChild(el('td', null, c.name));
        tr.appendChild(el('td', null, c.email || '-'));
        tr.appendChild(el('td', 'r', c.balance));
        tr.appendChild(el('td', 'r', String(c.invoice_count)));
        t.appendChild(tr);
      });
      card.appendChild(t); main.appendChild(card);
    });
  }
  function renderSalesInvoices(main) {
    api('/sales/invoices?entity=' + state.entity).then(function (d) {
      var card = el('div', 'hb-card');
      card.appendChild(el('h3', null, 'Invoices (' + d.count + ')'));
      if (!d.invoices.length) card.appendChild(el('div', 'hb-empty', 'No invoices yet.'));
      else {
        var t = el('table', 'hb-table');
        t.innerHTML = '<tr><th>Doc</th><th>Date</th><th>Customer</th><th class="r">Total</th><th class="r">Balance</th><th>Status</th><th>Email</th></tr>';
        d.invoices.forEach(function (i) {
          var tr = el('tr');
          tr.appendChild(el('td', null, i.doc_num));
          tr.appendChild(el('td', null, i.tx_date));
          tr.appendChild(el('td', null, i.customer_name));
          tr.appendChild(el('td', 'r', i.total));
          tr.appendChild(el('td', 'r', i.balance));
          tr.appendChild(el('td', null, i.status));
          tr.appendChild(el('td', null, i.email_status));
          t.appendChild(tr);
        });
        card.appendChild(t);
      }
      main.appendChild(card);
    });
  }
  function renderSalesAging(main) {
    api('/sales/aging?entity=' + state.entity + '').then(function (d) {
      var card = el('div', 'hb-card');
      card.appendChild(el('h3', null, 'AR Aging as of ' + d.as_of));
      var pre = el('pre'); pre.textContent = d.output || '(no output)';
      card.appendChild(pre);
      main.appendChild(card);
    });
  }
  function renderSalesNewInvoice(main) {
    var card = el('div', 'hb-card');
    card.appendChild(el('h3', null, 'New Invoice'));
    Promise.all([api('/sales/customers?entity=' + state.entity + '&limit=200'), api('/accounts?entity=' + state.entity)]).then(function (rs) {
      var custs = rs[0].customers, accs = rs[1].accounts;
      var custSel = el('select', 'hb-input');
      custs.forEach(function (c) { var o=el('option'); o.value=c.id; o.textContent=c.name; custSel.appendChild(o); });
      var dateInp = el('input', 'hb-input'); dateInp.type='date'; dateInp.value=today();
      var rateInp = el('input', 'hb-input'); rateInp.type='number';
      var qtyInp = el('input', 'hb-input'); qtyInp.type='number'; qtyInp.value='1';
      var accSel = el('select', 'hb-input');
      accs.filter(function(a){return a.active;}).forEach(function (a) { var o=el('option'); o.value=a.account_id; o.textContent=a.name + ' (' + a.type + ')'; accSel.appendChild(o); });
      var memoInp = el('input', 'hb-input'); memoInp.placeholder='memo';
      var btn = el('button', 'hb-btn', 'Preview invoice');
      btn.onclick = function () {
        var body = { entity: state.entity, customer_id: parseInt(custSel.value,10), date: dateInp.value, payee: custs.filter(function(c){return c.id==custSel.value;})[0].name, memo: memoInp.value, by: 'console', source: 'console',
          lines: [{ rate_cents: parseInt(rateInp.value,10), qty: parseFloat(qtyInp.value), account_id: parseInt(accSel.value,10), description: memoInp.value }] };
        postGeneric('/sales/invoice-preview', '/sales/invoice-post', body, function (p) { return p.preview; });
      };
      card.appendChild(el('div', 'hb-form-row', 'Customer: ')); card.appendChild(custSel);
      card.appendChild(el('div', 'hb-form-row', 'Date: ')); card.appendChild(dateInp);
      card.appendChild(el('div', 'hb-form-row', 'Income account: ')); card.appendChild(accSel);
      card.appendChild(el('div', 'hb-form-row', 'Rate (cents): ')); card.appendChild(rateInp);
      card.appendChild(el('span', null, ' Qty: ')); card.appendChild(qtyInp);
      card.appendChild(el('div', 'hb-form-row', 'Memo: ')); card.appendChild(memoInp);
      card.appendChild(btn); main.appendChild(card);
    });
  }
  function renderSalesNewPayment(main) {
    var card = el('div', 'hb-card');
    card.appendChild(el('h3', null, 'Record Customer Payment'));
    Promise.all([api('/sales/customers?entity=' + state.entity + '&limit=200'), api('/bank-accounts?entity=' + state.entity)]).then(function (rs) {
      var custs = rs[0].customers, bas = rs[1].bank_accounts;
      var custSel = el('select', 'hb-input');
      custs.forEach(function (c) { var o=el('option'); o.value=c.id; o.textContent=c.name; custSel.appendChild(o); });
      var baSel = el('select', 'hb-input');
      bas.forEach(function (b) { var o=el('option'); o.value=b.id; o.textContent=b.acct_name + ' (' + b.institution + ')'; baSel.appendChild(o); });
      var dateInp = el('input', 'hb-input'); dateInp.type='date'; dateInp.value=today();
      var amtInp = el('input', 'hb-input'); amtInp.type='number';
      var btn = el('button', 'hb-btn', 'Preview payment');
      btn.onclick = function () {
        var body = { entity: state.entity, customer_id: parseInt(custSel.value,10), amount_cents: parseInt(amtInp.value,10), bank_account_id: parseInt(baSel.value,10), date: dateInp.value, by: 'console' };
        postGeneric('/sales/payment-preview', '/sales/payment-post', body, function (p) { return p.preview; });
      };
      card.appendChild(el('div', 'hb-form-row', 'Customer: ')); card.appendChild(custSel);
      card.appendChild(el('div', 'hb-form-row', 'Deposit to bank: ')); card.appendChild(baSel);
      card.appendChild(el('div', 'hb-form-row', 'Date: ')); card.appendChild(dateInp);
      card.appendChild(el('div', 'hb-form-row', 'Amount (cents): ')); card.appendChild(amtInp);
      card.appendChild(btn); main.appendChild(card);
    });
  }

  // ---- purchases (AP): vendors, bills, payments, aging, create ------------
  function renderPurchases(main) {
    main.innerHTML = '';
    main.appendChild(el('h2', null, 'Purchases'));
    main.appendChild(el('div', 'hb-muted', 'Vendors, bills and payments.'));
    var tabs = el('div', 'hb-tabs-inline');
    var active = state.subRoute || 'vendors';
    [['vendors','Vendors'],['bills','Bills'],['aging','AP Aging'],['newbill','New Bill'],['newpayment','Record Payment']].forEach(function (n) {
      var b = el('button', 'hb-btn ' + (active===n[0]?'':'secondary'));
      b.textContent = n[1];
      b.onclick = function () { state.subRoute = n[0]; render(); };
      tabs.appendChild(b);
    });
    main.appendChild(tabs);
    if (active === 'vendors') return renderPurchasesVendors(main);
    if (active === 'bills') return renderPurchasesBills(main);
    if (active === 'aging') return renderPurchasesAging(main);
    if (active === 'newbill') return renderPurchasesNewBill(main);
    if (active === 'newpayment') return renderPurchasesNewPayment(main);
  }
  function renderPurchasesVendors(main) {
    api('/purchases/vendors?entity=' + state.entity + '&limit=200').then(function (d) {
      var card = el('div', 'hb-card');
      card.appendChild(el('h3', null, 'Vendors (' + d.count + ')'));
      var t = el('table', 'hb-table');
      t.innerHTML = '<tr><th>Name</th><th>Email</th><th class="r">Open Balance</th><th class="r">Bills</th></tr>';
      d.vendors.forEach(function (v) {
        var tr = el('tr');
        tr.appendChild(el('td', null, v.name));
        tr.appendChild(el('td', null, v.email || '-'));
        tr.appendChild(el('td', 'r', v.balance));
        tr.appendChild(el('td', 'r', String(v.bill_count)));
        t.appendChild(tr);
      });
      card.appendChild(t); main.appendChild(card);
    });
  }
  function renderPurchasesBills(main) {
    api('/purchases/bills?entity=' + state.entity).then(function (d) {
      var card = el('div', 'hb-card');
      card.appendChild(el('h3', null, 'Bills (' + d.count + ')'));
      if (!d.bills.length) card.appendChild(el('div', 'hb-empty', 'No bills yet.'));
      else {
        var t = el('table', 'hb-table');
        t.innerHTML = '<tr><th>Doc</th><th>Date</th><th>Vendor</th><th class="r">Total</th><th class="r">Balance</th><th>Status</th></tr>';
        d.bills.forEach(function (b) {
          var tr = el('tr');
          tr.appendChild(el('td', null, b.doc_num));
          tr.appendChild(el('td', null, b.tx_date));
          tr.appendChild(el('td', null, b.vendor_name));
          tr.appendChild(el('td', 'r', b.total));
          tr.appendChild(el('td', 'r', b.balance));
          tr.appendChild(el('td', null, b.status));
          t.appendChild(tr);
        });
        card.appendChild(t);
      }
      main.appendChild(card);
    });
  }
  function renderPurchasesAging(main) {
    api('/purchases/aging?entity=' + state.entity + '').then(function (d) {
      var card = el('div', 'hb-card');
      card.appendChild(el('h3', null, 'AP Aging as of ' + d.as_of + ' (' + d.count + ' vendors)'));
      if (!d.vendors.length) card.appendChild(el('div', 'hb-empty', 'No open AP.'));
      else {
        var t = el('table', 'hb-table');
        t.innerHTML = '<tr><th>Vendor</th><th class="r">Current</th><th class="r">1-30</th><th class="r">31-60</th><th class="r">61-90</th><th class="r">90+</th><th class="r">Total</th></tr>';
        d.vendors.forEach(function (v) {
          var tr = el('tr');
          tr.appendChild(el('td', null, v.vendor_name));
          tr.appendChild(el('td', 'r', money(v.current_cents)));
          tr.appendChild(el('td', 'r', money(v.d1_30_cents)));
          tr.appendChild(el('td', 'r', money(v.d31_60_cents)));
          tr.appendChild(el('td', 'r', money(v.d61_90_cents)));
          tr.appendChild(el('td', 'r', money(v.over90_cents)));
          tr.appendChild(el('td', 'r', v.total));
          t.appendChild(tr);
        });
        card.appendChild(t);
      }
      main.appendChild(card);
    });
  }
  function renderPurchasesNewBill(main) {
    var card = el('div', 'hb-card');
    card.appendChild(el('h3', null, 'New Bill'));
    Promise.all([api('/purchases/vendors?entity=' + state.entity + '&limit=200'), api('/accounts?entity=' + state.entity)]).then(function (rs) {
      var vends = rs[0].vendors, accs = rs[1].accounts;
      var vSel = el('select', 'hb-input');
      vends.forEach(function (v) { var o=el('option'); o.value=v.id; o.textContent=v.name; vSel.appendChild(o); });
      var dateInp = el('input', 'hb-input'); dateInp.type='date'; dateInp.value=today();
      var dueInp = el('input', 'hb-input'); dueInp.type='date';
      var rateInp = el('input', 'hb-input'); rateInp.type='number';
      var qtyInp = el('input', 'hb-input'); qtyInp.type='number'; qtyInp.value='1';
      var accSel = el('select', 'hb-input');
      accs.filter(function(a){return a.active;}).forEach(function (a) { var o=el('option'); o.value=a.account_id; o.textContent=a.name + ' (' + a.type + ')'; accSel.appendChild(o); });
      var btn = el('button', 'hb-btn', 'Preview bill');
      btn.onclick = function () {
        var body = { entity: state.entity, vendor_id: parseInt(vSel.value,10), date: dateInp.value, due_date: dueInp.value, by: 'console',
          lines: [{ rate_cents: parseInt(rateInp.value,10), qty: parseFloat(qtyInp.value), account_id: parseInt(accSel.value,10), description: '' }] };
        postGeneric('/purchases/bill-preview', '/purchases/bill-post', body, function (p) { return p.preview; });
      };
      card.appendChild(el('div', 'hb-form-row', 'Vendor: ')); card.appendChild(vSel);
      card.appendChild(el('div', 'hb-form-row', 'Date: ')); card.appendChild(dateInp);
      card.appendChild(el('span', null, ' Due: ')); card.appendChild(dueInp);
      card.appendChild(el('div', 'hb-form-row', 'Expense account: ')); card.appendChild(accSel);
      card.appendChild(el('div', 'hb-form-row', 'Rate (cents): ')); card.appendChild(rateInp);
      card.appendChild(el('span', null, ' Qty: ')); card.appendChild(qtyInp);
      card.appendChild(btn); main.appendChild(card);
    });
  }
  function renderPurchasesNewPayment(main) {
    var card = el('div', 'hb-card');
    card.appendChild(el('h3', null, 'Record Bill Payment'));
    Promise.all([api('/purchases/vendors?entity=' + state.entity + '&limit=200'), api('/bank-accounts?entity=' + state.entity)]).then(function (rs) {
      var vends = rs[0].vendors, bas = rs[1].bank_accounts;
      var vSel = el('select', 'hb-input');
      vends.forEach(function (v) { var o=el('option'); o.value=v.id; o.textContent=v.name; vSel.appendChild(o); });
      var baSel = el('select', 'hb-input');
      bas.forEach(function (b) { var o=el('option'); o.value=b.id; o.textContent=b.acct_name + ' (' + b.institution + ')'; baSel.appendChild(o); });
      var dateInp = el('input', 'hb-input'); dateInp.type='date'; dateInp.value=today();
      var amtInp = el('input', 'hb-input'); amtInp.type='number';
      var btn = el('button', 'hb-btn', 'Preview payment');
      btn.onclick = function () {
        var body = { entity: state.entity, vendor_id: parseInt(vSel.value,10), amount_cents: parseInt(amtInp.value,10), bank_account_id: parseInt(baSel.value,10), date: dateInp.value, by: 'console' };
        postGeneric('/purchases/billpayment-preview', '/purchases/billpayment-post', body, function (p) { return p.preview; });
      };
      card.appendChild(el('div', 'hb-form-row', 'Vendor: ')); card.appendChild(vSel);
      card.appendChild(el('div', 'hb-form-row', 'Pay from bank: ')); card.appendChild(baSel);
      card.appendChild(el('div', 'hb-form-row', 'Date: ')); card.appendChild(dateInp);
      card.appendChild(el('div', 'hb-form-row', 'Amount (cents): ')); card.appendChild(amtInp);
      card.appendChild(btn); main.appendChild(card);
    });
  }

  // ---- reports --------------------------------------------------------------
  function renderReports(main) {
    main.innerHTML = '';
    main.appendChild(el('h2', null, 'Reports'));
    main.appendChild(el('div', 'hb-muted', 'Download any report as Excel or PDF.'));
    var grid = el('div', 'hb-kpi-row');
    [
      ['bs','Balance Sheet'],['pl','Profit & Loss'],['gl','General Ledger'],
      ['tb','Trial Balance'],['t12','Trailing 12'],['cash','Cash Statement'],
      ['ar-aging','AR Aging'],['ap-aging','AP Aging'],['checks','CHECK rows'],
      ['package','Monthly package'],['export','Export bundle'],
    ].forEach(function (r) {
      var c = el('div', 'hb-kpi hb-account-card');
      c.appendChild(el('div', 'k', r[1]));
      c.appendChild(el('div', 'hb-muted', 'Excel or PDF'));
      c.onclick = function () { state.reportChoice = r[0]; renderReportRun(main, r[0], r[1]); };
      grid.appendChild(c);
    });
    main.appendChild(grid);
    if (state.reportChoice) renderReportRun(main, state.reportChoice, state.reportChoice.toUpperCase());
  }
  function renderReportRun(main, report, label) {
    var old = document.getElementById('hb-report-out'); if (old) old.remove();
    var card = el('div', 'hb-card'); card.id = 'hb-report-out';
    card.appendChild(el('h3', null, label));
    var yearInp = el('input', 'hb-input'); yearInp.type='number'; yearInp.value = today().slice(0,4);
    var monthInp = el('input', 'hb-input'); monthInp.type='number'; monthInp.value = String(Number(today().slice(5,7)));
    var fmtSel = el('select', 'hb-input');
    ['xlsx','pdf','both'].forEach(function (f) { var o=el('option'); o.value=f; o.textContent=f; fmtSel.appendChild(o); });
    var btn = el('button', 'hb-btn', 'Run report');
    var out = el('div');
    btn.onclick = function () {
      out.innerHTML = '<div class="hb-muted">Running...</div>';
      var q = '?report=' + report + '&entity=' + state.entity + '&year=' + yearInp.value + '&month=' + monthInp.value + '&format=' + fmtSel.value;
      request(API + '/reports/run' + q, {method:'POST'}).then(function (r){ return r.json(); }).then(function (j) {
        out.innerHTML = '';
        if (j.exit !== 0) { out.appendChild(el('div', 'hb-empty', 'exit=' + j.exit + (j.stderr ? ' stderr: ' + j.stderr : ''))); return; }
        if (!j.files || !j.files.length) { out.appendChild(el('div', 'hb-muted', 'No files produced.')); return; }
        var list = el('div');
        j.files.forEach(function (f) {
          var row = el('div', 'hb-form-row');
          var a = el('a', 'hb-btn secondary'); a.href = f.download_url; a.textContent = 'Download ' + f.path.split(/[\\/]/).pop() + ' (' + (f.size/1024).toFixed(1) + ' KB)';
          a.onclick = function (e) { e.preventDefault(); download(f); };
          row.appendChild(a);
          list.appendChild(row);
        });
        out.appendChild(list);
      });
    };
    card.appendChild(el('div', 'hb-form-row', 'Year: ')); card.appendChild(yearInp);
    card.appendChild(el('span', null, ' Month: ')); card.appendChild(monthInp);
    card.appendChild(el('span', null, ' Format: ')); card.appendChild(fmtSel);
    card.appendChild(btn);
    card.appendChild(out);
    main.appendChild(card);
  }

  function download(f) {
    request(f.download_url).then(function (r) {
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return r.blob();
    }).then(function (blob) {
      var a = el('a'); a.href = URL.createObjectURL(blob); a.download = f.path.split(/[\\/]/).pop();
      a.click(); setTimeout(function () { URL.revokeObjectURL(a.href); }, 1000);
    }).catch(function (e) { showError(e.message); });
  }

  // ---- generic preview->post helper ---------------------------------------
  function postGeneric(previewPath, postPath, body, extractPreview) {
    request(API + previewPath, {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body)})
      .then(function (r){ return r.json().then(function (j){return {s:r.status, j:j};}); })
      .then(function (out) {
        if (out.s >= 400) { showError(JSON.stringify(out.j)); return; }
        showPreview(out.j, postPath, extractPreview);
      }).catch(function (e) { showError(e.message); });
  }
  function showPreview(resp, postPath, extractPreview) {
    var p = extractPreview(resp);
    var content = p.preview_lines
      ? lineTable(['Account','Qty','Rate','Amount'], p.preview_lines.map(function (l) {
          return [l.account_name, String(l.qty), money(l.rate_cents), money(l.line_amount_cents)]; }))
      : el('div', 'hb-muted', 'Review the payment below before posting.');
    if (p.total_cents !== undefined) { var wrap = el('div'); wrap.appendChild(content); wrap.appendChild(el('div', 'hb-form-row', 'Total ' + money(p.total_cents))); content = wrap; }
    approve({ title: p.doc_num ? 'Post document ' + p.doc_num : 'Post payment', phrase: p.confirm_phrase,
      reasons: p.escalation ? p.escalation_reasons : [], content: content,
      submit: function (who, phrase, token) { return request(API + postPath, gate(resp.preview_id, phrase, who, token)); },
      done: function () { showOk('Posted.'); render(); } });
  }

  // ---- bootstrap ------------------------------------------------------------
  function render() {
    if (!root) return;
    var old = document.querySelector('.hb-shell'); if (old) old.remove();
    var main = shell();
    if (state.route === 'dashboard') renderDashboard(main);
    else if (state.route === 'banking') renderBanking(main);
    else if (state.route === 'statements') renderStatements(main);
    else if (state.route === 'statement') renderStatement(main);
    else if (state.route === 'sales') renderSales(main);
    else if (state.route === 'purchases') renderPurchases(main);
    else if (state.route === 'reports') renderReports(main);
  }
  function mount(node) {
    root = node;
    root.classList.add('hb-root');
    root.appendChild(st);
    api('/entities').then(function (d) { state.entityList = d.entities; render(); })
      .catch(function (e) { if (root) root.appendChild(el('div', 'hb-empty', 'API not reachable: ' + e.message)); });
  }

  if (PLUGINS && SDK) {
    PLUGINS.register('headless_books', function HeadlessBooks() {
      var ref = SDK.React.useRef(null);
      SDK.hooks.useEffect(function () {
        var node = ref.current;
        mount(node);
        return function () { root = null; node.textContent = ''; };
      }, []);
      return SDK.React.createElement('div', { ref: ref });
    });
  } else {
    mount(document.getElementById('headless_books_root') || document.body);  // standalone page
  }
})();
