"""An MCP server's events arrive as hook deliveries (row 46, #148).

Hermes has this as gateway/platforms/webhook_mcp_events.py: a server that
notifies - tools changed, a resource updated, a prompt list changed - is a
sender like any other, and its notification becomes a turn through the same
webhook path rather than a second integration. The mechanism worth taking is
exactly that sameness: the event is a signed POST to /hook/<name>, it passes
the same signature, timestamp, rate limit, dedupe and coalescing as a push, and
the agent sees one turn either way.

OFF BY DEFAULT, AND OFF IS NOTHING. The bridge is wired in solus/hooks.py only
when SOLUS_HOOK_MCP is set, so with the flag unset the name is not accepted,
the mapper is not registered and POST /hook/mcp is a 404 - there is no route
that quietly answers. A notification is a stranger's text arriving by machine,
so it is wrapped as untrusted exactly like a push.

The payload shape is the one this repo can produce: an MCP notification names
its server and its method, and carries params. A sender that spells the server
differently is still one turn - the method is what the turn is about.
"""

from __future__ import annotations

import json

DEFAULT_SERVER = "an MCP server"


def mcp_event(event: str, payload: dict) -> dict | None:
    """One MCP notification as a turn, or None when there is nothing to say.

    `event` is the x-mcp-event header, `payload` the body. Either can name the
    method; a delivery that names neither is not a notification and is
    acknowledged as ignored rather than turned into an empty task."""
    if not isinstance(payload, dict):
        return None
    method = str(payload.get("method") or event or "").strip()
    if not method:
        return None
    server = str(payload.get("server") or payload.get("server_name")
                 or DEFAULT_SERVER).strip() or DEFAULT_SERVER
    params = payload.get("params")
    detail = ""
    if isinstance(params, dict) and params:
        detail = ": " + json.dumps(params, ensure_ascii=False,
                                   sort_keys=True)[:500]
    return {"text": f"MCP server {server} sent {method}{detail}",
            "source": "mcp", "event": method, "server": server,
            "params": params}
