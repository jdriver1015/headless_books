# Run the books on their own server

The app and its SQLite database run on one small machine. People sign in through a browser; a Hermes agent
reaches it with an agent key and can only read, draft and submit.

You need a Fly.io account, a domain managed in Cloudflare, and `flyctl`. Both accounts bill you, so check
current prices first. `docs/HOSTING_PLAN.md` explains the choices.

## 1. Cloudflare

1. Create a tunnel (Zero Trust, Networks, Tunnels) and copy its token.
2. Give it a public hostname such as `books.example.com` pointing at `http://localhost:8080`.
3. Add an Access application for that hostname, allowing only named people, **before** the first deploy.
4. For the agent, add a second Access application for the path `/mcp` with a service token and a
   Service Auth policy.

## 2. Fly

Edit `deploy/fly.toml` (`app`, `primary_region`, `BOOKS_HOSTS`), then from the repository root:

    fly apps create your-books-app
    fly volumes create books_data --size 1 --region dfw --app your-books-app
    fly secrets set TUNNEL_TOKEN=... --app your-books-app
    fly deploy . --config deploy/fly.toml --ha=false

Keep it to one machine: the database is one file, and a second machine would be a second set of books.

## 3. Create the books

In a shell on the machine. It asks for your password; type it there.

    fly ssh console --app your-books-app
    books init yourname --company acme --company-name "Acme LLC"

Open the site, sign in, and under **Admin** add a second person as approver and an agent user with a key.

## 4. Connect Hermes

Put these in the agent's `.env` (keys settings), not in a chat, and restart it:

    BOOKS_URL=https://books.example.com
    BOOKS_AGENT_KEY=hb_...
    BOOKS_ACCESS_CLIENT_ID=...       # the Access service token, if /mcp is behind Access
    BOOKS_ACCESS_CLIENT_SECRET=...

The plugin then keeps nothing on the agent's machine. Its Hermes Desktop tab shows the same screens through the
agent; if Access covers the whole site, its policy must let the service token reach `/api` as well as `/mcp`.
Approvers should use the site itself, so their password never passes through the agent's machine. The agent name can be
anything; the key decides who it is. Without the plugin, any MCP client can use `https://.../mcp` directly.

## Backups

Nothing runs on a schedule yet. To take one and copy it off the machine:

    fly ssh console --app your-books-app -C "books backup /data/backup-2027-01-02.db"
    fly ssh sftp get /data/backup-2027-01-02.db --app your-books-app

Restore one into a fresh machine and run `books verify` before you rely on any of this.

## Trying the image on your own computer

    docker build -f deploy/Dockerfile -t headless-books .
    docker run --rm -p 8080:8080 -e BOOKS_HOSTS=localhost -e BOOKS_BIND=0.0.0.0 -e BOOKS_SECURE_COOKIE=0 -v books_try:/data headless-books
