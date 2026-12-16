"""A number he stated that never reached memory is a state, not a bug.

PARITY K2: "mom's flight lands 6pm sunday" was said in the chat and memory
never heard it. Nothing anywhere said so, and the loss was found later by
the wrong answer. The turn now checks what he stated against what the store
holds, and records anything missing.
"""

import tempfile

from solus.store import Store, gap_note

K2 = "mom's flight lands 6pm sunday"


def test_the_k2_sentence_states_two_values():
    st = Store(tempfile.mkdtemp())
    got = st.stated_not_stored(K2)
    assert got["stated"] == ["6pm", "sunday"], got
    assert got["missing"] == ["6pm", "sunday"], got


def test_the_same_sentence_after_the_write_has_nothing_missing():
    st = Store(tempfile.mkdtemp())
    st.remember("fact", K2, source="chat", trust="owner")
    got = st.stated_not_stored(K2)
    assert got["missing"] == [], got


def test_a_row_about_something_else_leaves_both_missing():
    st = Store(tempfile.mkdtemp())
    st.remember("fact", "my sister is called Meera", source="chat",
                trust="owner")
    assert st.stated_not_stored(K2)["missing"] == ["6pm", "sunday"]


def test_a_message_with_no_values_has_nothing_to_check():
    st = Store(tempfile.mkdtemp())
    got = st.stated_not_stored("bro why are u not replying")
    assert got == {"stated": [], "missing": []}


def test_a_single_stray_digit_is_not_a_stated_value():
    st = Store(tempfile.mkdtemp())
    got = st.stated_not_stored("add item 3 to the list")
    assert got["stated"] == [], got


def test_a_retired_row_does_not_count_as_kept():
    st = Store(tempfile.mkdtemp())
    old = st.remember("fact", K2, source="chat", trust="owner")
    new = st.remember("fact", "mom's flight lands 9pm sunday", source="chat",
                      trust="owner")
    st.db.execute("UPDATE memory SET superseded_by=? WHERE id=?", (new, old))
    st.db.commit()
    # 9pm is what the live row carries; 6pm is history, not memory
    assert st.stated_not_stored(K2)["missing"] == ["6pm"]


def test_the_drop_can_be_recorded_where_it_is_seen():
    """The row says how many, never which.

    This used to pin the values into the audit row ("missing=6pm"), which is
    the shape that put two four-digit groups of a card number in log.jsonl
    beside it (main 12-16). The values are in his own message row; the audit
    row records that the drop happened.
    """
    st = Store(tempfile.mkdtemp())
    gap = st.stated_not_stored(K2)
    st.audit_add("model", "stated_not_stored", "msg=1 " + gap_note(gap))
    rows = [r for r in st.db.execute(
        "SELECT detail FROM audit WHERE action='stated_not_stored'").fetchall()]
    assert rows, "the drop was not recorded at all"
    assert rows[0][0] == f"msg=1 missing={len(gap['missing'])}", rows
    for value in gap["missing"]:
        assert value not in rows[0][0], (value, rows)
