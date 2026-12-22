/* headless_books — modern accounting dashboard.
 * Plain JS, no build step. Renders against /api/plugins/headless_books/.
 * Layout: header + sidebar + main. Routes: dashboard, banking, statements, statement, sales, purchases, reports.
 * Theme: --foreground, --muted-foreground, --accent, --border, --card from the host. */
(function () {
  'use strict';
  var API = '/api/plugins/headless_books';
  var PHASE6_TOKEN_PLACEHOLDER = 'PHASE6_APPROVER_TOKEN (vault)';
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
    if (state.entity && url.indexOf('entity=') === -1 && url.indexOf('bank_account_id=') === -1) {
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
    '.hb-shell{display:grid;grid-template-columns:200px 1fr;grid-template-rows:48px 1fr;height:100%;min-height:80vh;font:13px/1.4 system-ui,var(--foreground);color:var(--foreground);background:var(--background)}',
    '.hb-header{grid-column:1/3;display:flex;align-items:center;gap:12px;padding:0 16px;border-bottom:1px solid var(--border);background:var(--card)}',
    '.hb-header h1{margin:0;font-size:14px;font-weight:600}',
    '.hb-header .hb-spacer{flex:1}',
    '.hb-header select,.hb-header input{background:var(--background);color:var(--foreground);border:1px solid var(--border);border-radius:4px;padding:4px 8px;font-size:12px}',
    '.hb-side{background:var(--card);border-right:1px solid var(--border);padding:8px 0;overflow:auto}',
    '.hb-side a{display:block;padding:8px 16px;color:var(--muted-foreground);cursor:pointer;text-decoration:none;border-left:3px solid transparent;font-size:13px}',
    '.hb-side a:hover{background:var(--background);color:var(--foreground)}',
    '.hb-side a.active{background:var(--background);color:var(--foreground);border-left-color:var(--accent);font-weight:600}',
    '.hb-main{padding:24px;overflow:auto;background:var(--background)}',
    '.hb-card{background:var(--card);border:1px solid var(--border);border-radius:8px;padding:16px;margin-bottom:16px}',
    '.hb-card h3{margin:0 0 8px 0;font-size:12px;font-weight:600;color:var(--muted-foreground);text-transform:uppercase;letter-spacing:.5px}',
    '.hb-kpi-row{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:16px;margin-bottom:16px}',
    '.hb-kpi{background:var(--card);border:1px solid var(--border);border-radius:8px;padding:14px 16px}',
    '.hb-kpi .k{font-size:11px;color:var(--muted-foreground);text-transform:uppercase;letter-spacing:.5px}',
    '.hb-kpi .v{font-size:20px;font-weight:600;margin-top:4px;font-variant-numeric:tabular-nums}',
    '.hb-table{width:100%;border-collapse:collapse;font-size:12px}',
    '.hb-table th{text-align:left;padding:8px 10px;border-bottom:1px solid var(--border);color:var(--muted-foreground);font-weight:600;font-size:11px;text-transform:uppercase;letter-spacing:.5px}',
    '.hb-table td{padding:8px 10px;border-bottom:1px solid var(--border);font-variant-numeric:tabular-nums}',
    '.hb-table tr:hover td{background:var(--background)}',
    '.hb-table td.r{text-align:right}',
    '.hb-btn{display:inline-block;background:var(--accent);color:var(--card);border:none;border-radius:5px;padding:7px 14px;font-size:12px;font-weight:600;cursor:pointer;text-decoration:none;margin:2px}',
    '.hb-btn:disabled{opacity:.5;cursor:not-allowed}',
    '.hb-btn.secondary{background:var(--background);color:var(--foreground);border:1px solid var(--border)}',
    '.hb-btn.danger{background:#c44;color:#fff}',
    '.hb-input{background:var(--background);color:var(--foreground);border:1px solid var(--border);border-radius:4px;padding:4px 8px;font-size:12px;font-family:inherit;margin:2px}',
    '.hb-input:focus{outline:2px solid var(--accent);outline-offset:-1px}',
    '.hb-banner{position:fixed;top:60px;right:16px;padding:10px 16px;border-radius:6px;font-size:13px;z-index:1000;box-shadow:0 4px 12px rgba(0,0,0,.15);max-width:400px}',
    '.hb-banner.hb-error{background:#fee;color:#c44;border:1px solid #c44}',
    '.hb-banner.hb-ok{background:#efe;color:#282;border:1px solid #282}',
    '.hb-empty{text-align:center;padding:40px;color:var(--muted-foreground);font-size:13px}',
    '.hb-pill{display:inline-block;padding:2px 8px;border-radius:10px;font-size:10px;font-weight:600;text-transform:uppercase;letter-spacing:.5px;background:var(--background);border:1px solid var(--border)}',
    '.hb-pill.ok{background:#efe;color:#282;border-color:#282}',
    '.hb-pill.warn{background:#fef3cd;color:#856404;border-color:#856404}',
    '.hb-pill.err{background:#fee;color:#c44;border-color:#c44}',
    '.hb-preview{border:2px solid var(--accent);background:var(--card);padding:16px;border-radius:8px;margin-top:16px}',
    '.hb-preview h4{margin:0 0 8px 0;color:var(--accent);font-size:12px;text-transform:uppercase;letter-spacing:.5px}',
    '.hb-account-card{cursor:pointer;transition:transform .1s,box-shadow .1s}',
    '.hb-account-card:hover{transform:translateY(-1px);box-shadow:0 4px 12px rgba(0,0,0,.08)}',
    '.hb-muted{color:var(--muted-foreground);font-size:11px}',
    '.hb-back{display:inline-block;color:var(--accent);cursor:pointer;font-size:12px;margin-bottom:12px;text-decoration:none}',
    '.hb-form-row{margin:6px 0}',
    '.hb-tabs-inline{display:flex;gap:6px;margin-bottom:16px;flex-wrap:wrap}',
  ].join('\n');

  // ---- shell ----------------------------------------------------------------
  function shell() {
    var wrap = el('div', 'hb-shell');
    var header = el('div', 'hb-header');
    header.appendChild(el('h1', null, 'Headless Books'));
    var sp = el('div', 'hb-spacer'); header.appendChild(sp);
    header.appendChild(el('label', 'hb-muted', 'Company: '));
    var sel = el('select', 'hb-input');
    state.entityList.forEach(function (e) {
      var o = el('option'); o.value = e.short_name; o.textContent = e.short_name + ' — ' + e.legal_name;
      if (e.short_name === state.entity) o.selected = true;
      sel.appendChild(o);
    });
    sel.onchange = function () { state.entity = sel.value; render(); };
    header.appendChild(sel);
    wrap.appendChild(header);

    var side = el('div', 'hb-side');
    [['dashboard','Dashboard'],['banking','Banking'],['sales','Sales'],['purchases','Purchases'],['reports','Reports']].forEach(function (r) {
      var a = el('a', state.route === r[0] ? 'active' : '', r[1]);
      a.href = '#/' + r[0];
      a.onclick = function (e) { e.preventDefault(); state.route = r[0]; state.subRoute = null; render(); };
      side.appendChild(a);
    });
    wrap.appendChild(side);

    var main = el('div', 'hb-main'); main.id = 'hb-main';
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
      main.appendChild(el('div', 'hb-muted', 'As of ' + d.as_of + ' · Cash on hand across all bank accounts'));

      var kpi = el('div', 'hb-kpi-row');
      kpi.appendChild(kpiCard('Cash on hand', d.cash_on_hand));
      kpi.appendChild(kpiCard('YTD net', d.ytd_net));
      kpi.appendChild(kpiCard('Bank accounts', String(d.bank_accounts.length)));
      main.appendChild(kpi);

      var grid = el('div');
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
      main.appendChild(el('div', 'hb-muted', 'Bank accounts for ' + state.entity));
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
    var m = document.getElementById('hb-main'); if (!m) return;
    var wrap = el('div', 'hb-preview');
    wrap.appendChild(el('h4', null, 'Import preview'));
    wrap.appendChild(el('div', null, 'Lines: ' + p.line_count + '  ·  Movement: ' + money(p.movement_cents) + '  ·  Residual: ' + p.residual_cents + ' cents'));
    if (p.residual_cents !== 0) {
      wrap.appendChild(el('div', 'hb-muted', '⚠ Residual must be 0 to import. Adjust opening/closing cents.'));
    } else {
      var ta = el('textarea', 'hb-input'); ta.placeholder=PHASE6_TOKEN_PLACEHOLDER; ta.value='';
      var btn = el('button', 'hb-btn', 'Post import');
      var cancel = el('button', 'hb-btn secondary', 'Cancel');
      cancel.onclick = function () { wrap.remove(); };
      btn.onclick = function () {
        var approver = prompt('Approver (must differ from "console"):'); if (!approver) return;
        var token = ta.value;
        request(API + '/statements/import-post', gate(p.preview_id, 'I approve importing ' + p.line_count + ' lines; residual=0 cents.', approver, token))
          .then(function (r){ return r.json().then(function (j){return {s:r.status, j:j};}); })
          .then(function (out){ if (out.s>=400) showError(JSON.stringify(out.j)); else { showOk('Imported.'); wrap.remove(); render(); }})
          .catch(function (e){ showError(e.message); });
      };
      wrap.appendChild(el('div', null, 'Approver token (if any line ≥ $10k): '));
      wrap.appendChild(ta);
      wrap.appendChild(btn); wrap.appendChild(cancel);
    }
    m.appendChild(wrap);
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
      main.appendChild(t);
    });
  }

  function renderStatement(main) {
    main.innerHTML = '';
    var back = el('a', 'hb-back', '← Back to Statements');
    back.onclick = function () { state.route = 'statements'; render(); };
    main.appendChild(back);
    main.appendChild(el('div', 'hb-muted', 'Loading…'));
    var accounts = [];
    api('/accounts').then(function (ad) { accounts = ad.accounts; });
    api('/statements/' + state.statementId + '/lines').then(function (d) {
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

      var catCard = el('div', 'hb-card');
      catCard.appendChild(el('h3', null, 'Categorize lines'));
      catCard.appendChild(el('div', 'hb-muted', 'Pick account + side. Then Preview → Post.'));
      var t = el('table', 'hb-table');
      t.innerHTML = '<tr><th>Date</th><th>Description</th><th class="r">Amount</th><th>Account</th><th>Side</th><th>Memo</th></tr>';
      d.lines.forEach(function (ln) {
        var tr = el('tr');
        tr.appendChild(el('td', null, ln.tx_date));
        tr.appendChild(el('td', null, ln.description));
        tr.appendChild(el('td', 'r', money(ln.amount_cents)));
        var accSel = el('select', 'hb-input');
        var blank = el('option'); blank.value=''; blank.textContent='— pick —'; accSel.appendChild(blank);
        accounts.forEach(function (a) {
          var o = el('option'); o.value = a.account_id; o.textContent = a.name + ' (' + a.type + ')';
          accSel.appendChild(o);
        });
        var sideSel = el('select', 'hb-input');
        [['debit','debit (use)'],['credit','credit (source)']].forEach(function (s) {
          var o = el('option'); o.value=s[0]; o.textContent=s[1]; sideSel.appendChild(o);
        });
        if (ln.amount_cents < 0) sideSel.value = 'debit';
        else sideSel.value = 'credit';
        var memoInp = el('input', 'hb-input'); memoInp.placeholder = 'memo';
        accSel.onchange = function () { state.catMap[ln.id] = { account_id: parseInt(accSel.value,10), side: sideSel.value, memo: memoInp.value }; };
        sideSel.onchange = function () { state.catMap[ln.id] = state.catMap[ln.id] || {}; state.catMap[ln.id].side = sideSel.value; };
        memoInp.oninput = function () { state.catMap[ln.id] = state.catMap[ln.id] || {}; state.catMap[ln.id].memo = memoInp.value; };
        tr.appendChild(accSel);
        tr.appendChild(sideSel);
        tr.appendChild(memoInp);
        t.appendChild(tr);
      });
      catCard.appendChild(t);
      var prevBtn = el('button', 'hb-btn', 'Preview JE');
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
    var m = document.getElementById('hb-main'); if (!m) return;
    var wrap = el('div', 'hb-preview');
    wrap.appendChild(el('h4', null, 'JE preview · doc ' + p.preview.doc_num));
    var t = el('table', 'hb-table');
    t.innerHTML = '<tr><th>Account</th><th class="r">Debit</th><th class="r">Credit</th></tr>';
    p.preview.preview_lines.forEach(function (l) {
      var tr = el('tr');
      tr.appendChild(el('td', null, l.account_name));
      tr.appendChild(el('td', 'r', l.debit));
      tr.appendChild(el('td', 'r', l.credit));
      t.appendChild(tr);
    });
    var ttr = el('tr');
    ttr.appendChild(el('td', null, 'TOTAL'));
    ttr.appendChild(el('td', 'r', money(p.preview.total_debits)));
    ttr.appendChild(el('td', 'r', money(p.preview.total_credits)));
    t.appendChild(ttr);
    wrap.appendChild(t);
    if (p.preview.escalation) {
      wrap.appendChild(el('div', null, '⚠ ESCALATION REQUIRED:'));
      p.preview.escalation_reasons.forEach(function (r) {
        wrap.appendChild(el('div', 'hb-muted', '· ' + r));
      });
    }
    wrap.appendChild(el('div', null, 'Confirm phrase (server-enforced): "' + p.preview.confirm_phrase + '"'));
    var ta = el('textarea', 'hb-input'); ta.placeholder=PHASE6_TOKEN_PLACEHOLDER; ta.value='';
    var btn = el('button', 'hb-btn', 'Post JE');
    var cancel = el('button', 'hb-btn secondary', 'Cancel');
    cancel.onclick = function () { wrap.remove(); };
    btn.onclick = function () {
      var approver = prompt('Approver:'); if (!approver) return;
      var confirm = prompt('Type exactly: ' + p.preview.confirm_phrase); if (!confirm) return;
      request(API + '/statements/categorize-post', gate(p.preview_id, confirm, approver, ta.value))
        .then(function (r){ return r.json().then(function (j){return {s:r.status, j:j};}); })
        .then(function (out){
          if (out.s >= 400) showError(JSON.stringify(out.j));
          else { showOk('Posted ' + out.j.doc_num); wrap.remove(); render(); }
        }).catch(function (e){ showError(e.message); });
    };
    wrap.appendChild(el('div', null, 'Approver token (if escalated): '));
    wrap.appendChild(ta);
    wrap.appendChild(btn); wrap.appendChild(cancel);
    m.appendChild(wrap);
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
    main.appendChild(el('div', 'hb-muted', 'AR for ' + state.entity + ' · preview->Post via ar.py'));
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
    main.appendChild(el('div', 'hb-muted', 'AP for ' + state.entity + ' · preview->Post via ar.py'));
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
    main.appendChild(el('div', 'hb-muted', 'Generates from headless_books.db GL via report.py (native reportlab/xlsx). PDF opt-in.'));
    var grid = el('div', 'hb-kpi-row');
    [
      ['bs','Balance Sheet'],['pl','Profit & Loss'],['gl','General Ledger'],
      ['tb','Trial Balance'],['t12','Trailing 12'],['cash','Cash Statement'],
      ['ar-aging','AR Aging'],['ap-aging','AP Aging'],['checks','CHECK rows'],
      ['package','Monthly package'],['export','Export bundle'],
    ].forEach(function (r) {
      var c = el('div', 'hb-kpi hb-account-card');
      c.appendChild(el('div', 'k', r[1]));
      c.appendChild(el('div', 'v', '-'));
      c.appendChild(el('div', 'hb-muted', 'report.py ' + r[0]));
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
    var m = document.getElementById('hb-main'); if (!m) return;
    var p = extractPreview(resp);
    var wrap = el('div', 'hb-preview');
    wrap.appendChild(el('h4', null, 'Preview · doc ' + (p.doc_num || '')));
    if (p.preview_lines) {
      var t = el('table', 'hb-table');
      t.innerHTML = '<tr><th>Account</th><th class="r">Qty</th><th class="r">Rate</th><th class="r">Amount</th></tr>';
      p.preview_lines.forEach(function (l) {
        var tr = el('tr');
        tr.appendChild(el('td', null, l.account_name));
        tr.appendChild(el('td', 'r', String(l.qty)));
        tr.appendChild(el('td', 'r', money(l.rate_cents)));
        tr.appendChild(el('td', 'r', money(l.line_amount_cents)));
        t.appendChild(tr);
      });
      wrap.appendChild(t);
    }
    if (p.total_cents !== undefined) wrap.appendChild(el('div', null, 'Total: ' + money(p.total_cents)));
    if (p.escalation) {
      wrap.appendChild(el('div', null, '⚠ ESCALATION REQUIRED:'));
      p.escalation_reasons.forEach(function (r) { wrap.appendChild(el('div', 'hb-muted', '· ' + r)); });
    }
    wrap.appendChild(el('div', null, 'Confirm phrase: "' + p.confirm_phrase + '"'));
    var ta = el('textarea', 'hb-input'); ta.placeholder='PHASE6_APPROVER_TOKEN (vault)'; ta.value='';
    var btn = el('button', 'hb-btn', 'Post');
    var cancel = el('button', 'hb-btn secondary', 'Cancel');
    cancel.onclick = function () { wrap.remove(); };
    btn.onclick = function () {
      var approver = prompt('Approver (not console):'); if (!approver) return;
      var confirm = prompt('Type exactly: ' + p.confirm_phrase); if (!confirm) return;
      request(API + postPath, gate(resp.preview_id, confirm, approver, ta.value)).then(function (r){ return r.json().then(function (j){return {s:r.status, j:j};}); })
        .then(function (out){
          if (out.s >= 400) showError(JSON.stringify(out.j));
          else { showOk('Posted.'); wrap.remove(); render(); }
        }).catch(function (e){ showError(e.message); });
    };
    wrap.appendChild(el('div', null, 'Approver token (if escalated): ')); wrap.appendChild(ta);
    wrap.appendChild(btn); wrap.appendChild(cancel);
    m.appendChild(wrap);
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
