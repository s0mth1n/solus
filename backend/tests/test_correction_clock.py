"""The clock a correction reads is the clock the resolver reads.

REG-615's lane: "no wait, 5pm" after a stored fact left the old value in the
store while the reply said it had changed. The lane asks two questions and
used one pattern, digits with am/pm, for both:

    "does this stored sentence carry a clock?"  - to pick the row he means
    "where in it is that clock?"                - to replace it

So a row written "at 18:00", "at noon" or "at nine" was invisible to the
first question and the correction was silently dropped, and the second
question could not find a clock in "9:30 am" at all: it tokenises on word
characters, which splits that into 9, 30 and am, and no token is a clock. A
stored 9:30 am could not be corrected by any wording.

Two questions, two readers now. What the sentence means is the resolver's.
Where the clock sits is _clock_spans', because the swap REPLACES the text and
the resolver does not say where anything is.

WHY THE ASSERTIONS ARE ABOUT THE STORE AND NOT ABOUT THE RETURN VALUE: a
correction that lands can still come back False. Store.remember runs its own
write-time supersede check, so the old row can be retired before the swap's
own supersede() runs, and that call then reports "nothing to do" for a
correction that already happened. What a reader of these tests needs to know
is whether his row changed, so that is what they assert.
"""
from test_core import make_app, run


def _app(tmp_path, *texts):
    app, srv = make_app(tmp_path, {"front": []})
    for t in texts:
        assert app.store.remember("fact", t, source="chat")
    return app, srv


def _live(app):
    return [r["text"] for r in app.store.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL ORDER BY id")]


def _swap(app, q):
    return run(app._correction_swap(q, 11))


def test_a_stored_24_hour_clock_can_be_corrected(tmp_path):
    """The row the setter writes is 18:00; the lane only knew "6pm"."""
    app, srv = _app(tmp_path, "mom's flight is at 18:00")
    _swap(app, "no wait, 5pm")
    live = _live(app)
    assert "mom's flight is at 5pm" in live, live
    assert "mom's flight is at 18:00" not in live, live
    srv.stop()


def test_a_stored_clock_with_its_minutes_apart_can_be_corrected(tmp_path):
    """9:30 am split into three word tokens, and none of them is a clock, so
    the correction had nowhere to land however it was worded."""
    app, srv = _app(tmp_path, "the visa slot is 9:30 am")
    _swap(app, "no wait, 10:45 am")
    live = _live(app)
    assert "the visa slot is 10:45am" in live, live
    assert "the visa slot is 9:30 am" not in live, live
    srv.stop()


def test_a_stored_clock_written_as_a_word_can_be_corrected(tmp_path):
    """The resolver reads "noon"; the pattern never did."""
    app, srv = _app(tmp_path, "the table is booked for noon")
    _swap(app, "no wait, 1pm")
    live = _live(app)
    assert "the table is booked for 1pm" in live, live
    assert "the table is booked for noon" not in live, live
    srv.stop()


def test_the_row_he_is_correcting_is_the_newest_one_carrying_a_clock(tmp_path):
    """"no wait, 5pm" names no old value, so the subject is the conversation:
    the newest live row that carries a clock. A newer row with no clock in it
    must not swallow the correction."""
    app, srv = _app(tmp_path, "mom's flight is at 18:00",
                    "the plumber comes on tuesday")
    _swap(app, "no wait, 5pm")
    live = _live(app)
    assert "mom's flight is at 5pm" in live, live
    assert "the plumber comes on tuesday" in live, live
    srv.stop()


def test_a_correction_that_landed_is_not_reported_as_refused(tmp_path):
    """THE SAME DEFECT WEARING THE OPPOSITE COAT (main 12-17).

    Store.remember runs its own write-time supersede check, so by the time
    _correction_swap calls supersede() the old row is often already retired.
    supersede() then answers "no row changed in this call" - the same False
    it gives for a refusal - and the lane read that as refused: no line, no
    "changed", nothing said about a change the store had just made.

    A bool with two meanings is the defect, so this asserts what he gets: the
    swap reports the change and the line that says it.
    """
    app, srv = _app(tmp_path, "mom's flight is at 6pm")
    app._corr_line = None
    answered = _swap(app, "no wait, 5pm")
    # WHAT HE GETS FIRST, and the order is the point: on the tree this fixes,
    # the first assertion to fail must be the missing line, not a bool that
    # answered False. A test whose first assertion is the return value proves
    # a function answered differently; this one proves he was told.
    assert app._corr_line == "Changed it - that now says 5pm.", app._corr_line
    assert _live(app) == ["mom's flight is at 5pm"], _live(app)
    # and the answer, last, because the contract matters too - just not more
    # than the line he reads
    assert answered is True
    srv.stop()


def test_the_shape_that_already_worked_still_works(tmp_path):
    """The pattern's own notation, so the fix cannot be a regression dressed
    as one: "6pm" in the row, "5pm" in the correction."""
    app, srv = _app(tmp_path, "mom's flight is at 6pm")
    _swap(app, "no wait, 5pm")
    live = _live(app)
    assert "mom's flight is at 5pm" in live, live
    assert "mom's flight is at 6pm" not in live, live
    srv.stop()
