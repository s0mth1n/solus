"""Every recalled fact says where it came from.

He should be able to weigh a memory by who it came from: his own word, a tool
I ran, a page I read, something the dream pass worked out, an import. These
tests pin that the answer says it in words a person would use, that it never
leaks the store's own labels or an id, and that the phrase survives the other
notes a line can carry.
"""

import re

from stick import provenance
from stick.store import Store, render_recall_why

NOW = 1_800_000_000.0


def _add(st, text, days=1, trust="owner", source="chat"):
    i = st.remember("fact", text, source=source, trust=trust)
    st.db.execute("UPDATE memory SET ts=? WHERE id=?", (NOW - days * 86400, i))
    st.db.commit()
    return i


def _one(st, q):
    got = st.recall(q, now=NOW)
    assert len(got) == 1, got
    return got[0]


def test_his_own_word_says_so(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "my sister is called Meera")
    assert _one(st, "sister").endswith("(you told me)")


def test_a_tool_says_so(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "the boiler service was booked for the 9th", trust="agent",
         source="tool")
    line = _one(st, "boiler")
    assert "a tool I ran" in line


def test_a_page_says_so(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "the passport office opens at 9am", trust="web", source="web")
    assert "a page I read" in _one(st, "passport")


def test_something_worked_out_says_it_was_worked_out(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "he probably works late on Fridays", trust="agent", source="dream")
    line = _one(st, "works late")
    assert "worked it out from earlier chats" in line


def test_an_import_says_so(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "the old flat was on FC Road", trust="agent", source="import")
    assert "your imported history" in _one(st, "old flat")


def test_a_row_with_no_source_says_it_does_not_know(tmp_path):
    st = Store(str(tmp_path))
    i = _add(st, "there is a spare key with the neighbour", trust="agent")
    st.db.execute("UPDATE memory SET source=NULL WHERE id=?", (i,))
    st.db.commit()
    assert "not sure where I got it" in _one(st, "spare key")


def test_no_line_ever_shows_a_label_or_an_id(tmp_path):
    st = Store(str(tmp_path))
    for text, src, trust in [
            ("my sister is called Meera", "chat", "owner"),
            ("the boiler service was booked for the 9th", "tool", "agent"),
            ("the passport office opens at 9am", "web", "web"),
            ("he probably works late on Fridays", "dream", "agent"),
            ("the old flat was on FC Road", "import", "agent")]:
        _add(st, text, trust=trust, source=src)
    known = ("you told me", "a tool I ran", "a page I read",
             "I worked it out from earlier chats", "your imported history",
             "I am not sure where I got it")
    for q in ("sister", "boiler", "passport", "works late", "old flat"):
        line = _one(st, q)
        # the note that ends the line is one of the human phrases, never the
        # store's own vocabulary and never an id
        note = line.rsplit("(", 1)[-1].rstrip(")")
        assert any(note.startswith(k) for k in known), (q, line)
        assert "source" not in line and "trust" not in line, (q, line)
        assert not re.search(r"\b(msg|id)\b|#\d", line), (q, line)


def test_the_phrase_sits_after_the_date_and_the_other_notes(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "the gym membership costs 1500 rupees a month", days=195,
         trust="web", source="web")
    line = _one(st, "gym membership")
    assert line.startswith("the gym membership costs 1500 rupees a month [")
    assert "(tentative)" in line
    assert "a page I read in July 2026" in line
    assert line.index("a page I read") > line.index("(tentative)")


def test_the_reason_carries_the_same_words(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "the passport office opens at 9am", trust="web", source="web")
    why = st.recall_why("passport", now=NOW)
    top = why["picked"][0]
    assert top["provenance"] == "a page I read"
    assert "a page I read" in render_recall_why(why)


def test_the_short_form_is_for_tables_only(tmp_path):
    assert provenance.short({"source": "chat", "trust": "owner"}) == "his word"
    assert provenance.short({"source": "tool"}) == "a tool"
    assert provenance.short({}) == "unclear"


def test_strip_takes_the_note_back_out(tmp_path):
    line = "my sister is called Meera [2025-12-11] (you told me)"
    assert provenance.strip(line) == "my sister is called Meera [2025-12-11]"
    kept = "the gym membership costs 1500 rupees a month [2026-06-29] (tentative)"
    assert provenance.strip(kept) == kept
