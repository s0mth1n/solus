"""Every text that leaves for him, through one ordered set of guards.

Each guard used to be added where someone remembered to add it: a score in a
reply, a number he never said, an internal id, a date that disagreed with a
stored row. Five hooks in five places means a text can leave with four of the
five applied and nobody can say which order they ran in.

So the guards are registered here, once, in a stated order, and applied in one
loop at the exit:

  0. untrusted_tags our own <untrusted> / <app-instruction> markers are for
                   the model; he reads the words, never the tag
  1. ids           internal ids and host paths never reach him
  2. date_conflict a statement that disagrees with a dated row asks which day
  3. claim         a number he never stated is not put in his mouth
  4. score         a score, and the counts behind it, are a run's or the
                   dated record's
  5. display       a bidirectional control that could reorder what he reads
                   is shown as its code point instead
  6. tool_failure  a turn that could not do the thing does not end as though
                   it did

Two display rules, and they are deliberately not the same. The card is about
to run something, so every code point matters and it gets the full pass
(solus/carddisplay.py). A reply has already run: the risk there is misreading,
not misexecution, and it is text he may copy, so only the bidi class is
escaped and an invisible joiner or variation selector stays literal.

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
from .carddisplay import escape_bidi
from .visible import scrub_ids

# (name, fn, kinds) in the order they run
GUARDS: list = []


class Ctx:
    """What a guard may need: the app, who it is for, the envelope, and any
    span that must reach him byte for byte (a card's command)."""

    __slots__ = ("app", "reply_to", "kind", "verbatim", "files")

    def __init__(self, app=None, reply_to=None, kind: str = "text",
                 verbatim=(), files=()):
        self.app = app
        self.reply_to = reply_to
        self.kind = kind
        self.verbatim = tuple(v for v in (verbatim or ()) if v)
        # the files this envelope carries, when the sender knows them: a
        # caption rides on a document, so the file claim it makes can be
        # checked against the file that is actually going with it
        self.files = tuple(f for f in (files or ()) if f)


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

_ID_TABLES = ("schedules", "watches", "tasks", "reminders")


def _owns_number(store, number: int) -> bool:
    """Does this box own a row with that id?

    Only a number the box can point at is bookkeeping worth hiding; anything
    else is his own reference number and goes through. A lookup that cannot
    answer says no, because the scrub fails open for cosmetic ids - see
    visible.scrub_ids."""
    for table in _ID_TABLES:
        try:
            row = store.db.execute(
                f"SELECT 1 FROM {table} WHERE id=?", (number,)).fetchone()
        except Exception:      # noqa: BLE001 - an unknown id is not ours
            return False
        if row:
            return True
    return False


def _ids(text: str, ctx) -> str:
    """'#34', 'task #34' and the host path under the data dir never leave.

    A span the caller marked verbatim is the exception, because it is a
    handle he has to be able to type back: /schedules prints a job's id so
    /runs and /unschedule can take it, and the scrubber eating it made the
    listing useless and turned an empty /runs reply into a sentence with its
    subject removed. The spans are lifted out, the rest is scrubbed, and
    they go back in byte for byte."""
    spans = [s for s in (getattr(ctx, "verbatim", ()) or ())
             if s and s in text]
    if not spans:
        return scrub_ids(text)
    held = {}
    out = text
    for i, span in enumerate(sorted(set(spans), key=len, reverse=True)):
        token = f"\x00{i}\x00"
        held[token] = span
        out = out.replace(span, token)
    out = scrub_ids(out)
    for token, span in held.items():
        out = out.replace(token, span)
    return out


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
    """A number or a fact he never said is not put in his mouth - on a card
    or a caption any more than in a reply.

    A card quotes a command, and a command's arguments are not claims: the
    spans in `ctx.verbatim` are cut out, the prose around them is guarded, and
    the spans go back in byte for byte. If the prose does not change, the
    original string is returned, so the funnel reports nothing."""
    app = getattr(ctx, "app", None)
    if app is None:
        return text
    key = getattr(ctx, "reply_to", None)
    spans = getattr(ctx, "verbatim", ()) or ()
    if not spans:
        return app._claim_guard(text, key)
    pieces = [text]
    for span in spans:
        nxt = []
        for piece in pieces:
            if piece == span:
                nxt.append(piece)
                continue
            chunks = piece.split(span)
            for i, chunk in enumerate(chunks):
                if i:
                    nxt.append(span)
                nxt.append(chunk)
        pieces = nxt
    out = []
    for piece in pieces:
        if piece in spans or not piece.strip():
            out.append(piece)
            continue
        guarded = app._claim_guard(piece, key)
        if guarded == piece:
            out.append(piece)
            continue
        # the guard rebuilds a sentence from its kept parts, so it drops the
        # whitespace that separated the prose from the command: put it back,
        # or the command lands on the end of the guard's line
        lead = piece[:len(piece) - len(piece.lstrip())]
        trail = piece[len(piece.rstrip()):]
        out.append(lead + guarded.strip() + trail)
    new = "".join(out)
    return text if new == text else new


def _score(text: str, ctx) -> str:
    app = getattr(ctx, "app", None)
    store = getattr(app, "store", None)
    return scoreline.guard_reply(text, store)


def _display(text: str, ctx) -> str:
    """Only the bidirectional embeddings, overrides and isolates, and nothing
    else. A reply quotes shell output, a listing, a tool's error text, a page;
    a bidi control in that text can reverse the order of everything after it,
    so what he reads is not what came back. ZWJ, ZWNJ and variation selectors
    are left alone: an escaped one is no longer the literal thing that came
    back. The card keeps the full normaliser - see the module docstring.

    WHAT THIS DELIBERATELY DOES NOT COVER, so nobody chases it as a bug:

      * a reply keeps the typographic invisibles - SOFT HYPHEN, WORD JOINER,
        LEFT-TO-RIGHT MARK, ZWNJ, ZWJ. They are legitimate in a sentence, and
        escaping them would mangle ordinary text and RTL script.
      * so a path quoted INSIDE a reply is shown as the model wrote it. If a
        filename carries one of those characters it can read identically to
        another name - the look-alike class, not the reordering class.
      * the surfaces that DO carry the path rule - carddisplay.escape_unsafe,
        whose class list and its exemptions are stated where it is defined: a
        card's command and fields, the refusal sentences, tool output that
        names a path, and the doctor once that row lands.
      * the reordering class - the bidi embeddings, overrides and isolates -
        is covered HERE, for every reply, so nothing that can reverse the
        order of a sentence reaches him through this path.

    Closing the look-alike gap in replies was considered and left: it is six
    sentences in agent.py with no common shape, so it would be six edits and a
    convention nobody follows. Named here instead."""
    return escape_bidi(text)


# THE WRAPPERS ARE OURS TO ADD AND OURS TO REMOVE (12-17). <untrusted> and
# <app-instruction> are trust markers for the model, not text for him: a reply
# that quotes a page, a file or a command's output came back carrying the tag
# verbatim, and a worker's report did the same - measured on both paths, the
# tag reached his chat. Stripping happens here, in the one funnel every
# outgoing text passes, so no sender can be the one that forgets.
#
# Text only: a card carries a command that must reach him byte for byte, and
# an approval of altered bytes is not an approval. The inner text stays: it is
# what he asked to read.
# BOTH SPELLINGS, AND NOTHING ELSE (12-17). wrap_untrusted neutralises a
# marker that appears inside content by putting a backslash immediately after
# the bracket ("<\\untrusted ...>", "<\\/untrusted>"), so that spelling has
# to go too or a file that carries the marker itself reaches him wearing a
# backslash. What must NOT match is ordinary prose: "a path < \\ untrusted
# thing > here" is a sentence he wrote, and the escaped form is only ever a
# backslash with no space between it and the bracket.
#
# Attributes are matched as attributes, quoted values included, because a
# value can contain ">": source="a > b" is one tag, not a tag and a fragment.
# Stopping at the first ">" left the rest of the wrapper in his text.
# A KNOWN COST, not a bug to rediscover: this is a blanket strip, so a
# sentence that EXPLAINS the marker - "it looks like <untrusted source="x">
# and closes with </untrusted>" - loses its two examples. Telling a wrapper
# from a question about a wrapper is not something a regex can do, and a
# stray tag in his chat was the worse of the two.
_ATTRS = r"""(?:[^>"']|"[^"]*"|'[^']*')*"""
_UNTRUSTED_TAGS = re.compile(
    r"<\/?(?:untrusted|app-instruction)\b" + _ATTRS + ">"
    r"|<\\/?(?:untrusted|app-instruction)\b" + _ATTRS + ">", re.I)


def _untrusted_tags(text: str, ctx) -> str:
    out = _UNTRUSTED_TAGS.sub("", text or "")
    if out == text:
        return text
    # a wrapper on its own line leaves the blank line it stood on
    return re.sub(r"\n{3,}", "\n\n", out).strip("\n")


# HE IS THE ONE BEING TALKED TO (row 9, 12-17; our own, no peer has it).
# The A4 parity failure was a reply that narrated him: "the user asked for the
# 6am one", "the owner's flight is at nine". FRONT rule 3 already says replies
# speak to him as "you" and never about him as "he", and the measured failure
# happened anyway, which is what a prompt rule is worth on a free model. So
# the unambiguous shapes are fixed in code.
#
# WHAT IS NOT REWRITTEN, and why: a pronoun. "He said the parcel arrives
# Tuesday" is a sentence about somebody else, and a guard cannot tell his "he"
# from a colleague's without guessing. A rewrite that mangles a real reply is
# worse than the narration it was fixing, so the pronoun opening is COUNTED
# instead (third_person_opening, below) and the prompt carries the rule.
_SELF_REF = re.compile(r"\bthe (?:user|owner)\b('s)?", re.I)
_OPENS_THIRD = re.compile(
    r"^\s*(he|she|they)(?:'s|\s+is|\s+was|'d|\s+has|\s+had)?\s+"
    r"(asked|said|says|wants|wanted|needs|needed|told|mentions?|"
    r"requested|would like|is asking|has asked)\b", re.I)


def _second_person(text: str, ctx) -> str:
    """The owner is "you" in a reply to him, never "the user" or "the owner"."""
    src = text or ""
    if not _SELF_REF.search(src):
        return text

    def swap(m):
        word = "your" if m.group(1) else "you"
        before = src[:m.start()].rstrip()
        if not before or before[-1] in ".!?:":
            word = word.capitalize()
        return word

    return _SELF_REF.sub(swap, src)


def third_person_opening(text: str, turn_text: str = "") -> str:
    """The reply's opening words when it narrates him, or "" when it does not.

    A count, not a rewrite: the shape is real and worth seeing in the trace,
    and it is also the shape a third party arrives in. `turn_text` is his own
    message this turn; when it holds a first-person pronoun the opening is
    almost certainly about him, which is the case worth counting."""
    src = str(text or "")
    m = _OPENS_THIRD.match(src)
    if not m:
        return ""
    # lowercase on purpose: he types "i want the 6am one" far more often than
    # he capitalises it, and a detector that only reads "I" misses him
    if not re.search(r"\b(i|i'm|i've|i'd|i'll|my|me)\b", str(turn_text or ""),
                     re.I):
        return ""
    return m.group(0).strip()


def _note_third_person(text: str, ctx) -> str:
    """Trace the opening when it narrates him; the text is not changed."""
    try:
        from . import agent as _agent
        turn_text = str(_agent._TURN_TEXT.get() or "")
    except Exception:                    # noqa: BLE001 - a trace is best-effort
        turn_text = ""
    said = third_person_opening(text, turn_text)
    if said and ctx is not None and getattr(ctx, "app", None) is not None:
        try:
            ctx.app.trace("reply_narrates_him", opening=said[:40])
        except Exception:                # noqa: BLE001
            pass
    return text


register("second_person", _second_person, kinds=("text", "caption"),
         before="untrusted_tags")
register("untrusted_tags", _untrusted_tags, kinds=("text", "caption"),
         before="ids")
register("ids", _ids, kinds=("text", "caption"))
register("date_conflict", _date_conflict, kinds=("text",))
register("claim", _claim, kinds=("text", "card", "caption"))
def _run_claims(text: str, ctx) -> str:
    """A sentence about what this run did is checked against the run.

    The worker's result line has been checked since 12-18 (solus/verify.py,
    called from _verified_result). The front's own sentences were not: "I've
    emailed Ana", "it is in the file", "I checked it" went out as written,
    because the only caller of the checker was the delivery path for a task.
    This is the same checker, not a second one - same four kinds, same
    correction sentences - reading the front's record for the message this
    turn answers.

    A record that cannot be read leaves the words alone: a broken lookup is
    not a verdict about the model."""
    app = getattr(ctx, "app", None)
    if app is None or not str(text or "").strip():
        return text
    if getattr(app, "_delivering_result", False):
        # a worker's result line: _verified_result already checked it against
        # the task's own rows, and this record knows nothing about those
        return text
    try:
        from . import verify as _vf
        if not _vf.claims(text):
            return text
        acts, recorded = app._front_acts(getattr(ctx, "reply_to", None))
        if not recorded:
            return text
        # a file claim is checked only where the sender handed over the file
        # it is sending: without that list there is nothing to check it
        # against, and a kind a caller cannot back is a kind it must not judge
        _files = tuple(getattr(ctx, "files", ()) or ())
        _only = ("send", "store", "verify", "file") if _files \
            else ("send", "store", "verify")
        out, dropped, _emptied = _vf.worker_result(
            text, acts=acts, files=_files, only=_only,
            data_dir=getattr(app.cfg, "data_dir", ""), recorded=True)
        if dropped:
            app.trace("front_claim_corrected", kinds=",".join(dropped))
        return out
    except Exception as e:      # noqa: BLE001 - never lose a reply to this
        app.trace("front_claim_check_failed", err=type(e).__name__)
        return text


register("run_claims", _run_claims, kinds=("text", "card", "caption"),
         before="score")
register("score", _score, kinds=("text", "card", "caption"))
register("display", _display, kinds=("text", "caption"))

#: the words that admit a failure. On their own they are not enough: a reply
#: can admit an unrelated failure ("I couldn't reach your calendar") and still
#: assert this send worked, which is the mixed turn this guard exists for. So an
#: admission only counts inside a clause that also carries the person or the
#: send (see _admits_this).
_ADMITS_FAILURE = re.compile(
    r"(?i)\b(couldn'?t|could not|can'?t|failed|did not|didn't|not sent|"
    r"wasn'?t sent|no message|unable|did not go out|never went out)\b")

#: the words that assert a send DID happen. A reply that claims delivery is the
#: one case where no admission anywhere may silence the guard (main 12-16).
_CLAIMS_DELIVERY = re.compile(
    r"(?i)\b(told|messaged|texted|forwarded)\b|"
    r"\bsent\s+(?:it|that|this|them|the message|your message)?\s*to\b|"
    r"\b(?:has|have|got|received)\s+(?:it|the message|your message)\b|"
    r"\b(?:is|was|went)\s+(?:sent|out|through)\b")

_CLAUSE_SPLIT = re.compile(r"(?<=[.!?;:])\s+|,\s+|\s+(?:but|though|however)\s+")

#: what each must-say tool's failure reads like to him
_TOOL_FAIL_LINE = {
    "send_person": ("The message to {who} was not sent.",
                    "The message was not sent."),
}


def _claims_delivery(text: str, who: str) -> bool:
    """Does the reply assert that this send happened?

    Scoped to the person when the reply names them: a claim about someone else
    ("I told your landlord") is not a claim about this failure, and it must not
    force a line about Priya."""
    low = str(text or "")
    if not _CLAIMS_DELIVERY.search(low):
        return False
    if not who:
        return True
    if who.lower() in low.lower():
        return True
    for clause in _CLAUSE_SPLIT.split(low):
        if _CLAIMS_DELIVERY.search(clause) and who.lower() in clause.lower():
            return True
    return False


def _admits_this(text: str, who: str) -> bool:
    """Does the reply admit THIS failure, in the clause that is about it?

    The clause has to carry a send word - sent, message, told, delivered - and
    not only the person. The gate measured the difference: with send_person
    raising, "I couldn't reach Priya on the phone." named the person, matched an
    admission word, and silenced the guard, though it never says nothing was
    sent. Naming the person is not admitting the send failed (main 12-16)."""
    for clause in _CLAUSE_SPLIT.split(str(text or "")):
        if not _ADMITS_FAILURE.search(clause):
            continue
        if re.search(r"(?i)\b(send|sent|message|told|text|deliver)\w*", clause):
            return True
    return False


def failure_line(tool: str, rec: dict | None = None) -> str:
    """The one sentence he gets about a must-say tool that could not work.

    Shared with the turn-end path, so a failure recorded after the turn spoke
    reads the same as one the reply carried."""
    who = str((rec or {}).get("who") or "").strip()
    words = str((rec or {}).get("words") or "").strip()
    # A SEND IN DOUBT IS NOT A SEND THAT DID NOT GO (#245). The tool result
    # already says so, and this line used to contradict it with "was not
    # sent" - the last sentence of a reply, telling him to send it again over
    # a message that may already be at the other end. The doubt is the
    # record's own field (#274): `why` is cut at 200 characters, so reading it
    # out of that text lost the fact exactly when the error was long.
    if (rec or {}).get("doubt"):
        if who:
            return (f"The message to {who} may have gone: the send stopped "
                    "part way, so check before sending it again.")
        return ("The message may have gone: the send stopped part way, so "
                "check before sending it again.")
    if words:
        # THE WORDS GO WITH THE FAILURE (#356 review). When the send was to
        # him there is no message that failed to reach someone else: the only
        # thing that failed is saying it here, and the generic line below
        # would report the failure without the content - the half that
        # matters least, while his words were the whole point.
        return f"That did not go out, so here it is: {words}"
    said, bare = _TOOL_FAIL_LINE.get(
        tool, ("That did not happen.", "That did not happen."))
    return said.format(who=who) if who else bare


def _tool_failure(text: str, ctx) -> str:
    """A TURN THAT COULD NOT DO THE THING DOES NOT END AS THOUGH IT DID.

    run_tool hands a failure back to the model as data, which it has to: the
    model is the thing that can retry or explain. But data is not a line, and
    a model can answer "I told Priya" after the send failed - the last silence
    in the tree, and the one with the worst consequence, because the next
    thing he learns is that Priya never heard from him (main 12-16).

    The failure is recorded by the tool layer and taken here, once per turn.
    A reply that already admits the failure is left exactly as it is.
    """
    app = getattr(ctx, "app", None)
    taker = getattr(app, "take_tool_failure", None)
    if taker is None:
        return text
    try:
        fails = taker()
    except Exception:       # noqa: BLE001 - a broken guard costs no reply
        return text
    if not fails:
        return text
    lines = []
    for tool, rec in fails.items():
        who = str((rec or {}).get("who") or "").strip()
        # A CLAIM OF DELIVERY OUTRANKS AN ADMISSION (main 12-16). The gate
        # measured the mixed reply end to end: "I couldn't reach your calendar,
        # but Priya has the message." admits a failure and asserts this send
        # worked, and a keyword search over the whole reply silenced the guard
        # on exactly the turn it exists for.
        words = str((rec or {}).get("words") or "").strip()
        if _claims_delivery(text, who):
            pass                    # say the line whatever else the reply says
        elif _admits_this(text, who):
            continue                # this reply already told him about this
        elif words and words in str(text or ""):
            # HE ALREADY HAS THE WORDS (#357 review). A model that echoes them
            # admits nothing, so the guard used to append them a second time:
            # "stand up and stretch That did not go out, so here it is: stand
            # up and stretch". The reply carried them, which is the outcome
            # the failed line was trying to reach, so the guard has nothing
            # to add. A reply that claims the send still gets its line above.
            continue
        lines.append(failure_line(tool, rec))
    if not lines:
        return text
    return (str(text or "").rstrip() + " " + " ".join(lines)).strip()


register("tool_failure", _tool_failure)
register("third_person_opening", _note_third_person, kinds=("text", "caption"))
