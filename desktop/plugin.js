/**
 * Headless Books: the Hermes Desktop tab (plain ESM, loaded uncompiled, so no JSX).
 *
 * The tab starts the web app and opens it in your own browser. Signing in and approving happen there,
 * away from the agent's windows.
 */
import { ROUTES_AREA, PALETTE_AREA, SIDEBAR_NAV_AREA, host, Button } from '@hermes/plugin-sdk'
import { useState, useEffect } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const LABEL = 'Headless Books'
const ROUTE = '/headless_books'

let ctx = null

function Page() {
  const [status, setStatus] = useState(null)
  const [message, setMessage] = useState('')
  const [absent, setAbsent] = useState(false)

  const load = (path, opts) =>
    ctx.rest(path, opts)
      .then(s => { setStatus(s); setMessage(''); setAbsent(false) })
      .catch(e => {
        const text = String((e && e.message) || e)
        // A 404 means the connected agent has no Headless Books server: usually a cloud or remote one.
        if (/\b404\b/.test(text)) setAbsent(true)
        else setMessage(text)
      })

  useEffect(() => { load('/status') }, [])
  // The app takes a moment to come up after Start.
  useEffect(() => {
    if (!status || !status.started_here || status.running) return
    const timer = setTimeout(() => load('/status'), 1000)
    return () => clearTimeout(timer)
  }, [status])

  const line = absent
    ? 'The agent this window is connected to does not have Headless Books. It runs on the computer where you installed it: in Connections, switch to the local agent, then check again. If you already have, restart Hermes.'
    : !status ? 'Checking…'
    : status.remote ? 'Your books are on their own server at ' + status.url + '.'
    : status.hosted ? 'Open your books at ' + status.url + '. Sign in to this agent’s web page in that browser first.' + (status.set_up ? '' : ' The first visit creates your login.')
    : status.running ? 'Running at ' + status.url + (status.set_up ? '' : '. Open it to create your login.')
    : status.started_here ? 'Starting…' : 'Not running.'

  return jsxs('div', { style: { padding: '24px', maxWidth: '620px', display: 'grid', gap: '12px' }, children: [
    jsx('h1', { style: { fontSize: '18px', fontWeight: 600 }, children: LABEL }),
    jsx('p', { children: 'Ask Hermes to read the books or draft entries. You approve and post them in the app.' }),
    jsx('p', { style: { color: 'var(--ui-text-secondary)' }, children: line }),
    message ? jsx('p', { role: 'alert', children: message }) : null,
    jsxs('div', { style: { display: 'flex', gap: '8px', flexWrap: 'wrap' }, children: absent ? [
      jsx(Button, { onClick: () => load('/status'), children: 'Check again' })
    ] : [
      status && status.running
        ? jsx(Button, { onClick: () => ctx.os.openExternal(status.url), children: 'Open in browser' })
        : jsx(Button, { onClick: () => load('/start', { method: 'POST' }), disabled: !status, children: 'Start' }),
      status && status.started_here
        ? jsx(Button, { variant: 'ghost', onClick: () => load('/stop', { method: 'POST' }), children: 'Stop' })
        : null
    ] })
  ] })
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
          run: () => host.navigate(ROUTE)
        } },
      { id: 'nav', area: SIDEBAR_NAV_AREA, order: 60, data: { path: ROUTE, label: LABEL, codicon: 'book' } }
    ])
  }
}
