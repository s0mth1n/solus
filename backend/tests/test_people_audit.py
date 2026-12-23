"""The people table against the chat he wrote.

A joined line is headed by a person only when the people table knows the
name, so the table decides whether his own words about someone are ever
joined. Two failures matter: a name he uses that the table does not know,
and an entry in the table that is not a person.
"""

import tempfile

from stick import tools
from stick.store import Store


def _store(messages):
    st = Store(tempfile.mkdtemp())
    for m in messages:
        st.add_message("chat", "user", m)
    return st


_CHAT = ["I told Meera about the pipecd pr",
         "ask Meera what she thinks",
         "Shadow Slave is a good book",
         "Give me the Card details",
         "the card is in the drawer",
         "Bro why are u not replying on telegram"]


def test_a_name_he_uses_and_the_table_lacks_is_reported():
    st = _store(_CHAT)
    res = st.people_audit()
    assert "Meera" in res["unknown"], res


def test_a_title_or_a_product_is_not_a_missing_person():
    st = _store(_CHAT)
    res = st.people_audit()
    assert "Shadow" not in res["unknown"], res
    assert "Slave" not in res["unknown"], res


def test_a_common_noun_written_capitalised_is_not_a_missing_person():
    st = _store(_CHAT)
    res = st.people_audit()
    assert "Card" not in res["unknown"], res


def test_a_name_the_table_knows_is_not_reported():
    st = _store(_CHAT)
    st.people_upsert("Meera", relation="sister", trust="owner", source="chat")
    assert "Meera" not in st.people_audit()["unknown"]


def test_a_date_word_in_the_table_is_reported_as_wrong():
    st = _store(_CHAT)
    st.people_upsert("February", trust="agent", source="dream")
    sus = {x["name"]: x["why"] for x in st.people_audit()["suspect"]}
    assert sus.get("february", "").startswith("a date word"), sus


def test_an_entry_that_is_not_a_person_is_reported():
    st = _store(_CHAT)
    st.people_upsert("Telegram", trust="agent", source="dream")
    sus = {x["name"]: x["why"] for x in st.people_audit()["suspect"]}
    assert "telegram" in sus, sus


def test_an_entry_he_never_mentions_is_reported():
    st = _store(_CHAT)
    st.people_upsert("Ravi", trust="agent", source="dream")
    sus = {x["name"]: x["why"] for x in st.people_audit()["suspect"]}
    assert sus.get("ravi", "").startswith("never appears"), sus


def test_the_tool_says_both_halves():
    st = _store(_CHAT)
    st.people_upsert("Telegram", trust="agent", source="dream")

    class Ctx:
        pass
    ctx = Ctx()
    ctx.store = st
    out = tools._people_audit({}, ctx, None)
    assert "Meera" in out, out
    assert "telegram" in out and "not a person" in out, out
    assert "checked against 6 of his messages" in out, out
