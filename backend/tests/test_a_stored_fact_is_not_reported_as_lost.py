"""A fact the store holds is never announced as lost.

Measured 12-19, from the red that started it: he said "the boiler service is on
3 march", the composer stored "the boiler service is on Wednesday 3 Mar 2027",
and stated_not_stored compared his words against that row as plain text. "3
march" is not a substring of "3 Mar 2027", so a fact the store was holding read
as missing and he heard "I did not keep what you told me about 'the boiler
service is on 3 march'".

That is the opposite lie to the one the check exists for, and it is worse for
him: a dropped fact he can restate, but a fact that is there and called lost
teaches him the store cannot be trusted, and he restates it into a duplicate.

Both sides are normalised before they are compared now - month names to three
letters, weekdays to theirs, ordinals to their number - and a value that is
still not a substring is asked of its parts, because the composer also reorders
the words around the date.

Two directions, because only one of them is the fix and the other is the guard:
a value the store holds says nothing, and a value it does not hold still
speaks.

THE TRADE, CHOSEN RATHER THAN MISSED (12-19). A value whose normalised form is
not a substring is accepted when ONE ROW carries both its number and its month,
which is the row the composer built for that date: "3 march" is not satisfied
by a row holding "3 april" and another holding "5 march", because neither row
carries both parts. The parts are not required to sit next to each other,
because the composer puts a day name and a year around them.

What would make it tight is matching with the composer's own date grammar
instead of a substring test. That is a bigger change than the failure it would
prevent, and the failure being prevented - telling him a date the store holds
was lost - is the one that teaches him a working store cannot be trusted. So
this is a deliberate direction, and the next person should change it with the
grammar rather than by loosening the test.
"""
import asyncio

from solus.store import Store
from test_core import make_app


def test_a_date_the_composer_rewrote_is_not_missing(tmp_path):
    """The store holds it in the composer's spelling; his spelling is the same
    date, and the answer is that nothing is missing."""
    st = Store(str(tmp_path))
    st.remember("fact", "the boiler service is on Wednesday 3 Mar 2027",
                source="chat", trust="owner")
    gap = st.stated_not_stored("the boiler service is on 3 march", None)
    assert gap["stated"] == ["3 march"], gap
    assert gap["missing"] == [], gap


def test_an_ordinal_in_his_words_matches_the_stored_number(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "the boiler service is on Wednesday 3 Mar 2027",
                source="chat", trust="owner")
    assert st.stated_not_stored("the boiler service is on the 3rd of march",
                                None)["missing"] == []


def test_a_time_in_the_composer_row_is_not_missing(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "the plumber comes at 6pm sunday", source="chat",
                trust="owner")
    assert st.stated_not_stored("the plumber comes at 6pm sunday",
                                None)["missing"] == []


def test_a_value_the_store_does_not_hold_is_still_missing(tmp_path):
    """The guard on the fix: normalising may not turn a real miss into a pass.
    The number and the month are in no row here."""
    st = Store(str(tmp_path))
    st.remember("fact", "the boiler service is on Wednesday 3 Mar 2027",
                source="chat", trust="owner")
    gap = st.stated_not_stored("the boiler service is on 9 june", None)
    assert gap["missing"] == ["9 june"], gap


def _drive(tmp_path, said, keeps):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})

    async def extractor(text, one_thought=False):
        return {"content": keeps}
    app._auto_remember_call = extractor
    app.cfg.auto_memory = True
    asyncio.run(asyncio.wait_for(app._memory_extract(said, 1, False), 25))
    srv.stop()
    return [b for k, b in app.tg.sent if k == "text"]


def test_he_is_not_told_a_stored_date_was_lost(tmp_path):
    """End to end, the sentence he actually hears: none of it."""
    sent = _drive(tmp_path, "the boiler service is on 3 march",
                  "fact: the boiler service is on 3 march")
    assert not [t for t in sent if "did not keep" in t], sent


def test_he_is_told_when_the_value_really_did_not_land(tmp_path):
    """And the other direction through the same path: two stated values, one
    grounded fact kept, so the other is a real miss and it speaks."""
    sent = _drive(tmp_path,
                  "the plumber comes at 6pm sunday and the boiler service is "
                  "on 3 march",
                  "fact: the boiler service is on 3 march")
    said = [t for t in sent if "did not keep" in t]
    assert len(said) == 1, sent
    assert "6pm" in said[0], said[0]
