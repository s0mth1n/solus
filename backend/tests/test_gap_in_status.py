"""The record of what never arrived outlives the outage.

A stale row carries the message's own first line, so /status can say what
he is missing rather than that something failed, and it stays listed until
he acknowledges it (12-16).
"""

from solus.agent import _gap_lines
from solus.store import Store


def test_status_lists_what_never_arrived_with_its_first_line(tmp_path):
    st = Store(str(tmp_path))
    did = st.delivery_add("telegram", "text",
                          "the answer he waited for\nwith more after it")
    st.delivery_stale(did, "too old")
    lines = _gap_lines(st)
    assert lines and lines[0] == "not delivered: 1", lines
    assert any("the answer he waited for" in ln for ln in lines), lines
    # the first line only: a summary is not the whole message
    assert not any("with more after it" in ln for ln in lines), lines


def test_acknowledging_clears_it_and_keeps_the_record(tmp_path):
    st = Store(str(tmp_path))
    did = st.delivery_add("telegram", "text", "the answer he waited for")
    st.delivery_stale(did, "too old")
    assert _gap_lines(st), "nothing was listed"
    st.delivery_ack(did)
    assert _gap_lines(st) == [], _gap_lines(st)
    row = [r for r in st.delivery_rows() if r["id"] == did][0]
    assert row["summary"] == "the answer he waited for", row


def test_nothing_outstanding_says_nothing(tmp_path):
    st = Store(str(tmp_path))
    assert _gap_lines(st) == []
