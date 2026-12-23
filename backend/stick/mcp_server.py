"""MCP server mode (row 64): a named few of his tools, offered to another
MCP client on this box.

Solus is an MCP client everywhere else (mcp.py, mcp_sdk.py). This is the other
direction, and every rule in it exists because that direction hands his tools
to a caller who is not him:

* OFF BY DEFAULT, and off means no listener at all. Nothing in this module is
  constructed unless cfg.mcp_server is on (appapi.mcp_server decides), and a
  message that reaches dispatch() with no server gets a sentence, not a
  traceback.
* LOOPBACK ONLY. bind_problem() refuses any host that is not a loopback IP
  literal, at config validation and again in McpServer itself. "localhost" is
  refused too: it is a name /etc/hosts can point anywhere.
* A NAMED ALLOWLIST. mcp_server_tools lists tool names, and a name counts only
  if it sits in one of the existing TOOLSETS groups and has a handler and a
  schema. Empty list, empty server.
* THE CHAT TURN'S OWN GATE. Every call is judged by tools.tool_allowed and
  tools.tool_offered on a context built the way a chat turn builds its own
  (chat_turn_context), so an MCP caller cannot reach a tool a chat turn could
  not. Same context, same answer.
* HIS CARD BEFORE ANY RESULT. A client session he has not approved gets an
  approval card sent to him and a refusal back; nothing runs until he taps
  yes. The card goes through the agent's own approval path (_ask_request ->
  _ask_approval), wired in appapi.mcp_server.

What it does NOT run (NOT_REMOTE, refused at load with the reason):
* tools whose approval gate lives on the chat turn's own path in agent.py
  rather than in tools.run_tool (the shell and code tiers, the mail and
  calendar send gates). This server calls tools.run_tool, so those cards
  would never be shown (AGENT_GATED);
* start_command, which has no card on any path and starts a job that outlives
  the call;
* recipe_save and recipe_run: a recipe step runs as his own saved list
  (origin internal), past the door and past the cards above, so a saved step
  naming shell or mail_send would carry another client straight to them.

Transport: JSON-RPC 2.0 over HTTP POST to /mcp, one JSON reply per request,
with an Mcp-Session-Id issued at initialize. No SSE stream, no server-to-client
requests. The protocol version and result shape are the ones our client speaks
(mcp.PROTOCOL, the content/isError pair _Client.call_tool reads).
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import secrets
from urllib.parse import urlsplit

PATH = "/mcp"
MAX_BODY = 1024 * 1024
MAX_HEADER = 16 * 1024
MAX_SESSIONS = 16
READ_TIMEOUT = 10.0

OFF_SENTENCE = ("MCP server mode is off on this box (mcp_server in config), "
                "so nothing ran and no tool is offered.")

# Tools whose approval card lives in agent.py's front path, not in run_tool.
# Run from here, they would skip that card, so they are never offered.
AGENT_GATED = frozenset({"shell", "execute_code",
                         "mail_send", "mailbox_send", "calendar_manage"})

# Every tool this server never offers, with the reason the refusal gives.
NOT_REMOTE = {name: ("its approval card lives on the chat turn's own path, "
                     "which this server does not run, so it is not offered")
              for name in AGENT_GATED}
NOT_REMOTE["start_command"] = (
    "it starts a detached command that outlives the call, with no card on "
    "any path, so it is not handed to another client")
for _name in ("recipe_save", "recipe_run"):
    NOT_REMOTE[_name] = (
        "a recipe step runs as his own saved list, past the door and past "
        "the shell, mail and calendar cards, so it is not handed to another "
        "client")


def bind_problem(host) -> str | None:
    """Why this bind address is refused, or None for a loopback literal."""
    h = str(host or "").strip().strip("[]")
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return (f"mcp_server_host {host!r} is not a loopback address: MCP "
                "server mode binds 127.0.0.1 or ::1 only, written as an "
                "address, never a name")
    if not ip.is_loopback:
        return (f"mcp_server_host {host!r} is not a loopback address: MCP "
                "server mode binds 127.0.0.1 or ::1 only, so nothing off this "
                "box can reach his tools")
    return None


def chat_turn_context(cfg, store):
    """A context shaped the way a chat turn shapes its own: the front's
    default groups, nothing disabled, the admin gate closed (agent.py sets
    the same three on the front's context before each turn)."""
    from . import tools
    ctx = tools.ToolContext(cfg, store)
    ctx.enabled_toolsets = tools.front_default_toolsets()
    ctx.disabled_toolsets = None
    ctx.front_admin_gate = True
    ctx.owner_ask = ""          # not his words: another client's request
    return ctx


def _schemas() -> dict:
    """name -> function schema, the chat turn's own first. A chat turn runs
    some tools its byte-budgeted schema leaves out (web_fetch, read_file:
    see tools.front_call_allowed), so the worker list fills the rest."""
    from . import tools
    out = {}
    for lst in (tools.FRONT_TOOLS, tools.WORKER_TOOLS, tools.google_tools(),
                tools.mailbox_tools()):
        for t in lst:
            out.setdefault(t["function"]["name"], t["function"])
    return out


def plan_allowlist(names) -> tuple[list, list]:
    """(offered names, problems) for the configured list. A name is offered
    only if it sits in an existing group, has a handler and a schema, and is
    not one whose card lives in agent.py. Whether a chat turn may run it is
    asked per call, not here (McpServer.refusal)."""
    from . import tools
    front = _schemas()
    grouped = set().union(*tools.TOOLSETS.values())
    ok, problems = [], []
    for raw in names or []:
        name = str(raw).strip()
        if not name or name in ok:
            continue
        if name in NOT_REMOTE:
            problems.append(f"{name}: {NOT_REMOTE[name]}")
        elif name not in grouped:
            problems.append(f"{name}: not in any toolset group")
        elif name not in front:
            problems.append(f"{name}: no schema to offer")
        elif name not in tools._IMPLS:
            problems.append(f"{name}: no handler outside the chat turn")
        else:
            ok.append(name)
    return ok, problems


def _clean_label(v, n=60) -> str:
    s = "".join(c if c.isprintable() else " " for c in str(v or ""))
    return " ".join(s.split())[:n] or "unnamed"


def _rpc_error(mid, code, message) -> dict:
    return {"jsonrpc": "2.0", "id": mid,
            "error": {"code": code, "message": message}}


def _rpc_result(mid, result) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def _text(text: str, is_error: bool) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


async def dispatch(server, msg, session_id=None):
    """One JSON-RPC message in, (reply or None, session id) out. With no
    server - the mode is off - every request gets the off sentence."""
    if server is None:
        mid = msg.get("id") if isinstance(msg, dict) else None
        if isinstance(msg, dict) and "id" not in msg:
            return None, None
        return _rpc_error(mid, -32000, OFF_SENTENCE), None
    return await server.handle(msg, session_id)


class McpServer:
    """The gate and the protocol. `run(name, args, ctx)` runs a tool and
    `ask(summary)` shows him a card and returns his answer; both are the
    agent's, handed in by appapi.mcp_server so this module never imports
    agent.py."""

    def __init__(self, cfg, store, run, ask, host=None, port=None):
        host = cfg.mcp_server_host if host is None else host
        why = bind_problem(host)
        if why:
            raise ValueError(why)
        self.cfg = cfg
        self.store = store
        self._run = run
        self._ask = ask
        self.host = str(host).strip().strip("[]")
        self.port = int(cfg.mcp_server_port if port is None else port)
        self.allowed, self.problems = plan_allowlist(cfg.mcp_server_tools)
        self.sessions: dict = {}
        self._server = None

    # ---- the gate ----

    def offered(self) -> list:
        """Allowlisted names a chat turn would also be offered right now."""
        from . import tools
        ctx = chat_turn_context(self.cfg, self.store)
        return [n for n in self.allowed if tools.tool_offered(n, ctx)]

    def refusal(self, name: str, ctx) -> str | None:
        """Why this call may not run, or None. Order: the list, then the
        chat turn's own predicate."""
        from . import tools
        if name not in self.allowed:
            listed = ", ".join(self.allowed) or "nothing"
            return (f"refused: {name} is not on this server's tool list "
                    f"(mcp_server_tools), so nothing ran. It offers: {listed}.")
        if not tools.tool_allowed(name, ctx):
            hit = tools.deny_reason(name)
            if hit is not None:
                why = f"tools.policy denies it ('{hit}')"
            else:
                why = (f"its toolset '{tools._toolset_of(name)}' is off for "
                       "a chat turn")
            return (f"refused: a chat turn could not run {name} either: "
                    f"{why}. Nothing ran.")
        if not tools.tool_offered(name, ctx):
            return (f"refused: a chat turn is not offered {name}, so this "
                    "server does not run it either. Nothing ran.")
        return None

    def _approval(self, sess: dict) -> str | None:
        """None when this session may run tools; otherwise the refusal, and
        the card is started once per session."""
        if sess.get("approved") is True:
            return None
        card = sess.get("card")
        if card is not None and card.done():
            # a cancelled card (shutdown, stop_all) is a no: result() would
            # raise CancelledError, which is not an Exception
            try:
                yes = (not card.cancelled()) and card.result() is True
            except Exception:          # noqa: BLE001 - a broken card is a no
                yes = False
            sess["approved"] = yes
            if yes:
                return None
        if sess.get("approved") is False:
            return ("refused: the owner did not approve this client, so "
                    "nothing runs for it in this session.")
        if card is None:
            listed = ", ".join(self.allowed) or "nothing"
            summary = (
                "An MCP client on this box wants to call your tools.\n"
                f"It calls itself: {sess['client']} (any local program can "
                "claim any name)\n"
                f"Session: {sess['tag']}\n"
                f"It could reach only: {listed}\n"
                "Approve it for this session?")
            sess["card"] = asyncio.ensure_future(self._ask(summary))
        return (f"waiting: this client ({sess['client']}) is not approved yet. "
                "An approval card went to the owner and nothing ran; call "
                "again after he approves.")

    async def call_tool(self, sess: dict, name: str, args) -> dict:
        ctx = chat_turn_context(self.cfg, self.store)
        why = self.refusal(name, ctx)
        if why is None:
            why = self._approval(sess)
        if why is not None:
            return _text(why, True)
        if not isinstance(args, dict):
            return _text(f"error: {name} needs a JSON object of arguments",
                         True)
        try:
            out = await self._run(name, args, ctx)
        except Exception as e:         # noqa: BLE001 - say why, never raise
            return _text(f"error: {name} failed ({type(e).__name__}); its "
                         "result is unknown.", True)
        from .redact import redact
        out = redact(str(out if out is not None else ""))
        return _text(out or "(no output)",
                     out.startswith(("error:", "refused:")))

    # ---- the protocol ----

    def tool_specs(self) -> list:
        from . import mcp
        by_name = _schemas()
        out = []
        for name in self.offered():
            fn = by_name.get(name) or {}
            out.append({"name": name,
                        "description": str(fn.get("description") or "")[:500],
                        "inputSchema": mcp.clean_schema(
                            fn.get("parameters"))})
        return out

    def _new_session(self, params) -> str:
        info = (params or {}).get("clientInfo") or {}
        label = _clean_label(info.get("name"))
        ver = _clean_label(info.get("version"), 20)
        if ver != "unnamed":
            label = f"{label} {ver}"
        while len(self.sessions) >= MAX_SESSIONS:
            old = next(iter(self.sessions))
            card = self.sessions.pop(old).get("card")
            if card is not None and not card.done():
                card.cancel()
        sid = secrets.token_hex(16)
        # the card shows a tag of its own, never the bearer id: with it, two
        # sessions never ask the same text, so a second one can never ride
        # the first one's card (agent._ask_approval reuses an open card for
        # an identical ask) and be approved by a tap meant for the other
        self.sessions[sid] = {"client": label, "approved": None, "card": None,
                              "tag": secrets.token_hex(3)}
        return sid

    async def handle(self, msg, session_id=None):
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" \
                or not isinstance(msg.get("method"), str):
            mid = msg.get("id") if isinstance(msg, dict) else None
            return _rpc_error(mid, -32600, "not a JSON-RPC 2.0 request"), None
        method, mid = msg["method"], msg.get("id")
        params = msg.get("params") if isinstance(msg.get("params"),
                                                 dict) else {}
        if "id" not in msg:              # a notification gets no reply
            return None, None
        if method == "initialize":
            from . import mcp, releases
            sid = self._new_session(params)
            return _rpc_result(mid, {
                "protocolVersion": mcp.PROTOCOL,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "solus",
                               "version": releases.version()}}), sid
        if method == "ping":
            return _rpc_result(mid, {}), None
        sess = self.sessions.get(session_id or "")
        if sess is None:
            return _rpc_error(mid, -32001, "no such session: send initialize "
                              "first and carry its Mcp-Session-Id"), None
        if method == "tools/list":
            return _rpc_result(mid, {"tools": self.tool_specs()}), None
        if method == "tools/call":
            name = str(params.get("name") or "")
            res = await self.call_tool(sess, name, params.get("arguments")
                                       if "arguments" in params else {})
            return _rpc_result(mid, res), None
        return _rpc_error(mid, -32601, f"method {method!r} is not offered "
                          "by this server"), None

    # ---- the listener (loopback only) ----

    async def start(self) -> None:
        self._server = await asyncio.start_server(
            self._conn, self.host, self.port)

    async def serve(self) -> None:
        """Run until cancelled. A bind that fails says so and returns: the
        server is an extension and must not take the agent down."""
        try:
            await self.start()
        except OSError as e:
            import logging
            logging.getLogger("stick.mcp_server").warning(
                "MCP server mode could not bind %s:%s (%s)", self.host,
                self.port, e)
            return
        try:
            await asyncio.Event().wait()
        finally:
            await self.stop()

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            self._server = None
        for sess in self.sessions.values():
            card = sess.get("card")
            if card is not None and not card.done():
                card.cancel()

    async def _conn(self, reader, writer) -> None:
        try:
            peer = (writer.get_extra_info("peername") or ("",))[0]
            try:
                local = ipaddress.ip_address(str(peer)).is_loopback
            except ValueError:
                local = False
            if not local:
                return await self._reply(writer, 403, {
                    "error": "refused: not a loopback peer"})
            head = await asyncio.wait_for(
                reader.readuntil(b"\r\n\r\n"), READ_TIMEOUT)
            if len(head) > MAX_HEADER:
                return await self._reply(writer, 431, {
                    "error": "headers too large"})
            lines = head.decode("latin-1").split("\r\n")
            method, target = (lines[0].split(" ") + ["", ""])[:2]
            hdrs = {}
            for ln in lines[1:]:
                if ":" in ln:
                    k, v = ln.split(":", 1)
                    hdrs[k.strip().lower()] = v.strip()
            origin = hdrs.get("origin")
            if origin and (urlsplit(origin).hostname or "") not in (
                    "127.0.0.1", "localhost", "::1"):
                # a web page in his browser is not a local client (DNS
                # rebinding): the spec says servers must check Origin
                return await self._reply(writer, 403, {
                    "error": "refused: a page from another origin"})
            if urlsplit(target).path != PATH:
                return await self._reply(writer, 404, {"error": "not found"})
            sid = hdrs.get("mcp-session-id")
            if method == "DELETE":
                self.sessions.pop(sid or "", None)
                return await self._reply(writer, 200, {"ok": True})
            if method != "POST":
                return await self._reply(writer, 405, {
                    "error": "POST JSON-RPC to /mcp; no event stream here"})
            try:
                n = int(hdrs.get("content-length", "0"))
            except ValueError:
                n = -1
            if n < 0 or n > MAX_BODY:
                return await self._reply(writer, 413, {
                    "error": "body missing or too large"})
            body = await asyncio.wait_for(reader.readexactly(n),
                                          READ_TIMEOUT)
            try:
                msg = json.loads(body.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return await self._reply(writer, 400, _rpc_error(
                    None, -32700, "not JSON"))
            out, new_sid = await self.handle(msg, sid)
            if out is None:
                return await self._reply(writer, 202, None)
            extra = f"Mcp-Session-Id: {new_sid}\r\n" if new_sid else ""
            await self._reply(writer, 200, out, extra)
        except (asyncio.TimeoutError, asyncio.IncompleteReadError,
                asyncio.LimitOverrunError, ConnectionError):
            pass
        finally:
            try:
                writer.close()
            except Exception:          # noqa: BLE001
                pass

    async def _reply(self, writer, status, obj, extra="") -> None:
        data = b"" if obj is None else json.dumps(obj).encode()
        writer.write((f"HTTP/1.1 {status} X\r\n"
                      "Content-Type: application/json\r\n"
                      f"Content-Length: {len(data)}\r\n{extra}"
                      "Connection: close\r\n\r\n").encode() + data)
        await writer.drain()
