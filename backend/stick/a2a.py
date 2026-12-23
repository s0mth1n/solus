"""Agent-to-agent requests (row 79): the minimum honest version, OFF by default.

A2A and ACP are published shapes for one agent asking another to do work on
someone's behalf. Stick has one owner and one agent, so this was set aside;
the owner said build the minimum anyway. What is here is that minimum and
nothing past it:

- A PEER ALLOWLIST KEYED ON A PINNED IDENTITY. A peer is known the way an MCP
  server is (stick/mcp_auth.py): by a name the owner gave it and a credential
  bound to that name. The box never keeps the credential, only its pin (the
  sha256, `mcp_auth.pin_of`), the same hash-pin idea McpManager uses for an
  approved mcp.json. Config: `a2a.peers: [{name, pin}]`.
- AN ENVELOPE that names the requesting peer, the task, and the tools it asks
  to use: `{"peer", "task": {"id", "goal"}, "tools": [{"name", "args"}]}`.
- REFUSAL BY DEFAULT. Identity is checked from the headers alone, before the
  body is parsed into anything; an unpinned peer never reaches the parser.
- THE SAME POLICY GATE A CHAT TURN PASSES. Every tool a peer names goes
  through `tools.tool_allowed` with the context a front turn builds (the
  front's default groups, the owner's deny list first), and then through
  `tools.tool_offered`, the door run_tool reads for a model's call (the
  admin block, the shell switch, worker-only tools). Anything that is not
  on the small read-only list below is treated as mutating and waits for an
  approval card addressed to the owner; nothing runs until he says yes.
- A REFUSAL THAT NAMES ITS REASON, with a kind: "policy" (the owner's rules
  said no) or "fault" (the request itself was broken), so a peer's operator
  can tell the two apart.

What is NOT here, on purpose: discovery, a published capability card,
streaming, push notifications, a persisted task store (tasks live in memory
and a restart forgets them), and any outbound call to a peer. Stick only
answers; it never asks another agent for anything.

With the flag off (the default) `build` returns None, nothing is constructed,
and appapi answers the path with the owner's own token check like any other
unknown route.
"""
from __future__ import annotations

import json
import secrets as _secrets

from . import mcp_auth
from . import tools

PATH = "/a2a"
MAX_BODY = 64 * 1024
MAX_CALLS = 8
MAX_RESULT = 4000

# The only tools a peer may run without his card: they read nothing of his
# and change nothing. Everything else counts as mutating (fail closed): a
# list of what is safe can only be too short, a list of what is dangerous
# can be too short the other way.
READ_ONLY = frozenset({"convert", "date_math", "weather"})

POLICY, FAULT = "policy", "fault"


class Refusal(Exception):
    """A request we will not serve, with the kind and the reason said."""

    def __init__(self, kind: str, reason: str, status: int = 403):
        super().__init__(reason)
        self.kind = kind
        self.reason = reason
        self.status = status


def refusal(kind: str, reason: str, task_id=None) -> dict:
    return {"ok": False, "state": "refused", "task": task_id,
            "refusal": {"kind": kind, "reason": reason}}


def load_peers(entries) -> dict:
    """name -> pin, from config. An entry without a name or with a pin that
    is not a sha256 hex digest is dropped: a malformed pin must never read as
    'any key matches'."""
    out = {}
    for e in entries or []:
        if not isinstance(e, dict):
            continue
        name = str(e.get("name") or "").strip()
        pin = str(e.get("pin") or "").strip().lower()
        if name and len(pin) == 64 and all(c in "0123456789abcdef"
                                           for c in pin):
            out[name] = pin
    return out


def chat_turn_ctx(cfg, store, peer: str):
    """The context a front chat turn hands tools.tool_allowed: a fresh
    ToolContext with the front's default groups and the admin block closed
    (agent.py builds the same thing for a front call). owner_ask stays empty
    on purpose: a peer's words are never his."""
    ctx = tools.ToolContext(cfg, store)
    ctx.owner_ask = ""
    ctx.enabled_toolsets = tools.front_default_toolsets()
    ctx.disabled_toolsets = None
    ctx.front_admin_gate = True
    ctx.a2a_peer = peer
    return ctx


def parse_envelope(body: bytes) -> dict:
    """The envelope, checked. Raises a fault refusal on anything malformed.
    Only ever called after the peer's identity has been accepted."""
    if len(body or b"") > MAX_BODY:
        raise Refusal(FAULT, "the envelope is larger than this agent takes",
                      413)
    try:
        obj = json.loads((body or b"").decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        raise Refusal(FAULT, "the envelope is not valid JSON", 400)
    if not isinstance(obj, dict):
        raise Refusal(FAULT, "the envelope must be a JSON object", 400)
    peer = obj.get("peer")
    task = obj.get("task")
    calls = obj.get("tools")
    if not isinstance(peer, str) or not peer:
        raise Refusal(FAULT, "the envelope does not name the requesting "
                      "peer", 400)
    if not isinstance(task, dict) or not isinstance(task.get("id"), str) \
            or not task.get("id") or len(task["id"]) > 100:
        raise Refusal(FAULT, "the envelope does not name the task (task.id)",
                      400)
    goal = task.get("goal", "")
    if not isinstance(goal, str) or len(goal) > 2000:
        raise Refusal(FAULT, "task.goal must be text up to 2000 characters",
                      400)
    if not isinstance(calls, list) or not calls:
        raise Refusal(FAULT, "the envelope names no tools to use", 400)
    if len(calls) > MAX_CALLS:
        raise Refusal(FAULT, f"at most {MAX_CALLS} tool calls per task", 400)
    clean = []
    for c in calls:
        if not isinstance(c, dict) or not isinstance(c.get("name"), str) \
                or not c["name"]:
            raise Refusal(FAULT, "every tool needs a name", 400)
        args = c.get("args", {})
        if not isinstance(args, dict):
            raise Refusal(FAULT, f"args for {c['name']} must be an object",
                          400)
        clean.append({"name": c["name"], "args": args})
    return {"peer": peer, "task_id": task["id"], "goal": goal,
            "tools": clean}


def build(cfg, store, emit=None, app=None, runner=None):
    """The gateway, or None when the flag is off (the default). Off means
    nothing here is constructed and nothing is offered."""
    if not getattr(cfg, "a2a_enabled", False):
        return None
    card = None
    if emit is not None:
        def card(aid: str, summary: str) -> None:
            emit("approval", text=summary,
                 approval={"id": aid, "summary": summary, "risk": "high"})
    if runner is None:
        async def runner(name, args, ctx):
            return await tools.run_tool(name, args, ctx, app=app,
                                        origin="model")
    return Gateway(cfg, store, load_peers(getattr(cfg, "a2a_peers", [])),
                   card=card, runner=runner)


class Gateway:
    """Pinned peers in, one task per envelope, the owner's card in between."""

    def __init__(self, cfg, store, peers: dict, card=None, runner=None):
        self.cfg = cfg
        self.store = store
        self.path = PATH
        self.peers = dict(peers or {})
        self.card = card
        self.runner = runner
        self.tasks: dict = {}       # (peer, task_id) -> record
        self.cards: dict = {}       # approval id -> (peer, task_id)

    # ---- identity: headers only, never the body ----

    def _identify(self, headers) -> str:
        if not self.peers:
            raise Refusal(POLICY, "no peer is pinned on this agent, so every "
                          "request is refused")
        name = str(headers.get("x-a2a-peer") or "").strip()
        auth = str(headers.get("authorization") or "")
        key = auth[7:].strip() if auth[:7].lower() == "bearer " else ""
        pin = self.peers.get(name)
        if not name or not key or pin is None \
                or not mcp_auth.pin_matches(pin, key):
            raise Refusal(POLICY, "this peer is not pinned here: the name is "
                          "unknown or its key does not match the pin")
        return name

    # ---- the lifecycle ----

    def _view(self, rec: dict) -> dict:
        out = {"ok": rec["state"] not in ("refused", "failed"),
               "state": rec["state"], "task": rec["task_id"],
               "peer": rec["peer"]}
        if rec.get("refusal"):
            out["refusal"] = dict(rec["refusal"])
        if rec.get("results") is not None:
            out["results"] = list(rec["results"])
        return out

    def _refuse(self, rec: dict, kind: str, reason: str) -> dict:
        rec["state"] = "refused"
        rec["refusal"] = {"kind": kind, "reason": reason}
        return self._view(rec)

    async def submit(self, headers, body: bytes) -> tuple:
        """(status, payload). Identity first, then the envelope, then the
        policy gate on every tool, then the card or the run."""
        try:
            peer = self._identify(headers)
        except Refusal as r:
            return r.status, refusal(r.kind, r.reason)
        try:
            env = parse_envelope(body)
        except Refusal as r:
            return r.status, refusal(r.kind, r.reason)
        if env["peer"] != peer:
            return 400, refusal(FAULT, "the envelope names a different peer "
                                "from the one that authenticated",
                                env["task_id"])
        key = (peer, env["task_id"])
        if key in self.tasks:
            return 409, refusal(FAULT, "this task id was already used by "
                                "this peer", env["task_id"])
        rec = {"peer": peer, "task_id": env["task_id"], "goal": env["goal"],
               "tools": env["tools"], "state": "submitted", "results": None}
        self.tasks[key] = rec
        ctx = chat_turn_ctx(self.cfg, self.store, peer)
        for call in env["tools"]:
            why = self._policy_no(call["name"], ctx)
            if why:
                return 403, self._refuse(rec, POLICY, why)
        mutating = [c["name"] for c in env["tools"]
                    if c["name"] not in READ_ONLY]
        if mutating:
            if self.card is None:
                return 403, self._refuse(
                    rec, POLICY, "this request changes something, and there "
                    "is no way to put an approval card in front of the owner")
            aid = "a2a-" + _secrets.token_hex(8)
            rec["state"] = "awaiting_approval"
            rec["card"] = aid
            self.cards[aid] = key
            self.card(aid, self._summary(rec))
            return 202, self._view(rec)
        await self._run(rec)
        return (200 if rec["state"] == "done" else 500), self._view(rec)

    def _policy_no(self, name: str, ctx) -> str:
        """The reason a tool is refused, or "" when the chat-turn gate lets
        it through."""
        if not tools.tool_allowed(name, ctx):
            pat = tools.deny_reason(name)
            if pat is not None:
                return (f"tool {name} is refused by the owner's deny list "
                        f"({pat})")
            return (f"tool {name} is outside the owner's tool policy for a "
                    "chat turn")
        if not tools.tool_offered(name, ctx):
            # the door run_tool reads for a model's call: the admin block,
            # the shell switch, worker-only tools. tool_allowed alone passes
            # those, so the owner would be carded for a call that can't run
            return (f"tool {name} is not one a chat turn is given here, so "
                    "it is outside the owner's tool policy")
        return ""

    def _summary(self, rec: dict) -> str:
        lines = [f"Agent {rec['peer']} asks to run this for its task "
                 f"{rec['task_id']}. Its own words (not yours): "
                 f"{rec['goal'][:300] or '(no goal given)'}"]
        for c in rec["tools"]:
            args = json.dumps(c["args"], ensure_ascii=False,
                              sort_keys=True, default=str)
            lines.append(f"- {c['name']} {args[:300]}")
        lines.append("Nothing runs unless you approve.")
        return "\n".join(lines)

    async def _run(self, rec: dict) -> None:
        ctx = chat_turn_ctx(self.cfg, self.store, rec["peer"])
        results = []
        for call in rec["tools"]:
            # the policy can change while a card waits: judged again here
            why = self._policy_no(call["name"], ctx)
            if why:
                self._refuse(rec, POLICY, why)
                return
            try:
                out = await self.runner(call["name"], call["args"], ctx)
            except Exception as e:      # noqa: BLE001 - said, not hidden
                rec["state"] = "failed"
                rec["refusal"] = {"kind": FAULT, "reason":
                                  f"tool {call['name']} failed: "
                                  f"{type(e).__name__}"}
                rec["results"] = results
                return
            results.append({"name": call["name"],
                            "result": str(out)[:MAX_RESULT]})
        rec["results"] = results
        rec["state"] = "done"

    # ---- the owner's side ----

    def owns(self, aid) -> bool:
        return isinstance(aid, str) and aid in self.cards

    async def decide(self, aid: str, yes: bool):
        """His answer on the card. True when it was ours and open,
        "answered" when it was already decided, False when unknown."""
        key = self.cards.get(aid)
        rec = self.tasks.get(key) if key else None
        if rec is None:
            return False
        if rec["state"] != "awaiting_approval":
            return "answered"
        if not yes:
            self._refuse(rec, POLICY, "the owner declined this request on "
                         "his approval card")
            return True
        rec["state"] = "running"
        await self._run(rec)
        return True

    def pending_cards(self) -> list:
        out = []
        for aid, key in self.cards.items():
            rec = self.tasks.get(key)
            if rec and rec["state"] == "awaiting_approval":
                s = self._summary(rec)
                out.append({"type": "approval", "text": s,
                            "approval": {"id": aid, "summary": s,
                                         "risk": "high"}})
        return out

    # ---- the peer polls its own task ----

    def status(self, headers, task_id: str) -> tuple:
        try:
            who = self._identify(headers)
        except Refusal as r:
            return r.status, refusal(r.kind, r.reason)
        rec = self.tasks.get((who, task_id))
        if rec is None:
            return 404, refusal(FAULT, "no task with that id from this peer",
                                task_id)
        return 200, self._view(rec)
