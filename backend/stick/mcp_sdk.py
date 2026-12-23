"""An MCP client that is the official SDK, kept inside Stick's rules.

The hand-rolled clients in `mcp.py` speak JSON-RPC themselves. They cannot do
OAuth (that is discovery, registration, PKCE and refresh) or server-initiated
elicitation (a request coming the other way, mid-call) without becoming a
second implementation of the protocol. So for a server that asks for either,
this class hands the wire to the SDK and keeps everything that makes Stick's
MCP posture what it is: the allow/deny lists, the schema allowlist, the size
cap, the untrusted wrap and the approval card all live in `McpManager` and run
in front of `list_tools` and `call_tool` exactly as before.

Nothing here is deleted: a server with neither flag keeps the hand-rolled
client, so a box that never installs the SDK behaves as it does today.
"""
from __future__ import annotations

from . import mcp_auth
from .mcp import McpError, _Client, redact


class SdkClient(_Client):
    """stdio or streamable-http through the SDK, with OAuth and elicitation."""

    def __init__(self, cfg, ask=None):
        super().__init__(cfg)
        self.ask = ask              # async (question, schema) -> answer dict
        self._stack = None
        self._session = None
        self._http = None

    async def _open(self, stack):
        from mcp import ClientSession
        elicitation = None
        if getattr(self.cfg, "elicitation", False):
            elicitation = self._on_elicit
        if self.cfg.transport == "stdio":
            from mcp import StdioServerParameters
            from mcp.client.stdio import stdio_client
            params = StdioServerParameters(
                command=self.cfg.command, args=list(self.cfg.args),
                env=dict(self.cfg.env) or None)
            read, write = await stack.enter_async_context(stdio_client(params))
        else:
            import httpx2
            from mcp.client.streamable_http import streamable_http_client
            auth = None
            if getattr(self.cfg, "oauth", False):
                auth = mcp_auth.provider(self.cfg)
            timeout = httpx2.Timeout(30.0, read=float(self.cfg.timeout or 60))
            self._http = await stack.enter_async_context(
                httpx2.AsyncClient(auth=auth, timeout=timeout))
            streams = await stack.enter_async_context(
                streamable_http_client(self.cfg.url, http_client=self._http))
            read, write = streams[0], streams[1]
        self._session = await stack.enter_async_context(
            ClientSession(read, write, elicitation_callback=elicitation))

    async def start(self):
        if not mcp_auth.lib():
            raise McpError(mcp_auth.missing_reason())
        from contextlib import AsyncExitStack
        self._stack = AsyncExitStack()
        await self._stack.__aenter__()
        try:
            await self._open(self._stack)
            res = await self._session.initialize()
        except Exception as e:                    # noqa: BLE001
            await self.close()
            raise McpError(f"could not connect: {redact(str(e))[:200]}")
        self.ready = True
        info = getattr(res, "server_info", None)
        return {"serverInfo": {"name": getattr(info, "name", ""),
                               "version": getattr(info, "version", "")}}

    async def list_tools(self) -> list:
        out, cursor = [], None
        for _ in range(5):
            page = await self._session.list_tools(
                **({"params": {"cursor": cursor}} if cursor else {}))
            for t in page.tools:
                out.append({"name": t.name,
                            "description": t.description or "",
                            "inputSchema": t.input_schema or {}})
            cursor = getattr(page, "next_cursor", None) or \
                getattr(page, "nextCursor", None)
            if not cursor or len(out) >= 200:
                break
        return out

    async def call_tool(self, name: str, arguments: dict):
        from mcp.types import ElicitRequest, ElicitResult, InputRequiredResult
        res = await self._session.call_tool(name, arguments or {},
                                            allow_input_required=True)
        # ON THE CURRENT PROTOCOL A QUESTION COMES BACK, IT DOES NOT CALL BACK
        # (SDK docs_src/mrtr/tutorial002.py): the tool returns
        # InputRequiredResult, the client answers with input_responses and the
        # call is retried. The legacy callback in _on_elicit cannot fire here,
        # so this loop is what makes elicitation reach him at all.
        rounds = 0
        while isinstance(res, InputRequiredResult):
            rounds += 1
            if rounds > 3:
                return ("the server kept asking for input and never ran the "
                        "call, so nothing was done", True)
            responses = {}
            for key, req in (res.input_requests or {}).items():
                responses[key] = await self._answer(req, ElicitRequest,
                                                    ElicitResult)
            res = await self._session.call_tool(
                name, arguments or {}, input_responses=responses,
                request_state=res.request_state, allow_input_required=True)
        parts = []
        for c in res.content or []:
            text = getattr(c, "text", None)
            parts.append(str(text) if text is not None
                         else f"[{getattr(c, 'type', 'data')} omitted]")
        return ("\n".join(parts) or "(no output)"), bool(res.is_error)

    async def _answer(self, req, ElicitRequest, ElicitResult):
        """One question from the server, put to him.

        Anything that is not a form elicitation is declined rather than
        guessed at, and no answer means decline: the server is told no, never
        given a default.
        """
        if not isinstance(req, ElicitRequest) or self.ask is None:
            return ElicitResult(action="decline")
        params = getattr(req, "params", None)
        question = str(getattr(params, "message", "") or "")
        schema = getattr(params, "requested_schema", None) or {}
        try:
            answer = await self.ask(question, schema)
        except Exception:                          # noqa: BLE001
            return ElicitResult(action="decline")
        if not answer:
            return ElicitResult(action="decline")
        return ElicitResult(action="accept", content=answer)

    async def _on_elicit(self, ctx, params):
        """A server asking him something mid-call.

        It goes to him, never to a default: an unanswered question is declined,
        and a decline tells the server no. The answer is his words.
        """
        from mcp.types import ElicitResult
        question = str(getattr(params, "message", "") or "")
        schema = getattr(params, "requestedSchema", None) or \
            getattr(params, "requested_schema", None) or {}
        if self.ask is None:
            return ElicitResult(action="decline")
        try:
            answer = await self.ask(question, schema)
        except Exception:                          # noqa: BLE001
            return ElicitResult(action="decline")
        if not answer:
            return ElicitResult(action="decline")
        return ElicitResult(action="accept", content=answer)

    async def close(self):
        self.ready = False
        stack, self._stack = self._stack, None
        self._session = None
        self._http = None
        if stack is not None:
            try:
                await stack.aclose()
            except Exception:                      # noqa: BLE001
                pass


def make(cfg, ask=None):
    """The SDK client, or a client that refuses in one sentence."""
    if not mcp_auth.lib():
        return _Missing(cfg)
    return SdkClient(cfg, ask=ask)


class _Missing(_Client):
    """A server that needs the SDK on a box without it: says which, plainly."""

    async def start(self):
        raise McpError(mcp_auth.missing_reason())

    async def list_tools(self):
        return []

    async def call_tool(self, name, arguments):
        raise McpError(mcp_auth.missing_reason())
