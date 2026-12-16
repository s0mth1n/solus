"""What it learned in a period: newest first, bounded, and honest about it."""

import time

from solus import timeline
from solus.store import Store

NOW = 1_800_000_000.0          # 2027-01-14, local time
DAY = 86400.0


def _fact(st, text, ts, source="chat", msg=None, trust="owner"):
    i = st.remember("fact", text, source=source, trust=trust)
    st.db.execute("UPDATE memory SET ts=?, source_message_id=? WHERE id=?",
                  (ts, msg, i))
    st.db.commit()
    return i


def _month_start(now=NOW):
    t = time.localtime(now)
    return time.mktime((t.tm_year, t.tm_mon, 1, 0, 0, 0, 0, 0, -1))


def test_a_month_with_a_correction(tmp_path):
    st = Store(str(tmp_path))
    start = _month_start()
    old = _fact(st, "mom's flight is at 6pm", start + 2 * DAY, msg=12)
    new = _fact(st, "no, mom's flight is 9pm", start + 6 * DAY, msg=30)
    st.db.execute("UPDATE memory SET superseded_by=?, valid_to=? WHERE id=?",
                  (new, start + 6 * DAY, old))
    _fact(st, "the gym membership costs 1500 rupees a month",
          start + 9 * DAY, msg=41)
    st.db.execute(
        "INSERT INTO commitments (text, due, status, created_at, origin) "
        "VALUES (?,?,?,?,?)",
        ("send the lease back", start + 10 * DAY, "open", start + 10 * DAY,
         "chat"))
    st.db.commit()
    res = timeline.learned(st, "2027-01", now=NOW)
    assert res["ok"] and not res["empty"]
    assert res["total"] == 4          # three facts and one commitment
    text = timeline.render(res)
    lines = [ln for ln in text.splitlines() if ln.startswith("- ")]
    # newest first
    assert "send the lease back" in lines[0]
    assert "1500" in lines[1]
    assert "no, mom's flight is 9pm" in lines[2]
    # the corrected one names what replaced it, dated
    corrected = lines[3]
    assert corrected.startswith("- 2027-01-03 [fact] mom's flight is at 6pm")
    assert "corrected 2027-01-07" in corrected
    assert "replaced by no, mom's flight is 9pm" in corrected


def test_the_retired_value_is_only_its_retirement_line(tmp_path):
    st = Store(str(tmp_path))
    start = _month_start()
    old = _fact(st, "the rent is 22000 rupees", start + 1 * DAY)
    new = _fact(st, "the rent is 24000 rupees", start + 3 * DAY)
    st.db.execute("UPDATE memory SET superseded_by=?, valid_to=? WHERE id=?",
                  (new, start + 3 * DAY, old))
    st.db.commit()
    text = timeline.render(timeline.learned(st, "2027-01", now=NOW))
    line = [x for x in text.splitlines() if "22000" in x][0]
    assert "corrected" in line and "replaced by the rent is 24000" in line
    assert text.count("22000") == 1        # named once, as the retired value


def test_a_period_with_nothing_in_it_says_so(tmp_path):
    st = Store(str(tmp_path))
    _fact(st, "the gym membership costs 1500 rupees a month",
          _month_start() - 400 * DAY)
    res = timeline.learned(st, "2027-01", now=NOW)
    assert res["empty"] is True and res["total"] == 0
    text = timeline.render(res)
    assert text.startswith("nothing was learned between ")
    assert "did not reach for the nearest thing instead" in text
    assert "1500" not in text


def test_the_answer_is_bounded_and_says_how_much_it_left_out(tmp_path):
    st = Store(str(tmp_path))
    start = _month_start()
    for i in range(12):
        _fact(st, f"note number {i} about the flat", start + (i + 1) * 3600)
    res = timeline.learned(st, "2027-01", now=NOW, limit=5)
    assert res["shown"] == 5 and res["total"] == 12 and res["left_out"] == 7
    text = timeline.render(res)
    assert "showing 5 of 12; 7 older entries were left out." in text


def test_everything_is_in_his_own_words_and_dated(tmp_path):
    st = Store(str(tmp_path))
    start = _month_start()
    _fact(st, "the plumber said the pipe is copper", start + 5 * DAY, msg=77)
    text = timeline.render(timeline.learned(st, "2027-01", now=NOW))
    assert "- 2027-01-06 [fact] the plumber said the pipe is copper" in text
    assert "from chat, message #77" in text


def test_a_credential_in_a_fact_is_redacted_in_the_timeline(tmp_path):
    st = Store(str(tmp_path))
    start = _month_start()
    _fact(st, "the openrouter key is sk-or-v1-0123456789abcdef0123",
          start + 4 * DAY)
    text = timeline.render(timeline.learned(st, "2027-01", now=NOW))
    assert "sk-or-v1-0123456789abcdef0123" not in text
    assert "[redacted credential]" in text


def test_an_unreadable_period_is_an_error_not_a_guess(tmp_path):
    st = Store(str(tmp_path))
    res = timeline.learned(st, "sometime around then", now=NOW)
    assert res["ok"] is False
    assert timeline.render(res).startswith("error:")


def test_the_tool_answers_with_the_timeline(tmp_path):
    from solus import tools
    st = Store(str(tmp_path))
    start = _month_start()
    _fact(st, "the plumber said the pipe is copper", start + 5 * DAY)

    class Ctx:
        store = None
    Ctx.store = st
    out = tools._memory_timeline({"period": "2027-01"}, Ctx(), None)
    assert "what I learned between" in out
    assert "the plumber said the pipe is copper" in out
    assert "memory_timeline" in tools.TOOLSETS["memory"]
