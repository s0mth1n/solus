"""Schedule incidents (row 41): the failure that outlives the run history.

schedule_runs is pruned - 50 rows per job, 500 overall - so a failure he wants
to look at in a month is gone by then. The incident ledger is that record,
ported from Hermes cron/incidents.py: one row per (job, error signature), the
same failure refreshing it, a changed error minting a new one, a good run
resolving the open ones, and a repeat of a resolved failure re-opening it so
he is told once more.
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from stick.store import Store  # noqa: E402


def _store(tmp_path):
    st = Store(str(tmp_path))
    sid = st.schedule_add(3600, time.time() + 60, "check the boiler")
    return st, sid


def test_a_failure_opens_one_incident_with_its_type(tmp_path):
    st, sid = _store(tmp_path)
    iid, new = st.incident_open(sid, "timeout waiting for the provider")
    assert new and iid
    row = st.incidents()[0]
    assert row["failure_type"] == "timeout", dict(row)
    assert row["state"] == "detected"
    assert "timeout" in row["error"]


def test_the_same_failure_refreshes_instead_of_piling_up(tmp_path):
    st, sid = _store(tmp_path)
    first, _ = st.incident_open(sid, "timed out after 12s")
    again, new = st.incident_open(sid, "timed out after 30s")
    assert again == first and new is False
    rows = st.incidents()
    assert len(rows) == 1 and rows[0]["count"] == 2, [dict(r) for r in rows]


def test_a_different_error_is_a_second_incident(tmp_path):
    st, sid = _store(tmp_path)
    st.incident_open(sid, "timed out after 12s")
    st.incident_open(sid, "401 unauthorized from the provider")
    kinds = sorted(r["failure_type"] for r in st.incidents())
    assert kinds == ["auth", "timeout"], kinds


def test_a_good_run_resolves_and_a_repeat_reopens(tmp_path):
    st, sid = _store(tmp_path)
    iid, _ = st.incident_open(sid, "timed out after 12s")
    assert st.incident_resolve(sid) == 1
    assert st.incidents() == []                    # nothing open
    assert st.incidents(state="resolved")[0]["id"] == iid
    # the same failure again: reopened, and that is news again
    same, new = st.incident_open(sid, "timed out after 12s")
    assert same == iid and new is True
    assert st.incident_count_open(sid) == 1


def test_an_acknowledged_incident_stays_quiet(tmp_path):
    st, sid = _store(tmp_path)
    iid, _ = st.incident_open(sid, "timed out after 12s")
    assert st.incident_ack(iid) is True
    _same, new = st.incident_open(sid, "timed out after 12s")
    assert new is False
    assert st.incidents() == [] and st.incident_count_open(sid) == 0


def test_the_stored_error_is_redacted_and_bounded(tmp_path):
    st, sid = _store(tmp_path)
    st.incident_open(sid, "key sk-or-v1-abcdef0123456789 was rejected")
    stored = st.incidents()[0]["error"]
    assert "sk-or-v1-abcdef0123456789" not in stored, stored
    assert len(stored) <= 500
