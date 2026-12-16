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
from solus.store import Store  # noqa: E402


def _loop(tmp_path, every, text, raises=True, iterations=1):
    """One or more scheduler iterations over one due row whose run dies."""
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

    async def fresh(title, brief):
        if raises:
            raise RuntimeError("provider down")
        return 0, False
    a._delegate_fresh = fresh

    async def go():
        t = asyncio.create_task(a._schedule_loop())
        for _ in range(iterations):
            for _ in range(120):
                await asyncio.sleep(0.05)
                runs = st.schedule_runs(sid, 1)
                if runs and runs[0]["status"] != "running":
                    break
            if raises:              # make it due again for the next pass
                st.db.execute("UPDATE schedules SET next_due=? WHERE id=?",
                              (time.time() - 5, sid))
                st.db.commit()
        a._stopping = True
        t.cancel()
        try:
            await t
        except asyncio.CancelledError:
            pass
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
