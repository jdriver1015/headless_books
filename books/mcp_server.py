"""The agent tools from tools.py, served over MCP and signed in by API key."""
import functools
import inspect
import os

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from . import core, tools
from .core import BooksError


def _serve(fn):
    """Add the MCP request context to a tool and sign in with its bearer token."""
    @functools.wraps(fn)
    def wrapper(*args, ctx, **kwargs):
        headers = ctx.headers
        token = (headers.get("authorization", "").removeprefix("Bearer ").strip() if headers
                 else os.environ.get("BOOKS_TOKEN", ""))
        try:
            with tools.signed_in(lambda con: core.principal(con, token, "api")):
                return fn(*args, **kwargs)
        except BooksError as exc:
            raise ToolError(str(exc))

    signature = inspect.signature(fn)
    context = inspect.Parameter("ctx", inspect.Parameter.KEYWORD_ONLY, annotation=Context)
    wrapper.__signature__ = signature.replace(parameters=[*signature.parameters.values(), context])
    wrapper.__annotations__ = {**fn.__annotations__, "ctx": Context}
    return wrapper


def build_mcp() -> MCPServer:
    mcp = MCPServer("headless-books", instructions=tools.INSTRUCTIONS)
    for fn in tools.TOOLS:
        mcp.tool()(_serve(fn))
    return mcp
