"""Forget actually forgets.

The register's C7: "forget the dentist appointment" replied that it was
cleared while the row stayed and was served after a restart. These tests pin
the fix at the level that matters - the store and the tool's own reply - and
the promise that a forgotten fact does not come back by itself.
"""

from stick import tools
from stick.store import Store


class Ctx:
    def __init__(self, store):
        self.store = store


def _fact(st, text, **kw):
    return st.remember("fact", text, source=kw.get("source", "chat"),
                       trust=kw.get("trust", "owner"))


def test_forget_the_dentist_appointment_actually_clears_it(tmp_path):
    st = Store(str(tmp_path))
    _fact(st, "the dentist appointment is next monday")
    assert st.recall("dentist")
    out = tools._forget({"query": "forget the dentist appointment"}, Ctx(st),
                        None)
    # the reply now says what the scrub covered, because the copies are
    # scrubbed before the reply is composed (solus/row-fixes): "1 item(s)
    # across facts, notes, chat history and summaries" rather than the
    # fact alone, and the two tests below pin the outcome, not the count
    assert out.startswith("forgotten: removed 1 item(s)"), out
    assert st.recall("dentist") == []
    assert st.db.execute("SELECT count(*) FROM memory").fetchone()[0] == 0


def test_the_instruction_words_are_not_part_of_the_subject(tmp_path):
    st = Store(str(tmp_path))
    _fact(st, "the dentist appointment is next monday")
    assert Store.forget_words("forget the dentist appointment") == [
        "dentist", "appointment"]
    assert Store.forget_words("please remove my old address from memory") == [
        "old", "address"]
    assert Store.forget_words("forget it") == []


def test_a_restart_keeps_it_forgotten(tmp_path):
    st = Store(str(tmp_path))
    _fact(st, "the dentist appointment is next monday")
    tools._forget({"query": "forget the dentist appointment"}, Ctx(st), None)
    st.close()
    again = Store(str(tmp_path))
    assert again.recall("dentist") == []
    assert again.db.execute("SELECT count(*) FROM memory").fetchone()[0] == 0


def test_a_passive_writer_cannot_put_it_back_and_he_can(tmp_path):
    st = Store(str(tmp_path))
    _fact(st, "the dentist appointment is next monday")
    tools._forget({"query": "forget the dentist appointment"}, Ctx(st), None)
    # the dream pass (or an import, or a tool) tries to write it again
    assert st.remember("fact", "the dentist appointment is next monday",
                       source="dream", trust="agent") is None
    assert st.recall("dentist") == []
    # his own words bring it back: he is allowed to change his mind
    rid = st.remember("fact", "the dentist appointment is on 21 December",
                      source="chat", trust="owner")
    assert rid
    assert st.recall("dentist")


def test_the_reply_is_checked_against_the_store_not_composed(tmp_path):
    st = Store(str(tmp_path))
    i = _fact(st, "the dentist appointment is next monday")
    st.db.execute("UPDATE memory SET pinned=1 WHERE id=?", (i,))
    st.db.commit()
    out = tools._forget({"query": "forget the dentist appointment"}, Ctx(st),
                        None)
    assert out.startswith("not cleared: 1 fact(s) still match"), out
    assert "pinned" in out
    assert "dentist appointment" in out
    assert st.recall("dentist")          # and it is still there, as said


def test_nothing_matching_is_said_plainly(tmp_path):
    st = Store(str(tmp_path))
    out = tools._forget({"query": "forget the boat insurance"}, Ctx(st), None)
    assert out.startswith("nothing matched"), out


def test_a_one_word_topic_still_removes_the_facts(tmp_path):
    st = Store(str(tmp_path))
    _fact(st, "the boiler service is due in March")
    out = tools._forget({"query": "forget the boiler"}, Ctx(st), None)
    # the reply now says what the scrub covered, because the copies are
    # scrubbed before the reply is composed (solus/row-fixes): "1 item(s)
    # across facts, notes, chat history and summaries" rather than the
    # fact alone, and the two tests below pin the outcome, not the count
    assert out.startswith("forgotten: removed 1 item(s)"), out
    assert st.recall("boiler") == []


def test_forget_report_names_what_is_left(tmp_path):
    st = Store(str(tmp_path))
    a = _fact(st, "the dentist appointment is next monday")
    b = _fact(st, "the dentist appointment reminder card is in the drawer")
    st.db.execute("UPDATE memory SET pinned=1 WHERE id=?", (b,))
    st.db.commit()
    tools._forget({"query": "forget the dentist appointment"}, Ctx(st), None)
    rep = st.forget_report("dentist appointment")
    assert [x["id"] for x in rep["left"]] == [b]
    assert rep["left"][0]["pinned"] is True
    assert a not in [x["id"] for x in rep["left"]]
