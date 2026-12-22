/* headless_books — modern accounting dashboard.
 * Plain JS, no build step. Renders against /api/plugins/headless_books/.
 * Layout: header + sidebar + main. Routes: dashboard, banking, statements, statement, sales, purchases, reports.
 * Theme: --foreground, --muted-foreground, --accent, --border, --card from the host. */
(function () {
  'use strict';
  var API = '/api/plugins/headless_books';
  var PHASE6_TOKEN_PLACEHOLDER = 'PHASE6_APPROVER_TOKEN (vault)';
  var root = document.getElementById('headless_books_root') || document.body;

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
    return fetch(url).then(function (r) {
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return r.json();
    });
  }
  function showError(msg) {
    var b = el('div', 'hb-banner hb-error', '⚠ ' + msg);
    root.appendChild(b);
    setTimeout(function(){ b.remove(); }, 8000);
  }
  function showOk(msg) {
    var b = el('div', 'hb-banner hb-ok', '✓ ' + msg);
    root.appendChild(b);
    setTimeout(function(){ b.remove(); }, 5000);
  }

  // ---- style ---------------------------------------------------------------
  var st = el('style');
  st.textContent = [
    '.hb-shell{display:grid;grid-template-columns:200px 1fr;grid-template-rows:48px 1fr;height:100vh;font:13px/1.4 system-ui,var(--foreground);color:var(--foreground);background:var(--background)}',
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
  ].join('\n');
  root.appendChild(st);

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
      a.onclick = function (e) { e.preventDefault(); state.route = r[0]; render(); };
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
      var periodStart = el('input', 'hb-input'); periodStart.type='date'; periodStart.value='2026-09-01';
      var periodEnd = el('input', 'hb-input'); periodEnd.type='date'; periodEnd.value='2026-09-30';
      var opening = el('input', 'hb-input'); opening.placeholder='opening_cents'; opening.value='24000000';
      var closing = el('input', 'hb-input'); closing.placeholder='closing_cents'; closing.value='417255000';
      var csvArea = el('textarea', 'hb-input'); csvArea.rows=6; csvArea.style.width='100%';
      csvArea.placeholder='Date,Description,Amount\n2026-09-02,Texas DSL,-5000\n...';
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
    fetch(API + '/statements/import-preview', {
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
        fetch(API + '/statements/import-post?preview_id=' + p.preview_id + '&confirm_phrase=' + encodeURIComponent('I approve importing ' + p.line_count + ' lines; residual=0 cents.') + '&approver=' + encodeURIComponent(approver) + '&approver_token=' + encodeURIComponent(token), {method:'POST'})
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
    fetch(API + '/statements/categorize-preview', {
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
      fetch(API + '/statements/categorize-post?preview_id=' + p.preview_id + '&confirm_phrase=' + encodeURIComponent(confirm) + '&approver=' + encodeURIComponent(approver) + '&approver_token=' + encodeURIComponent(ta.value), {method:'POST'})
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
    fetch(API + '/statements/' + state.statementId + '/rec-check', {method:'POST'})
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

  // ---- sales / purchases / reports -----------------------------------------
  function renderStub(main, name) {
    main.innerHTML = '';
    main.appendChild(el('h2', null, name));
    main.appendChild(el('div', 'hb-empty',
      name + ' is on the roadmap. The data layer (ar.py / bill workflows) is already in /opt/data/ledger/ and the ' +
      'preview→Post gate is wired in this plugin. Tell Coder which screen to build next.'));
  }
  function renderReports(main) {
    main.innerHTML = '';
    main.appendChild(el('h2', null, 'Reports'));
    main.appendChild(el('div', 'hb-muted', 'Backed by report.py — generates from headless_books.db GL.'));
    var grid = el('div', 'hb-kpi-row');
    ['Balance Sheet','Profit & Loss','General Ledger','Trial Balance','Trailing 12','Cash Statement','AR Aging','AP Aging'].forEach(function (r) {
      var c = el('div', 'hb-kpi');
      c.appendChild(el('div', 'k', r));
      c.appendChild(el('div', 'v', '—'));
      c.appendChild(el('div', 'hb-muted', 'Run via report.py CLI'));
      grid.appendChild(c);
    });
    main.appendChild(grid);
  }

  // ---- bootstrap ------------------------------------------------------------
  function render() {
    var old = document.querySelector('.hb-shell'); if (old) old.remove();
    var main = shell();
    if (state.route === 'dashboard') renderDashboard(main);
    else if (state.route === 'banking') renderBanking(main);
    else if (state.route === 'statements') renderStatements(main);
    else if (state.route === 'statement') renderStatement(main);
    else if (state.route === 'sales') renderStub(main, 'Sales');
    else if (state.route === 'purchases') renderStub(main, 'Purchases');
    else if (state.route === 'reports') renderReports(main);
  }
  api('/entities').then(function (d) { state.entityList = d.entities; render(); })
    .catch(function (e) { root.appendChild(el('div', 'hb-empty', 'API not reachable: ' + e.message)); });
})();
