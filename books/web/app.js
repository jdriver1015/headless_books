/* The Headless Books web page: gives the screens in ui.js a browser to run in. */
'use strict';
const ui = booksUI(document.getElementById('app'), {
  async request(path, body) {
    const res = await fetch('api' + path, body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Books': '1' }, body: JSON.stringify(body) });
    return { status: res.status, data: await res.json().catch(() => ({})) };
  },
  download: (path) => { location.href = 'api' + path; },
  route: () => location.hash,
  go: (route) => { location.hash = route; },
  get: (name) => localStorage.getItem(name),
  set: (name, value) => localStorage.setItem(name, value),
  server: location.origin,
  print: () => print(),
});
window.addEventListener('hashchange', ui.routed);
ui.start();
