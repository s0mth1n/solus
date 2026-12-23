"""A scheduled job of his that dies is said, not only traced.

TRACED AND NOT SAID IS STILL SILENT. The run row said "error", the log said
schedule_error, and tg.sent was empty: a check he set simply did not happen
and nothing told him (gate 6, live main 12-16). The maintenance jobs
(_job_run) already say their failures; his own schedules did not.

One line per failure, the job in his own words, and what happens next - the
same shape as the maintenance sentence, with the one difference that a
one-shot does not run again and must not claim it will.
"""
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import make_app, run  # noqa: E402
from tests.test_cron_manage import bare_agent  # noqa: E402
from stick.store import Store  # noqa: E402


def _loop(tmp_path, every, text, raises=True, iterations=1,
          requeue=True, errors=None):
    """One or more scheduler iterations over one due row whose run dies.

    requeue puts the row back to due between passes (a recurring job's next
    slot); with it off, a second pass is the test of whether the job is
    still armed at all. errors lets each pass fail differently."""
    st = Store(str(tmp_path))
    sid = st.schedule_add(every, time.time() - 5, text,
                          creator="owner", full_tools=True)
    a = bare_agent(st)
    a._stopping = False
    a.cfg.data_dir = str(tmp_path)
    a._schedule_runs = set()
    a.trace = lambda *x, **k: None
    a._in_quiet_hours = lambda: False
    a._schedule_config_dead = lambda: False
    sent = []

    class TG:
        async def send(self, t, **k):
            sent.append(t)
    a.tg = TG()

    seen = {"n": 0}

    async def fresh(title, brief):
        if raises:
            seen["n"] += 1
            msg = (errors[min(seen["n"], len(errors)) - 1] if errors
                   else "provider down")
            raise RuntimeError(msg)
        return 0, False
    a._delegate_fresh = fresh

    async def one_pass():
        """One loop lifetime: it fires what is due, then sleeps for the
        nearest slot (up to 30s). A fresh task per pass keeps the test
        honest - each pass is one scheduler iteration, not a wait for the
        loop's own sleep to expire."""
        before = len(st.schedule_runs(sid, 50))
        t = asyncio.create_task(a._schedule_loop())
        try:
            for _ in range(60):
                await asyncio.sleep(0.05)
                runs = st.schedule_runs(sid, 50)
                if len(runs) > before and runs[0]["status"] != "running":
                    break
        finally:
            t.cancel()
            try:
                await t
            except asyncio.CancelledError:
                pass
        return len(st.schedule_runs(sid, 50))

    async def go():
        for _ in range(iterations):
            await one_pass()
            if raises and requeue:  # put the recurring job back in due
                st.db.execute("UPDATE schedules SET next_due=? WHERE id=?",
                              (time.time() - 5, sid))
                st.db.commit()
    run(go())
    return st, sid, sent


def test_a_failing_schedule_of_his_says_so(tmp_path):
    st, sid, sent = _loop(tmp_path, 3600, "check the flights")
    assert sent, "a failing scheduled job was silent"
    line = " ".join(sent)
    assert "check the flights" in line, line
    assert "provider down" in line, line
    assert "runs again on its usual schedule" in line, line
    # and the row still records the failure it always did
    assert st.schedule_runs(sid, 1)[0]["status"] == "error"


def test_a_one_shot_that_dies_does_not_claim_it_will_run_again(tmp_path):
    # a text that is not a reminder line: those are said by the reminder
    # path and never delegate, so they cannot fail this way
    st, sid, sent = _loop(tmp_path, None, "check whether the rent landed")
    line = " ".join(sent)
    assert "check whether the rent landed" in line, line
    assert "will not run again" in line, line
    assert "usual schedule" not in line, line


def test_the_same_failure_twice_is_said_once(tmp_path):
    st, sid, sent = _loop(tmp_path, 3600, "check the flights",
                          iterations=2)
    assert len(sent) == 1, sent


def test_a_successful_run_says_nothing_new(tmp_path):
    st, sid, sent = _loop(tmp_path, 3600, "check the flights",
                          raises=False)
    assert sent == [], sent


def test_the_maintenance_jobs_keep_their_own_sentence(tmp_path):
    """The weekly backup and the nightly prune already said their failures;
    this change must not replace or silence that path."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    said = []
    app._say_soon = lambda line: said.append(line)
    try:
        async def boom(job):
            raise RuntimeError("disk full")
        run(app._job_run({"name": "weekly_backup"}, boom, "flag"))
    finally:
        srv.stop()
    assert said and "failed" in said[0] and "usual schedule" in said[0], said


def test_a_failed_one_shot_is_disarmed_and_does_not_run_again(tmp_path):
    """The sentence "It will not run again" has to be true in the store, not
    only in the words: a one-shot that fails is deactivated when its run
    completes, and a second pass does not run it. The gate proved this
    unpinned by leaving a failed one-shot active and every test staying
    green - the exact world where the sentence is a lie."""
    st, sid, sent = _loop(tmp_path, None, "check whether the rent landed",
                          iterations=2, requeue=False)
    assert len(sent) == 1, sent
    row = st.schedule_get(sid)
    assert row is not None and row["active"] == 0, row
    runs = st.schedule_runs(sid, 5)
    assert len(runs) == 1 and runs[0]["status"] == "error", runs


def test_two_different_failures_are_both_said(tmp_path):
    """The quiet rule is for the SAME failure repeating. A job that fails a
    new way is news, and the gate showed the dedupe could be narrowed to the
    status alone without any test noticing."""
    st, sid, sent = _loop(tmp_path, 3600, "check the flights", iterations=2,
                          errors=["provider down", "auth rejected"])
    assert len(sent) == 2, sent
    assert "provider down" in sent[0], sent
    assert "auth rejected" in sent[1], sent
