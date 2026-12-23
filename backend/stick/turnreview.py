"""A second look at the turn that just closed (COMPARISON row 17).

Hermes forks a cheap review after every turn and asks whether a memory or a
skill should be saved. solus extracts facts from his own words (auto-remember),
but nothing looks at the turn as a whole: a correction ("don't send me long
answers"), a preference he showed rather than stated, a lesson worth keeping.

WHAT THIS IS NOT. It is not another extractor. Auto-remember reads one message
and pulls facts out of it; this reads what he said AND what the bot answered,
so the thing it can catch is the pair - the reply he pushed back on, the
instruction he gave by correcting rather than by asking.

OFF THE TURN PATH. The turn has already replied when this runs. It is spawned,
never awaited, so a slow review cannot hold a reply and a failing one cannot
change one or raise into the turn: every failure here returns None.

FREE MODEL ONLY, AND RATE-LIMITED. One review per MIN_INTERVAL, and none at all
while the light provider is cooling - a pre-check rather than a call that fails,
so the cooling case costs zero calls. A turn that is not a new owner message (a
reminder firing, a task result folding back) is a quiet turn and gets nothing.

NOTHING IS INVENTED. The model must hand back the words from his message that
the proposal rests on, and the code checks that quote really is in his message.
What lands is tentative, carries the source message id, and is never confirmed
by this path - a restatement of his is what confirms it, through the store's
existing rule.

No import of agent.py. review() takes chat(messages) -> str (async), so a test
can hand it a fake model.
"""

from __future__ import annotations

import asyncio
import re
import time

from .redact import redact
from .tools import looks_secret

SESSION = "chat"
KV_LAST_TS = "turnreview_last_ts"
KV_LAST_MSG = "turnreview_last_msg"
MIN_INTERVAL = 300.0          # seconds between reviews
TIMEOUT = 20.0                # a review that outlives this is not worth having
MAX_TEXT = 240
MIN_QUOTE_WORDS = 2
KINDS = ("preference", "fact", "lesson")

_KIND = re.compile(r"^(preference|fact|lesson)\s*:\s*(.+)$", re.I)
_QUOTE = re.compile(r"^quote\s*:\s*(.+)$", re.I)


def _words(s: str) -> str:
    """Whitespace and case folded, for a quote that must appear verbatim."""
    return " ".join(str(s or "").lower().split())


def last_turn(store, session: str = SESSION):
    """(message id, his words, the bot's words) for the turn just closed.

    Read from the transcript rather than carried in from the turn, because the
    review may run after the turn's own state is gone, and because the id is
    what the stored row is sourced to."""
    try:
        row = store.db.execute(
            "SELECT id, content FROM messages WHERE session=? AND role='user'"
            " ORDER BY id DESC LIMIT 1", (session,)).fetchone()
    except Exception:                              # noqa: BLE001
        return None
    if not row:
        return None
    mid, said = row[0], row[1]
    if isinstance(said, (bytes, bytearray)):
        said = said.decode("utf-8", "replace")
    try:
        reply = store.last_assistant(session) or ""
    except Exception:                              # noqa: BLE001
        reply = ""
    if not isinstance(said, str) or not said.strip():
        return None
    return int(mid), said, str(reply)


def prompt(said: str, reply: str) -> list:
    """The one question: did this turn teach anything worth keeping?"""
    return [{"role": "user", "content":
             "You look at one exchange between an owner and his assistant, "
             "after the fact, and decide whether it taught one thing worth "
             "keeping long term: a preference he showed, a correction to how "
             "the assistant behaved, or a lesson for next time.\n"
             "Reply with exactly NOTHING when the exchange taught nothing "
             "(small talk, a question answered, a task done).\n"
             "Otherwise reply with two lines and nothing else:\n"
             "preference: <one short line, third person, what he wants>\n"
             "quote: <the words from HIS message the proposal rests on>\n"
             "or 'fact:' or 'lesson:' instead of 'preference:'. The quote "
             "must be copied from his message, not paraphrased. Never propose "
             "a password, key, address or anything secret-shaped.\n\n"
             "HIS MESSAGE:\n" + said[:1200] +
             "\n\nTHE ASSISTANT'S REPLY:\n" + (reply or "(none)")[:800]}]


def parse(out: str):
    """(kind, text, quote) from the model's two lines, or None."""
    kind = text = quote = ""
    for line in str(out or "").splitlines():
        line = line.strip().strip("*").strip()
        m = _KIND.match(line)
        if m and not text:
            kind, text = m.group(1).lower(), m.group(2).strip()
            continue
        m = _QUOTE.match(line)
        if m and not quote:
            quote = m.group(1).strip()
    if kind not in KINDS or not text or not quote:
        return None
    if len(text) > MAX_TEXT:
        return None
    return kind, text, quote


def _kv(store, key: str, default=None):
    try:
        return store.kv_get(key, default)
    except Exception:                              # noqa: BLE001
        return default


def _kv_set(store, key: str, value: str) -> None:
    try:
        store.kv_set(key, value)
    except Exception:                              # noqa: BLE001
        pass


async def review(*, store, chat, light_ready: bool = True, now=None,
                 min_interval: float = MIN_INTERVAL, timeout: float = TIMEOUT,
                 session: str = SESSION, trace=None) -> dict | None:
    """Look at the turn just closed. Returns the stored row, or None.

    None is the answer in every case that is not a stored proposal: nothing to
    review, a quiet turn, a rate-limited turn, a cooling provider, a model that
    said NOTHING, a proposal that failed the checks, a timeout, an error. The
    caller has nothing to handle either way."""
    def _say(event, **kw):
        if trace:
            try:
                trace(event, **kw)
            except Exception:                      # noqa: BLE001
                pass

    if not light_ready:
        # ZERO CALLS, not a call that fails: the free model is cooling, so the
        # review waits rather than spending a paid one.
        _say("turn_review_skipped", why="light_cooling")
        return None
    ts = now if now is not None else time.time()
    last = _kv(store, KV_LAST_TS)
    try:
        if last and ts - float(last) < float(min_interval):
            _say("turn_review_skipped", why="rate")
            return None
    except (TypeError, ValueError):
        pass
    turn = last_turn(store, session)
    if not turn:
        _say("turn_review_skipped", why="no_turn")
        return None
    mid, said, reply = turn
    if str(_kv(store, KV_LAST_MSG, "")) == str(mid):
        # A QUIET TURN IS NOT A NEW TURN: a reminder firing or a task result
        # folding back closes a turn with his last message unchanged, and
        # reviewing the same words again is a call that can only repeat itself.
        _say("turn_review_skipped", why="same_message")
        return None
    # The rate window opens BEFORE the call, so a slow review cannot be stacked
    # by the next turn's review landing while this one is still out.
    _kv_set(store, KV_LAST_TS, str(ts))
    try:
        out = await asyncio.wait_for(chat(prompt(said, reply)), timeout)
    except asyncio.TimeoutError:
        _say("turn_review_timeout", timeout=timeout)
        return None
    except Exception as e:                         # noqa: BLE001
        _say("turn_review_failed", err=type(e).__name__)
        return None
    got = parse(out)
    if not got:
        _say("turn_review_nothing")
        return None
    kind, text, quote = got
    if len(quote.split()) < MIN_QUOTE_WORDS or \
            _words(quote) not in _words(said):
        # THE QUOTE IS THE PROOF IT CAME FROM HIM. A proposal resting on words
        # he did not say is the model writing its own memory about him, which
        # is the one thing this path must never do.
        _say("turn_review_ungrounded", quote=quote[:60])
        return None
    if looks_secret(text) or looks_secret(quote):
        _say("turn_review_secret_rejected")
        return None
    text = redact(text).strip()
    if not text:
        return None
    try:
        rid = store.remember(kind, text, status="tentative",
                             source="review", source_message_id=mid)
    except Exception as e:                         # noqa: BLE001
        _say("turn_review_write_failed", err=type(e).__name__)
        return None
    _kv_set(store, KV_LAST_MSG, str(mid))
    if not rid:
        _say("turn_review_duplicate")
        return None
    _say("turn_review_saved", kind=kind, id=rid)
    return {"id": rid, "kind": kind, "text": text, "source_message_id": mid}
