"""A guard judges what the assistant asserted, not what he gave us (12-17).

Live: he sent a screenshot of this chat and asked for the text in it. Vision
worked - 505 characters in 11 seconds - and the transcription contained the
sentence "That reminder change did not go through - your reminders are
unchanged", because it was a picture of the conversation. The reminder guard
matched that sentence, treated a transcription as a claim about his reminders,
and replaced 505 characters of correct answer with its own 143.

The rule: a guard that asks "did the assistant assert this?" may only read the
words the assistant wrote. A transcription, a forwarded email, a page the model
read and a file it summarised all reach the guard as text, and none of them is
an assertion. It still has to catch our own false claims - a guard fixed by
going quiet is worse than one that fires wrongly.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from solus import agent as agentmod  # noqa: E402
from test_core import make_app, run  # noqa: E402

# the sentence the guard fires on: a claim about a change to a reminder. (The
# box's own line, "That reminder change did not go through", is a STATE to
# _is_claim, not a claim, so it is not the right fixture here: the guard has to
# be shown a claim it really does act on.)
CLAIM = "I've moved your reminder to 8:15 PM."

# what the OCR of a screenshot of this conversation looked like: his messages
# and ours, transcribed, with the guard's own line inside it
OCR = ("Here is the text in your screenshot.\n\n"
       "you: remind me to call the plumber tomorrow at 8:15 pm\n\n"
       "solus: Checking that now. I'll send you the result when it's done.\n\n"
       "solus: " + CLAIM + "\n\n"
       "you: ok\n\n"
       "solus: Your reminder is set for tomorrow at 8:15 PM.")


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    app._turn_reminder_snap = {}
    app._turn_sched_snap = {}
    app._turn_reminder_wm = 0
    app._turn_sched_wm = 0
    return app, srv


def test_a_transcription_of_his_own_chat_is_not_judged(tmp_path):
    app, srv = _app(tmp_path)
    try:
        out = app._back_reminder_claim(OCR)
        assert out == OCR, "a transcription is content he gave us, not a claim"
        assert len(out) == len(OCR)
    finally:
        srv.stop()


def test_a_quoted_email_does_not_trigger_the_guard(tmp_path):
    app, srv = _app(tmp_path)
    try:
        reply = ("The email says:\n\n" + CLAIM + "\n\nNothing in it needs you "
                 "to do anything.")
        assert app._back_reminder_claim(reply) == reply
    finally:
        srv.stop()


def test_our_own_unbacked_claim_is_still_replaced(tmp_path):
    """The other direction: the guard still catches a claim WE made with
    nothing in the store behind it."""
    app, srv = _app(tmp_path)
    try:
        out = app._back_reminder_claim(CLAIM)
        assert "did not change your reminders" in out, out
        assert "moved your reminder" not in out, out
    finally:
        srv.stop()


def test_the_quoted_text_survives_our_claim_being_replaced(tmp_path):
    app, srv = _app(tmp_path)
    try:
        reply = (CLAIM + "\n\nThe email says:\n\n" + CLAIM)
        out = app._back_reminder_claim(reply)
        assert "did not change your reminders" in out
        assert "The email says" in out, (
            "the quoted material he gave us must survive the guard: " + out)
        # our own sentence is gone; the quotation of the same words is his and
        # stays exactly once
        assert out.count(CLAIM) == 1, out
        assert not out.startswith(CLAIM), out
    finally:
        srv.stop()


# ---- the gate's four holes (12-17) ----

def test_an_introduction_nobody_listed_is_still_his_text(tmp_path):
    """A whitelist of cues is the same mistake as a whitelist of phrasings: one
    introduction nobody listed and the guard cuts his landlord's sentence."""
    app, srv = _app(tmp_path)
    try:
        reply = ("The forwarded note from my landlord is below:\n\n"
                 + CLAIM + "\n\nNothing there needs you to do anything.")
        out = app._back_reminder_claim(reply)
        assert out == reply, "his landlord's sentence was cut: " + out
    finally:
        srv.stop()


def test_a_list_and_a_table_survive_the_guard(tmp_path):
    app, srv = _app(tmp_path)
    try:
        reply = (CLAIM + "\n\n- milk\n- bread\n- eggs\n\n"
                 "| day | cost |\n| --- | --- |\n| mon | 40 |\n| tue | 55 |")
        out = app._back_reminder_claim(reply)
        assert "did not change your reminders" in out
        for kept in ("- milk", "- bread", "- eggs", "| mon | 40 |",
                     "| tue | 55 |"):
            assert kept in out, kept + " was destroyed: " + out
    finally:
        srv.stop()


def test_a_claim_beside_a_transcription_is_still_caught(tmp_path):
    """The image case excludes the transcription, not the whole turn: the guard
    going quiet is worse than the guard firing wrongly."""
    app, srv = _app(tmp_path)
    try:
        reply = (CLAIM + "\n\nHere is the text in your screenshot:\n\n"
                 "you: remind me to call the plumber\n\n"
                 "solus: Checking that now. I'll send you the result when "
                 "it's done.")
        out = app._back_reminder_claim(reply)
        assert "did not change your reminders" in out, out
        assert "you: remind me to call the plumber" in out, out
    finally:
        srv.stop()


def test_a_claim_said_twice_is_removed_twice(tmp_path):
    app, srv = _app(tmp_path)
    try:
        reply = CLAIM + " " + CLAIM
        out = app._back_reminder_claim(reply)
        assert "moved your reminder" not in out, out
        assert out.count("did not change your reminders") == 1, out
    finally:
        srv.stop()


def test_the_guard_is_reached_by_the_real_reply_path(tmp_path):
    """Every case the gate drove called the guard directly. This drives the
    path a reply really takes and looks for the guard's own trace, because a
    guard nobody reaches is a guard that does nothing."""
    # two responses, not one: since the light-turn backstop (12-17) a light
    # turn that claims an action is re-run on the normal model, so the claim
    # has to be there for the second call as well - with a single queued
    # response the retry gets the fixture's default "?" and the guard has
    # nothing to judge
    app, srv = make_app(tmp_path, {"front": [{"content": CLAIM},
                                             {"content": CLAIM}]})
    try:
        app._turn_reminder_snap = {}
        app._turn_sched_snap = {}
        app._turn_reminder_wm = 0
        app._turn_sched_wm = 0
        seen = []
        real = app.trace

        def spy(ev, *a, **k):
            seen.append(ev)
            return real(ev, *a, **k)
        app.trace = spy
        run(app.handle({"text": "hello there", "message_id": 1}))
        assert "reminder_claim_unbacked" in seen, (
            "the guard never ran on a real reply: " + repr(seen[-12:]))
    finally:
        srv.stop()


# ---- the guard never deletes his words (gate 12-17) ----

def test_a_quotation_after_a_full_stop_keeps_its_lead_in(tmp_path):
    """An introduction does not have to end in a colon. "My landlord wrote to
    me and said the following." then his sentence: the lead-in must survive and
    nothing may be deleted to make room for the correction."""
    app, srv = _app(tmp_path)
    try:
        lead = "My landlord wrote to me and said the following."
        out = app._back_reminder_claim(lead + "\n\n" + CLAIM)
        assert lead in out, "his lead-in was cut: " + out
        assert "did not change your reminders" in out, out
    finally:
        srv.stop()


def test_a_claim_inside_a_sentence_replaces_only_that_clause(tmp_path):
    """The clause goes and the rest of the sentence stays, exactly: a guard
    whose failure mode is judging too much must not be able to remove words it
    was not asked about."""
    app, srv = _app(tmp_path)
    try:
        out = app._back_reminder_claim("The rate is 5% and " + CLAIM)
        assert out == ("The rate is 5% and I did not change your reminders: "
                       "nothing was written, so nothing changed."), out
    finally:
        srv.stop()


def test_every_line_that_is_not_a_claim_comes_back_unchanged(tmp_path):
    """Nothing is rebuilt: the reply keeps its own line breaks, its bullets and
    its table rows byte for byte, with one clause swapped."""
    app, srv = _app(tmp_path)
    try:
        reply = ("Intro line.\n\n- milk\n- " + CLAIM + "\n\n| a | b |\n"
                 "| - | - |\n| 1 | 2 |\n\nClosing line.")
        out = app._back_reminder_claim(reply)
        for kept in ("Intro line.", "- milk", "| a | b |", "| 1 | 2 |",
                     "Closing line."):
            assert kept in out, kept + " was lost: " + out
        assert "- I did not change your reminders" in out, out
    finally:
        srv.stop()


# ---- the function this branch broke, driven directly (12-17) ----

def test_strip_injected_is_reached_without_the_reply_path(tmp_path):
    """Why this is here: the branch's twelve tests were all green on a tree
    where _strip_injected raised NameError on its first line of real work,
    because every one of them reached the guard through the reply path and on
    that tree the guard ran before this function. On main's ordering this runs
    first, the NameError voids the reply, and the guard never gets a turn. A
    test that only reaches a function through the path that can break it
    passes on the broken tree, so this drives the function itself."""
    app, srv = _app(tmp_path)
    try:
        text = ("Ruled out by him: peanuts. "
                + agentmod.ASK_MARK + " The rate is 5%.")
        out = app._strip_injected(text)
        assert isinstance(out, str) and out, out
        assert agentmod.ASK_MARK not in out, out
        assert "peanuts" not in out, out
        assert "5%" in out, out
    finally:
        srv.stop()


# ---- the gate's four follow-ups (main 12-17) ----

def test_a_claim_split_across_two_sentences_is_caught(tmp_path):
    """The shape a real model most plausibly produces: the first sentence says
    where the reminder sits, the second says what was done to it, and neither
    alone carries both. Both halves are the assertion, so both go: correcting
    only the action would leave "Your reminder is now at 8:15 PM." standing
    beside a line saying nothing changed."""
    app, srv = _app(tmp_path)
    try:
        reply = "Your reminder is now at 8:15 PM. I moved it this morning."
        out = app._back_reminder_claim(reply)
        assert CLAIM not in out, out
        assert "Your reminder is now at 8:15 PM." not in out, (
            "the state sentence survived the correction: " + out)
        assert "I moved it this morning" not in out, out
        assert CLAIM not in out, out
    finally:
        srv.stop()


def test_a_claim_inside_quotes_in_our_own_prose_is_corrected(tmp_path):
    """A quotation mark in our own prose is our prose (gate 12-17). Leaving the
    copy alone was worse than the mangling it replaced: a false claim on his
    screen. The words around the claim still have to survive."""
    app, srv = _app(tmp_path)
    try:
        q = '"' + CLAIM + '"'
        reply = CLAIM + " You said " + q + " and then " + q + " again."
        out = app._back_reminder_claim(reply)
        assert "moved your reminder" not in out, out
        assert CLAIM not in out, out
        assert "and then" in out and out.rstrip().endswith("again."), out
    finally:
        srv.stop()


def test_a_claim_that_is_only_quoted_is_still_corrected(tmp_path):
    """The bare-quote case: the line is ours - the mask says so - and the claim
    inside the quotes is ours too."""
    app, srv = _app(tmp_path)
    try:
        out = app._back_reminder_claim('"' + CLAIM + '"')
        assert "moved your reminder" not in out, out
        assert CLAIM not in out, out
    finally:
        srv.stop()


def test_a_material_block_keeps_its_copy_of_the_words(tmp_path):
    """The other half of the same distinction: the mask still protects what he
    gave us. Our own sentence is corrected and the quoted block beside it is
    untouched."""
    app, srv = _app(tmp_path)
    try:
        quoted = "> " + CLAIM
        out = app._back_reminder_claim(CLAIM + "\n\n" + quoted)
        assert out != CLAIM + "\n\n" + quoted, "our own claim survived"
        assert quoted in out, "his quoted block was edited: " + out
    finally:
        srv.stop()


def test_a_claim_in_brackets_keeps_its_bracket(tmp_path):
    app, srv = _app(tmp_path)
    try:
        for reply in ("The reminder stands as it was (" + CLAIM + ")",
                      "Noted (" + CLAIM + ")"):
            out = app._back_reminder_claim(reply)
            assert CLAIM not in out, out
            assert out.rstrip().endswith(")"), (
                "the closing bracket went: " + out)
    finally:
        srv.stop()


def test_a_semicolon_ends_the_claim_and_the_tail_survives(tmp_path):
    """The tail is the rest of the same sentence, so the correction loses its
    own full stop: "unchanged.; the 8:15 PM one is gone" is a machine's
    punctuation (gate 12-17)."""
    app, srv = _app(tmp_path)
    try:
        out = app._back_reminder_claim(CLAIM + "; the 8:15 PM one is gone.")
        assert CLAIM not in out, out
        assert ".;" not in out, out
        # the tail is joined to the correction with one semicolon, whatever
        # the correction says (gate 2: do not pin its words)
        assert "; the 8:15 PM one is gone." in out, out
    finally:
        srv.stop()


def test_a_claim_quoted_twice_leaves_no_empty_quote_pair(tmp_path):
    """Gate 6: the second copy is removed while the rule keeps the punctuation,
    so the reply came back with `""` in the middle of it - a visible artefact on
    his screen. Both copies are our own restatement, so both go, marks and all."""
    app, srv = _app(tmp_path)
    try:
        q = '"' + CLAIM + '"'
        reply = ("You said " + q + " and then " + q + " again.")
        out = app._back_reminder_claim(reply)
        assert "moved your reminder" not in out, out
        assert '""' not in out, "an empty quote pair was left standing: " + out
        assert "and then" in out and out.rstrip().endswith("again."), out
    finally:
        srv.stop()


def test_the_guard_is_on_in_every_negative_fixture(tmp_path):
    """A test that only asserts nothing happened cannot tell "the mask kept his
    words" from "the guard is off" (gate 6 turned the guard into a no-op and
    three of these stayed green). Each negative is paired with the positive on
    the same input."""
    app, srv = _app(tmp_path)
    try:
        assert app._back_reminder_claim(CLAIM) != CLAIM, "the guard is off"
        for reply in (
                OCR,
                "The email says:\n\n" + CLAIM + "\n\nNothing in it needs "
                "you to do anything.",
                "The forwarded note from my landlord is below:\n\n" + CLAIM
                + "\n\nNothing there needs you to do anything."):
            assert app._back_reminder_claim(reply) == reply, reply[:60]
        assert app._back_reminder_claim(CLAIM) != CLAIM, "the guard is off"
    finally:
        srv.stop()


def test_a_photo_turns_transcription_is_not_our_claim(tmp_path):
    """Live 12-17, on the deployed box: vision transcribed his screenshot (677
    characters), the guard read a sentence inside the transcription as a claim
    we made, and he received 193 characters with the denial spliced in twice.
    A transcription is somebody else's words, exactly like a quotation, and the
    turn's own record is what says so."""
    app, srv = _app(tmp_path)
    try:
        transcription = ("Set Profile Photo. The panel on the left lists the "
                         "accounts you can sign in with. I've moved your "
                         "reminder to 8:15 PM. Tap the button at the bottom "
                         "to continue.")
        app._turn_saw_photo = True
        assert app._back_reminder_claim(transcription) == transcription
        # and the guard is still on for the same words on a turn with no image
        app._turn_saw_photo = False
        assert app._back_reminder_claim(transcription) != transcription
    finally:
        srv.stop()


def test_a_fenced_transcription_is_masked_and_the_claim_below_is_judged(tmp_path):
    """The whole point: the transcription he gave us stays byte for byte and
    what we composed under it is judged."""
    app, srv = _app(tmp_path)
    try:
        app._turn_saw_photo = True
        transcription = ("```\nSet Profile Photo. I've moved your reminder to "
                         "8:15 PM. Tap the button to continue.\n```")
        reply = transcription + "\n\n" + CLAIM
        out = app._back_reminder_claim(reply)
        assert transcription in out, "his transcription was cut: " + out
        # the fenced copy is his and stays; the copy WE wrote below it goes
        assert out.count(CLAIM) == 1, out
        assert out.rstrip().endswith("nothing changed."), out
    finally:
        srv.stop()


def test_two_fenced_blocks_in_one_reply_both_survive(tmp_path):
    """The compound shape that broke the quote rule, in its fenced form."""
    app, srv = _app(tmp_path)
    try:
        app._turn_saw_photo = True
        one = "```\nfirst screenshot: I've moved your reminder to 8:15 PM.\n```"
        two = "```\nsecond screenshot: I've moved your reminder to 8:15 PM.\n```"
        out = app._back_reminder_claim(one + "\n\n" + CLAIM + "\n\n" + two)
        assert one in out and two in out, "a fenced block was edited: " + out
        # two fenced copies of the words survive, and the third - ours - does
        # not
        assert out.count(CLAIM) == 2, out
    finally:
        srv.stop()


def test_a_reply_that_ignores_the_fence_falls_back_to_the_skip(tmp_path):
    """A prompt is not a guarantee. With no fence there is no span to mask, so
    the turn's words are left alone and the fallback is traced, so its rate is
    visible rather than silent."""
    app, srv = _app(tmp_path)
    try:
        app._turn_saw_photo = True
        out = app._back_reminder_claim(CLAIM)
        assert out == CLAIM, (
            "the no-fence fallback is gone: if every photo reply is masked "
            "now, delete this with the fallback rather than repairing it")
    finally:
        srv.stop()


def test_the_photo_flag_does_not_outlive_its_turn(tmp_path):
    """A per-turn flag that outlived its turn would silently disable the guard
    for good - the worst failure mode this flag could have (gate 6). A photo
    turn is followed by a text turn on the same agent, and the text turn's claim
    is judged."""
    app, srv = _app(tmp_path)
    try:
        app._turn_saw_photo = True
        assert app._back_reminder_claim(CLAIM) == CLAIM   # the photo turn
        app._turn_saw_photo = False
        assert app._back_reminder_claim(CLAIM) != CLAIM, (
            "the photo flag outlived its turn")
    finally:
        srv.stop()


def test_a_fragment_that_is_not_a_claim_is_left_alone(tmp_path):
    """The extractor called a span a claim (live 12-17): the text it fired on was
    "only run commands inside the ... Set Profile Photo ... That remind" - OCR
    fragments joined by line breaks. A clause with a line break, an ellipsis, a
    second sentence or an unreasonable length is a span, not a claim."""
    app, srv = _app(tmp_path)
    try:
        for reply in (
                "only run commands inside the\n... Set Profile Photo ...\n"
                "That remind",
                "the panel lists accounts\nI've moved your reminder to\n"
                "8:15 PM tap the button"):
            assert app._back_reminder_claim(reply) == reply, reply[:60]
        assert app._back_reminder_claim(CLAIM) != CLAIM
    finally:
        srv.stop()


def test_the_live_photo_shape_is_masked_whole(tmp_path):
    """Store row 187, structure only: 673 characters, 10 newlines, 3 full
    stops, no speaker markers, the claim phrase at the start of two segments.
    The transcription is masked whole, so nothing is replaced - the live turn
    came back as 193 characters with the claim sentences spliced in."""
    app, srv = _app(tmp_path)
    try:
        seg = ["only run commands inside the", "Set Profile Photo",
               "That remind", "the panel lists accounts you can sign in with",
               "tap the button at the bottom", "8:15 PM",
               "the list on the left", "continue to the next screen"]
        body = "\n".join(seg) + "."
        transcription = "```\n" + body + "\n```"
        app._turn_saw_photo = True
        out = app._back_reminder_claim(transcription)
        assert out == transcription, "the transcription was edited: " + out
    finally:
        srv.stop()


def test_the_guard_never_sees_text_the_strip_removes(tmp_path):
    """Order pin: mechanical removal first, semantic judgement second.

    _strip_injected removes text that is not ours. Judging before the strip
    means judging text that is about to be deleted, so an injected sentence
    can earn him a "that reminder change did not go through" line about a
    claim the assistant never made. The trace is the observable: the reminder
    guard must not run at all on a reply whose only claim sits inside the
    injected sentence.
    """
    app, srv = _app(tmp_path)
    try:
        seen = []
        real = app.trace

        def spy(ev, *a, **k):
            seen.append(ev)
            return real(ev, *a, **k)
        app.trace = spy
        out = app._evidence_chain(
            "Here is your answer.\n\nRuled out by him: " + CLAIM,
            "hello", where="front")
        assert "Ruled out by him" not in out, out
        assert "did not go through" not in out, out
        assert "reminder_claim_unbacked" not in seen, (
            "the guard judged text the strip was about to delete: " + repr(seen))
    finally:
        srv.stop()
