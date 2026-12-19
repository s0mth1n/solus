"""Why it said that: the record behind one message, not the transcript.

He can reply to anything the app sent and ask why, and the answer comes from
what was written down when it happened: the turn his words opened, the events
the log recorded while that turn ran, and the delivery ledger row when the line
was a send on his behalf. Nothing here is reconstructed from the conversation
afterwards.

The honesty rule is the point. A window with no events says it has none, and a
message with no record says so; an explanation assembled from the words alone
is exactly the plausible-but-wrong answer this replaces.
"""
from __future__ import annotations

import json
import os
import re
import time

#: the question that asks for the record behind a message
WHY = re.compile(r"(?i)^\s*(?:why|how come|what made you)\b")
MAX_WORDS = 8
#: a line or two of the events, not the whole turn
MAX_EVENTS = 8
#: the window after the send still belongs to the turn that produced it
TAIL_SECONDS = 5.0
#: without a turn row, look back this far before the send
HEAD_SECONDS = 120.0
#: events that are about the asking, not about the answer
_NOISE = {"inbound", "outbound", "proactive_sent", "why_asked",
          "why_no_record", "outgoing_guards"}
#: events a reader must see whatever else the turn did. A page that carried an
#: injection pattern is the one thing in a turn's record that says "something
#: tried to steer this answer", and the tail cut below dropped it whenever the
#: turn logged eight events after the fetch (12-19).
_KEEP = ("injection_flagged",)


def looks_like_why(text: str) -> bool:
    """A short question about the message it replies to.

    "why did you say that" and a bare "why?" are this; "why is the sky blue"
    is a question about the world and belongs to the model, which is why the
    words have to point back at something that was said."""
    t = " ".join(str(text or "").split())
    if not t or len(t.split()) > MAX_WORDS:
        return False
    if not WHY.match(t):
        return False
    low = t.lower().rstrip("?!. ")
    if low in ("why", "how come"):
        return True
    return any(w in low.split() for w in
               ("you", "that", "this", "say", "said", "tell", "told",
                "answer", "reply", "mean"))


def _clip(text: str, n: int) -> str:
    t = " ".join(str(text or "").split())
    return t if len(t) <= n else t[:n - 1].rstrip() + "…"


def _lines(path: str):
    """The log lines in a file, oldest first, each as a dict or None."""
    try:
        with open(path, encoding="utf-8") as f:
            raw = f.read()
    except OSError:
        return []
    out = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


def events_between(data_dir: str, start: float, end: float) -> list:
    """The event names the log recorded in a window, in order, deduped.

    The rotation holds the older lines under another name, so both files are
    read: an answer that stopped at the live file would miss a turn that
    crossed the 1 MB boundary."""
    names = []
    for name in ("log.jsonl.1", "log.jsonl"):
        for obj in _lines(os.path.join(data_dir, name)):
            try:
                ts = float(obj.get("ts") or 0)
            except (TypeError, ValueError):
                continue
            if not (start <= ts <= end):
                continue
            ev = str(obj.get("event") or "").strip()
            if not ev or ev in _NOISE:
                continue
            if names and names[-1] == ev:
                continue
            names.append(ev)
    names.sort(key=lambda _e: 0)      # order already comes from the files
    tail = names[-MAX_EVENTS:]
    kept = [k for k in _KEEP if k in names and k not in tail]
    return kept + tail[len(kept):] if kept else tail


def _say_what_it_did(events: list) -> str:
    if not events:
        return ("The log has no events for that window, so I cannot say what "
                "produced it. I am not going to guess one.")
    return "The turn did: " + ", ".join(events) + "."


def explain(store, data_dir: str, mid=None, last: bool = False) -> str:
    """Why one message went out, from the rows behind it.

    mid is the transport id the reply points at. last=True is /why: the newest
    line, when there is nothing to point at."""
    row = store.said_by_mid(mid)
    if row is None and (last or mid in (None, "")):
        row = store.said_last()
    if row is None:
        return ("I have no record of that message, so I cannot say why it "
                "went out. Nothing here is guessed.")
    ts = float(row["ts"] or 0)
    turn = store.turn_get(row["turn_id"])
    parts = [f"That was: \"{_clip(row['text'], 140)}\""]
    if turn is not None:
        parts.append(f"It answered your message: \"{_clip(turn['text'], 100)}\"")
    start = float(turn["ts"]) if turn is not None else ts - HEAD_SECONDS
    parts.append(_say_what_it_did(events_between(data_dir, start,
                                                 ts + TAIL_SECONDS)))
    sent = store.outbound_by_mid(row["mid"]) if row["mid"] else None
    if sent is not None:
        who = sent["name"] or sent["address"] or "someone"
        parts.append(f"It went to {who} on {sent['channel']}: {sent['status']}.")
        if sent["error"]:
            parts.append(f"The transport said: {_clip(sent['error'], 120)}.")
    return "\n".join(parts)


def answer(store, data_dir: str, log_path: str = "", mid=None,
           last: bool = False, before=None) -> str:
    """One door for both why-questions.

    "Why did you say that" is about a statement and the record behind the line
    answers it. "Why did you do that" is about an action and the receipts
    answer it. He will not keep the two apart in his own words, so the entry
    point decides from what the turn actually did: a turn that changed the
    store gets the receipts, a turn that only produced words gets the line's
    record, and a turn that did both gets both, receipts first.
    """
    from . import receipts as _rc
    row = store.said_by_mid(mid) if mid not in (None, "") else None
    if row is None and (last or mid in (None, "")):
        row = store.said_last()
    msg_id = 0
    if row is not None and row["turn_id"]:
        turn = store.turn_get(row["turn_id"])
        if turn is not None and turn["msg_id"]:
            msg_id = int(turn["msg_id"])
    if not msg_id and before:
        msg_id = _rc.previous_message(store, before)
    rec = (_rc.for_message(store, log_path, msg_id) if msg_id
           else {"lines": [], "found": False})
    changes = [x for x in rec["lines"] if x["source"] in _rc._CHANGE_SOURCES]
    statement = explain(store, data_dir, mid=mid, last=last)
    has_statement = not statement.startswith("I have no record of that message")
    parts = []
    if changes:
        parts.append(_rc.say(store, log_path, msg_id))
    if has_statement:
        parts.append(statement)
    if not parts:
        return statement
    return "\n\n".join(parts)
