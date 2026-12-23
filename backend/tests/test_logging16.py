"""Survey 16: stdout mirror, daily rollup, killed-boot line."""
import asyncio
import json

from stick import rollup, usage
from stick.store import Store
from test_core import make_app, run


def test_trace_mirrors_one_redacted_line_to_stdout(tmp_path, capsys):
    app, srv = make_app(tmp_path, [])
    capsys.readouterr()
    app.trace("probe_event", note="key sk-abcdefghijklmnopqrstuvwxyz123456 end")
    out = [ln for ln in capsys.readouterr().out.splitlines()
           if "probe_event" in ln]
    assert len(out) == 1
    assert "sk-abcdefghijklmnopqrstuvwxyz123456" not in out[0]
    file_line = [ln for ln in open(app._log_path).read().splitlines()
                 if "probe_event" in ln]
    assert file_line == out                       # same line in both
    assert len(out[0]) <= 1400
    srv.stop()


def test_trace_survives_a_broken_stdout(tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, [])

    def boom(*a, **k):
        raise BrokenPipeError("pipe")
    monkeypatch.setattr("builtins.print", boom)
    app.trace("after_pipe_break", n=1)            # must not raise
    monkeypatch.undo()
    assert "after_pipe_break" in open(app._log_path).read()
    srv.stop()


def test_rollup_two_seeded_days_and_week_summary(tmp_path):
    st = Store(str(tmp_path))
    d1, d2 = usage.today(1), usage.today(0)
    for _ in range(3):
        rollup.note(st, "turn_start", {}, day=d1)
    rollup.note(st, "task_finish", {"status": "done"}, day=d1)
    rollup.note(st, "task_finish", {"status": "failed"}, day=d1)
    rollup.note(st, "tool_call", {"tool": "web_fetch", "ok": False}, day=d1)
    rollup.note(st, "tool_call", {"tool": "web_fetch", "ok": True}, day=d1)
    rollup.note(st, "provider_error", {"provider": "groq", "kind": "429"},
                day=d2)
    rollup.note(st, "provider_error", {"provider": "groq", "kind": "5xx"},
                day=d2)
    rollup.note(st, "turn_start", {}, day=d2)
    rollup.note(st, "task_finish", {"status": "done"}, day=d2)
    # tokens come from the usage table per day
    st.db.execute("INSERT INTO usage(day, provider, task_id, owner, calls, "
                  "prompt, completion, cost, unpriced, estimated) VALUES "
                  "(?,?,?,?,?,?,?,?,?,?)",
                  (d1, "groq", 0, 1, 2, 1000, 200, 0, 1, 0))
    st.db.commit()
    rows = rollup.days(st, 7)
    by = {r["day"]: r for r in rows}
    assert by[d1]["turns"] == 3 and by[d1]["tasks_done"] == 1
    assert by[d1]["tasks_failed"] == 1
    assert by[d1]["tool_errors"] == {"web_fetch": 1}
    assert by[d1]["tokens_in"] == 1000 and by[d1]["tokens_out"] == 200
    assert by[d2]["provider_errors"] == {"groq": 2}
    line = rollup.summary(st, 7)
    assert "4 turns" in line and "2 tasks done, 1 failed" in line
    assert "web_fetch 1" in line and "groq 2" in line
    assert "1,000 in, 200 out" in line
    # persisted in kv, readable by a fresh process
    assert json.loads(st.kv_get("rollup:" + d1))["turns"] == 3


def test_rollup_prune_drops_old_days(tmp_path):
    st = Store(str(tmp_path))
    st.kv_set("rollup:2020-01-01", "{}")
    st.kv_set("rollup:" + usage.today(), "{}")
    rollup.prune(st)
    assert st.kv_get("rollup:2020-01-01") is None
    assert st.kv_get("rollup:" + usage.today()) == "{}"


def test_real_events_feed_the_rollup_and_doctor_shows_it(tmp_path):
    from stick import doctor
    app, srv = make_app(tmp_path, [])
    app.trace("turn_start", text="x")
    app.trace("task_finish", id=1, status="failed")
    app.trace("tool_call", task=1, tool="shell", ok=False)
    app.llm._fail(app.cfg.providers[0], "429")
    row = rollup.days(app.store, 1)[0]
    assert row["turns"] >= 1 and row["tasks_failed"] >= 1
    assert row["tool_errors"].get("shell") == 1
    assert sum(row["provider_errors"].values()) == 1
    checks = {c["id"]: c for c in doctor.doctor(app)["checks"]}
    assert "Last 7 days" in checks["activity"]["message"]
    srv.stop()


def _boot(tmp_path, exit_kind, record=None):
    app, srv = make_app(tmp_path, [])
    app._boot_retry = 0
    if exit_kind == "killed":
        app.store.kv_set("alive_ts", "1000")
        app.store.kv_set("clean_exit", "0")
    elif exit_kind == "clean":
        app.store.kv_set("alive_ts", "1000")
        app.store.kv_set("clean_exit", "1")
    app.store.task_create("Goa PDF", "b", origin_msg=5)
    sent = []

    async def cap(text, reply_to=None, buttons=None):
        sent.append(text)
        return 9
    app.tg.send = cap
    run(app._boot_recovery())
    srv.stop()
    return [t for t in sent if "cut off" in t]


def test_killed_boot_names_the_cause_the_record_gives(tmp_path, monkeypatch):
    # THE CAUSE COMES FROM THE RECORD (main 12-17): this used to say "the
    # host" on the strength of a missing note, which is not evidence. Here
    # systemd has the core dump, so the line says what the record says.
    from stick import unitrecord
    monkeypatch.setattr(unitrecord, "read", lambda *a, **k: {
        "ok": True, "result": "core-dump", "code": "dumped", "status": 7,
        "why": ""})
    msgs = _boot(tmp_path, "killed")
    assert len(msgs) == 1
    assert msgs[0].rstrip().endswith("anything cut off is listed above.")
    assert "The operating system killed me with a crash, not you" in msgs[0]


def test_killed_boot_with_no_readable_record_names_no_cause(tmp_path,
                                                            monkeypatch):
    from stick import unitrecord
    monkeypatch.setattr(unitrecord, "read", lambda *a, **k: {
        "ok": False, "result": "", "code": "", "status": None,
        "why": "systemctl is not on this box"})
    msgs = _boot(tmp_path, "killed")
    assert len(msgs) == 1
    # IT KNOWS IT WAS KILLED AND NOT FOR HOW LONG (#297, 12-21): the record
    # carries no readable time, so the line names the kill and states no
    # duration. It used to subtract the unreadable stamp as epoch zero and say
    # "I was down for 20807 days 19 hours", which is a figure he would read as
    # real. The old assertion here expected "could not read why I stopped",
    # which the code stopped saying when the kill itself became the cause.
    assert "killed" in msgs[0].lower(), msgs[0]
    # no figure at all: the gap is unknown, and the line does not state one
    assert "I was down for" not in msgs[0], msgs[0]
    assert "days" not in msgs[0], msgs[0]
    assert "20807" not in msgs[0], msgs[0]
    assert "host" not in msgs[0], msgs[0]


def _boot_all_lines(tmp_path, alive):
    """Every line a killed boot says, captured without filtering.

    _boot above keeps only the "cut off" line, and the gap sentence rides on
    the restart-cause line, which _say sends proactively. That line is what
    these cases are about, so this driver captures every send and takes
    keyword arguments the way _say makes them.
    """
    app, srv = make_app(tmp_path, [])
    app._boot_retry = 0
    app.store.kv_set("alive_ts", alive)
    app.store.kv_set("clean_exit", "0")
    app.store.task_create("Goa PDF", "b", origin_msg=5)
    sent = []

    async def cap(text, **kw):
        sent.append(text)
        return 9
    app.tg.send = cap
    run(app._boot_recovery())
    srv.stop()
    return sent


def test_the_reason_a_boot_cannot_say_the_gap_is_the_one_that_happened(
        tmp_path):
    """THREE REASONS, THREE SENTENCES, END TO END (#297 review, second pass).

    A twelve-year-old stamp parses and is not believable. A stamp ahead of the
    clock parses and is not old at all - a clock skew, which the line used to
    call "too old to trust", the same small falsehood pointing the other way.
    A stamp that is not a time says so. Each line names the one that happened,
    and none of them states a figure."""
    import time

    def gap_line(lines):
        got = [ln for ln in lines if "cannot say how long I was away" in ln]
        assert len(got) == 1, lines
        return got[0]

    old = gap_line(_boot_all_lines(tmp_path / "old",
                                   str(time.time() - 12 * 365 * 86400)))
    assert "too old to trust" in old, old
    assert "ahead of this clock" not in old, old

    future = gap_line(_boot_all_lines(tmp_path / "future",
                                      str(time.time() + 3600)))
    assert "ahead of this clock" in future, future
    assert "too old" not in future, future
    assert "no readable time" not in future, future

    junk = gap_line(_boot_all_lines(tmp_path / "junk", "nonsense"))
    assert "carries no readable time" in junk, junk
    assert "too old" not in junk and "ahead of this clock" not in junk, junk

    for line in (old, future, junk):
        assert "I was down for" not in line, line


def test_clean_and_first_boot_have_no_host_line(tmp_path):
    for kind in ("clean", "first"):
        d = tmp_path / kind
        d.mkdir()
        msgs = _boot(d, kind)
        assert len(msgs) == 1 and "killed" not in msgs[0], kind


def test_rollup_pending_counts_belong_to_the_store_not_its_address(tmp_path):
    """THE PIN for the id(store) leak (12-11). id() is a PROXY for identity
    and CPython reuses addresses: a Store that is freed hands its pending
    counts to the next Store that lands on the same address, which is how
    the week summary above started failing under xdist. Red on the old code,
    which keyed _mem by id(store) - an int, never a path."""
    import gc
    import os
    a = Store(str(tmp_path / "a"))
    rollup.note(a, "turn_start", {})
    keys = [k for k in rollup._mem if str(tmp_path / "a") in str(k[0])]
    assert keys, ("pending counts are not attributed to the store's own data "
                  "dir: " + repr(list(rollup._mem)[:3]))
    assert os.path.abspath(str(tmp_path / "a")) in str(keys[0][0]), keys
    # and a different store never sees them, even after the first is freed
    del a
    gc.collect()
    b = Store(str(tmp_path / "b"))
    assert rollup.days(b, 7)[0]["turns"] == 0, rollup.days(b, 7)[0]
    rollup._mem.clear()
