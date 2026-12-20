"""The Sources footer: where an answer's evidence came from, written in code.

ROW 66 (docs/COMPARISON.md). Solus read pages and answered from them without
the answer saying which pages, so a reader had to take the prose on trust. The
footer is the receipt, and it is built here rather than asked of the model for
one reason: a model that forgets leaves a page uncited, and a model that
guesses cites a page nobody opened. Neither is a receipt.

What the ledger holds is the point. It records a page only when the page's own
text was handed to this turn - a fetch that came back with readable text, a
research page whose passages were quoted, a page the browser opened. It does
not record:

- a fetch that failed, hit a wall, or came back with no readable text: that is
  a result the answer never saw (tools._mark_unusable keeps that record, which
  is a different fact);
- a page the research budget dropped before its text reached the model: read,
  and never quoted, so it cannot have informed the answer;
- a page from an earlier turn: the ledger is per turn, so yesterday's reading
  cannot appear as today's source.

The model may still write its own "Sources:" line. It is not thrown away: the
URLs in it narrow the list, so a turn that read four pages and used one cites
one. A URL it names that the turn never read is dropped, and a turn that read
nothing gets no footer at all - a footer on every answer is a footer he learns
to skip.

WHEN, NOT ONLY WHERE (backlog block 4, "grounding he can see"). A URL on its
own dates nothing: the same page can say one price this morning and another
this evening, and a footer that names the page without the hour leaves him to
guess which reading he is looking at. So each entry carries the instant its
text reached the turn, and the footer prints it in the owner's zone - the box
is often UTC and he is not, and a time in the wrong zone is worse than none.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

# A footer longer than this stops being a receipt and becomes a wall of
# links on a phone. The pages beyond it are counted rather than hidden.
MAX_LINES = 8


@dataclass
class Entry:
    """One page this turn read, what it gave, and when it gave it."""
    url: str
    title: str = ""
    route: str = ""          # fetch | research | browser
    at: float = 0.0          # when the page's text reached this turn


def _key(url: str) -> str:
    """The same page under one spelling, so one page is one source."""
    try:
        from .research import norm_url
        return norm_url(url)
    except Exception:                                     # noqa: BLE001
        return str(url or "").strip().rstrip("/")


def ledger(ctx) -> list:
    """The pages this turn read, in the order it read them.

    Kept on the turn's own context: a context is made per turn on the front
    lane, so a fresh context is a fresh ledger and nothing carries over. A
    caller with no context has no ledger and gets no footer."""
    if ctx is None:
        return []
    got = getattr(ctx, "sources", None)
    if got is None:
        got = []
        try:
            ctx.sources = got
        except Exception:                                 # noqa: BLE001
            return []
    return got


def note(ctx, url: str, title: str = "", route: str = "",
         at: float = 0.0) -> None:
    """Record one page whose text reached this turn, and when.

    Never raises: a turn whose ledger cannot be written still answers, it just
    answers without a receipt (and the call site traces nothing, because a
    footer is not worth a failed reply)."""
    url = str(url or "").strip()
    if ctx is None or not url:
        return
    try:
        when = float(at or time.time())
        pages = ledger(ctx)
        k = _key(url)
        for e in pages:
            if _key(e.url) == k:
                if title and not e.title:
                    e.title = str(title)[:200]
                if not getattr(e, "at", 0.0):
                    e.at = when
                return
        pages.append(Entry(url=url, title=str(title or "")[:200],
                           route=str(route or ""), at=when))
    except Exception:                                     # noqa: BLE001
        return


def absorb(into, ctx) -> None:
    """Carry the pages a tool's own context recorded onto the turn's ledger.

    The front lane builds a fresh tool context per call, so a tool that
    recorded a page has recorded it somewhere the turn cannot see."""
    if into is None or ctx is None or into is ctx:
        return
    for e in ledger(ctx):
        note(into, e.url, title=e.title, route=e.route)


# ------------------------------------------------------------- reading text
_URL = re.compile(r"https?://[^\s<>\"')\]]+", re.I)


def _header(line: str) -> bool:
    """Whether a line opens a sources list. "Sources of error are..." does
    not: the word has to stand alone or be followed by a colon."""
    t = line.strip().strip("*_#").strip()
    if not t:
        return False
    low = t.lower()
    return low == "sources" or low.startswith("sources:") \
        or low.startswith("sources :")


def _item(line: str) -> bool:
    """A line that can belong to a sources list: a URL, or a bulleted or
    numbered line that carries one. Prose after a header means the header was
    a sentence, not a list."""
    t = line.strip()
    if not t:
        return True
    if "http://" in t.lower() or "https://" in t.lower():
        return True
    return bool(re.match(r"^([-*\u2022]|\d+[.)])\s*", t))


def split(text: str) -> tuple:
    """(the answer without its trailing Sources block, the URLs it named)."""
    body = str(text or "")
    lines = body.split("\n")
    start = None
    for i in range(len(lines) - 1, -1, -1):
        if not _header(lines[i]):
            continue
        tail = lines[i + 1:]
        if all(_item(ln) for ln in tail):
            start = i
            break
    if start is None:
        return body, []
    named = []
    for ln in lines[start:]:
        for u in _URL.findall(ln):
            u = u.rstrip(".,;:)")
            if u not in named:
                named.append(u)
    out = "\n".join(lines[:start]).rstrip()
    if not out.strip():
        # a reply that was nothing but a list of links: stripping it would
        # leave nothing to say, so the line stays and the caller's guards can
        # judge it
        return body, named
    return out, named


def _clock(at: float, zone: str = "") -> str:
    """The wall-clock time a page was read, in the owner's zone.

    A footer time in the box's zone is worse than no time at all: a VPS in
    UTC would date a page he watched being read at 21:14 as 15:44, and the
    one thing a receipt cannot be is confidently wrong. An unknown or absent
    zone falls back to the machine's, which is what the rest of the app does.
    """
    if not at:
        return ""
    tz = None
    if zone:
        try:
            from zoneinfo import ZoneInfo
            tz = ZoneInfo(str(zone))
        except Exception:                                 # noqa: BLE001
            tz = None
    try:
        from datetime import datetime
        return datetime.fromtimestamp(float(at), tz).strftime("%H:%M")
    except Exception:                                     # noqa: BLE001
        return ""


def _zone(ctx) -> str:
    """The zone the reply is written for, from the config the turn carries."""
    try:
        return str(getattr(getattr(ctx, "cfg", None), "timezone", "") or "")
    except Exception:                                     # noqa: BLE001
        return ""


def footer(pages, zone: str = "") -> str:
    """The block itself, or "" when there is nothing to cite."""
    seen, lines = set(), []
    for e in pages or []:
        k = _key(e.url)
        if not k or k in seen:
            continue
        seen.add(k)
        when = _clock(getattr(e, "at", 0.0), zone)
        lines.append(f"- {e.url}" + (f" (read {when})" if when else ""))
    if not lines:
        return ""
    out = ["Sources:"] + lines[:MAX_LINES]
    if len(lines) > MAX_LINES:
        out.append(f"- and {len(lines) - MAX_LINES} more pages read")
    return "\n".join(out)


def apply(answer: str, ctx) -> str:
    """The answer with its Sources footer, built from this turn's ledger.

    Idempotent: the trailing block is removed before it is written again, so
    an answer that passes two guards ends with one footer, not two."""
    text = str(answer or "")
    if not text.strip():
        return answer
    body, named = split(text)
    pages = ledger(ctx)
    if not pages:
        return body if body.strip() else text
    keep = []
    if named:
        want = {_key(u) for u in named}
        keep = [e for e in pages if _key(e.url) in want]
    if not keep:
        # nothing the model named is a page this turn read: cite what was
        # read rather than what was claimed
        keep = pages
    block = footer(keep, _zone(ctx))
    if not block:
        return body if body.strip() else text
    head = body.rstrip()
    return f"{head}\n\n{block}" if head else block
