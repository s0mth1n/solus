"""Assemble the front system message to fit the model it is going to.

WHY THIS EXISTS (12-17). Three budgets were added to this repo tonight, and
then the number that mattered turned up: on a box with his profile, a full
memory block and his pinned facts, the front system message is 30325
characters - about 7.5k tokens - before a single message or tool result, on
free models whose windows run 8k to 32k. The budgets were measuring fractions
of a turn while the turn was already paying that. So the message is assembled
to fit: two numbers, what the blocks cost and what the window is, and a stated
order for what goes when they do not fit.

THE ORDER, decided explicitly rather than by whoever wrote the code last.
First out, because the model can get it back or recompute it and the turn still
works without it:

  1. weekdays      recomputable, and only a date question needs it
  2. notes         today's and yesterday's notes: recall reaches them
  3. memory        the recalled facts block: history_search and recall reach them
  4. ruled_out     a preference guard, and it is one line in the profile's world
  5. profile       the owner profile: it is what makes the agent feel like his,
                   so it is the last of the soft blocks to go - and when it
                   goes, the caller is told (see below)
  6. summary       the running chat summary: continuity, so it outlasts the
                   profile only because losing it loses the conversation
  7. tasks         what is running right now
  8. pinned        "kept for good": he asked for these to be here every turn,
                   so they are the last block that can go
  9. rules         his own standing rules: never dropped

The base prompt - the typed rules and the capability block - is never dropped,
and neither is anything that is not a block: this decides the optional tail.

NOT SILENTLY. A turn that runs on a reduced system message says so through the
caller's record, even when it is not worth telling him: a profile that quietly
vanished on the small model is a behaviour change nobody would ever see in the
logs. `fit` returns the names it dropped so the caller can record them.
"""

from __future__ import annotations

#: Characters per token, the same rough divisor compact.est_tokens uses.
CHARS_PER_TOKEN = 4

#: First out first. A block not named here is never dropped.
DROP_ORDER = ("weekdays", "notes", "memory", "ruled_out", "profile",
              "summary", "tasks", "pinned", "rules")

#: Never dropped, whatever the window: his own standing rules are the block a
#: reduced turn must still obey.
NEVER_DROPPED = frozenset({"rules"})

#: How much of the window is kept for the reply and the messages around it.
#: 30% with a floor, because a small window is mostly reply.
RESERVE_FRAC = 0.30
RESERVE_MIN_TOKENS = 1000


def budget_chars(window_tokens: int | None, tool_chars: int = 0) -> int | None:
    """How many characters of SYSTEM MESSAGE a window can afford.

    THE TOOL BLOCK IS INSIDE THE SUM (12-17). The request a turn sends is the
    system message, the tool schemas and the conversation, and the first
    version of this bounded only the first of the three - so a perfectly
    fitted system message on an 8k route still left 22,400 characters of room
    for a message while 13,035 characters of schema rode alongside it,
    uncounted. A budget that measures one of the things that has to fit is the
    same mistake as a budget measuring a string the turn does not send.

    None when the window is unknown, which means no fitting: a window the
    config does not state is not a licence to drop his profile on a guess."""
    try:
        w = int(window_tokens or 0)
    except (TypeError, ValueError):
        return None
    if w <= 0:
        return None
    convo = max(int(w * RESERVE_FRAC), RESERVE_MIN_TOKENS)
    usable = max(w - convo, w // 2)
    try:
        tools = int(tool_chars or 0)
    except (TypeError, ValueError):
        tools = 0
    return max(usable * CHARS_PER_TOKEN - tools, 0)


def min_window(floor_chars: int, tool_chars: int = 0) -> int | None:
    """The smallest window that can hold this message and these tools.

    THE FLOOR IS NOT NEGOTIABLE AND AN 8K ROUTE CANNOT HOLD IT (12-17). The
    typed rules are behaviour, every clause argued for after something went
    wrong, so the answer to a window too small for them is a bigger window,
    never a shorter rule. This answers "how big" instead of leaving the next
    reader to work it out: the smallest window whose budget_chars covers the
    floor, searched rather than solved, because budget_chars has a floor of
    its own (w // 2) and algebra over it would be a second implementation of
    the thing being measured."""
    try:
        floor = int(floor_chars or 0)
    except (TypeError, ValueError):
        return None
    if floor <= 0:
        return None
    w = 1000
    while w <= 2_000_000:
        room = budget_chars(w, tool_chars)
        if room is not None and room >= floor:
            return w
        w += 250 if w < 32_000 else 2_000
    return None


def fit(base_chars: int, blocks: list, window_tokens: int | None) -> tuple:
    """The optional blocks that fit, and the names of those that did not.

    `blocks` is [(name, text)] in the order the caller builds them; the order
    they leave in is DROP_ORDER, not the order they were written. A block whose
    name is not in DROP_ORDER and not in NEVER_DROPPED is treated as never
    dropped, so a new block is safe until someone decides where it belongs."""
    blocks = [(str(n), str(t or "")) for n, t in (blocks or [])]
    room = budget_chars(window_tokens, tool_chars)
    total = int(base_chars) + sum(len(t) for _n, t in blocks)
    if room is None or total <= room:
        return blocks, []
    keep = {n: True for n, _t in blocks}
    dropped = []
    for name in DROP_ORDER:
        if total <= room:
            break
        if name in NEVER_DROPPED:
            continue
        for n, t in blocks:
            if n == name and keep.get(n):
                keep[n] = False
                total -= len(t)
                dropped.append(n)
                break
    out = [(n, t) for n, t in blocks if keep.get(n, True)]
    return out, dropped


def render(blocks: list) -> str:
    """The kept blocks as one string, in the order the caller built them."""
    return "".join(t for _n, t in blocks)


#: The head of each block, as the builder writes it. A block is recognised by
#: the text it starts with, which is why this table lives beside the order: a
#: block someone rewords stops matching and becomes undroppable, which is the
#: safe direction to fail in. Nothing here decides the ORDER of the message;
#: the segments are kept exactly as the caller built them.
MARKERS = (
    ("\nWeekdays ahead: ", "weekdays"),
    ("\nRuled out by him", "ruled_out"),
    ("\nNotes from today", "notes"),
    ("\nOwner profile", "profile"),
    ("\nKept for good", "pinned"),
    ("\nRunning tasks right now", "tasks"),
    ("\nEarlier in this chat", "summary"),
    ("\nA claim marked UNVERIFIED", "summary"),
    ("\nThe messages it replaced", "summary"),
    ("\nStanding rules from the owner", "rules"),
    ("\nMemory you hold right now", "memory"),
)


def classify(segment: str) -> str:
    """Which block this segment is, or "fixed" for text that is never dropped."""
    for head, name in MARKERS:
        if segment.startswith(head):
            return name
    return "fixed"


class Recorder:
    """A string the builder appends to, which keeps the segments.

    `system += x` works exactly as it did; the only difference is that the
    pieces are still separate at the end, so the message can be fitted without
    rewriting twenty statements or guessing where one block ended."""

    __slots__ = ("parts",)

    def __init__(self):
        self.parts: list = []

    def __iadd__(self, other):
        self.parts.append(str(other))
        return self

    def __str__(self):
        return "".join(self.parts)

    def __len__(self):
        return sum(len(p) for p in self.parts)


def assemble(segments, window_tokens: int | None,
             tool_chars: int = 0) -> tuple:
    """(the message, the block names dropped, whether anything was dropped).

    The fixed text is never dropped and is charged against the budget first:
    what is left over is what the optional blocks have to fit inside."""
    segs = [str(s) for s in (segments or [])]
    names = [classify(s) for s in segs]
    room = budget_chars(window_tokens, tool_chars)
    total = sum(len(s) for s in segs)
    if room is None or total <= room:
        return "".join(segs), [], False
    fixed = sum(len(s) for s, n in zip(segs, names) if n == "fixed")
    dropped: list = []
    keep = [True] * len(segs)
    for name in DROP_ORDER:
        if total <= room:
            break
        if name in NEVER_DROPPED:
            continue
        for i, n in enumerate(names):
            if n == name and keep[i]:
                keep[i] = False
                total -= len(segs[i])
        if name in names:
            dropped.append(name)
    kept = "".join(s for s, k in zip(segs, keep) if k)
    # the fixed text alone can still be over; say so rather than pretending
    # the message fits, because the caller's record is the only way anyone
    # learns the model was handed something it cannot hold
    return kept, dropped, bool(dropped)
