# Hosting plan

Goal: run Headless Books on its own server so a person can sign in and approve from any device,
and a cloud Hermes agent can read, draft and submit without being able to approve.

Status: the server files are written (`deploy/`) and the plugin can connect to such a server. Nothing has been
bought or deployed, and the image has not been built. The plugin can now also serve the app from a cloud Hermes agent
(see the README). This plan is for when the approvals must hold even against the agent.

## Shape

```
You (browser) ──► Cloudflare Access (company sign-in + MFA) ─┐
                                                             ├─► tunnel ─► books app ─► SQLite on a disk
Cloud Hermes ──► Cloudflare Access (service token) ──► /mcp ─┘             (agent key)
```

- **Server:** one small Fly.io machine with a persistent disk. The app and `cloudflared` run on it.
  It has no public address of its own; the tunnel is the only way in.
- **Sign-in:** Cloudflare Access sits in front of everything. People pass Access, then sign in to the
  app as they do today. This adds multi-factor sign-in without building it.
- **Agent:** Hermes connects to `https://books.<your-domain>/mcp` as a remote MCP server. It sends two
  things: an Access service token and the books agent key. The plugin can do this for it (`BOOKS_URL`,
  `BOOKS_AGENT_KEY`), or Hermes can use the endpoint directly.
- **One machine only.** The ledger is SQLite, so there is never a second copy of the app running.

The server must not be the machine the agent runs on. An agent with a shell there could change the
database directly and skip every approval.

## Why this and not the alternatives

| Option | Verdict |
|---|---|
| Fly.io + Cloudflare Access (above) | Recommended. Little to run, small cost, app barely changes. |
| A virtual machine in the company's own cloud account | Choose this if company policy says financial data stays in the company tenant. Same design; you also patch the server. |
| Plugin on the cloud agent | Works for drafting and review. The agent can touch the database, so approvals are not a hard control. |
| Private network only (VPN, Tailscale) | Safest, but only works if the cloud agent can join that network. Not checked. |

## Cost

Approximate, from web searches on 2026-12-24. Check the current price pages before buying.

- Fly.io shared-cpu-1x machine with 1 GB RAM and a 1 GB disk: about $7 a month, plus snapshots and traffic.
- Cloudflare Access: free plan covers up to 50 users.
- A domain name managed in Cloudflare, if there isn't one to use.

## Work

1. **Package the app.** Written, not yet built: `deploy/`. Settings: `BOOKS_DB` on the disk,
   `BOOKS_HOSTS=books.<your-domain>`, `BOOKS_SECURE_COOKIE=1`.
2. **Set up Access.** One policy for the app (named people only) and one for `/mcp` (service token only).
3. **Backups.** A nightly `books backup` copied off the server to separate storage, encrypted, plus disk
   snapshots. Restore one into a fresh machine before trusting it.
4. **Hardening.** Security review; an HSTS header; decide how long sessions and agent keys last
   (agent keys do not expire today); check the failed-login lockout behind the tunnel. The lockout is
   per username, so someone who reaches the login page can lock a person out for 15 minutes.
5. **Accounts.** An administrator, at least one other approver, and one agent user for Hermes.
   Passwords are typed by their owners.
6. **Prove it with practice data.** Draft from Hermes, approve in the browser, confirm the agent cannot
   approve, restore a backup, run `books verify`.

## Decisions needed

1. **Whose accounts?** Company or personal Fly.io and Cloudflare accounts, and whether IT has to approve
   putting company books there.
2. **Which domain?**
3. **Who is the second approver?** Nobody can approve their own entry.
4. **How do people pass Access?** Use the company sign-in with an authenticator. Avoid emailed one-time
   codes if any agent can read that mailbox.

## Not in scope

Moving real books. QuickBooks Online stays the system of record until 2027-01-01, and real data goes in
only after step 6 passes.

## Not yet checked

- Whether the cloud Hermes agent can reach a remote MCP server with custom headers. Hermes documents
  `headers` for MCP servers; it has not been tried on your cloud agent.
- How the app's `/mcp` host and origin checks behave behind the tunnel.
