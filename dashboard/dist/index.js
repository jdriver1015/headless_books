/* Headless Books: the Hermes web dashboard tab. Starts the web app and links to it. */
(function () {
  'use strict';
  var API = '/api/plugins/headless_books';
  var SDK = window.__HERMES_PLUGIN_SDK__;
  var PLUGINS = window.__HERMES_PLUGINS__;
  if (!SDK || !PLUGINS) return;
  var h = SDK.React.createElement;

  function Page() {
    var state = SDK.React.useState(null), status = state[0], setStatus = state[1];
    var note = SDK.React.useState(''), message = note[0], setMessage = note[1];

    function load(path, init) {
      return SDK.authedFetch(API + path, init)
        .then(function (r) { return r.json().then(function (d) { if (!r.ok) throw new Error(d.detail || 'HTTP ' + r.status); return d; }); })
        .then(function (d) { setStatus(d); setMessage(''); })
        .catch(function (e) { setMessage(e.message); });
    }
    SDK.hooks.useEffect(function () { load('/status'); }, []);
    SDK.hooks.useEffect(function () {
      if (!status || !status.started_here || status.running) return undefined;
      var timer = setTimeout(function () { load('/status'); }, 1000);
      return function () { clearTimeout(timer); };
    }, [status]);

    var line = !status ? 'Checking…'
      : status.remote ? 'Your books are on their own server at ' + status.url + '.'
      : !status.set_up && status.running ? 'Open the app to create your login.'
      : status.running ? 'Running.' : status.started_here ? 'Starting…' : 'Not running.';
    return h('div', { style: { padding: 24, maxWidth: 620, display: 'grid', gap: 12 } },
      h('h1', null, 'Headless Books'),
      h('p', null, 'Ask Hermes to read the books or draft entries. You approve and post them in the app.'),
      h('p', null, line),
      message ? h('p', { role: 'alert' }, message) : null,
      h('div', { style: { display: 'flex', gap: 8 } },
        status && status.running
          ? h('a', { href: status.hosted ? status.path : status.url, target: '_blank', rel: 'noreferrer' }, 'Open the app')
          : h('button', { disabled: !status, onClick: function () { load('/start', { method: 'POST' }); } }, 'Start'),
        status && status.started_here ? h('button', { onClick: function () { load('/stop', { method: 'POST' }); } }, 'Stop') : null));
  }

  PLUGINS.register('headless_books', Page);
})();
