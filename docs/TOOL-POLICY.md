# Tool policy: a deny list, and why it stops there

A tool can be switched off by name. `tools.policy.deny` in the config takes a
list of tool-name globs; a name that matches one is refused everywhere a call
is decided, whatever its group, its per-task pin or its MCP server says.

```yaml
tools:
  policy:
    deny:
      - "mcp__filesystem__*"     # one MCP server, all of its tools
      - "shell"                  # one tool by name
      - "browser_*"              # a whole family
```

`*` matches any run of characters and every other character is literal. The
refusal says which pattern refused the call, so a tool that goes quiet can be
traced to the line that did it.

## Deny only

There is no allow list, deliberately. A deny list can only take capability
away: it cannot make the product do something new on its own. An allow list can
widen as easily as it narrows - and the usual spelling, "an empty allow list
means permit everything", is a permission model that opens on an edit. What the
product may do on its own is the owner's decision, not a change to make in
passing.

## Where it is checked

One predicate, read by every decider in `solus/tools.py`:

- `tool_allowed`, so a group being on and a task being pinned to that group
  cannot re-open a denied name;
- `front_call_allowed`, before its dispatcher branch, because `delegate_task`
  is answered without a schema and a deny below that branch would never be
  read for it;
- `run_tool`'s refusal, which names the pattern.

The offer is filtered by the same predicate: the schema a turn is given is
built with `filter_tools`, which keeps a tool only when `tool_offered` says so,
and `tool_offered` reads `tool_allowed`. So a denied tool is not listed to the
model, and it is not in `_schema_names` either, which is the set the front's
door judges a call against. Measured 12-18: adding a second deny check inside
`filter_tools` changed no test, so there is one check rather than two that can
disagree. The refusal at call time is still separate, because an internal call
- a recipe step, a replay - never passes the front's door.

The deny is installed once at startup from the config (`Solus.__init__`), the
same way the network policy is.

## The peer's version, and why we did not port it

Moltis (moltis-org/moltis, read 12-18) has a per-tool permission table rather
than a list: six policy layers, each an allow list and a deny list of tool-name
globs - global, per-provider, per-agent-preset, per-channel-chat-type,
per-sender, sandbox. Deny accumulates across every layer and always wins; a
non-empty allow replaces the previous allow wholesale; an empty allow means
permit-all-not-denied; named profiles (minimal, coding, full) expand to preset
allow lists. Before any of that runs, a host-owned audience ceiling: guest,
shared-room and unknown-topology channel turns get no tools at all, and MCP and
WASM tools need the account to opt in twice (`untrusted_audience = "trusted"`
and `untrusted_tools = "policy"`). Exec carries its own approval plane on top:
approval mode off / on-miss / always, a security level of deny / allowlist /
full, a safe-binary allowlist and a dangerous-command pattern list.

What we already have, so that the gap is the right one: tool groups
(`TOOLSETS`, twenty of them over about 120 names), per-task pinning through
`delegate_task` and `use_toolsets`, the front door's offer/hide rules, the
consent cards in `solus/consent.py` with a fail-closed timeout and an
append-only ledger, `solus/deny.py`'s absolute path denials, and
`solus/mcpshape.py`, which already refuses shell interpreters and `-c`/`-e`
flags when an MCP server is spawned. Until this change, a tool was in or out by
group, by pin, or by server enablement, and there was no way to say "this
server, but not its write tool" without switching the server off.

Why one layer and not six:

- **The layers multiply the state space.** Six layers, each with an allow and a
  deny list, globs and profiles, is a large set of combinations to test, and
  each combination is a way for the product to behave in a way nobody can
  predict from the config in front of them.
- **The peer's own docs admit one layer is inert.** Channel chat-type policies
  stored in the database are described as "not currently part of runtime policy
  resolution" - configurable and doing nothing. A permission model with a layer
  that looks live and is not is worse than a smaller model that is honest.
- **Most of the layers we already have in another shape.** Per-task pinning is
  the preset layer; the group gate is the channel layer for a member's turn;
  `deny.py` is the path half of the sandbox layer. What we lack is a name-level
  deny, and that is what landed.
- **The rest is a configuration system, not a capability.** Per-provider and
  per-sender narrowing have no case in this product yet. When one appears, it
  can be added to this list rather than built around it.

If an allow list is ever wanted, it is the owner's call and its semantics are
the decision: an empty allow meaning permit-all is the trap, and a model where
the allow list is the complete answer - a name not on it is refused - is a
different product from this one.
