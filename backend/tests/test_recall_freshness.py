"""A fact past its shelf life is not served as current.

The answer surface has said so since stick/memory-age. This row closes the
other half: the block the reply reads beside it (memory_dump) listed the same
stale price as a bare current fact, with no date and no warning, so the reply
could serve it as though it were true today.
"""

from stick.store import Store

NOW = 1_800_000_000.0
DAY = 86400.0


def _add(st, text, days, trust="agent", source="tool"):
    i = st.remember("fact", text, source=source, trust=trust)
    st.db.execute("UPDATE memory SET ts=? WHERE id=?", (NOW - days * DAY, i))
    st.db.commit()
    return i


def test_a_stale_price_is_marked_in_the_block_the_reply_reads(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "the gym membership costs 1500 rupees a month", 200)
    line = st.memory_dump(5, now=NOW)[0]
    assert "out of date" in line
    assert "a tool I ran in June 2026" in line
    assert "holds 30 days" in line
    assert "check the current price" in line


def test_a_fresh_price_is_not_marked(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "the gym membership costs 1500 rupees a month", 5)
    assert st.memory_dump(5, now=NOW) == [
        "the gym membership costs 1500 rupees a month"]


def test_a_fact_that_never_ages_is_never_marked(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "my sister is called Meera", 900, trust="owner", source="chat")
    assert st.memory_dump(5, now=NOW) == ["my sister is called Meera"]


def test_the_same_words_as_the_answer(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "the gym membership costs 1500 rupees a month", 200)
    block = st.memory_dump(5, now=NOW)[0]
    answer = st.recall_answer("gym membership", now=NOW)[0]
    # the block and the answer name the same age, the same shelf life and
    # the same thing to check; the answer adds the offer to update it
    for phrase in ("a tool I ran in June 2026", "30 days",
                   "check the current price"):
        assert phrase in block and phrase in answer, (phrase, block, answer)


def test_a_retired_row_is_still_not_in_the_block(tmp_path):
    st = Store(str(tmp_path))
    a = _add(st, "the gym membership costs 1500 rupees a month", 200)
    b = _add(st, "the gym membership costs 1800 rupees a month", 1)
    st.db.execute("UPDATE memory SET superseded_by=? WHERE id=?", (b, a))
    st.db.commit()
    block = st.memory_dump(5, now=NOW)
    assert len(block) == 1 and "1800" in block[0], block
