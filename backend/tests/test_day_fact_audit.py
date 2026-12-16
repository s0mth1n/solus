"""Every retirement of a fact says why, in a name a reader can sort on.

Measured before this (12-16): after "the shoot is on friday" then "actually
the shoot is on saturday", the retired row still carried its text, its
successor id and valid_to - the fact was safe - and the audit table was empty.
Nothing said which rule retired it, so a reader could not tell the deliberate
ambiguous merge from a wrong one without re-deriving the rule from the two
sentences.

Two doors retire a fact and both are covered here: the day path's own
correction loop, and the write-side restatement dedupe in store._remember,
which retired "the dinner with sam and priya" when he said "the dinner" and
wrote nothing at all.
"""
import asyncio

from solus.store import Store
from test_core import make_app, run


def _app(tmp_path):
    return make_app(tmp_path, {"front": [{"content": "ok"}] * 12,
                               "memory": [{"content": "NOTHING"}] * 8,
                               "quick": [{"content": "ok"}] * 6})


def _send(app, texts):
    async def go():
        for i, t in enumerate(texts, 1):
            await app.handle({"text": t, "message_id": i, "chat_id": 555})
            await asyncio.sleep(0.3)
    run(go())


def _audit(app):
    return [(r["id"], r["action"], r["detail"] or "")
            for r in app.store.db.execute(
                "SELECT id, action, detail FROM audit ORDER BY id")]


def _live(app):
    return [r["text"] for r in app.store.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL ORDER BY id")]


def test_a_same_subject_correction_names_its_rule(tmp_path):
    app, srv = _app(tmp_path)
    _send(app, ["the shoot is on friday", "actually the shoot is on saturday"])
    srv.stop()
    rows = _audit(app)
    assert len(rows) == 1, rows
    _id, action, detail = rows[0]
    assert action == "day_fact_replaced_same", rows
    assert "old=1" in detail and "new=2" in detail, detail


def test_a_value_slot_correction_names_its_rule(tmp_path):
    app, srv = _app(tmp_path)
    _send(app, ["my flight is to Goa on friday",
                "no, my flight is to Delhi on friday"])
    srv.stop()
    rows = _audit(app)
    assert [a for _i, a, _d in rows] == ["day_fact_replaced_value_slot"], rows


def test_a_subset_correction_names_its_rule(tmp_path):
    app, srv = _app(tmp_path)
    _send(app, ["the shoot is on friday", "move the tablecraft shoot to monday"])
    srv.stop()
    rows = _audit(app)
    assert [a for _i, a, _d in rows] == ["day_fact_replaced_subset"], rows


def test_the_write_side_dedupe_says_why_too(tmp_path):
    app, srv = _app(tmp_path)
    _send(app, ["the dinner with sam and priya is on friday",
                "no, the dinner is on friday"])
    srv.stop()
    rows = _audit(app)
    assert [a for _i, a, _d in rows] == ["row_replaced_restatement"], rows
    assert "old=1" in rows[0][2] and "new=2" in rows[0][2], rows[0][2]


def test_two_corrections_read_in_order_from_the_audit_alone(tmp_path):
    """A reader with the audit and the rows, and not the two sentences, can
    follow the chain: 1 replaced by 2, 2 replaced by 3, 3 live."""
    app, srv = _app(tmp_path)
    _send(app, ["the shoot is on friday", "actually the shoot is on saturday",
                "no, the shoot is on sunday"])
    srv.stop()
    chain = []
    for _id, _action, detail in _audit(app):
        old = int(detail.split("old=")[1].split()[0])
        new = int(detail.split("new=")[1].split()[0])
        chain.append((old, new))
    assert chain == [(1, 2), (2, 3)], chain
    assert len(_live(app)) == 1 and "Sunday" in _live(app)[0], _live(app)


def test_both_texts_pass_through_the_stores_redaction(tmp_path, monkeypatch):
    app, srv = _app(tmp_path)
    real = Store.redact_text
    seen = []

    def spy(text):
        seen.append(text)
        return real("SECRET-" + str(len(seen)))

    monkeypatch.setattr(Store, "redact_text", staticmethod(spy))
    _send(app, ["the shoot is on friday", "actually the shoot is on saturday"])
    srv.stop()
    detail = _audit(app)[0][2]
    # the detail carries what redaction returned, never the raw sentence
    assert "SECRET-" in detail, detail
    assert "18 Dec 2026" not in detail, detail
    assert len(seen) >= 2, seen


def test_the_third_door_says_why_too(tmp_path):
    """The swap door retires a row too, and it wrote nothing (gate, 12-16):
    audit [] after a correction that changed the live row."""
    app, srv = _app(tmp_path)
    _send(app, ["the shoot is on friday",
                "i meant sunday not friday for the shoot"])
    srv.stop()
    rows = _audit(app)
    assert [a for _i, a, _d in rows] == ["day_fact_replaced_swap"], rows
    assert "old=1" in rows[0][2] and "new=2" in rows[0][2], rows[0][2]


def test_every_door_names_its_rule_in_the_same_vocabulary(tmp_path):
    """Three doors, one shape: day_fact_replaced_* for the day path, so a
    reader can sort on the action and tell which rule decided."""
    seen = set()
    for texts in (["the shoot is on friday", "actually the shoot is on saturday"],
                  ["my flight is to Goa on friday",
                   "no, my flight is to Delhi on friday"],
                  ["the shoot is on friday",
                   "move the tablecraft shoot to monday"],
                  ["the shoot is on friday",
                   "i meant sunday not friday for the shoot"]):
        sub = tmp_path / ("door%d" % len(seen))
        sub.mkdir()
        app, srv = _app(sub)
        _send(app, texts)
        srv.stop()
        seen |= {a for _i, a, _d in _audit(app)}
    assert seen == {"day_fact_replaced_same", "day_fact_replaced_value_slot",
                    "day_fact_replaced_subset", "day_fact_replaced_swap"}, seen
