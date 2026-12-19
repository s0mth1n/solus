"""Row 133, the speaking half: a stated value that never landed is said.

The path a stated fact takes: his message -> _memory_extract (spawned after
the turn) -> _auto_remember, where the extractor stores what it keeps ->
store.stated_not_stored(text, msg_id) compares the numbers and dates he stated
against what the store now holds -> and, when something is missing, an audit
row, a trace, and one line to him that names the phrase he used (12-18: a
count told him something was lost and gave him nothing to do about it).

Where it used to stop, twice over:
- the report called gap_note/gap_fields as methods on the store when they are
  module functions, so the AttributeError was swallowed by a bare except and
  nothing at all happened (fixed on main);
- with that fixed, the line itself is the last link, and nothing tested it -
  which is what this file pins. Revert the await _say(...) block in
  _memory_extract and this reds; the helper tests in test_stated_not_stored.py
  stay green, which is exactly how the loss was invisible before.

The phrase is his own words, so nothing new is disclosed, and it still goes
through Store.redact_text on the way out: a line is written to the messages
table as well as sent, which is the same reason the audit row carries no
values.
"""
import asyncio

from test_core import make_app

K2 = ("mom's flight lands 6pm sunday. my sister is called Meera")


def _drive(tmp_path):
    # A WRITE THAT DOES NOT LAND (12-19). This used to be produced by the
    # product itself: the memory lane kept the sister and the flight was
    # dropped, which is the loss this file was written about. The flight now
    # lands (row 17's floor runs per sentence), so the lost write is made
    # here instead - the store refuses the row - because what this file pins
    # is the LAST link: when a stated value does not land, he is told. Delete
    # the refusal and both tests red, which is the link failing, not the
    # fixture.
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}] * 4,
                                   "memory": [{"content": "fact: my sister is called Meera"}] * 4,
                                   "quick": [{"content": "ok"}] * 4})
    _remember = app.store.remember

    def _refuse_the_flight(*a, **kw):
        if "flight" in str(a[1] if len(a) > 1 else "").lower():
            return None
        return _remember(*a, **kw)
    app.store.remember = _refuse_the_flight
    sent = []
    orig = app.tg.send

    async def send(t, *a, **k):
        sent.append(str(t))
        return await orig(t, *a, **k)
    app.tg.send = send
    asyncio.run(app._memory_extract(K2, 1, False))
    srv.stop()
    return app, sent


def test_a_stated_value_that_never_landed_is_named_back_to_him(tmp_path):
    app, sent = _drive(tmp_path)
    said = [t for t in sent if "did not keep" in t]
    assert len(said) == 1, sent
    line = said[0]
    # it names the thing in his own words, so he knows what to repeat
    assert "6pm" in line, line
    assert "say it again" in line.lower(), line
    # and the count is gone: a count told him something was lost and gave
    # him nothing to do about it
    assert "did not make it into memory" not in line, line


def _extract(tmp_path, text):
    app, srv = make_app(tmp_path, {   # no front lane: this drives the line itself
                                   "memory": [{"content":
                                               "fact: my sister is called Meera"
                                               }] * 4,
                                   "quick": [{"content": "ok"}] * 4})
    sent = []
    orig = app.tg.send

    async def send(t, *a, **k):
        sent.append(str(t))
        return await orig(t, *a, **k)
    app.tg.send = send
    asyncio.run(app._memory_extract(text, 1, False))
    srv.stop()
    return sent


def test_a_card_number_in_the_named_phrase_never_reaches_the_line(tmp_path):
    """The phrase is his own words, and it still goes through the redactor:
    a line is written to the messages table as well as sent, which is the
    same reason the audit row carries no values."""
    sent = _extract(tmp_path, "the gate code is 48291 and my sister is "
                              "called Meera")
    said = [t for t in sent if "did not keep" in t]
    assert said, sent
    assert "48291" not in said[0], said[0]


def test_a_declined_card_is_not_asked_for_again(tmp_path):
    """A message carrying a card is refused whole by the secret guard ("keep
    it out of chat and I'll treat it as unsaid"), so the number is not a
    stated value that went missing: no line asks him to say it again, and
    no line carries any of its digits (B16, 12-19). This test used to drive
    the redactor with this message and assert the "did not keep" line was
    said; that line was the defect, and redact() kept twelve of the sixteen
    digits of "my card number is 4111 1111 1111 1111" in it."""
    sent = _extract(tmp_path, "my card is 4111 1111 1111 1111 and my sister "
                              "is called Meera")
    blob = " ".join(sent)
    assert "did not keep" not in blob and "say it again" not in blob.lower(), sent
    assert "4111" not in blob and "1111" not in blob, sent


def test_the_audit_row_is_written_beside_it(tmp_path):
    app, _sent = _drive(tmp_path)
    rows = app.store.db.execute(
        "SELECT detail FROM audit WHERE action='stated_not_stored'"
    ).fetchall()
    assert rows, "no audit row for a dropped stated value"
    detail = str(rows[0]["detail"])
    assert "6pm" not in detail and "sunday" not in detail.lower(), detail
