"""A correction of the same thing replaces the row, and he is told which it was.

Measured on main 12-16: "my flight is to Goa on friday" then "no, my flight is
to Delhi on friday" left TWO live rows, both confirmed, and both replies said
"Noted". The two subject keys are "flight goa" and "flight delhi", so neither
is the same subject and neither is a subset of the other, and the correction
path never opened.

A correction of the same thing is the case a person actually means: same
possessor, same head noun, a different qualifier. That replaces the row. A
different thing - his sister's flight - stays its own row, and the reply says
which of the two it did.
"""
import asyncio

from test_core import make_app, run


def _app(tmp_path):
    return make_app(tmp_path, {"front": [{"content": "ok"}] * 10,
                               "memory": [{"content": "NOTHING"}] * 8,
                               "quick": [{"content": "ok"}] * 6})


def _send(app, texts):
    async def go():
        for i, t in enumerate(texts, 1):
            await app.handle({"text": t, "message_id": i, "chat_id": 555})
            await asyncio.sleep(0.3)
    run(go())
    live = [r["text"] for r in app.store.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL ORDER BY id")]
    said = [b for k, b in app.tg.sent if k == "text"]
    return live, said


def test_a_correction_of_the_same_thing_replaces_the_row(tmp_path):
    app, srv = _app(tmp_path)
    live, said = _send(app, ["my flight is to Goa on friday",
                             "no, my flight is to Delhi on friday"])
    srv.stop()
    assert len(live) == 1, live
    assert "Delhi" in live[0] and "Goa" not in live[0], live


def test_he_is_told_which_of_the_two_it_used(tmp_path):
    app, srv = _app(tmp_path)
    _live, said = _send(app, ["my flight is to Goa on friday",
                              "no, my flight is to Delhi on friday"])
    srv.stop()
    assert said[0].startswith("Noted"), said
    assert "had" not in said[0].lower() and "replac" not in said[0].lower(), \
        said[0]
    # the correction says what it corrected, so a silent replacement does not
    # read as a second note
    assert ("had" in said[1].lower() or "replac" in said[1].lower()), said[1]
    assert "Goa" in said[1], said[1]


def test_a_different_thing_is_a_new_row_not_a_correction(tmp_path):
    app, srv = _app(tmp_path)
    live, said = _send(app, ["my flight is to Goa on friday",
                             "my sister's flight is to Delhi on friday"])
    srv.stop()
    assert len(live) == 2, live
    assert "replac" not in said[1].lower() and "had" not in said[1].lower(), \
        said[1]


def test_a_correction_with_nothing_to_correct_says_so(tmp_path):
    app, srv = _app(tmp_path)
    live, said = _send(app, ["actually the dentist appointment is on tuesday"])
    srv.stop()
    assert len(live) == 1, live
    # "which of the two it used" includes the case where it used neither
    assert "new" in said[0].lower(), said[0]


def test_an_interview_and_its_prep_are_two_things(tmp_path):
    """Same first word, different thing. "my interview is with Acme" and "my
    interview prep" share "interview" and nothing else that matters, so the
    first-word rule retired a real fact (gate 7, 12-16)."""
    app, srv = _app(tmp_path)
    live, said = _send(app, ["my interview is with Acme on friday",
                             "no, my interview prep is on friday"])
    srv.stop()
    assert len(live) == 2, live
    assert any("Acme" in r for r in live), live
    # and it says which of the two it used: a new row, not a replacement
    assert "new row" in said[1].lower(), said[1]
    assert "i had" not in said[1].lower(), said[1]


def test_a_parcel_for_someone_and_a_parcel_pickup_are_two_things(tmp_path):
    app, srv = _app(tmp_path)
    live, said = _send(app, ["the parcel is for Ravi on friday",
                             "no, the parcel pickup is on friday"])
    srv.stop()
    assert len(live) == 2, live
    assert any("Ravi" in r for r in live), live
    assert "new row" in said[1].lower(), said[1]
    assert "i had" not in said[1].lower(), said[1]
