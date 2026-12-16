"""Schedule run history (solus/ops): every fire leaves a record - when it
fired, how it ended, why not, what it said - so "did my morning check
run?" is answered from the store instead of a guess.

Both directions for each rule: the fire that ran, the fire that was
skipped, the slot missed while the process was down, the cap that paused
the job, and the row left behind by a crash (it must say so, not stay
'running' forever).
"""
import asyncio
import time

from tests.test_cron_manage import bare_agent, ctx_for
from tests.test_fixes import run
from solus import backonline, tools
from solus.store import Store


def _agent(tmp_path, every=3600, due=None, precheck="", outcome="ok",
           tid=7, delay=0.2):
    st = Store(str(tmp_path))
    sid = st.schedule_add(every, time.time() - 5 if due is None else due,
                          "check the report folder", creator="owner",
                          full_tools=True)
    st.schedule_set_options(sid, precheck, "chat")
    a = bare_agent(st)
    a._stopping = False
    a.cfg.data_dir = str(tmp_path)
    a._schedule_runs = set()
    a.trace = lambda *x, **k: None
    a._in_quiet_hours = lambda: False
    a._schedule_config_dead = lambda: False
    a.tg = _TG()

    async def fresh(title, brief):
        await asyncio.sleep(delay)
        return tid, True
    a._delegate_fresh = fresh

    async def outcome_of(_tid):
        return outcome
    a._task_outcome = outcome_of
    return a, st, sid


class _TG:
    def __init__(self):
        self.sent = []

    async def send(self, text, **kw):
        self.sent.append(text)


def _spin(a, st, sid, want=lambda runs: runs and runs[0]["status"]
          != "running", ticks=120):
    async def go():
        t = asyncio.create_task(a._schedule_loop())
        for _ in range(ticks):
            await asyncio.sleep(0.05)
            if want(st.schedule_runs(sid, 10)):
                break
        a._stopping = True
        t.cancel()
        try:
            await t
        except asyncio.CancelledError:
            pass
    run(go())


# ---- the store's own record ---------------------------------------------

def test_a_fire_is_recorded_when_it_starts_and_closed_when_it_ends(tmp_path):
    st = Store(str(tmp_path))
    sid = st.schedule_add(3600, time.time(), "check", creator="owner")
    fired = time.time()
    run_id = st.schedule_run_start(sid)
    row = st.schedule_runs(sid, 1)[0]
    assert row["status"] == "running" and row["note"] == ""
    # ts is the fire time, not the finish time: a ten-minute run still
    # says when it began
    assert abs(row["ts"] - fired) < 2
    time.sleep(0.05)
    st.schedule_run_finish(run_id, "ok", "nothing new", 1234)
    runs = st.schedule_runs(sid, 5)
    assert len(runs) == 1                      # one row, closed - not two
    assert runs[0]["status"] == "ok" and runs[0]["ms"] == 1234
    assert runs[0]["note"] == "nothing new"
    assert abs(runs[0]["ts"] - fired) < 2


def test_a_run_cut_off_by_a_restart_says_interrupted(tmp_path):
    st = Store(str(tmp_path))
    sid = st.schedule_add(3600, time.time(), "check", creator="owner")
    done = st.schedule_run_start(sid)
    st.schedule_run_finish(done, "ok", "fine", 10)
    st.schedule_run_start(sid)                 # the process dies here
    assert st.schedule_run_sweep() == 1
    runs = st.schedule_runs(sid, 5)
    assert runs[0]["status"] == "interrupted"
    assert "restart" in runs[0]["note"]
    assert runs[1]["status"] == "ok"           # a closed row is untouched
    assert st.schedule_run_sweep() == 0        # nothing left to sweep


def test_the_run_log_is_capped_per_schedule_and_overall(tmp_path):
    st = Store(str(tmp_path))
    sid = st.schedule_add(3600, time.time(), "check", creator="owner")
    for i in range(80):
        st.schedule_run_add(sid, "ok", f"n{i}")
    runs = st.schedule_runs(sid, 100)
    assert len(runs) == st.SCHEDULE_RUNS_KEPT and runs[0]["note"] == "n79"
    # and the whole table has a ceiling, however many jobs there are
    for j in range(15):
        other = st.schedule_add(3600, time.time(), f"job {j}")
        for i in range(60):
            st.schedule_run_add(other, "ok", f"j{j}n{i}")
    total = st.db.execute("SELECT COUNT(*) FROM schedule_runs").fetchone()[0]
    assert total <= st.SCHEDULE_RUNS_TOTAL
    # the newest rows are the ones kept
    newest = st.schedule_runs(other, 1)[0]
    assert newest["note"] == "j14n59"


def test_the_nightly_prune_drops_old_runs(tmp_path):
    st = Store(str(tmp_path))
    sid = st.schedule_add(3600, time.time(), "check", creator="owner")
    st.schedule_run_add(sid, "ok", "fresh")
    old = time.time() - (st.SCHEDULE_RUNS_DAYS + 1) * 86400
    st.db.execute("INSERT INTO schedule_runs(schedule_id, ts, status, ms,"
                  " note) VALUES (?,?,'ok',0,'ancient')", (sid, old))
    st.db.commit()
    out = st.prune()
    assert out["schedule_runs"] == 1
    runs = st.schedule_runs(sid, 10)
    assert [r["note"] for r in runs] == ["fresh"]


# ---- the scheduler loop -------------------------------------------------

def test_a_run_that_worked_is_recorded_with_its_start_and_outcome(tmp_path):
    a, st, sid = _agent(tmp_path, outcome="ok")
    _spin(a, st, sid)
    runs = st.schedule_runs(sid, 5)
    assert len(runs) == 1
    assert runs[0]["status"] == "ok"
    # the fire time, not the moment the 0.2s run ended
    assert time.time() - runs[0]["ts"] < 5
    assert runs[0]["ms"] >= 150


def test_a_run_that_failed_keeps_the_reason(tmp_path):
    a, st, sid = _agent(tmp_path, outcome="failed: the site was down")
    _spin(a, st, sid)
    r = st.schedule_runs(sid, 1)[0]
    assert r["status"] == "failed: the site was down"


def test_a_crash_inside_the_run_is_recorded_as_error_with_its_text(tmp_path):
    a, st, sid = _agent(tmp_path)

    async def boom(_tid):
        raise RuntimeError("provider exploded")
    a._task_outcome = boom
    _spin(a, st, sid)
    r = st.schedule_runs(sid, 1)[0]
    assert r["status"] == "error"
    assert "provider exploded" in r["note"]


def test_a_fire_that_overlaps_the_previous_run_is_recorded_once(tmp_path):
    a, st, sid = _agent(tmp_path)
    a._schedule_runs = {sid}          # the previous run is still going
    _spin(a, st, sid, want=lambda runs: bool(runs), ticks=60)
    runs = st.schedule_runs(sid, 20)
    assert runs and runs[0]["status"].startswith("skipped (previous run")
    # the loop keeps spinning on the same schedule; it must not write a
    # row every tick
    assert sum(1 for r in runs if r["status"].startswith("skipped")) == 1


def test_a_slot_missed_inside_the_catchup_window_runs_late_and_says_so(
        tmp_path):
    # due two hours ago on an hourly job: past the catch-up grace, inside the
    # window, so it runs now rather than being given up on (main 12-16: a slot
    # missed while the box was down used to mean the thing simply did not
    # happen that day)
    from solus import backonline
    assert 7200 < backonline.CATCHUP_WINDOW_S
    a, st, sid = _agent(tmp_path, every=3600, due=time.time() - 7200)
def test_a_slot_missed_while_down_is_recorded_as_missed(tmp_path):
    # due past the catch-up window on an hourly job: main 12-16 made a slot
    # inside backonline.CATCHUP_WINDOW_S run late instead of being given up,
    # so "missed" now means later than that window, not later than the grace
    a, st, sid = _agent(tmp_path, every=3600,
                        due=time.time() - (backonline.CATCHUP_WINDOW_S + 3600))
    _spin(a, st, sid, want=lambda runs: bool(runs), ticks=60)
    r = st.schedule_runs(sid, 1)[0]
    assert r["status"].startswith("late (missed ")
    assert "ran late" in r["status"]
    # the row is the record; the line he hears goes through _say, which this
    # bare agent does not wire, so it is not asserted here


def test_a_slot_missed_beyond_the_window_is_recorded_as_missed(tmp_path):
    # a day and an hour late on an hourly job: past the catch-up window, so
    # it is given up on, and the row says why
    from solus import backonline
    late = backonline.CATCHUP_WINDOW_S + 3600
    a, st, sid = _agent(tmp_path, every=3600, due=time.time() - late)
    _spin(a, st, sid, want=lambda runs: bool(runs), ticks=60)
    r = st.schedule_runs(sid, 1)[0]
    assert r["status"].startswith("missed ")
    assert "(down)" in r["status"]


def test_a_fire_blocked_by_the_daily_cap_is_recorded(tmp_path):
    a, st, sid = _agent(tmp_path)
    day = time.strftime("%Y-%m-%d", time.localtime(time.time()))
    st.db.execute("UPDATE schedules SET fires_today=?, fires_day=?"
                  " WHERE id=?", (st.DAILY_FIRE_CAP, day, sid))
    st.db.commit()
    _spin(a, st, sid, want=lambda runs: bool(runs), ticks=60)
    r = st.schedule_runs(sid, 1)[0]
    assert r["status"] == "paused: daily fire cap"


# ---- the record the model reads ----------------------------------------

def test_list_schedules_shows_the_last_runs_so_the_question_has_an_answer(
        tmp_path):
    st = Store(str(tmp_path))
    sid = st.schedule_add(86400, time.time() + 3600, "morning check",
                          cron="0 8 * * *", creator="owner")
    ctx = ctx_for(st, tmp_path)
    out = tools._list_schedules({}, ctx, None)
    assert f"#{sid}" in out and "never run yet" in out
    st.schedule_run_add(sid, "ok", "the site had nothing new", 4200)
    st.schedule_run_add(sid, "missed 08:00 (down)")
    out = tools._list_schedules({}, ctx, None)
    assert "last run" in out and "missed 08:00 (down)" in out
    assert "before that" in out and "the site had nothing new" in out
    assert "(4s)" in out


def test_list_schedules_with_no_jobs_still_says_so(tmp_path):
    st = Store(str(tmp_path))
    assert tools._list_schedules({}, ctx_for(st, tmp_path), None) \
        == "no scheduled jobs"
