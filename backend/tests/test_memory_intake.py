"""His turn is kept until the write succeeds.

COMPARISON row 17, the lead half: a raw turn lands in an intake row, the row
is deleted only when the extraction returned, and a failure stays there as a
state the heartbeat says out loud. A crash mid-write therefore loses
nothing, and a drop is visible instead of being found by a wrong answer.
"""

import tempfile

from solus import heartbeat
from solus.store import Store

TEXT = "mom's flight lands 6pm sunday"


def test_a_turn_is_kept_while_the_write_is_running():
    st = Store(tempfile.mkdtemp())
    rid = st.intake_add(TEXT, msg_id=7)
    assert [r["text"] for r in st.intake_rows("pending")] == [TEXT]
    assert st.intake_rows("failed") == []
    st.intake_done(rid)
    assert st.intake_rows("pending") == []


def test_a_failed_write_stays_with_its_reason():
    st = Store(tempfile.mkdtemp())
    rid = st.intake_add(TEXT, msg_id=7)
    st.intake_fail(rid, "TimeoutError")
    failed = st.intake_rows("failed")
    assert len(failed) == 1, failed
    assert failed[0]["last_error"] == "TimeoutError"
    assert failed[0]["attempts"] == 1
    assert failed[0]["text"] == TEXT


def test_it_survives_a_restart():
    d = tempfile.mkdtemp()
    st = Store(d)
    rid = st.intake_add(TEXT, msg_id=7)
    st.intake_fail(rid, "cancelled")
    st.close()
    again = Store(d)
    assert [r["text"] for r in again.intake_rows("failed")] == [TEXT]


def test_the_heartbeat_says_a_write_failed():
    st = Store(tempfile.mkdtemp())
    rid = st.intake_add(TEXT, msg_id=7)
    st.intake_fail(rid, "TimeoutError")
    state = heartbeat.build_state(st, 1_800_000_000.0)
    assert "1 write(s) failed" in state, state
    assert "mom's flight" in state, state


def test_the_heartbeat_is_quiet_when_nothing_failed():
    st = Store(tempfile.mkdtemp())
    assert "write(s) failed" not in heartbeat.build_state(st, 1_800_000_000.0)


def test_a_successful_write_leaves_no_trace_in_the_intake():
    st = Store(tempfile.mkdtemp())
    rid = st.intake_add(TEXT, msg_id=7)
    st.remember("fact", TEXT, source="chat", trust="owner")
    st.intake_done(rid)
    assert st.intake_rows("pending") == [] and st.intake_rows("failed") == []
