"""Where a fact came from, in the few words he can act on.

A fact is worth what its source is worth: what he told me himself, what a
tool I ran reported, what a page said, what the dream pass worked out from
earlier chats, what an import carried in. The answer says which, in words,
never in the store's own labels ("chat", "dream", "tool") and never with an
id.
"""
from __future__ import annotations

import re

_BY_SOURCE = {
    "chat": "I took it from the chat",
    "app": "I took it from the chat",
    "owner": "you told me",
    "tool": "a tool I ran",
    "web": "a page I read",
    "dream": "I worked it out from earlier chats",
    "import": "your imported history",
    "file": "a file you gave me",
    "gdoc": "a document you shared",
    "drive": "a document you shared",
    "peer": "another Instinct",
}
_BY_TRUST = {"owner": "you told me", "web": "a page I read",
             "peer": "another Instinct"}


def words(row) -> str:
    """A few words for where this row came from. Never an id, never the
    store's own vocabulary."""
    try:
        source = str(row["source"] or "").lower()
    except Exception:                                  # noqa: BLE001
        source = ""
    try:
        trust = str(row["trust"] or "").lower()
    except Exception:                                  # noqa: BLE001
        trust = ""
    if trust == "owner" and source in ("", "chat", "app", "owner"):
        return "you told me"
    if source in _BY_SOURCE:
        return _BY_SOURCE[source]
    if trust in _BY_TRUST:
        return _BY_TRUST[trust]
    return "I am not sure where I got it"


def short(row) -> str:
    """The same thing as a tag for a table."""
    return {
        "you told me": "his word",
        "I took it from the chat": "from the chat",
        "a tool I ran": "a tool",
        "a page I read": "a page",
        "I worked it out from earlier chats": "worked out",
        "your imported history": "an import",
        "a file you gave me": "a file",
        "a document you shared": "a document",
        "another Instinct": "a peer",
    }.get(words(row), "unclear")


_GROUP = re.compile(r" \(([^()]*)\)")


def strip(line: str) -> str:
    """The line with the provenance note taken back out.

    For tests that pin the answer as it was before this row, and for anything
    that wants the fact without the trail behind it.
    """
    known = set(_BY_SOURCE.values()) | set(_BY_TRUST.values()) \
        | {"I am not sure where I got it"}

    def drop(m):
        inner = m.group(1)
        return "" if any(p in inner for p in known) else m.group(0)
    return _GROUP.sub(drop, line)
