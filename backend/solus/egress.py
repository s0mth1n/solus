"""Inspection of an outbound tool call before it leaves the app.

A reply on its way out is already checked (redact.scrub_messages,
redact_egress). A tool call is the other way a value leaves, and it left
whole: a fetch URL with a password in it, a search query built from a key,
a browser call that types a token into a page, an MCP call to a host the
network policy refuses. So an outbound call is read before it runs: its
arguments are checked for credential shapes and for a destination the
network policy refuses, and the call is refused with a reason instead of
sent.

Sources (see NOTICE and docs/PROVENANCE.md):
  - invariantlabs-ai/invariant (Apache-2.0): invariant/analyzer/stdlib/
    invariant/detectors/secrets.py and invariant/analyzer/runtime/utils/
    secrets.py - a detector run over the data of a call before the call is
    allowed, and the vendor pattern table.
  - the destination rules are solus/netpolicy.py's own (net.allow and
    net.deny, deny wins, subdomains follow their host).
The credential shapes themselves come from redact.py, so the same value is
recognised on every path it can leave by.
"""
from __future__ import annotations

import re

from . import netpolicy
from .redact import hold_placeholders, redact_credentials

# tools whose call leaves the box: the web, a page driven by the browser, a
# message, a calendar, another program over MCP
OUTBOUND = frozenset({"web_fetch", "web_search", "web_research",
                      "mail_send", "calendar_manage", "mail_draft"})
OUTBOUND_PREFIXES = ("browser_", "phone_", "mcp__")

_URL = re.compile(r"(?i)\b(?:https?|ftps?|wss?)://[^\s'\"<>]+")
_HOSTNAME = re.compile(r"^[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?\.[a-z]{2,}$")


def is_outbound(name: str) -> bool:
    name = str(name or "")
    return name in OUTBOUND or name.startswith(OUTBOUND_PREFIXES)


def _strings(value, path="args"):
    """Every string in the arguments with the path it sits at, so a refusal
    can name the field."""
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from _strings(v, f"{path}.{k}")
    elif isinstance(value, (list, tuple)):
        for i, v in enumerate(value):
            yield from _strings(v, f"{path}[{i}]")


def _destination(value: str) -> str | None:
    """The first destination in a value the network policy refuses, with the
    policy's own reason."""
    for url in _URL.findall(value or ""):
        why = netpolicy.blocked(url)
        if why:
            return why
    bare = (value or "").strip().rstrip("/")
    if _HOSTNAME.match(bare.lower()) and " " not in bare:
        why = netpolicy.blocked("https://" + bare)
        if why:
            return why
    return None


def inspect(name: str, args, cfg=None) -> str | None:
    """The refusal for an outbound call, or None when it may leave.

    Both directions: a call that carries no credential and names no refused
    destination passes untouched, and a stored secret written as
    {{secret:NAME}} is a name, not a value, so it passes too (the store
    swaps it in later, on its own host)."""
    if not is_outbound(name):
        return None
    if not isinstance(args, dict):
        return None
    for path, value in _strings(args):
        if not value:
            continue
        held_text, held = hold_placeholders(value)
        why = _destination(held_text)
        if why:
            return (f"refused: {name} would send to a destination the "
                    f"network policy refuses ({why}), and the argument is "
                    f"{path}. Nothing was sent.")
        scrubbed = redact_credentials(held_text)
        if scrubbed != held_text:
            return (f"refused: {path} in this {name} call carries what "
                    "looks like a credential, so the call was not sent. A "
                    "stored secret is named as {{secret:NAME}}, never "
                    "written out.")
    return None
