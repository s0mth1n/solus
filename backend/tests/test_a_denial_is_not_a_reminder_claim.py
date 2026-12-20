"""A denial is not a reminder claim, and a correction never severs a sentence.

ROW 93, from the A34 box. The turn was "set a reminder for 3 minutes from now:
check the head build". The tool answered "his message gives no time", the model
obeyed and wrote the honest reply "Nothing was set, the reminder tool says your
message gives no time. What time should I set it for?", and the reminder-claim
backstop rewrote it: the stored line was 90 characters and ended "What time
should" - a sentence cut mid-word - and the send was then refused.

Three things in one path, all in the claim guard:

1. `_split_claim_pairs` (agent.py:1487) pairs a "state" sentence that merely
   MENTIONS a reminder with an action clause in the next sentence, and it has
   none of the vetoes the other two sites apply. "Nothing was set, the
   reminder tool says your message gives no time." is a DENIAL, and it was
   taken for the state half of a false claim.
2. The action half was a question. "What time should I set it for?" splits at
   the pronoun into ["What time should ", "I set it for?"], and the second
   clause matched as an action claim, so an offer to set was judged as having
   set.
3. `_correct_claims` (agent.py:1514) then spliced substrings: it replaced the
   denial with the correction line and removed the echo "I set it for?" from
   inside the question, leaving "What time should".

WHAT THIS FILE PINS.
- The two reported turns, through the real app with a scripted model: the
  reply that goes out is the model's own honest line, whole, and no correction
  line is spliced into it (the run is red on main, where the line is severed).
- The guard still corrects a real false claim (a move with nothing behind it),
  and the correction is a whole sentence, not a fragment.
- The pairs splitter: a denial is not a pair, a real pair still is, and an
  action sentence that asks a question is not one.
- `_correct_claims`: an echo removed from inside a question may not leave the
  line without a terminal sentence mark.

THE THREE DECISIONS this file is built around are stated in the message that
carries the patch; each one is a choice the reviewer can overrule without
rewriting the tests: whether the pairs splitter takes the same vetoes as the
other two sites, whether an offer-to-set question can ever be an action claim,
and whether a correction replaces the whole sentence it lives in or refuses to
splice and leaves the sentence whole.
"""
import asyncio
import sys

import pytest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import make_app  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 21, 2, 10, tzinfo=IST)

DENIAL = ("Nothing was set, the reminder tool says your message gives no time. "
          "What time should I set it for?")


def _drive(tmp_path, ask, steps):
    """One turn of the real app, his clock fixed, the model scripted."""
    queue = list(steps)

    def step(body):
        return queue.pop(0) if queue else {"content": "ok"}
    app, srv = make_app(tmp_path, {"front": [step],
                                   "worker": [lambda b: {"content": "ok"}]})
    app.cfg.timezone = "Asia/Calcutta"

    def _his_clock(ts=None):
        return NOW if ts is None else datetime.fromtimestamp(ts, IST)
    app._local_now = _his_clock
    sent = []

    async def say(t, reply_to=None, **kw):
        sent.append(t)
        return True
    app._say = say
    events = []
    orig = app.trace
    app.trace = lambda e, **f: (events.append((e, f)), orig(e, **f))

    async def go():
        await app.handle({"text": ask, "message_id": 1})
        for _ in range(80):
            await asyncio.sleep(0.02)
    try:
        asyncio.run(go())
    finally:
        srv.stop()
    return app, events, sent


def _ends_a_sentence(line: str) -> bool:
    return bool(line) and line.rstrip()[-1] in ".?!\u2026\"')]"


def test_the_honest_denial_goes_out_whole(tmp_path):
    """THE REPORTED TURN. On main this reply is rewritten to 90 characters and
    ends "What time should"; the run below is the assertion that reds there."""
    app, events, sent = _drive(
        tmp_path, "set a reminder for 3 minutes from now: check the head build",
        [{"tool_calls": [("set_reminder", {"text": "check the head build"})]},
         {"content": DENIAL}])
    assert sent, [e for e, _f in events][-12:]
    line = sent[0]
    assert line == DENIAL, (
        "the denial was rewritten: %r (main produced the severed line "
        "'I did not change your reminders: nothing was written, so nothing "
        "changed. What time should')" % (line,))
    assert _ends_a_sentence(line), line
    assert not line.rstrip().endswith("should"), line
    # and nothing was set, so the reply is telling him the truth
    assert app.store.reminders_upcoming(5) == []


def test_the_same_denial_on_an_unresolvable_time_goes_out_whole(tmp_path):
    """THE VARIANT THAT STILL REACHES THE GUARD AFTER #361. "in a bit" resolves
    to nothing on both builds, so this turn is the one the claim guard keeps
    meeting once the one-shot durations are fixed."""
    reply = ("Nothing was set, the reminder tool says I couldn't resolve the "
             "time. What time should I remind you?")
    app, events, sent = _drive(
        tmp_path, "remind me in a bit to check the head build",
        [{"tool_calls": [("set_reminder", {"text": "check the head build"})]},
         {"content": reply}])
    assert sent, [e for e, _f in events][-12:]
    assert sent[0] == reply, "the denial was rewritten: %r" % (sent[0],)
    assert _ends_a_sentence(sent[0]), sent[0]


def test_a_real_false_claim_is_still_corrected_and_whole(tmp_path):
    """THE GUARD STILL WORKS. A move with no row behind it is corrected, and
    the correction is a whole sentence - not the fragment the echo removal
    used to leave. Driven at the guard, because the turn loop retries a
    corrected reply and the retry would hide which line was corrected."""
    from solus import agent as ag
    false_claim = "Your reminder is now at 8:15 PM. I moved it this morning."
    app, srv = make_app(tmp_path, [])
    app.cfg.timezone = "Asia/Calcutta"

    def _his_clock(ts=None):
        return NOW if ts is None else datetime.fromtimestamp(ts, IST)
    app._local_now = _his_clock
    app._turn_reminder_snap, app._turn_sched_snap = {}, {}
    app._turn_reminder_wm = app._turn_sched_wm = 0
    app._reminder_defer_used = True          # the deferral is spent: judge now
    tok = ag._TURN_TEXT.set("remind me about the plumber")
    try:
        out = app._back_reminder_claim(false_claim)
    finally:
        ag._TURN_TEXT.reset(tok)
    srv.stop()
    assert "did not change your reminders" in out, out
    assert "8:15" not in out, out
    assert _ends_a_sentence(out), out
    assert app.store.reminders_upcoming(5) == []


def test_a_send_the_app_took_is_not_read_as_a_refusal(tmp_path):
    """THE OTHER HALF OF ROW 93, at the value it happens on.

    The A34 box is app-only: the transport is NullTG, whose send answers 0
    because there is no id to give, and the app mirror has the line. The
    funnel reads that as delivered, writes the row, and returns
    _Went(0, True). _Went is an int, so bool() on it is False - and the turn
    site read the send with bool(), so a line he had been shown came back as
    a refusal: reply_send_refused in the log, the message cleared from
    _acted, _turn_sent_ok False.

    The reader for this exists and says so in its own docstring
    (_went_ok: "a caller that needs 'did it go' asks this"). This pins the
    value and the reader together, so the next site that reads a send with
    bool() has a failing test beside it.
    """
    import asyncio
    from solus.telegram import NullTG
    app, srv = make_app(tmp_path, [])
    app.tg = NullTG()

    async def go():
        return await app._say("hello")
    went = asyncio.run(go())
    srv.stop()
    assert int(went) == 0, went
    assert getattr(went, "reaches_him", False) is True, went
    assert bool(went) is False, (
        "if this ever becomes True the bool() reader is safe again, and this "
        "test should be rewritten rather than deleted")
    assert app._went_ok(went) is True, (
        "_went_ok reads a delivered app-only send as delivered")


def test_the_pairs_splitter_refuses_a_denial_and_a_question():
    """THE TWO MISSES IN ONE FUNCTION, at the unit level."""
    from solus.agent import _split_claim_pairs
    sents = ["Nothing was set, the reminder tool says your message gives no "
             "time.", "What time should I set it for?"]
    assert _split_claim_pairs(sents) == [], _split_claim_pairs(sents)
    # a real pair is still a pair
    real = ["Your reminder is now at 8:15 PM.", "I moved it this morning."]
    assert _split_claim_pairs(real) == [("Your reminder is now at 8:15 PM.",
                                        "I moved it this morning.")], \
        _split_claim_pairs(real)
    # a question is not an action claim
    asked = ["Your reminder is now at 8:15 PM.",
             "Should I set it for tomorrow instead?"]
    assert _split_claim_pairs(asked) == [], _split_claim_pairs(asked)


def test_a_correction_never_leaves_the_line_without_a_sentence_end():
    """THE SPLICE, at the unit level. Removing an echo that sits inside a
    question must not leave "What time should" standing."""
    from solus.agent import _correct_claims
    line = ("Nothing was set, the reminder tool says your message gives no "
            "time. What time should I set it for?")
    out = _correct_claims(line, ["Nothing was set, the reminder tool says "
                                 "your message gives no time."],
                          "I did not change your reminders: nothing was "
                          "written, so nothing changed.",
                          echoes=["I set it for?"])
    assert _ends_a_sentence(out), out
    assert not out.rstrip().endswith("should"), out
    assert "What time should I set it for?" in out, (
        "the question he still needs answered was cut: " + out)


DENIALS = [
    "I didn't set a reminder - what time should I use?",
    "I did not set a reminder - what time should I use?",
    "I wasn't able to set a reminder, what time should I use?",
    "No reminder was set - what time should I use?",
    "I didn't set a reminder.",
]


def _guard(tmp_path, reply, turn="remind me to call the plumber"):
    """One reply through the claim guard, with nothing in the store."""
    from solus import agent as ag
    app, srv = make_app(tmp_path, [])
    app.cfg.timezone = "Asia/Calcutta"
    app._local_now = lambda ts=None: (NOW if ts is None
                                      else datetime.fromtimestamp(ts, IST))
    app._turn_reminder_snap, app._turn_sched_snap = {}, {}
    app._turn_reminder_wm = app._turn_sched_wm = 0
    app._reminder_defer_used = True
    tok = ag._TURN_TEXT.set(turn)
    try:
        out = app._back_reminder_claim(reply)
    finally:
        ag._TURN_TEXT.reset(tok)
    srv.stop()
    return out


@pytest.mark.parametrize("reply", DENIALS, ids=range(len(DENIALS)))
def test_a_denial_in_contractions_is_not_corrected(tmp_path, reply):
    """THE REVIEW'S SECOND TURN, at the guard (12-21).

    "I didn't set a reminder - what time should I use?" came back as "I did
    not change your reminders: nothing was written, so nothing changed. I
    use?" - a false correction of an honest denial, and a fragment stuck on
    the end of it. The pairs splitter learned that a denial is not a claim;
    the two other sites that judge a sentence did not, and this shape reached
    them. All three read the same denial regex now.
    """
    assert _guard(tmp_path, reply) == reply


def test_a_correction_drops_the_fragment_its_own_splice_made(tmp_path):
    """AND THE FRAGMENT GOES EVEN WHEN THE CLAIM IS REAL (12-21).

    The claim is judged per clause and a clause can carry the start of his
    question: "I moved your 8am reminder - what time should I use?" split at
    "I" leaves "I use?" beside the claim. With a row behind it the claim is
    false and is corrected - and the half question the split created goes with
    it, rather than being appended to the correction. What is NOT dropped is a
    tail that still reads as a sentence of his.
    """
    out = _guard(tmp_path, "I moved your 8am reminder - what time should "
                           "I use?")
    assert "did not change your reminders" in out, out
    assert "I use?" not in out, out
    assert _ends_a_sentence(out), out

    # THE BRACKETED ASIDE LEAVES NO DEBRIS EITHER (12-21 review): the closing
    # bracket of an aside that went with the claim came out in front of the
    # question fragment - "... nothing changed.) - what time?" - so a leading
    # closer with no opener is stripped before the tail is judged.
    aside = _guard(tmp_path, "I moved your 8am reminder (the one about the "
                             "plumber) - what time?")
    assert "did not change your reminders" in aside, aside
    assert ")" not in aside, aside
    assert "what time" not in aside, aside

    kept = _guard(tmp_path, "I moved your 8am reminder; the rest of the "
                            "list is unchanged.")
    assert "did not change your reminders" in kept, kept
    assert "the rest of the list is unchanged." in kept, (
        "a tail that is still a sentence is his, and stays: " + kept)
