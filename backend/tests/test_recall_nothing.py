"""When nothing is remembered, and when the nearest thing is only a guess.

A blank recall block is not neutral: the reply fills it with general
knowledge, and general knowledge arrives looking like something he told me.
So the surface the reply reads from (recall_answer) says nothing remembered
in one plain line, and the closest fact it could have meant comes back as a
question he can answer, not as the answer. recall() itself still returns the
rows, so anything that counts or measures memory is unaffected.
"""

import time

from solus.store import Store, render_recall_why

NOW = 1_800_000_000.0


def _add(st, text, days=1, trust="owner", source="chat"):
    i = st.remember("fact", text, source=source, trust=trust)
    st.db.execute("UPDATE memory SET ts=? WHERE id=?", (NOW - days * 86400, i))
    st.db.commit()
    return i


def test_an_empty_store_says_so_in_one_line(tmp_path):
    st = Store(str(tmp_path))
    got = st.recall_answer("what is the wifi password", now=NOW)
    assert got == [Store.NOTHING]
    assert "\n" not in got[0]


def test_a_store_full_of_other_things_still_says_it_has_nothing(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "my sister is called Meera")
    _add(st, "the boiler service was booked for the 9th")
    assert st.recall_answer("what is the wifi password", now=NOW) \
        == [Store.NOTHING]


def test_the_line_says_what_it_is_not(tmp_path):
    st = Store(str(tmp_path))
    line = st.recall_answer("anything", now=NOW)[0]
    # it has to rule out the general-knowledge answer in the same breath, or
    # the reply reads the blank as permission to answer anyway
    assert "nothing remembered" in line
    assert "general knowledge" in line
    assert not line.endswith("?")


def test_recall_still_returns_rows_so_counting_is_unaffected(tmp_path):
    st = Store(str(tmp_path))
    assert st.recall("what is the wifi password", now=NOW) == []
    _add(st, "my sister is called Meera")
    assert len(st.recall("sister", now=NOW)) == 1


def test_the_nearest_fact_comes_back_as_a_question(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "shoot is on 14 december", days=2)
    got = st.recall_answer("when is that thing again", now=NOW)
    assert len(got) == 1, got
    line = got[0]
    assert line.startswith("nothing remembered about that")
    assert line.endswith("?")
    assert '"shoot is on 14 december"' in line
    # a question about a guess still says where the guess came from
    assert "(you told me)" in line


def test_the_question_offers_the_newest_first(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "the dentist is on the 14th", days=1)
    _add(st, "mom's flight lands at 6pm", days=5)
    line = st.recall_answer("what was that thing again", now=NOW)[0]
    assert line.index("dentist") < line.index("flight"), line


def test_a_real_match_is_still_an_answer_not_a_question(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "shoot is on 14 december", days=2)
    got = st.recall_answer("when is the shoot", now=NOW)
    assert got == ["shoot is on 14 december [2027-01-13] (you told me)"]
    assert not got[0].endswith("?")


def test_the_reason_still_reports_what_it_searched(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "shoot is on 14 december", days=2)
    why = st.recall_why("what is the wifi password", now=NOW)
    assert why["empty"] is True and why["nothing"] is True
    assert why["lines"] == []
    assert why["searched"]["words"] == ["wifi", "password"]
    assert "nothing came back for" in render_recall_why(why)


def test_the_recall_tool_prints_the_line_not_a_blank(tmp_path):
    from solus import tools
    st = Store(str(tmp_path))
    _add(st, "shoot is on 14 december", days=2)

    class Ctx:
        pass
    ctx = Ctx()
    ctx.store = st
    out = tools._recall({"query": "wifi password"}, ctx, None)
    assert out.startswith("- nothing remembered about that"), out
    assert "no memory found" not in out


def test_nothing_is_never_a_tentative_fact(tmp_path):
    st = Store(str(tmp_path))
    # the tool layer scans the lines for "(tentative)" and makes a send rest
    # on his approval: the statement must never look like one of those
    assert "(tentative)" not in Store.NOTHING
