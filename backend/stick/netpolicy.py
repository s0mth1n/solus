"""Domain allow/deny for everything the agent fetches or opens.

Deny wins. If an allow list exists, only matching hosts pass. A rule
matches the host itself and every subdomain ("example.com" covers
"www.example.com"). Rules come from config (net.allow / net.deny) and the
STICK_NET_ALLOW / STICK_NET_DENY environment lists.
"""
from __future__ import annotations

import os
import urllib.parse

_allow: list[str] = []
_deny: list[str] = []


def _norm(rules) -> list[str]:
    out = []
    for r in rules or []:
        r = str(r).strip().lower().lstrip("*.").rstrip(".")
        if r:
            out.append(r)
    return out


def configure(allow=None, deny=None) -> None:
    global _allow, _deny
    env_a = [x for x in os.environ.get("STICK_NET_ALLOW", "").split(",") if x]
    env_d = [x for x in os.environ.get("STICK_NET_DENY", "").split(",") if x]
    _allow = _norm(list(allow or []) + env_a)
    _deny = _norm(list(deny or []) + env_d)


def _match(host: str, rules: list[str]) -> bool:
    return any(host == r or host.endswith("." + r) for r in rules)


def host_of(url: str) -> str:
    return (urllib.parse.urlsplit((url or "").strip()).hostname or "") \
        .lower().rstrip(".")


def blocked(url: str) -> str:
    """'' when the URL may be used, else a short plain reason."""
    host = host_of(url)
    if not host:
        return ""
    if _match(host, _deny):
        return f"{host} is on the blocked list"
    if _allow and not _match(host, _allow):
        return f"{host} is not on the allowed list"
    return ""
