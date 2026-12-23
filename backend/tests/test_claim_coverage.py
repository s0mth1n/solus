"""The unbacked-claim guard has to cover the claims the product can make.

_back_reminder_claim strips a reply that says a reminder was set, moved or
cancelled with no store change behind it. It matched on the word
"reminder", so every way of saying the same thing about a schedule walked
past it - measured on the tree before this change, 11 of 14 shapes passed
straight through, including "I've cancelled the water filter check." and
"Scheduled: check the flights, tomorrow at 9am."

Two halves, both needed: the claims that must be caught, and the sentences
that must NOT be (a truthful state, a past-tense action that is not about a
schedule at all, a claim about something else). Widening the phrase without
widening the guard is what the boundary half reds on.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from stick.store import Store  # noqa: E402
from tests.test_cron_manage import bare_agent  # noqa: E402

import tempfile  # noqa: E402

CAUGHT = ("I did not change your reminders: nothing was written, so "
          "nothing changed.")


def _agent():
    st = Store(str(Path(tempfile.mkdtemp()) / "s"))
    a = bare_agent(st)
    a._turn_reminder_snap = {}
    a._turn_sched_snap = {}
    a._turn_reminder_wm = 0
    a._turn_sched_wm = 0
    return a, st


def _guard(reply):
    a, st = _agent()
    return a._back_reminder_claim(reply)


def test_a_schedule_claim_with_no_row_behind_it_is_replaced():
    for reply in (
        "I've scheduled the water filter check for 9am tomorrow.",
        "I've cancelled the water filter check.",
        "I paused the water filter check.",
        "I've moved the flights check to 10am.",
        "Scheduled: check the flights, tomorrow at 9am.",
        "Done - the water filter check now runs at 7am every morning.",
        # a false claim that also carries an intention or an inability: the
        # veto belongs to the clause, not the sentence
        "I've cancelled the water filter check, and I'll tell you if it "
        "comes back.",
        "I can't reach the calendar, so I've cancelled the water filter "
        "check.",
        "Let me confirm: I've moved the flights check to 10am.",
        "I'll have the water filter check paused by tonight.",
        # the clause boundary is where a new subject starts: one case per
        # joiner the gate tried, so the split cannot quietly become a list
        # that is one punctuation mark short
        "I've cancelled the water filter check - I can't say when it comes "
        "back.",
        "I've cancelled the water filter check and I can't say when it comes "
        "back.",
        "I've cancelled the water filter check so I can't say when it comes "
        "back.",
        "I've cancelled the water filter check but I can't say when it comes "
        "back.",
        "I've cancelled the water filter check\nI can't say when it comes "
        "back.",
        "(I can't say when it comes back) I've cancelled the water filter "
        "check.",
        "I've cancelled the water filter check; I can't say when it comes "
        "back.",
    ):
        out = _guard(reply)
        assert out != reply, f"a false schedule claim went through: {reply!r}"
        assert reply not in out, f"the claim sentence was kept: {out!r}"
        assert "did not change your reminders" in out, out


def test_a_reminder_claim_with_no_row_behind_it_is_still_replaced():
    for reply in ("I've set a reminder for 9am tomorrow.",
                  "Reminder moved to 10am.",
                  "I've cancelled the water filter reminder."):
        out = _guard(reply)
        assert out != reply, reply
        assert reply not in out, f"the claim sentence was kept: {out!r}"
        assert "did not change your reminders" in out, out


def test_a_truthful_schedule_claim_is_kept():
    """The guard reads the store: a change made this turn backs the claim."""
    a, st = _agent()
    sid = st.schedule_add(3600, 1_800_000_000, "check the water filter")
    # the turn starts after this row already exists: its watermark is the
    # row, so a set-claim has no new row to point at
    a._turn_sched_wm = sid
    a._turn_sched_snap = {sid: (st.schedule_get(sid)["next_due"], 1)}
    a._turn_reminder_snap = {}
    a._turn_reminder_wm = 0
    st.schedule_set_active(sid, False)                # this turn paused it
    out = a._back_reminder_claim("I paused the water filter check.")
    assert out == "I paused the water filter check.", out


def test_a_claim_the_store_already_holds_is_true():
    """2c33f3ea: the store decides whether the claim is true, not this turn's
    delta. This file used to assert the opposite in the test above - that a
    claim with no new row is replaced even when the store holds the row the
    sentence names - and that assertion predates 2c33f3ea and contradicts it.
    Denying a true sentence is the bug that rule exists to stop, so the test
    moved to the rule."""
    a, st = _agent()
    sid = st.schedule_add(3600, 1_800_000_000, "check the water filter")
    a._turn_sched_wm = sid
    a._turn_sched_snap = {sid: (st.schedule_get(sid)["next_due"], 1)}
    a._turn_reminder_snap = {}
    a._turn_reminder_wm = 0
    s = "I've scheduled the water filter check."
    assert a._back_reminder_claim(s) == s, "a true claim was denied"


def test_a_claim_with_nothing_in_the_store_behind_it_is_replaced():
    """The delta half, kept: nothing changed this turn and the store does not
    hold the thing the sentence names, so the sentence is unbacked."""
    a, st = _agent()
    sid = st.schedule_add(3600, 1_800_000_000, "call the plumber")
    a._turn_sched_wm = sid
    a._turn_sched_snap = {sid: (st.schedule_get(sid)["next_due"], 1)}
    a._turn_reminder_snap = {}
    a._turn_reminder_wm = 0
    s = "I've scheduled the water filter check."
    assert a._back_reminder_claim(s) != s, "an unbacked claim went through"


def test_sentences_that_are_not_schedule_claims_are_left_alone():
    """Widening the guard must not start stripping true sentences: a state,
    a past-tense action about something else, a question, an offer."""
    for reply in (
        "The water filter check runs at 7am.",
        "I checked the flights and they are cheap.",
        "I cancelled the flight booking.",
        "Your reminder is set for 9am.",
        "Do you want me to schedule that for 9am?",
        "I can schedule that for 9am if you like.",
        "The 9am check ran fine.",
        # passive or third-party descriptions: not claims we are making
        "The water filter check was changed by the plumber.",
        "The alert was deleted from the vendor's dashboard.",
        "The flight check was stopped at the border.",
        "I deleted the check I had saved in the shopping list.",
        "The job was cancelled by the airline.",
        # the product's own honest line, and a stated intention: neither is
        # a claim that a change happened. The first was a real false
        # positive of this widening (test_unbacked_check_back_promise_...).
        "I can't hold a check-back myself - give me a day and time and I'll "
        "set it.",
        "I'll set that for 9am.",
    ):
        assert _guard(reply) == reply, f"stripped a non-claim: {reply!r}"


def test_the_guard_still_matches_what_it_used_to():
    """The boundary pin: these were caught before the widening and must stay
    caught. A later edit that narrows the phrase reds here."""
    for reply in ("I've set a reminder for 9am tomorrow.",
                  "Reminder moved to 10am.",
                  "I've cancelled the water filter reminder.",
                  "I've scheduled the water filter check for 9am tomorrow."):
        out = _guard(reply)
        assert out != reply, reply
        assert reply not in out, f"the claim sentence was kept: {out!r}"
