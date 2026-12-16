"""Every text that leaves for him, through one ordered set of guards.

Each guard used to be added where someone remembered to add it: a score in a
reply, a number he never said, an internal id, a date that disagreed with a
stored row. Five hooks in five places means a text can leave with four of the
five applied and nobody can say which order they ran in.

So the guards are registered here, once, in a stated order, and applied in one
loop at the exit:

  1. ids           internal ids and host paths never reach him
  2. date_conflict a statement that disagrees with a dated row asks which day
  3. claim         a number he never stated is not put in his mouth
  4. score         a score, and the counts behind it, are a run's or the
                   dated record's

Two properties matter more than the list:

  * each guard sees the text the last one produced, so the order is a real
    pipeline rather than five independent reads of the same input;
  * a guard that raises never costs him the text. A broken guard is a missing
    guard, not a dropped reply.

A text that no guard has anything to say about comes out byte for byte
unchanged: `apply` only assigns when a guard returned a different string.

Kinds: a reply and a card and a caption are not the same envelope. A card
carries a command that must reach him verbatim, so a guard declares the kinds
it may touch, and the id scrubber - which rewrites "#12" - stays off cards.

What does not live here: `redact_literals` and `outgoing_text` in
solus/telegram.py. The first is a last-mile scrub for registered secrets and
must run after every transformation, so it belongs at the transport; the
second is about how a line reads (narration, pronouns, semicolons), not about
whether it is true.
"""

from __future__ import annotations

import re

from . import scoreline
from .visible import scrub_ids

# (name, fn, kinds) in the order they run
GUARDS: list = []


class Ctx:
    """What a guard may need: the app, who it is for, and the envelope."""

    __slots__ = ("app", "reply_to", "kind")

    def __init__(self, app=None, reply_to=None, kind: str = "text"):
        self.app = app
        self.reply_to = reply_to
        self.kind = kind


def register(name: str, fn, kinds=("text",), before: str | None = None) -> None:
    """Add a guard. This one call is the whole change: every sender - a
    reply, a card, a caption, a progress line, a worker relay - gets it, and
    the structural test keeps every sender on this path."""
    if any(n == name for n, _, _ in GUARDS):
        GUARDS[:] = [g for g in GUARDS if g[0] != name]
    entry = (name, fn, tuple(kinds))
    if before:
        for i, (n, _, _) in enumerate(GUARDS):
            if n == before:
                GUARDS.insert(i, entry)
                return
    GUARDS.append(entry)


def unregister(name: str) -> None:
    GUARDS[:] = [g for g in GUARDS if g[0] != name]


def order() -> list:
    return [n for n, _, _ in GUARDS]


def apply(text: str, ctx: Ctx | None = None, kind: str | None = None):
    """Run every guard this envelope allows, in order. Returns the text and
    the names of the guards that changed it."""
    if not isinstance(text, str):
        return text, []
    ctx = ctx or Ctx()
    kind = kind or ctx.kind or "text"
    changed = []
    for name, fn, kinds in list(GUARDS):
        if kind not in kinds:
            continue
        try:
            out = fn(text, ctx)
        except Exception:              # noqa: BLE001 - a guard never costs
            continue                   # him the text
        if isinstance(out, str) and out != text:
            changed.append(name)
            text = out
    return text, changed


# ---------- the guards, in the order they run ----------

def _ids(text: str, ctx) -> str:
    """'#34', 'task #34' and the host path under the data dir never leave."""
    return scrub_ids(text)


def _date_conflict(text: str, ctx) -> str:
    app = getattr(ctx, "app", None)
    if app is None:
        return text
    dc = app.store.take_date_conflict()
    if not dc:
        return text
    app.trace("date_conflict_asked", old=str(dc.get("old"))[:60])
    return (text.rstrip() + " " + app._date_conflict_line(dc)).strip()


def _claim(text: str, ctx) -> str:
    app = getattr(ctx, "app", None)
    if app is None:
        return text
    return app._claim_guard(text, getattr(ctx, "reply_to", None))


def _score(text: str, ctx) -> str:
    app = getattr(ctx, "app", None)
    store = getattr(app, "store", None)
    return scoreline.guard_reply(text, store)


register("ids", _ids, kinds=("text", "caption"))
register("date_conflict", _date_conflict, kinds=("text",))
register("claim", _claim, kinds=("text",))
register("score", _score, kinds=("text", "card", "caption"))
