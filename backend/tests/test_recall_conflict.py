"""Two values for one thing: one answer, and the other named by its date.

The rules pinned here: the answer carries the value he holds, never both as
if they were two facts; the value he corrected deliberately wins over a
later mention a passive writer picked up; both dates are visible; and two
different subjects are never collapsed into a conflict.
"""

import time

from solus.store import Store, render_recall_why

NOW = 1_800_000_000.0


def _add(st, text, days, trust="owner", source="chat", msg=None):
    i = st.remember("fact", text, source=source, trust=trust)
    st.db.execute("UPDATE memory SET ts=?, source_message_id=? WHERE id=?",
                  (NOW - days * 86400, msg, i))
    st.db.commit()
    return i


def _live_both(st, rows):
    """Two (or more) rows live at once, the way a store written before the
    write-time fix holds them: the write path supersedes an older value and
    drops its index entry, so this puts the rows and their index back."""
    ids = []
    for text, days, kw in rows:
        i = st.remember("fact", text, source=kw.get("source", "chat"),
                        trust=kw.get("trust", "owner"))
        st.db.execute("UPDATE memory SET ts=?, source_message_id=? WHERE id=?",
                      (NOW - days * 86400, kw.get("msg"), i))
        ids.append(i)
    for i, (text, _d, _kw) in zip(ids, rows):
        st.db.execute("UPDATE memory SET superseded_by=NULL WHERE id=?", (i,))
    st.db.commit()
    for i, (text, _d, _kw) in zip(ids, rows):
        st.vault_fts_add("memory", str(i), text)
    return ids


def _day(days):
    return time.strftime("%Y-%m-%d", time.localtime(NOW - days * 86400))


def test_two_values_for_one_thing_come_back_as_one(tmp_path):
    st = Store(str(tmp_path))
    # a store written before the write-time fix keeps both rows live: that is
    # the case this has to answer for
    _live_both(st, [("mom's flight is at 6pm", 30, {"msg": 12}),
                    ("mom's flight is 9pm", 2, {"msg": 30})])
    got = st.recall("mom's flight", now=NOW)
    assert len(got) == 1, got
    assert "9pm" in got[0]
    assert "6pm" not in got[0]                  # the old value is not quoted
    assert "this replaced the other value he has, from " + _day(30) in got[0]


def test_a_deliberate_correction_beats_a_later_incidental_mention(tmp_path):
    st = Store(str(tmp_path))
    # he corrected it on day 5; a passive writer picked the old time up
    # again on day 1, later than the correction
    _live_both(st, [
        ("no, mom's flight is 9pm", 5, {"msg": 30}),
        ("mom's flight is at 6pm", 1, {"trust": "agent", "source": "dream",
                                       "msg": 44})])
    why = st.recall_why("mom's flight", now=NOW)
    assert len(why["lines"]) == 1
    assert "9pm" in why["lines"][0] and "6pm" not in why["lines"][0]
    c = why["conflicts"][0]
    assert c["kept_when"] == _day(5) and c["older_when"] == _day(1)
    assert "deliberate correction" in c["why"]
    text = render_recall_why(why)
    assert "conflict: no, mom's flight is 9pm" in text
    assert "beat mom's flight is at 6pm" in text
    assert "not offered as current" in text


def test_without_a_deliberate_one_the_newer_value_wins(tmp_path):
    st = Store(str(tmp_path))
    _live_both(st, [
        ("the wifi password is hunter2", 20, {"trust": "agent",
                                              "source": "tool"}),
        ("the wifi password is swordfish", 3, {"trust": "agent",
                                               "source": "tool"})])
    why = st.recall_why("wifi password", now=NOW)
    assert len(why["lines"]) == 1
    assert "swordfish" in why["lines"][0] and "hunter2" not in why["lines"][0]
    assert why["conflicts"][0]["why"] == "the newer of the two"


def test_two_people_are_two_facts_not_a_conflict(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "mom's flight is at 6pm", 3)
    _add(st, "dad's flight is at 6pm", 3)
    got = st.recall("flight", now=NOW)
    assert len(got) == 2, got
    assert st.recall_why("flight", now=NOW)["conflicts"] == []


def test_the_loser_is_not_offered_as_the_runner_up(tmp_path):
    st = Store(str(tmp_path))
    _live_both(st, [("the gym membership costs 1500 rupees", 9, {}),
                    ("the gym membership costs 1800 rupees", 2, {})])
    why = st.recall_why("gym membership", now=NOW)
    assert len(why["lines"]) == 1
    assert why["conflicts"], why
    if why["runner_up"]:
        assert "1500" not in why["runner_up"]["line"]
        assert "1800" not in why["runner_up"]["line"]


def test_no_conflict_means_the_answer_is_untouched(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "the dentist is Dr Rao, appointment on the 14th", 3)
    _add(st, "the car service is due every 10000 km", 40)
    _add(st, "dinner was at Malaka Spice, the Thai place on Lane 7", 9)
    got = st.recall("dentist", now=NOW)
    # an appointment decays, so the line carries its age; nothing else moved
    assert len(got) == 1, got
    assert got[0].startswith("the dentist is Dr Rao, appointment on the "
                             "14th [2027-01-12]"), got
    assert got[0].endswith("(you told me in January)"), got
    assert st.recall_why("dentist", now=NOW)["conflicts"] == []


def test_a_superseded_row_is_still_not_resurrected_by_the_conflict_path(
        tmp_path):
    st = Store(str(tmp_path))
    a = _add(st, "mom's flight is at 6pm", 30)
    b = _add(st, "mom's flight is 9pm", 2)
    st.db.execute("UPDATE memory SET superseded_by=? WHERE id=?", (b, a))
    st.db.commit()
    got = st.recall("mom's flight", now=NOW)
    assert len(got) == 1 and "9pm" in got[0]
    assert "6pm" not in got[0]
