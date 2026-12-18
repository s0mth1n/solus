"""A replacement is said only when the record shows it (12-19).

`refresh.take` wrote the new value, ran a bare `UPDATE memory SET
superseded_by` inside a try/except that swallowed anything that went wrong, and
then answered "that replaces the old value, and I will use this one from now
on" whatever had happened. Two states the store already refuses made that
sentence false:

- a PINNED fact, which the store never retires this way and which is read into
  every prompt, so after the refresh both values were live and the old one was
  still being used;
- a DATED fact given a value with no day, where the store's rule is to keep the
  day and ask which one he means (live 12-11) rather than drop it.

The correction now goes through store.supersede() and the answer reads the
record back, so each of those says what it is instead of claiming a
replacement that did not happen.
"""
from solus import refresh
from solus.store import Store

NOW = 1_800_000_000.0
DAY = 86400.0


def _add(st, text, days):
    i = st.remember("fact", text, source="chat", trust="owner")
    st.db.execute("UPDATE memory SET ts=? WHERE id=?", (NOW - days * DAY, i))
    st.db.commit()
    return i


def _live(st, fid):
    row = st.db.execute("SELECT superseded_by FROM memory WHERE id=?",
                        (fid,)).fetchone()
    return row["superseded_by"] is None


def test_a_pinned_fact_is_not_replaced_and_the_line_does_not_say_it_was(tmp_path):
    st = Store(str(tmp_path))
    i = _add(st, "the gym membership costs 1500 rupees a month", 195)
    st.db.execute("UPDATE memory SET pinned=1 WHERE id=?", (i,))
    st.db.commit()
    res = refresh.take(st, i, "the gym membership costs 1800 rupees a month",
                       NOW)
    assert res["ok"] is True
    assert res["replaced"] is False
    assert "pinned" in res["why"]
    assert _live(st, i) is True
    line = refresh.text(res)
    assert "replaces the old value" not in line
    assert "does not replace" in line
    # the pinned row is the one read into every prompt, and it is still there
    assert any("1500" in t for t in st.pinned_facts())


def test_a_value_with_no_day_does_not_retire_a_dated_fact(tmp_path):
    st = Store(str(tmp_path))
    i = _add(st, "the flight is on 15 dec 2026 at 9pm", 30)
    res = refresh.take(st, i, "the flight is at 6pm", NOW)
    assert res["ok"] is True
    assert res["replaced"] is False
    assert "day" in res["why"]
    assert _live(st, i) is True
    kept = st.db.execute("SELECT text FROM memory WHERE id=?",
                         (i,)).fetchone()["text"]
    assert "2026" in kept               # the day it carried is not lost
    assert "replaces the old value" not in refresh.text(res)


def test_a_stored_value_replaces_the_old_row_and_says_so(tmp_path):
    st = Store(str(tmp_path))
    i = _add(st, "the gym membership costs 1500 rupees a month", 195)
    res = refresh.take(st, i, "the gym membership costs 1800 rupees a month",
                       NOW)
    assert res["replaced"] is True
    assert res["superseded"] == i
    assert _live(st, i) is False
    assert "replaces the old value" in refresh.text(res)


def test_a_value_that_was_not_stored_leaves_the_old_one_alone(tmp_path):
    """The write itself dropped the value as a restatement of the row already
    held. Nothing was stored, so nothing can have replaced anything."""
    st = Store(str(tmp_path))
    i = _add(st, "the gym costs 1500 rupees a month on 3 dec", 30)
    before = st.db.execute("SELECT text FROM memory WHERE id=?",
                           (i,)).fetchone()["text"]
    res = refresh.take(st, i, "the gym costs 1500 rupees a month", NOW)
    assert res["ok"] is False
    assert _live(st, i) is True
    after = st.db.execute("SELECT text FROM memory WHERE id=?",
                          (i,)).fetchone()["text"]
    assert after == before
    assert refresh.text(res).startswith("not changed")
