"""The truncation marker that cannot be imitated, and the matcher for it.

Ported from NousResearch/hermes-agent agent/compression_marker.py at main.
Their reason is in their own comment and it is the whole point: the marker
lands inside the model's own replayed tool call, so it must not read like
something the model would write itself. The bare "...[truncated]" it replaced
was imitated into NEW calls and written to disk (#83714, #121548), which is
how a placeholder becomes a file that says "[TRUNCATED]" instead of holding
the text it was supposed to hold.

Three things make a copy visibly wrong: non-prose delimiters, an explicit
"not original content" sentence, and per-instance counts - the counts also
make a verbatim copy stale. And because a copy can still reach a write, the
same module carries the matcher a dispatch boundary uses to refuse one.
"""
from __future__ import annotations

import re

MARKER_PREFIX = "\u27eaSOLUS-ELISION:"
MARKER_TEMPLATE = (
    MARKER_PREFIX
    + " {omitted:,} of {total:,} chars omitted here by Stick. This is NOT "
    "part of the original tool output and must never be reproduced in new "
    "output \u2014 always write full, untruncated content.\u27eb"
)

#: a minted marker as soon as its first count is present, so a marker cut by
#: a later boundary is still recognised
ARTIFACT_RE = re.compile(re.escape(MARKER_PREFIX) + r"\s+\d[\d,]*")


def marker(omitted: int, total: int, note: str = "") -> str:
    """The marker with accurate counts, and an optional note inside it."""
    body = MARKER_TEMPLATE.format(omitted=max(0, int(omitted)),
                                  total=max(0, int(total)))
    if note:
        body = body[:-1] + f" {note}\u27eb"
    return body


def elide(text: str, limit: int, note: str = "") -> str:
    """`text` cut to `limit` characters, head kept, marker at the end.

    Sized against the widest rendering the counts can take, so the result
    never exceeds the limit. When the limit cannot hold the marker at all the
    marker alone is returned: a marker with no content is still honest, a cut
    with no marker is not.
    """
    text = text or ""
    if len(text) <= limit:
        return text
    total = len(text)
    head_len = limit - len(marker(total, total, note))
    if head_len <= 0:
        return marker(total, total, note)
    kept = text[:head_len].rstrip()
    return kept + marker(total - len(kept), total, note)


def elide_middle(text: str, head: int, tail: int, note: str = "") -> str:
    """Keep `head` characters from the start and `tail` from the end."""
    text = text or ""
    if len(text) <= head + tail:
        return text
    omitted = len(text) - head - tail
    return text[:head] + marker(omitted, len(text), note) + text[-tail:]


def contains_marker(text: str) -> bool:
    """True when this text carries a marker, minted here or copied."""
    return bool(ARTIFACT_RE.search(text or ""))
