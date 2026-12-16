"""A stale fact is worth one question, and the answer is kept.

The offer is made once per fact, comes back only after a long interval, is
never made again for a fact he declined, and never more than one fact at a
time. A value he gives replaces the old one as a correction.
"""

import time

from solus import refresh
from solus.store import Store

NOW = 1_800_000_000.0
DAY = 86400.0


def _add(st, text, days, now=NOW, **kw):
    i = st.remember("fact", text, source=kw.get("source", "chat"),
                    trust=kw.get("trust", "owner"))
    st.db.execute("UPDATE memory SET ts=? WHERE id=?",
                  (now - days * DAY, i))
    st.db.commit()
    return i


def _offers(lines):
    return [x for x in lines if "offer to update it once" in x]


def test_a_stale_fact_is_offered_once(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "the gym membership costs 1500 rupees a month", 195)
    first = st.recall("gym membership", now=NOW)
    assert len(_offers(first)) == 1, first
    second = st.recall("gym membership", now=NOW)
    assert _offers(second) == [], second
    # and again only after a long interval
    later = st.recall("gym membership", now=NOW + (refresh.REASK_DAYS + 1) * DAY)
    assert len(_offers(later)) == 1, later


def test_a_fresh_fact_is_not_offered(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "the gym membership costs 1500 rupees a month", 3)
    assert _offers(st.recall("gym membership", now=NOW)) == []


def test_a_fact_that_does_not_decay_is_never_offered(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "my sister is called Meera", 900)
    assert _offers(st.recall("sister", now=NOW)) == []


def test_only_one_stale_fact_is_asked_about_in_one_message(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "the gym membership costs 1500 rupees a month", 195)
    _add(st, "the gym locker costs 200 rupees a month", 190)
    lines = st.recall("gym", now=NOW)
    assert len(lines) == 2, lines
    assert len(_offers(lines)) == 1, lines


def test_a_decline_is_remembered_and_never_asked_again(tmp_path):
    st = Store(str(tmp_path))
    i = _add(st, "the gym membership costs 1500 rupees a month", 195)
    assert _offers(st.recall("gym membership", now=NOW))
    refresh.decline(st, i, NOW)
    assert _offers(st.recall("gym membership", now=NOW + 400 * DAY)) == []
    assert refresh.should_ask(st, i, NOW + 4000 * DAY) is False


def test_a_new_value_replaces_the_old_one_as_a_correction(tmp_path):
    st = Store(str(tmp_path))
    i = _add(st, "the gym membership costs 1500 rupees a month", 195)
    res = refresh.take(st, i, "the gym membership costs 1800 rupees a month",
                       NOW)
    assert res["ok"] and res["superseded"] == i
    line = refresh.text(res)
    assert "1800" in line
    assert "1500" not in line            # the old value is not quoted back
    after = st.recall("gym membership", now=NOW)
    assert len(after) == 1, after
    assert "1800" in after[0] and "1500" not in after[0], after
    # the old row is retired, not deleted
    row = st.db.execute("SELECT superseded_by FROM memory WHERE id=?",
                        (i,)).fetchone()
    assert row[0] == res["new_id"]


def test_it_never_invents_a_value(tmp_path):
    st = Store(str(tmp_path))
    i = _add(st, "the gym membership costs 1500 rupees a month", 195)
    before = st.db.execute("SELECT count(*) FROM memory").fetchone()[0]
    for bad in ("", "   ", None):
        res = refresh.take(st, i, bad, NOW)
        assert res["ok"] is False
    assert st.db.execute("SELECT count(*) FROM memory").fetchone()[0] == before
    assert st.recall("gym membership", now=NOW)[0].count("1500") == 1


def test_a_missing_fact_is_refused(tmp_path):
    st = Store(str(tmp_path))
    assert refresh.take(st, 999, "anything", NOW)["ok"] is False
    assert st.db.execute("SELECT count(*) FROM memory").fetchone()[0] == 0


def test_the_tool_takes_a_value_and_declines(tmp_path):
    from solus import tools
    st = Store(str(tmp_path))
    i = _add(st, "the gym membership costs 1500 rupees a month", 195)

    class Ctx:
        store = None
    Ctx.store = st
    out = tools._memory_refresh({"action": "take", "query": "gym membership",
                                 "value": "the gym membership costs 1800 "
                                          "rupees a month"}, Ctx(), None)
    assert out.startswith("kept: the gym membership costs 1800"), out
    assert "1500" not in out
    j = _add(st, "the locker costs 200 rupees a month", 190)
    out2 = tools._memory_refresh({"action": "decline", "query": "locker"},
                                 Ctx(), None)
    assert out2.startswith("noted:")
    assert refresh.should_ask(st, j, NOW + 5000 * DAY) is False
    assert tools._memory_refresh({"action": "take", "query": "nothing here",
                                  "value": "x"}, Ctx(), None).startswith(
        "error:")


def test_the_offer_does_not_disturb_the_store(tmp_path):
    st = Store(str(tmp_path))
    i = _add(st, "the gym membership costs 1500 rupees a month", 195)
    before = st.db.execute("SELECT id, text, ts, superseded_by FROM memory "
                           "WHERE id=?", (i,)).fetchone()
    st.recall("gym membership", now=NOW)
    after = st.db.execute("SELECT id, text, ts, superseded_by FROM memory "
                          "WHERE id=?", (i,)).fetchone()
    assert tuple(before) == tuple(after)
    assert st.db.execute("SELECT count(*) FROM memory").fetchone()[0] == 1
