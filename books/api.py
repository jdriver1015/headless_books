"""HTTP API and static web app. Sessions are cookies; every change needs the X-Books header."""
import base64
import contextlib
import os
from pathlib import Path

from fastapi import Body, FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import core, db, export, extras, modules, qbo, reports
from .core import BooksError

try:
    from .mcp_server import build_mcp
except ImportError:  # an older MCP library, as inside Hermes: everything but /mcp still works
    build_mcp = None

WEB = Path(__file__).parent / "web"
COOKIE = "hb_session"


def hosts() -> list[str]:
    extra = [h.strip() for h in os.environ.get("BOOKS_HOSTS", "").split(",") if h.strip()]
    return ["127.0.0.1", "localhost", *extra]


def create_app(setup_agent: str | None = None):
    """setup_agent turns on the first-run screen, which creates the first person and this agent user."""
    setup_agent = setup_agent or os.environ.get("BOOKS_SETUP_AGENT")
    db.init()
    mcp = build_mcp and build_mcp()
    mcp_app = mcp and mcp_http_app(mcp)

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        async with mcp.session_manager.run() if mcp else contextlib.nullcontext():
            yield

    app = FastAPI(title="Headless Books", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts())

    @app.exception_handler(BooksError)
    async def books_error(_req, exc):
        extra = {"need_password": True} if getattr(exc, "need_password", False) else {}
        return JSONResponse({"detail": str(exc), **extra}, status_code=exc.status)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.url.path
        if path.startswith("/api/") and request.method != "GET" and request.headers.get("x-books") != "1":
            return JSONResponse({"detail": "missing X-Books header"}, status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'; base-uri 'none'"
        response.headers["Cache-Control"] = "no-store"
        return response

    def run(request: Request, fn, write=False):
        with db.session(write) as con:
            user = core.principal(con, request.cookies.get(COOKIE), "session")
            if user["tab"] and request.method != "GET":
                sent = request.headers.get("x-books-password")
                if sent:
                    try:
                        core.confirm_password(con, user, base64.b64decode(sent).decode(), "that password is wrong")
                    except BooksError as exc:
                        exc.need_password = True
                        raise
                else:
                    user["locked"] = True
            return fn(con, user)

    def scoped(request: Request, code: str, fn, write=False):
        return run(request, lambda con, user: fn(con, user, core.entity(con, code)), write)

    def done(value=None):
        return {"ok": True, "id": value} if not isinstance(value, dict) else value

    # ---- first run -----------------------------------------------------------
    def has_users(con) -> bool:
        return bool(con.execute("SELECT 1 FROM users LIMIT 1").fetchone())

    @app.get("/api/setup")
    def setup_state():
        with db.session() as con:
            return {"needed": bool(setup_agent) and not has_users(con)}

    @app.post("/api/setup")
    def first_run(body: dict = Body(...)):
        if not setup_agent:
            raise BooksError("not found", 404)
        username, password, code, name = (str(body.get(k) or "") for k in ("username", "password", "company", "company_name"))
        with db.session(True) as con:  # the write lock makes "no users yet" safe against a second request
            if has_users(con):
                raise BooksError("these books are already set up", 409)
            if username.strip().lower() == setup_agent:
                raise BooksError(f"'{setup_agent}' is the agent's name; choose another username")
            uid = core.create_user(con, None, username, username.strip(), "admin", password=password)
            actor = {"id": uid, "username": username.strip().lower(), "kind": "human", "role": "admin"}
            core.create_entity(con, actor, code, name)
            core.create_user(con, None, setup_agent, setup_agent.title(), "preparer", kind="agent")
        return {"ok": True}

    # ---- session -------------------------------------------------------------
    @app.post("/api/login")
    def login(body: dict = Body(...)):
        with db.session(True) as con:
            token, error = core.login(con, body.get("username"), body.get("password"))
        if error:
            return JSONResponse({"detail": error}, status_code=401)
        response = JSONResponse({"ok": True})
        response.set_cookie(COOKIE, token, httponly=True, samesite="strict", path="/",
                            secure=os.environ.get("BOOKS_SECURE_COOKIE") == "1")
        return response

    @app.post("/api/logout")
    def logout(request: Request):
        token = request.cookies.get(COOKIE)
        if token:
            with db.session(True) as con:
                con.execute("DELETE FROM tokens WHERE hash=? AND kind='session'", (core._token_hash(token),))
        response = JSONResponse({"ok": True})
        response.delete_cookie(COOKIE, path="/")
        return response

    @app.get("/api/me")
    def me(request: Request):
        return run(request, lambda con, user: {
            "user": user, "today": core.today(), "subtypes": core.SUBTYPES,
            "reports": [{"name": k, "title": v, "params": reports.NEEDS[k]} for k, v in reports.NAMES.items()],
            "entities": [dict(r) for r in con.execute("SELECT * FROM entities ORDER BY name")]})

    # ---- dashboard and accounts ---------------------------------------------
    @app.get("/api/e/{code}/dashboard")
    def dashboard(code: str, request: Request):
        def fn(con, user, ent):
            today = core.today()
            pl = reports.income_statement(con, ent, today[:4] + "-01-01", today)
            banks = modules.bank_accounts(con, ent)
            counts = {r[0]: r[1] for r in con.execute(
                "SELECT status, COUNT(*) FROM entries WHERE entity_id=? GROUP BY status", (ent["id"],))}
            open_ = lambda kind: modules.documents(con, ent, kind, open_only=True)
            invoices, bills = open_("invoice"), open_("bill")
            return {
                "banks": banks, "cash_cents": sum(b["balance_cents"] for b in banks),
                "net_income_cents": next(r["v0"] for r in pl["rows"] if r["name"] == "Net income"),
                "ar_cents": sum(d["balance_cents"] for d in invoices), "ar_count": len(invoices),
                "ap_cents": sum(d["balance_cents"] for d in bills), "ap_count": len(bills),
                "overdue_bills": sum(d["due_date"] < today for d in bills),
                "pending": counts.get("pending", 0), "drafts": counts.get("draft", 0),
                "unreconciled": sum(not s["reconciled_at"] for s in modules.statements(con, ent)),
                "closed_through": core.closed_through(con, ent["id"]),
                "recent": [e for e in core.list_entries(con, ent, "posted", 8)],
            }
        return scoped(request, code, fn)

    @app.get("/api/e/{code}/accounts")
    def accounts(code: str, request: Request):
        def fn(con, user, ent):
            bal = reports._balances(con, ent)
            return [{**a, "balance_cents": bal.get(a["id"], 0)} for a in reports._accounts(con, ent)]
        return scoped(request, code, fn)

    @app.post("/api/e/{code}/accounts")
    def add_account(code: str, request: Request, body: dict = Body(...)):
        return scoped(request, code, lambda con, user, ent: done(core.create_account(
            con, user, ent, body.get("number"), body.get("name"), body.get("type"), body.get("subtype"))), True)

    @app.post("/api/e/{code}/accounts/{number}/active")
    def account_active(code: str, number: str, request: Request, body: dict = Body(...)):
        return scoped(request, code, lambda con, user, ent: done(
            core.set_account_active(con, user, ent, number, body.get("active"))), True)

    # ---- journal entries -----------------------------------------------------
    @app.get("/api/e/{code}/entries")
    def entries(code: str, request: Request, status: str = ""):
        return scoped(request, code, lambda con, user, ent: core.list_entries(con, ent, status or None))

    @app.post("/api/e/{code}/entries")
    def add_entry(code: str, request: Request, body: dict = Body(...)):
        return scoped(request, code, lambda con, user, ent: done(core.create_entry(
            con, user, ent, body.get("date"), body.get("memo"), body.get("lines"), payee=body.get("payee", ""),
            entry_type="opening" if body.get("opening") else "journal", submit=bool(body.get("submit")),
            reverse_on=body.get("reverse_on") or None)), True)

    def owned(con, ent, entry_id):
        if core.entry_row(con, entry_id)["entity_id"] != ent["id"]:
            raise BooksError("unknown entry", 404)
        return entry_id

    @app.get("/api/e/{code}/entries/{entry_id}")
    def entry(code: str, entry_id: int, request: Request):
        return scoped(request, code, lambda con, user, ent: core.get_entry(con, user, owned(con, ent, entry_id)))

    @app.post("/api/e/{code}/entries/{entry_id}/{action}")
    def act(code: str, entry_id: int, action: str, request: Request, body: dict = Body(default={})):
        def fn(con, user, ent):
            eid = owned(con, ent, entry_id)
            if action == "submit":
                core.submit_entry(con, user, eid)
            elif action == "approve":
                return {"status": core.approve_entry(con, user, eid, body.get("confirm"), body.get("password"))}
            elif action == "reject":
                core.reject_entry(con, user, eid, body.get("reason"))
            elif action == "void":
                core.void_entry(con, user, eid)
            elif action == "reverse":
                return done(core.reverse_entry(con, user, eid, body.get("date"), body.get("reason")))
            else:
                raise BooksError("unknown action", 404)
            return done(eid)
        return scoped(request, code, fn, True)

    # ---- sales and purchases -------------------------------------------------
    @app.get("/api/e/{code}/parties")
    def parties(code: str, kind: str, request: Request):
        return scoped(request, code, lambda con, user, ent: modules.list_parties(con, ent, kind))

    @app.post("/api/e/{code}/parties")
    def add_party(code: str, request: Request, body: dict = Body(...)):
        return scoped(request, code, lambda con, user, ent: done(modules.create_party(
            con, user, ent, body.get("kind"), body.get("name"), body.get("email", ""))), True)

    @app.get("/api/e/{code}/documents")
    def docs(code: str, kind: str, request: Request):
        return scoped(request, code, lambda con, user, ent: modules.documents(con, ent, kind))

    @app.post("/api/e/{code}/documents")
    def add_doc(code: str, request: Request, body: dict = Body(...)):
        return scoped(request, code, lambda con, user, ent: done(modules.create_document(
            con, user, ent, body.get("kind"), body.get("party"), body.get("date"), body.get("due_date"),
            body.get("lines"), body.get("number", ""), body.get("memo", ""))), True)

    @app.post("/api/e/{code}/payments")
    def add_payment(code: str, request: Request, body: dict = Body(...)):
        return scoped(request, code, lambda con, user, ent: done(modules.record_payment(
            con, user, ent, body.get("kind"), body.get("document_id"), body.get("date"), body.get("amount"),
            body.get("bank_account"), body.get("number", ""))), True)

    # ---- banking -------------------------------------------------------------
    @app.get("/api/e/{code}/banking")
    def banking(code: str, request: Request):
        return scoped(request, code, lambda con, user, ent: {
            "accounts": modules.bank_accounts(con, ent), "statements": modules.statements(con, ent)})

    @app.post("/api/e/{code}/bank-accounts")
    def add_bank(code: str, request: Request, body: dict = Body(...)):
        return scoped(request, code, lambda con, user, ent: done(modules.add_bank_account(
            con, user, ent, body.get("account"), body.get("institution"), body.get("mask", ""))), True)

    @app.post("/api/e/{code}/statements")
    def add_statement(code: str, request: Request, body: dict = Body(...)):
        return scoped(request, code, lambda con, user, ent: done(modules.import_statement(
            con, user, ent, body.get("bank_account_id"), body.get("period_start"), body.get("period_end"),
            body.get("opening"), body.get("closing"), body.get("csv"))), True)

    @app.get("/api/e/{code}/statements/{statement_id}")
    def statement(code: str, statement_id: int, request: Request):
        return scoped(request, code, lambda con, user, ent: modules.reconciliation(con, ent, statement_id))

    @app.post("/api/e/{code}/statements/{statement_id}/close")
    def close_statement(code: str, statement_id: int, request: Request):
        return scoped(request, code, lambda con, user, ent: done(
            modules.close_reconciliation(con, user, ent, statement_id)), True)

    @app.post("/api/e/{code}/statements/{statement_id}/delete")
    def remove_statement(code: str, statement_id: int, request: Request):
        return scoped(request, code, lambda con, user, ent: done(
            modules.delete_statement(con, user, ent, statement_id)), True)

    @app.post("/api/e/{code}/statement-lines/{line_id}/{action}")
    def line_action(code: str, line_id: int, action: str, request: Request, body: dict = Body(default={})):
        def fn(con, user, ent):
            if action == "categorize":
                return done(modules.categorize_line(con, user, ent, line_id, body.get("account"), body.get("memo", "")))
            if action == "match":
                return done(modules.match_line(con, user, ent, line_id, body.get("entry_id")))
            raise BooksError("unknown action", 404)
        return scoped(request, code, fn, True)

    # ---- reports and close ---------------------------------------------------
    @app.get("/api/e/{code}/reports/{name}")
    def report(code: str, name: str, request: Request, format: str = "json"):
        data = scoped(request, code, lambda con, user, ent: reports.run(con, ent, name, dict(request.query_params)))
        if format == "json":
            return data
        if format not in export.FORMATS:
            raise BooksError("format must be json, csv, xlsx or pdf")
        render, media = export.FORMATS[format]
        stem = f"{code}-{name}-{core.today()}"
        return Response(render(data), media_type=media,
                        headers={"Content-Disposition": f'attachment; filename="{stem}.{format}"'})

    @app.get("/api/e/{code}/periods")
    def periods(code: str, request: Request):
        return scoped(request, code, lambda con, user, ent: [dict(r) for r in con.execute(
            "SELECT p.month, p.closed_at, u.name AS closed_by FROM periods p JOIN users u ON u.id=p.closed_by"
            " WHERE entity_id=? ORDER BY month DESC", (ent["id"],))])

    @app.post("/api/e/{code}/periods/{action}")
    def period(code: str, action: str, request: Request, body: dict = Body(...)):
        def fn(con, user, ent):
            if action == "close":
                return done(core.close_period(con, user, ent, body.get("month")))
            if action == "reopen":
                return done(core.reopen_period(con, user, ent, body.get("month"), body.get("reason")))
            raise BooksError("unknown action", 404)
        return scoped(request, code, fn, True)

    # ---- recurring, files, budgets, credits, rules ---------------------------
    @app.get("/api/e/{code}/schedules")
    def schedules(code: str, request: Request):
        return scoped(request, code, lambda con, user, ent: extras.schedules(con, ent))

    @app.post("/api/e/{code}/schedules")
    def add_schedule(code: str, request: Request, body: dict = Body(...)):
        return scoped(request, code, lambda con, user, ent: done(extras.create_schedule(
            con, user, ent, body.get("name"), body.get("memo"), body.get("lines"), body.get("frequency"),
            body.get("start_date"), body.get("end_date", ""), body.get("payee", ""), body.get("reverse"))), True)

    @app.post("/api/e/{code}/schedules/run")
    def run_schedules(code: str, request: Request, body: dict = Body(default={})):
        return scoped(request, code, lambda con, user, ent: extras.run_due(con, user, ent), True)

    @app.post("/api/e/{code}/schedules/{schedule_id}/stop")
    def stop_schedule(code: str, schedule_id: int, request: Request, body: dict = Body(default={})):
        return scoped(request, code, lambda con, user, ent: done(
            extras.stop_schedule(con, user, ent, schedule_id)), True)

    @app.post("/api/e/{code}/entries/{entry_id}/files/add")
    def add_file(code: str, entry_id: int, request: Request, body: dict = Body(...)):
        return scoped(request, code, lambda con, user, ent: done(extras.attach(
            con, user, ent, entry_id, body.get("name"), body.get("data"))), True)

    @app.get("/api/e/{code}/files/{file_id}")
    def get_file(code: str, file_id: int, request: Request):
        name, data = scoped(request, code, lambda con, user, ent: extras.download(con, ent, file_id))
        return Response(data, media_type="application/octet-stream",
                        headers={"Content-Disposition": f'attachment; filename="{name.encode("ascii", "replace").decode()}"'})

    @app.post("/api/e/{code}/files/{file_id}/remove")
    def remove_file(code: str, file_id: int, request: Request, body: dict = Body(default={})):
        return scoped(request, code, lambda con, user, ent: done(extras.detach(con, user, ent, file_id)), True)

    @app.post("/api/e/{code}/budget")
    def budget(code: str, request: Request, body: dict = Body(...)):
        return scoped(request, code, lambda con, user, ent: done(extras.set_budget(
            con, user, ent, body.get("year"), body.get("csv"))), True)

    @app.post("/api/e/{code}/credits")
    def add_credit(code: str, request: Request, body: dict = Body(...)):
        return scoped(request, code, lambda con, user, ent: done(extras.create_credit(
            con, user, ent, body.get("kind"), body.get("document_id"), body.get("date"), body.get("amount"),
            body.get("account"), body.get("memo", ""))), True)

    @app.get("/api/e/{code}/rules")
    def rules(code: str, request: Request):
        return scoped(request, code, lambda con, user, ent: extras.rules(con, ent))

    @app.post("/api/e/{code}/rules")
    def add_rule(code: str, request: Request, body: dict = Body(...)):
        return scoped(request, code, lambda con, user, ent: done(extras.add_rule(
            con, user, ent, body.get("contains"), body.get("account"), body.get("memo", ""))), True)

    @app.post("/api/e/{code}/rules/{rule_id}/delete")
    def drop_rule(code: str, rule_id: int, request: Request, body: dict = Body(default={})):
        return scoped(request, code, lambda con, user, ent: done(extras.delete_rule(con, user, ent, rule_id)), True)

    @app.post("/api/e/{code}/statements/{statement_id}/apply-rules")
    def apply_rules(code: str, statement_id: int, request: Request, body: dict = Body(default={})):
        return scoped(request, code, lambda con, user, ent: extras.apply_rules(con, user, ent, statement_id), True)

    # ---- QuickBooks import ---------------------------------------------------
    @app.get("/api/e/{code}/imports")
    def imports(code: str, request: Request):
        def fn(con, user, ent):
            core.require(user, "approver")
            return qbo.batches(con, ent, user)
        return scoped(request, code, fn)

    @app.post("/api/e/{code}/imports")
    def add_import(code: str, request: Request, body: dict = Body(...)):
        """preview=true runs the whole import and then throws it away."""
        class Preview(Exception):
            pass

        def fn(con, user, ent):
            result = qbo.run_import(con, user, ent, body.get("as_of"), body.get("files"))
            if body.get("preview"):
                raise Preview(result)
            return result
        try:
            return scoped(request, code, fn, True)
        except Preview as preview:
            return preview.args[0]

    @app.post("/api/e/{code}/imports/{batch_id}/{action}")
    def decide_import(code: str, batch_id: int, action: str, request: Request, body: dict = Body(...)):
        def fn(con, user, ent):
            if action == "approve":
                return {"status": qbo.approve_batch(con, user, ent, batch_id, body.get("confirm"), body.get("password"))}
            if action == "reject":
                return done(qbo.reject_batch(con, user, ent, batch_id, body.get("reason")))
            raise BooksError("unknown action", 404)
        return scoped(request, code, fn, True)

    # ---- administration ------------------------------------------------------
    @app.get("/api/users")
    def users(request: Request):
        def fn(con, user):
            core.require(user, "admin")
            return {
                "users": [dict(r) for r in con.execute(
                    "SELECT id,username,name,kind,role,limit_cents,active FROM users ORDER BY username")],
                "keys": [dict(r) for r in con.execute(
                    "SELECT substr(t.hash,1,12) AS id, t.label, t.created_at, u.username FROM tokens t"
                    " JOIN users u ON u.id=t.user_id WHERE t.kind='api' ORDER BY t.created_at DESC")]}
        return run(request, fn)

    @app.post("/api/users")
    def add_user(request: Request, body: dict = Body(...)):
        return run(request, lambda con, user: done(core.create_user(
            con, user, body.get("username"), body.get("name"), body.get("role"), body.get("kind", "human"),
            body.get("password"), body.get("limit"))), True)

    @app.post("/api/users/{user_id}")
    def edit_user(user_id: int, request: Request, body: dict = Body(...)):
        return run(request, lambda con, user: done(core.update_user(
            con, user, user_id, body.get("role"), body.get("limit"), body.get("active"), body.get("password"))), True)

    @app.post("/api/users/{user_id}/keys")
    def add_key(user_id: int, request: Request, body: dict = Body(default={})):
        def fn(con, user):
            core.require(user, "admin")
            target = con.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
            if not target or target["kind"] != "agent":
                raise BooksError("API keys are for agent users only")
            key = core.issue_token(con, user_id, "api", str(body.get("label") or "mcp")[:60])
            con.execute("INSERT OR IGNORE INTO agent_owners VALUES(?,?)", (user_id, user["id"]))
            core.audit(con, user, None, "key.create", f"user:{target['username']}")
            return {"key": key}
        return run(request, fn, True)

    @app.post("/api/keys/{key_id}/revoke")
    def revoke_key(key_id: str, request: Request):
        def fn(con, user):
            core.require(user, "admin")
            if len(key_id) != 12 or not con.execute(
                    "DELETE FROM tokens WHERE kind='api' AND substr(hash,1,12)=?", (key_id,)).rowcount:
                raise BooksError("unknown key", 404)
            core.audit(con, user, None, "key.revoke", f"key:{key_id}")
            return done()
        return run(request, fn, True)

    @app.post("/api/entities")
    def add_entity(request: Request, body: dict = Body(...)):
        return run(request, lambda con, user: done(core.create_entity(
            con, user, body.get("code"), body.get("name"))), True)

    @app.post("/api/e/{code}/thresholds")
    def thresholds(code: str, request: Request, body: dict = Body(...)):
        return scoped(request, code, lambda con, user, ent: done(core.set_thresholds(
            con, user, ent, body.get("review"), body.get("dual"))), True)

    # ---- static --------------------------------------------------------------
    @app.get("/")
    def index():
        return FileResponse(WEB / "index.html")

    @app.get("/static/{name}")
    def static(name: str):
        if name not in ("app.js", "ui.js", "style.css"):
            raise BooksError("not found", 404)
        return FileResponse(WEB / name)

    async def root(scope, receive, send):
        """/mcp goes to the MCP server (bearer key required); everything else to the web app."""
        if scope["type"] == "http" and scope["method"] == "POST":
            sent = dict(scope["headers"]).get(b"content-length", b"")
            limit = 10_000 if scope["path"] in ("/api/login", "/api/setup") else 60_000_000
            if not sent.isdigit() or int(sent) > limit:
                await JSONResponse({"detail": "the request is too large or has no length"},
                                   status_code=413)(scope, receive, send)
                return
        if scope["type"] == "http" and scope["path"].rstrip("/") == "/mcp":
            headers = {k.decode().lower(): v.decode("latin-1") for k, v in scope["headers"]}
            try:
                with db.session() as con:
                    core.principal(con, headers.get("authorization", "").removeprefix("Bearer ").strip(), "api")
            except BooksError:
                await JSONResponse({"detail": "a valid API key is required"}, status_code=401,
                                   headers={"WWW-Authenticate": "Bearer"})(scope, receive, send)
                return
            await mcp_app({**scope, "path": "/mcp"}, receive, send)
            return
        await app(scope, receive, send)

    return root


def mcp_http_app(mcp):
    from mcp.server.transport_security import TransportSecuritySettings
    names = hosts()
    return mcp.streamable_http_app(
        stateless_http=True, json_response=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[h for n in names for h in (n, f"{n}:*")],
            allowed_origins=[f"{s}://{n}{p}" for n in names for s in ("http", "https") for p in ("", ":*")]))
