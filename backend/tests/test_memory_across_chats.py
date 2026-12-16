"""A FACT KEEPS THE CHAT IT WAS SAID IN, AND ANOTHER CHAT CAN RECALL IT.

The row: memory was per-conversation. What he told Solus on Monday has to be
there on Friday, in a different thread, and the answer has to say which chat
it came from - a fact from another conversation that reads as if it was said
in this one is a wrong attribution, and that is worse than no memory.

Store level only: the row carries the chat and his own words, the answer
names the chat when it is not the one asking, and a row with no chat (an
older row, a summary, a worker note) says nothing rather than guessing.
"""
import tempfile

from solus.store import Store


def _store():
    return Store(tempfile.mkdtemp())


def _rows(st):
    return [dict(r) for r in st.db.execute(
        "SELECT id, text, chat_id, words, ts FROM memory "
        "WHERE superseded_by IS NULL ORDER BY id").fetchall()]


# ---- the row carries its provenance -------------------------------------

def test_a_fact_keeps_the_chat_it_was_said_in_and_his_words():
    st = _store()
    st.remember("fact", "the rent is due on friday", source="chat",
                trust="owner", chat_id="tg:111",
                words="the rent is due on friday")
    rows = _rows(st)
    assert len(rows) == 1, rows
    assert rows[0]["chat_id"] == "tg:111", rows
    assert rows[0]["words"] == "the rent is due on friday", rows
    assert rows[0]["ts"], rows


def test_memory_provenance_gives_each_row_its_chat_and_date():
    st = _store()
    st.remember("fact", "the rent is due on friday", source="chat",
                trust="owner", chat_id="tg:111")
    got = st.memory_provenance(["the rent is due on friday"])
    assert got["the rent is due on friday"]["chat"] == "tg:111", got
    assert got["the rent is due on friday"]["ts"], got


# ---- a different chat recalls it, and says where it came from -----------

def test_a_fact_survives_into_a_different_chat_and_says_which_chat():
    st = _store()
    st.remember("fact", "the rent is due on friday", source="chat",
                trust="owner", chat_id="tg:111")
    elsewhere = st.recall("rent due", now=1e9, chat_id="app")
    assert len(elsewhere) == 1, elsewhere
    assert "rent is due" in elsewhere[0], elsewhere
    assert "your Telegram chat" in elsewhere[0], elsewhere
    # the chat it was said in needs no attribution: a fact said here is not
    # "from" anywhere
    here = st.recall("rent due", now=1e9, chat_id="tg:111")
    assert len(here) == 1, here
    assert "your Telegram chat" not in here[0], here


def test_a_row_with_no_chat_is_never_attributed_to_one():
    st = _store()
    st.remember("fact", "the rent is due on friday", source="chat",
                trust="owner")
    served = st.recall("rent due", now=1e9, chat_id="app")
    assert len(served) == 1, served
    assert "your Telegram chat" not in served[0], served
    assert "said in" not in served[0], served


# ---- the interaction with a superseded value ---------------------------

def test_a_correction_from_another_chat_beats_the_older_value():
    """The two rows are one subject, so the correction wins even though it
    was said somewhere else, and the answer says both which value he holds
    now and that it replaced the other one. Attribution must never cost the
    correction its place: a newer value from a different chat is still the
    value he holds."""
    st = _store()
    st.remember("fact", "the gate code is 4417", source="chat",
                trust="owner", chat_id="tg:111")
    st.remember("fact", "the gate code is 4418", source="chat",
                trust="owner", chat_id="app")
    for asked in ("tg:111", "app", None):
        served = st.recall("gate code", now=1e9, chat_id=asked)
        assert len(served) == 1, (asked, served)
        assert "4418" in served[0], (asked, served)
        assert "this replaced the other value" in served[0], (asked, served)
