"""Rows 15 and 16 (12-19): a repeat said in other words adds no row, and a
fact he says has changed retires the old one at write time, with history,
without waiting on a model call.

Probed on main 12-19 before the change:
- "my wife's name is Meera" then "my wife is called Meera" made two live rows,
  as did "my dog is named Bruno" / "my dog's name is Bruno";
- "favourite colour" against "favorite color" made two live rows;
- "25k" against "25,000" retired the first row as if it had been replaced;
- "25000 a month" against "monthly rent ... 27000" left both live;
- "I live in Exampletown" then "I live in Bangalore now" left both live until the
  light model (when there is one) got round to it.
The negatives at the bottom are the pairs that have to stay two rows.
"""
import time

from stick.store import Store


def _live(st):
    return [r["text"] for r in st.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL ORDER BY id")]


def _all(st):
    return [dict(r) for r in st.db.execute("SELECT * FROM memory ORDER BY id")]


def _say(st, *texts, source="chat"):
    out = []
    for i, t in enumerate(texts):
        out.append(st.remember("fact", t, source=source,
                               source_message_id=100 + i))
    return out


# ---- row 15: reworded repeats ------------------------------------------

def test_a_name_said_three_ways_is_one_row(tmp_path):
    st = Store(str(tmp_path))
    _say(st, "my wife's name is Meera", "Meera is my wife's name",
         "my wife is called Meera")
    assert _live(st) == ["my wife's name is Meera"]
    # a repeat is not a replacement: nothing was retired
    assert len(_all(st)) == 1


def test_named_and_name_is_are_one_wording(tmp_path):
    st = Store(str(tmp_path))
    _say(st, "my dog is named Bruno", "my dog's name is Bruno")
    assert len(_live(st)) == 1 and len(_all(st)) == 1


def test_a_tool_rewording_of_his_name_fact_adds_nothing(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "my wife's name is Meera", source="chat",
                source_message_id=1)
    st.remember("fact", "my wife is called Meera", source="tool",
                source_message_id=2)
    assert _live(st) == ["my wife's name is Meera"]


def test_british_and_american_spelling_are_one_fact(tmp_path):
    st = Store(str(tmp_path))
    _say(st, "my favourite colour is blue", "my favorite color is blue")
    assert len(_live(st)) == 1 and len(_all(st)) == 1


def test_a_thousands_comma_is_a_spelling_not_a_new_value(tmp_path):
    st = Store(str(tmp_path))
    _say(st, "my rent is 25k", "my rent is 25,000")
    # one row, and the first is not shown as "replaced" by its own repeat
    assert len(_all(st)) == 1


def test_an_indian_grouped_amount_is_the_same_amount(tmp_path):
    st = Store(str(tmp_path))
    _say(st, "my salary is 2.5 lakh", "my salary is 2,50,000")
    assert len(_all(st)) == 1


def test_monthly_and_a_month_are_one_period(tmp_path):
    st = Store(str(tmp_path))
    _say(st, "my rent is 25000 a month", "my monthly rent is 25000")
    assert len(_all(st)) == 1


# ---- row 16: supersede with history, no model call ----------------------

def test_a_changed_amount_supersedes_with_history(tmp_path):
    st = Store(str(tmp_path))
    _say(st, "my rent is 25000 a month", "my monthly rent is 27000")
    assert _live(st) == ["my monthly rent is 27000"]
    old = _all(st)[0]
    assert old["superseded_by"] == _all(st)[1]["id"]
    assert old["valid_to"]


def test_now_on_a_new_place_retires_the_old_place(tmp_path):
    st = Store(str(tmp_path))
    _say(st, "I live in Exampletown", "I live in Bangalore now")
    assert _live(st) == ["I live in Bangalore now"]
    old = _all(st)[0]
    assert old["text"] == "I live in Exampletown" and old["valid_to"]


def test_a_cued_change_reaches_a_fact_from_months_ago(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "I work at Infosys", source="chat",
                source_message_id=1, ts=time.time() - 90 * 86400)
    st.remember("fact", "I work at TCS now", source="chat",
                source_message_id=2)
    assert _live(st) == ["I work at TCS now"]


def test_a_changed_word_after_is_with_now_supersedes(tmp_path):
    st = Store(str(tmp_path))
    _say(st, "my gym is Cult", "my gym is now Anytime")
    assert _live(st) == ["my gym is now Anytime"]


# ---- the pairs that stay two rows ----------------------------------------

def test_without_a_change_cue_a_new_place_is_not_a_replacement(tmp_path):
    # "I lived in Exampletown" and "I live in Bangalore" may both be true of
    # different times he has not told us about; without his "now" the
    # light model decides, not a word match
    st = Store(str(tmp_path))
    _say(st, "I have a flat in Exampletown", "I have a flat in Goa")
    assert len(_live(st)) == 2


def test_a_different_subject_with_now_is_a_second_fact(tmp_path):
    st = Store(str(tmp_path))
    _say(st, "dad is in Delhi", "mom is now in Delhi")
    assert len(_live(st)) == 2


def test_also_with_now_adds_rather_than_replaces(tmp_path):
    st = Store(str(tmp_path))
    _say(st, "I play tennis", "I now also play squash")
    assert len(_live(st)) == 2


def test_a_tool_write_with_now_never_retires_his_row(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "I live in Exampletown", source="chat", source_message_id=1)
    st.remember("fact", "I live in Bangalore now", source="tool",
                source_message_id=2)
    assert "I live in Exampletown" in _live(st)


def test_two_people_with_one_name_stay_two(tmp_path):
    st = Store(str(tmp_path))
    _say(st, "my wife's name is Meera", "my sister's name is Meera")
    assert len(_live(st)) == 2


def test_labelled_notes_stay_two_rows(tmp_path):
    st = Store(str(tmp_path))
    _say(st, "note a is filed", "note b is filed")
    assert len(_live(st)) == 2


def test_two_parcels_stay_two_with_a_comma_number(tmp_path):
    st = Store(str(tmp_path))
    _say(st, "the parcel 1,370 is here", "the parcel 1,380 is here")
    assert len(_live(st)) == 2
