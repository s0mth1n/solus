"""Row 133, the speaking half: a stated value that never landed is said.

The path a stated fact takes: his message -> _memory_extract (spawned after
the turn) -> _auto_remember, where the extractor stores what it keeps ->
store.stated_not_stored(text, msg_id) compares the numbers and dates he stated
against what the store now holds -> and, when something is missing, an audit
row, a trace, and one line to him that names a COUNT and never the values.

Where it used to stop, twice over:
- the report called gap_note/gap_fields as methods on the store when they are
  module functions, so the AttributeError was swallowed by a bare except and
  nothing at all happened (fixed on main);
- with that fixed, the line itself is the last link, and nothing tested it -
  which is what this file pins. Revert the await _say(...) block in
  _memory_extract and this reds; the helper tests in test_stated_not_stored.py
  stay green, which is exactly how the loss was invisible before.

The values never reach the line: the same rule that keeps a card number out of
the audit row applies to a reply, which would put it in his history again.
"""
import asyncio

from test_core import make_app

K2 = ("mom's flight lands 6pm sunday. my sister is called Meera")


def _drive(tmp_path):
    # the memory lane keeps nothing, so both stated values are missing
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}] * 4,
                                   "memory": [{"content": "fact: my sister is called Meera"}] * 4,
                                   "quick": [{"content": "ok"}] * 4})
    sent = []
    orig = app.tg.send

    async def send(t, *a, **k):
        sent.append(str(t))
        return await orig(t, *a, **k)
    app.tg.send = send
    asyncio.run(app._memory_extract(K2, 1, False))
    srv.stop()
    return app, sent


def test_a_stated_value_that_never_landed_is_said_out_loud(tmp_path):
    app, sent = _drive(tmp_path)
    said = [t for t in sent if "did not make it into memory" in t]
    assert len(said) == 1, sent
    line = said[0]
    # it names a count, never the values
    assert "2 things" in line, line
    assert "6pm" not in line and "sunday" not in line.lower(), line


def test_the_audit_row_is_written_beside_it(tmp_path):
    app, _sent = _drive(tmp_path)
    rows = app.store.db.execute(
        "SELECT detail FROM audit WHERE action='stated_not_stored'"
    ).fetchall()
    assert rows, "no audit row for a dropped stated value"
    detail = str(rows[0]["detail"])
    assert "6pm" not in detail and "sunday" not in detail.lower(), detail
