"""The Bibo MCP server: how Hermes reaches back into Bibo.

Hermes can't POST to arbitrary URLs (its webhooks are inbound only), but it is an MCP client. This server
runs inside the relay's event loop on 127.0.0.1, behind a bearer token, and offers:
  - bibo_notify: put an update in the owner's inbox (spoken now if a Stick is connected, badge otherwise)
  - bibo_profile_brief: refresh the short brief the voice starts each conversation with
  The owner's notes are deliberately not offered: any Hermes run reads web pages, and an injected one
  could leak them into searches. Bibo has no data tools of its own to share.
"""

import hmac
import logging

import uvicorn
from mcp.server.mcpserver import MCPServer

from . import tools
from .agent import AgentHub

log = logging.getLogger("bibo.mcp")


def build(ctx: tools.ToolContext, hub: AgentHub) -> MCPServer:
    mcp = MCPServer(
        name="bibo",
        instructions=(
            "Tools of Bibo, the owner's pocket voice assistant (an M5StickS3 with a tiny speaker and a 240x135 "
            "screen). The owner speaks Polish and Bibo answers in Polish, so write anything meant to be "
            "spoken in Polish, short enough to be said out loud. Use bibo_notify to tell the owner "
            "something through Bibo. Bibo has no data tools of its own, so anything current — weather, "
            "daylight, prices, opening hours — you look up yourself."
        ),
    )

    @mcp.tool(description=(
        "Send the owner an update through Bibo. It is spoken aloud if Bibo is awake, otherwise it waits in "
        "Bibo's inbox with a badge. `summary`: one or two short spoken sentences, no markdown or URLs. "
        "`card_title` (<= 22 chars) and `card_lines` (<= 5 lines of <= 26 chars) are shown on the screen. "
        "`details_md` holds the full text. From a watch job whose condition was met, pass `watch` = the exact "
        "watch key given in that job's instructions, so it stops."
    ))
    async def bibo_notify(summary: str, card_title: str = "", card_lines: list[str] | None = None,
                         details_md: str = "", watch: str = "") -> str:
        if not hub.notify_allowed():
            log.warning("bibo_notify refused: too many updates this hour")
            return "refused: too many updates this hour"
        card = {"title": card_title, "lines": card_lines or []} if card_title or card_lines else None
        item = await hub.notify(str(summary), card, str(details_md), source="watch" if watch else "hermes")
        stopped = bool(watch) and ctx.scheduler is not None and await ctx.scheduler.watch_fired(str(watch))
        return f"queued as update {item.id}" + ("; watch stopped" if stopped else "")

    @mcp.tool(description=(
        "Replace the short brief Bibo's voice starts every conversation with: at most 800 characters of plain "
        "factual sentences about the owner (most useful facts first). Only for memory updates after a "
        "conversation, with the one-time `key` given in those instructions; any other call is refused."
    ))
    async def bibo_profile_brief(brief: str, key: str = "") -> str:
        return "brief updated" if hub.set_brief(brief, key) else "refused: missing or expired key"

    # Bibo nie wystawia Hermesowi narzędzi do danych: pogodę i światło Hermes bierze z własnego
    # wyszukiwania. Zostaje `bibo_notify` (powiedz właścicielowi) i `bibo_profile_brief` (pamięć o nim).
    return mcp


class _BearerAuth:
    """Reject any HTTP request without the shared token before it reaches the MCP app."""

    def __init__(self, app, token: str):
        self.app, self.expected = app, f"Bearer {token}".encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "lifespan"):
            return  # nothing but plain HTTP is served (no websockets)
        if scope["type"] == "http":
            auth = dict(scope.get("headers") or []).get(b"authorization", b"")
            if not hmac.compare_digest(auth, self.expected):
                await send({"type": "http.response.start", "status": 401,
                            "headers": [(b"content-type", b"text/plain")]})
                await send({"type": "http.response.body", "body": b"unauthorized"})
                return
        await self.app(scope, receive, send)


async def serve(ctx: tools.ToolContext, hub: AgentHub, host: str, port: int, token: str) -> None:
    if host == "0.0.0.0":  # noqa: S104 - sprawdzamy wlasnie ten przypadek
        log.warning("MCP na 0.0.0.0: jedyna oslona jest token. Wskaz konkretny interfejs "
                    "(np. adres mostka dockera), jesli Hermes stoi w kontenerze.")
    app = build(ctx, hub).streamable_http_app(host=host)
    config = uvicorn.Config(_BearerAuth(app, token), host=host, port=port, log_level="warning",
                            lifespan="on")
    log.info("Bibo MCP server on http://%s:%d/mcp", host, port)
    await uvicorn.Server(config).serve()
