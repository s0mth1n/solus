"""WHERE HAVE I CORRECTED YOU (feature).

The store has known every replaced pair since it started superseding, and he
has only ever seen them one at a time - "this replaced the other value he has"
on a single answer. This is the set: what he changed his mind about, newest
first, with both dates, so he can ask for it in one sentence.
"""
import tempfile

import pytest

from stick.store import Store


def _store():
    st = Store(tempfile.mkdtemp())
    st.remember("fact", "the gate code is 4417", source="chat",
                trust="owner")
    st.remember("fact", "the gate code is 4418", source="chat",
                trust="owner")
    # the day composer retires the row it replaces at write time; that is
    # what supersede() is, and the list has to carry those pairs too
    old_id = st.remember("fact", "my flight is to Goa", source="chat",
                         trust="owner")
    new_id = st.remember("fact", "my flight is to Delhi", source="chat",
                         trust="owner")
    st.supersede(old_id, new_id)
    st.remember("fact", "the boiler is serviced in may", source="chat",
                trust="owner")
    return st


def test_every_replaced_pair_is_listed_with_both_sides():
    st = _store()
    got = st.corrections()
    was = {c["was"] for c in got}
    now = {c["now"] for c in got}
    assert "the gate code is 4417" in was, got
    assert "the gate code is 4418" in now, got
    assert "my flight is to Goa" in was, got
    assert "my flight is to Delhi" in now, got
    # a fact he never changed is not a correction
    assert not any("boiler" in c["was"] or "boiler" in c["now"]
                   for c in got), got


def test_the_newest_correction_comes_first():
    st = _store()
    got = st.corrections()
    assert got[0]["now"] == "my flight is to Delhi", got


def test_the_list_is_bounded():
    st = _store()
    assert len(st.corrections(limit=1)) == 1


def test_nothing_corrected_is_an_empty_list_not_an_error():
    st = Store(tempfile.mkdtemp())
    st.remember("fact", "the boiler is serviced in may", source="chat",
                trust="owner")
    assert st.corrections() == []


# ---- and the sentence he would actually say ----------------------------

import asyncio

from test_core import _texts, make_app, run


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}] * 6,
                                   "memory": [{"content": "NOTHING"}] * 6})
    app.cfg.auto_memory = True
    return app, srv


def test_asking_in_chat_lists_what_he_changed(tmp_path):
    app, srv = _app(tmp_path)
    app.store.remember("fact", "the gate code is 4417", source="chat",
                       trust="owner")
    app.store.remember("fact", "the gate code is 4418", source="chat",
                       trust="owner")

    async def go():
        await app.handle({"text": "where have I corrected you",
                          "message_id": 1})
        await asyncio.sleep(0.2)

    run(go())
    srv.stop()
    # what he is SENT, not the stored copy: the store redacts four-digit
    # numbers on the way in, so the stored line reads "[redacted]" where the
    # code was - correct for a log, useless as evidence of the reply
    said = " ".join(_texts(app))
    assert "4417" in said and "4418" in said, said
