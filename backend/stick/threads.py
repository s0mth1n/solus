"""The weekly stale-thread review (row 45): what he still owes people.

The open-threads view already exists - people.open_threads joins every "i
owe" fact to the person it belongs to - and it answers when he asks. What was
missing is the review: a promise made three weeks ago is exactly the thing
nobody looks up, so it is the thing that needs saying without being asked.

NO PEER HAS THIS, and the row's evidence was misleading about it. Read at
NousResearch/hermes-agent e84079c3, tools/todo_tool.py (342 lines): an
in-memory todo list per agent, list position is priority, the list is
re-injected after context compression and every write bumps a monotonic
revision so a UI can reject stale updates - a live task list, with no notion
of an item going stale and no review pass. Read at HKUDS/nanobot main,
nanobot/session/goal_state.py (44 lines): the sustained goal lives in session
metadata and is injected as runtime lines while it is active or blocked - a
context block, not a review. So this is our design rather than a port, and it
is small on purpose: one line, once a week, only when there is something to
say.

The rules it keeps, which are the ones this codebase already holds to:
- silence is the default. Nothing stale means nothing is said, not "all
  clear".
- one line, not a list dump. Three named, the rest counted.
- it never spends a model call: the threads are rows and the sentence is
  arithmetic over them.
- it rides the weekly digest's Sunday gate rather than adding a second
  schedule, and it keeps its own kv key so a digest that already ran today
  cannot swallow it.
"""
from __future__ import annotations

import time

#: a thread is stale once it has been open this long
STALE_DAYS = 7
#: how many are named before the rest are counted
NAMED = 3


def stale(store, now: float | None = None, days: int = STALE_DAYS) -> list:
    """Open threads older than `days`, oldest first."""
    from . import people
    now = time.time() if now is None else now
    cutoff = now - days * 86400
    rows = [t for t in people.open_threads(store)
            if float(t.get("ts") or 0) <= cutoff]
    return sorted(rows, key=lambda t: float(t.get("ts") or 0))


def _age_days(ts: float, now: float) -> int:
    return max(1, int((now - float(ts)) // 86400))


def line(threads: list, now: float | None = None) -> str:
    """One sentence: what he owes, to whom, how long it has been open."""
    now = time.time() if now is None else now
    if not threads:
        return ""
    named = threads[:NAMED]
    bits = [f'{t["person"]} - {str(t["text"]).strip()[:80]} '
            f'({_age_days(t["ts"], now)} days)' for t in named]
    rest = len(threads) - len(named)
    head = ("One thing I owe someone is over a week old: "
            if len(threads) == 1 else
            f"{len(threads)} things I owe people are over a week old: ")
    tail = f", and {rest} more" if rest > 0 else ""
    return head + "; ".join(bits) + tail + "."


async def weekly_review(app, now: float | None = None) -> str:
    """The Sunday pass: say the line once, or say nothing at all."""
    now = time.time() if now is None else now
    # HIS DAY, NOT THE BOX'S (12-18): this key is what stops the review
    # running twice, so "today" has to be the day he is living in. On the live
    # box the clock is UTC and the key rolled over at 05:30 his time, which
    # let one of his days hold two reviews and gave another none. Same rule as
    # every shown time (tests/test_a_shown_time_is_his_time.py), and the same
    # helper cmdhist and store already use for a day key.
    from . import dates as _ds
    day = _ds.owner_str(now, "%Y-%m-%d")
    if app.store.kv_get("threads_review") == day:
        return ""
    try:
        rows = stale(app.store, now=now)
    except Exception as e:      # noqa: BLE001 - a review never breaks the night
        app.trace("threads_review_error", err=type(e).__name__)
        return ""
    app.store.kv_set("threads_review", day)
    text = line(rows, now)
    if not text:
        app.trace("threads_review", stale=0)
        return ""
    app.trace("threads_review", stale=len(rows))
    await app._say(text)
    app.store.add_message("chat", "assistant", text)
    return text
