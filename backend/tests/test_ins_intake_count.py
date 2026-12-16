"""The heartbeat's state line counts every failed write, not the page it quotes.

COMPARISON row 17: the line is what tells the model a write failed, and it
quoted one row from a page of three and reported the page's length as the
count. Twelve failed writes read as "3 write(s) failed", so the number the
owner hears back is not the number of turns waiting to be written.
"""

import tempfile

from solus import heartbeat
from solus.store import Store


def _failed_writes(st, n):
    for i in range(n):
        rid = st.intake_add(f"mom's flight lands 6pm sunday, note {i}")
        st.intake_fail(rid, "TimeoutError")


def _memory_line(state):
    return [ln for ln in state.splitlines() if ln.startswith("memory:")][0]


def test_the_count_is_every_failed_write_not_the_page():
    st = Store(tempfile.mkdtemp())
    _failed_writes(st, 12)
    line = _memory_line(heartbeat.build_state(st, 1_800_000_000.0))
    assert line.startswith("memory: 12 write(s) failed and are waiting"), line


def test_the_count_is_every_pending_turn_not_the_page():
    st = Store(tempfile.mkdtemp())
    for i in range(5):
        st.intake_add(f"mom's flight lands 6pm sunday, note {i}")
    line = _memory_line(heartbeat.build_state(st, 1_800_000_000.0))
    assert line.startswith("memory: 5 turn(s) waiting to be written"), line


def test_the_quoted_row_is_still_one_of_them():
    st = Store(tempfile.mkdtemp())
    _failed_writes(st, 4)
    line = _memory_line(heartbeat.build_state(st, 1_800_000_000.0))
    assert "note 3" in line, line
