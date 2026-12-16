"""The silence audit: every end signal is judged, and a new one fails.

An ask ends in a message. The audit walks the code for the places a run,
a job, a schedule or a wait can stop, and requires each one to be either
covered by something that speaks for it or named open with the reason. A
new silent path therefore fails here instead of shipping (main 12-16).
"""

import asyncio
import textwrap

import pytest

from solus import silence
from test_core import make_app, run

ROOT = "solus"


def test_the_walk_finds_the_end_signals_it_is_meant_to():
    ends = silence.find_ends(ROOT)
    keys = {e["key"] for e in ends}
    # it has to find a real population, or "nothing unregistered" would be
    # true of a walker that found nothing at all
    assert len(ends) >= 25, [e["key"] for e in ends]
    for known in (
            "agent.py:_worker:task_finish:1",
            "agent.py:_worker_run:task_finish:3",
            "agent.py:_silence_sweep:task_finish:1",
            "agent.py:_jobs_spec:job_delete:1",
            "agent.py:_stop_after_denials:task_finish:1"):
        assert known in keys, known


def test_every_end_signal_is_covered_or_named_open():
    rep = silence.audit(ROOT)
    assert rep["unregistered"] == [], [
        f'{e["file"]}:{e["line"]} {e["func"]} {e["kind"]}'
        for e in rep["unregistered"]]
    # and the registry does not rot: a judged site that no longer exists is
    # a claim about code that is gone
    assert rep["stale"] == [], rep["stale"]
    # every judged signal sits in exactly one of the two lists: covered by
    # something that speaks for it, or named open with the reason. Zero open
    # is a pass - an empty open list means every end now speaks, and a test
    # that needs something to still be broken is a bad assertion, not a
    # finding (main 12-16).
    covered = set(rep["covered"])
    opened = {k for k, _ in rep["open"]}
    assert not (covered & opened), sorted(covered & opened)
    assert covered | opened == set(silence.REGISTRY), (
        "judged neither way: "
        f"{sorted(set(silence.REGISTRY) - (covered | opened))}")
    for key, why in rep["open"]:
        assert why and len(why.split()) >= 5, key


def test_a_signal_judged_neither_way_fails_the_audit(monkeypatch):
    """The union has to be checked, not just each list on its own: an entry
    whose state is neither covered nor open falls through both and would
    otherwise pass."""
    reg = dict(silence.REGISTRY)
    key = next(iter(reg))
    reg[key] = {"state": "maybe", "why": "someone left this half judged"}
    monkeypatch.setattr(silence, "REGISTRY", reg)
    rep = silence.audit(ROOT)
    judged = set(rep["covered"]) | {k for k, _ in rep["open"]}
    assert key not in judged
    assert judged != set(silence.REGISTRY)


def test_a_new_silent_end_fails_the_audit(tmp_path, monkeypatch):
    """The gate has to bite: a lifecycle function that ends a task with
    nothing said is unregistered, and the audit says so."""
    (tmp_path / "agent.py").write_text(textwrap.dedent('''
        class A:
            async def _delivery_sweep(self, task_id):
                self.store.task_finish(task_id, "failed", "gave up", [])
    '''), encoding="utf-8")
    monkeypatch.setattr(silence, "REGISTRY", dict(silence.REGISTRY))
    rep = silence.audit(str(tmp_path))
    keys = [e["key"] for e in rep["unregistered"]]
    assert keys == ["agent.py:_delivery_sweep:task_finish:1"], keys


def test_the_three_refusal_stop_is_spoken(tmp_path):
    """The fix this row carries: a task he refused three times ends with a
    line, not in silence. A cancelled row is outside the silence sweep."""
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        tid = app.store.task_create("Pune to Delhi flights", "find flights",
                                    origin_msg=5)
        with pytest.raises(asyncio.CancelledError):
            run(app._stop_after_denials(tid))
        said = [b for k, b in app.tg.sent if k == "text"]
        assert any("three refusals in a row" in t for t in said), said
        row = app.store.task_get(tid)
        assert row["status"] == "cancelled"
        assert row["delivered"], row
    finally:
        srv.stop()

def test_a_bare_status_write_is_an_end_signal_even_outside_the_lifecycle():
    """The blind spot the gate found: the walk only looked at lifecycle
    functions, so a task ended by writing its row directly - _verified_result
    marking a worker's unbacked claim failed - was invisible to an audit that
    claims to judge every end. A bare write of a terminal status is now walked
    in every function, which is what makes the promise less
    five-mechanism-shaped (main 12-16)."""
    found = silence.find_ends(ROOT)
    kinds = {e["kind"] for e in found}
    assert "bare_status" in kinds, sorted(kinds)
    # the gate's own site: it ends through task_finish now, so the walk must
    # NOT still see a bare status write there
    assert not [e for e in found
                if e["func"] == "_verified_result"
                and e["kind"] == "bare_status"], "the bare UPDATE is back"


def test_a_bare_status_write_in_any_function_fails_the_audit(tmp_path,
                                                             monkeypatch):
    """The gate has to bite on the mechanism it was blind to: a function the
    walk has never heard of, ending a task by writing the row."""
    (tmp_path / "agent.py").write_text(textwrap.dedent("""
        class A:
            async def some_helper(self, tid, out):
                self.store.db.execute(
                    "UPDATE tasks SET result=?, status='failed' WHERE id=?",
                    (out, tid))
                self.store.db.commit()
    """), encoding="utf-8")
    monkeypatch.setattr(silence, "REGISTRY", dict(silence.REGISTRY))
    rep = silence.audit(str(tmp_path))
    keys = [e["key"] for e in rep["unregistered"]]
    assert keys == ["agent.py:some_helper:bare_status:1"], keys


def test_a_reopen_is_not_an_end():
    """task_reopen names failed and cancelled in its WHERE clause and writes
    running. A detector that searched the statement for the word would call a
    reopen an end; it reads what the statement writes (main 12-16)."""
    found = silence.find_ends(ROOT)
    assert not [e for e in found if e["func"] == "task_reopen"], [
        e["key"] for e in found if e["func"] == "task_reopen"]
