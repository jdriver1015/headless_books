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

/* SCREENS */

const CSS = /* STYLES */ ''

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
