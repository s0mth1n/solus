"""KEEP A FACT FOREVER, FROM CHAT (feature).

The app can pin the row it is showing; in chat he has no way to say it, which
is where he thinks of it: "keep the flat deposit forever", "don't ever forget
the gate code". A pinned fact is not curated away and is reported rather than
deleted when he forgets the topic.
"""
import tempfile

import pytest

from solus.store import Store


def _store():
    st = Store(tempfile.mkdtemp())
    st.remember("fact", "the flat deposit is 40k", source="chat",
                trust="owner", chat_id="tg:111")
    st.remember("fact", "the flat viewing is saturday", source="chat",
                trust="owner", chat_id="app")
    st.remember("fact", "the gate code is 4418", source="chat",
                trust="owner", chat_id="tg:111")
    return st


def test_keeping_a_subject_pins_every_fact_about_it():
    st = _store()
    out = st.pin_subject("the flat")
    assert out["count"] == 2, out
    rows = st.db.execute(
        "SELECT text, pinned FROM memory ORDER BY id").fetchall()
    pinned = {r[0] for r in rows if r[1]}
    assert pinned == {"the flat deposit is 40k",
                      "the flat viewing is saturday"}, pinned
    assert "the gate code is 4418" not in pinned, pinned


def test_a_pinned_fact_is_reported_rather_than_deleted_when_he_forgets():
    st = _store()
    st.pin_subject("the flat deposit")
    out = st.forget_now("the flat")
    assert out["remaining"]["pinned_memories"] >= 1, out
    live = [r[0] for r in st.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL").fetchall()]
    assert any("deposit" in t for t in live), live


def test_letting_it_go_unpins_it_again():
    st = _store()
    st.pin_subject("the flat")
    out = st.pin_subject("the flat", pinned=False)
    assert out["count"] == 2, out
    pinned = [r[0] for r in st.db.execute(
        "SELECT text FROM memory WHERE pinned=1").fetchall()]
    assert pinned == [], pinned


# ---- the same thing said in chat ---------------------------------------

import asyncio

from test_core import make_app, run


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}] * 6,
                                   "memory": [{"content": "NOTHING"}] * 6})
    # the memory step is off by default in the harness, and a pin is a
    # memory write: without this the turn skips the step and pins nothing
    app.cfg.auto_memory = True
    return app, srv


def test_keeping_it_in_chat_pins_the_row(tmp_path):
    app, srv = _app(tmp_path)
    app.store.remember("fact", "the flat deposit is 40k", source="chat",
                       trust="owner", chat_id="tg:111")

    async def go():
        await app.handle({"text": "keep the flat deposit forever",
                          "message_id": 1})
        await asyncio.sleep(0.2)

    run(go())
    srv.stop()
    rows = app.store.db.execute(
        "SELECT text, pinned FROM memory WHERE instr(lower(text), "
        "'deposit') > 0").fetchall()
    assert rows and any(r[1] for r in rows), [tuple(r) for r in rows]


def test_never_forget_is_a_keep_and_not_a_delete(tmp_path):
    """'never forget the gate code' must not go down the delete path: the
    forget cue is anchored at the start of the sentence and the pin branch
    runs first. And the sentence itself is NOT stored as a fact - the pin
    path has read it, so the extractor does not - because that noise row
    outranked the fact it had just pinned."""
    app, srv = _app(tmp_path)
    app.store.remember("fact", "the gate code is 4418", source="chat",
                       trust="owner", chat_id="tg:111")

    async def go():
        await app.handle({"text": "never forget the gate code",
                          "message_id": 1})
        await asyncio.sleep(0.2)

    run(go())
    srv.stop()
    rows = app.store.db.execute(
        "SELECT text, pinned FROM memory ORDER BY id").fetchall()
    assert [r["text"] for r in rows] == ["the gate code is 4418"], \
        [tuple(r) for r in rows]
    assert rows[0]["pinned"] == 1, tuple(rows[0])
    # and the answer he asks for leads with the fact, not with the keep
    served = app.store.recall("what is the gate code", now=1e9)
    assert served and "4418" in served[0], served


@pytest.mark.parametrize("said", [
    "never, ever forget the gate code",
    "don't ever forget the gate code",
    "do not ever forget the gate code",
    "always remember the gate code",
    "pin the gate code",
])
def test_the_phrasings_he_actually_uses_all_keep_it(tmp_path, said):
    """The cue wanted 'never forget' adjacent, so 'never, ever forget' and
    "don't ever forget" pinned nothing and nothing said so."""
    app, srv = _app(tmp_path)
    app.store.remember("fact", "the gate code is 4418", source="chat",
                       trust="owner", chat_id="tg:111")

    async def go():
        await app.handle({"text": said, "message_id": 1})
        await asyncio.sleep(0.2)

    run(go())
    srv.stop()
    rows = app.store.db.execute(
        "SELECT text, pinned FROM memory WHERE instr(lower(text), "
        "'gate code') > 0").fetchall()
    assert rows and rows[0]["pinned"] == 1, (said, [tuple(r) for r in rows])


def test_keeping_something_it_does_not_have_says_so():
    """A keep that matched nothing must not pass as a keep: the prestep knows
    the count, and the reply is owed it."""
    st = _store()
    st.pin_subject("the boat licence")     # nothing matches
    assert st.pin_subject("the boat licence")["count"] == 0
