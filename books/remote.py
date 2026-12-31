"""Sends the Hermes plugin's tool calls to a Headless Books server running somewhere else.

Set BOOKS_URL and BOOKS_AGENT_KEY and nothing is kept on this machine: the calls go to the server's MCP
endpoint, which only offers reading, drafting and submitting. Standard library only, as inside Hermes.
"""
import json
import os
import urllib.error
import urllib.request
from urllib.parse import urlsplit

LOCAL = ("127.0.0.1", "localhost", "::1")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # following one would hand the agent key to wherever it points


_open = urllib.request.build_opener(_NoRedirect).open


def url() -> str:
    """The server's address, or "" when the books are on this machine."""
    return os.environ.get("BOOKS_URL", "").strip().rstrip("/").removesuffix("/mcp")


def server() -> tuple[str, dict]:
    """The server's address, checked, and the headers that get a request as far as it."""
    base = url()
    parts = urlsplit(base)
    if parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in LOCAL):
        raise RuntimeError("BOOKS_URL must start with https://")
    headers = {"User-Agent": "headless-books-plugin"}
    # A Cloudflare Access service token, for a server that sits behind Access.
    client, secret = os.environ.get("BOOKS_ACCESS_CLIENT_ID"), os.environ.get("BOOKS_ACCESS_CLIENT_SECRET")
    if client and secret:
        headers.update({"CF-Access-Client-Id": client, "CF-Access-Client-Secret": secret})
    return base, headers


def call(tool: str, args: dict):
    base, headers = server()
    key = os.environ.get("BOOKS_AGENT_KEY", "").strip()
    if not key:
        raise RuntimeError("BOOKS_URL is set but BOOKS_AGENT_KEY is not. A person creates an agent and its key "
                           "under Admin in the Headless Books web app.")
    headers |= {"Authorization": "Bearer " + key, "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream"}
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}}
    request = urllib.request.Request(base + "/mcp", json.dumps(body).encode(), headers, method="POST")
    try:
        with _open(request, timeout=60) as response:
            reply = json.load(response)
    except urllib.error.HTTPError as exc:
        why = {401: "it refused the agent key", 403: "access was refused"}.get(exc.code, f"HTTP {exc.code}")
        if 300 <= exc.code < 400:
            why = "it redirected, probably to a sign-in page: check the Access service token"
        raise RuntimeError(f"The books server did not take the request: {why}.") from None
    except (urllib.error.URLError, TimeoutError) as exc:
        raise RuntimeError(f"Could not reach the books server at {base}: {getattr(exc, 'reason', exc)}. "
                           "If this was a change, check whether it arrived before trying again.") from None
    except ValueError:
        raise RuntimeError(f"{base} did not answer like a books server.") from None
    if "error" in reply:
        raise RuntimeError(reply["error"].get("message", "the books server reported an error"))
    result = reply["result"]
    text = "\n".join(c.get("text", "") for c in result.get("content", []))
    if result.get("isError"):
        raise RuntimeError(text)
    if "structuredContent" in result:
        return result["structuredContent"]
    return json.loads(text)
