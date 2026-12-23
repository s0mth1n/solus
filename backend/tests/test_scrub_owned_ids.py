"""What the outgoing scrubber removes, and what it must not (12-16).

The ids guard used to delete every "#" followed by digits. That is exactly how
a person writes a reference number, and the deletion was silent: "Ref #4471-A"
became "Ref -A" and "Page 12 of #100" became "Page 12 of." - sentences he
cannot act on that still read as if they were complete.

The rule is now: a bare "#n" goes only when this box owns that number. A
number it cannot attribute goes through, because an outgoing filter fails
CLOSED when what it hides is a secret and fails OPEN when what it hides is
cosmetic (visible.scrub_ids).

Every row of the table is here, the survivors included: a test that only
asserted the broken shapes get fixed would pass on a rule that eats
everything.
"""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest

from stick import outgoing
from test_core import make_app, run


def _app(tmp_path):
    return make_app(tmp_path, {"front": [], "worker": []})


SURVIVES = [
    "Your pickup PIN is 4821.",
    "Your OTP is 904213, valid 5 minutes.",
    "Order 447193 is confirmed.",
    "Plate MH12AB1234 is at the gate.",
    "Confirmation code CONF-8891-XY.",
    "Ticket 88-2211 is booked.",
    "Tracking 1Z999AA10123456784.",
    "Flight 6E-2041 at 18:40.",
    "Booking ref #A-77Q2.",
    "Seat #12A.",
    "Use code #SAVE20.",
    "Order 12, room 402.",
    # the shapes the old rule ate, in sentences that still parsed
    "Room #402, key at the desk.",
    "Order #4471 has shipped.",
    "Invoice #12 is due.",
    "Gate code #4821.",
    "Ref #4471-A at the desk.",
    "Booking (#8891) confirmed.",
    "Page 12 of #100.",
]


@pytest.mark.parametrize("text", SURVIVES)
def test_an_identifier_he_must_act_on_survives(text, tmp_path):
    app, srv = _app(tmp_path)
    try:
        out, _changed = outgoing.apply(text, outgoing.Ctx(app=app))
        assert out == text, out
    finally:
        srv.stop()


def test_the_boxes_own_ids_are_still_removed(tmp_path):
    """The rule is about authorship, not shape: a row this box owns is
    bookkeeping and goes, whichever way it was written."""
    app, srv = _app(tmp_path)
    try:
        sid = app.store.schedule_add(1800, time.time() + 600, "check the train")
        for text, want in (
                (f"Job #{sid} is due.", "Job is due."),
                (f"Job (#{sid}) is due.", "Job is due."),
                (f"task #{sid} finished.", "your task finished.")):
            out, _changed = outgoing.apply(text, outgoing.Ctx(app=app))
            assert out == want, (text, out)
        # and the same sentence with a number it does not own is untouched
        out, _changed = outgoing.apply(f"Job #{sid + 900} is due.",
                                       outgoing.Ctx(app=app))
        assert out == f"Job #{sid + 900} is due.", out
    finally:
        srv.stop()


def test_a_scrub_that_cannot_ask_lets_the_text_through():
    """Fail open: no store, no answer, no deletion. A bare "#12" in a reply is
    a small oddity; a deleted reference number is a reply he cannot act on."""
    from stick.visible import scrub_ids
    assert scrub_ids("Order #4471 shipped.") == "Order #4471 shipped."
    assert scrub_ids("Booking (#8891).") == "Booking (#8891)."
