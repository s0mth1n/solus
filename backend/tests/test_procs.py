"""The processes Solus runs, and a death that is said out loud (row 71).

Before this, a background command that died while the box was up said
nothing: the registry recorded it and the boot reconcile tidied the row, but
the only way to find out was to ask for its id. The shape is ported from
NousResearch/hermes-agent's process registry (terminal_backends/
process_registry.py): a completion reason of exited|killed|lost, a notice
armed when a process ends, and an uptime written short. What is ours is the
registry (solus/bgjob.py's JSON file), the wording, and the fact that the
notice is a chat line rather than a gateway event.
"""
import json
import os
import time

import pytest

from solus import bgjob, procs


def _registry(tmp_path, rows):
    d = str(tmp_path)
    os.makedirs(os.path.join(d, "bg"), exist_ok=True)
    with open(os.path.join(d, "bg_jobs.json"), "w", encoding="utf-8") as f:
        json.dump(rows, f)
    return d


def _row(d, jid="7-1-1", pid=999999, exit_code=None, status="running",
         cmd="sleep 300", started=None, log_text="working\n"):
    os.makedirs(os.path.join(d, "bg"), exist_ok=True)
    log = os.path.join(d, "bg", f"{jid}.log")
    with open(log, "w", encoding="utf-8") as f:
        f.write(log_text)
    exit_file = os.path.join(d, "bg", f"{jid}.exit")
    if exit_code is not None:
        with open(exit_file, "w", encoding="utf-8") as f:
            f.write(str(exit_code))
    return {"id": jid, "pid": pid, "token": "solus-bg-" + jid, "log": log,
            "exit_file": exit_file,
            "started": started if started is not None else time.time() - 125,
            "command": cmd, "status": status, "sandboxed": True}


def test_a_job_that_died_is_reported_once(tmp_path):
    d = _registry(tmp_path, {"7-1-1": _row(str(tmp_path), exit_code=3)})
    first = procs.observe(d)
    assert len(first) == 1, first
    line = procs.notice(first[0])
    assert "#7-1-1" in line and "exit 3" in line, line
    assert "working" in line, line          # the last lines ride along
    # said once: the second look has nothing new
    assert procs.observe(d) == []


def test_a_job_killed_by_a_signal_says_why(tmp_path):
    d = _registry(tmp_path, {"8-1-1": _row(str(tmp_path), jid="8-1-1",
                                           exit_code=137)})
    got = procs.observe(d)
    line = procs.notice(got[0])
    assert "137" in line and "SIGKILL" in line, line


def test_a_job_with_no_exit_status_reads_as_gone(tmp_path):
    d = _registry(tmp_path, {"9-1-1": _row(str(tmp_path), jid="9-1-1")})
    got = procs.observe(d)
    line = procs.notice(got[0])
    assert "not running any more" in line and "no exit status" in line, line
    # and it does not name a single cause it never checked
    assert "may have ended its shell" in line and "may have restarted" in line, line


def test_a_job_he_stopped_is_not_announced(tmp_path):
    d = _registry(tmp_path, {"5-1-1": _row(str(tmp_path), jid="5-1-1",
                                           exit_code=0, status="stopped")})
    assert procs.observe(d) == []


def test_a_running_job_is_not_announced(tmp_path, monkeypatch):
    d = _registry(tmp_path, {"6-1-1": _row(str(tmp_path), jid="6-1-1")})
    monkeypatch.setattr(bgjob, "_alive", lambda pid, token: True)
    assert procs.observe(d) == []


def test_the_summary_says_what_runs_and_what_died(tmp_path, monkeypatch):
    live = _row(str(tmp_path), jid="1-1-1", cmd="make build")
    dead = _row(str(tmp_path), jid="2-1-1", cmd="curl slow", exit_code=0,
                log_text="done\n")
    d = _registry(tmp_path, {"1-1-1": live, "2-1-1": dead})
    real = bgjob._alive
    monkeypatch.setattr(bgjob, "_alive",
                        lambda pid, token: token == "solus-bg-1-1-1")
    text = procs.summary(d)
    assert "1 running" in text, text
    assert "make build" in text and "curl slow" in text, text
    assert "exit 0" in text, text
    monkeypatch.setattr(bgjob, "_alive", real)


def test_uptime_is_written_short():
    assert procs.uptime_short(0) == "0s"
    assert procs.uptime_short(59) == "59s"
    assert procs.uptime_short(60) == "1m 0s"
    assert procs.uptime_short(3725) == "1h 2m"


def test_a_finished_job_carries_its_reason_in_the_registry(tmp_path):
    d = _registry(tmp_path, {"4-1-1": _row(str(tmp_path), jid="4-1-1",
                                           exit_code=0)})
    procs.observe(d)
    row = bgjob.status("4-1-1", data_dir=d)
    assert row["reason"] == "exited", row
    assert row["ended"], row


def test_the_registry_write_is_not_raced(tmp_path):
    """Two writers must not share one temporary file: the watcher writes the
    registry while a turn can start or stop a job."""
    d = _registry(tmp_path, {})
    names = []
    real = os.replace

    def _spy(src, dst):
        names.append(src)
        real(src, dst)

    os.replace = _spy
    try:
        bgjob._write_registry(d, {"a": {"id": "a"}})
        bgjob._write_registry(d, {"b": {"id": "b"}})
    finally:
        os.replace = real
    assert len(set(names)) == 2, names
    assert [n for n in os.listdir(d) if n.startswith("bg_jobs.json.")] == []
    with open(os.path.join(d, "bg_jobs.json"), encoding="utf-8") as f:
        assert json.load(f) == {"b": {"id": "b"}}


def test_the_watch_speaks_a_death_once_and_stays_quiet_after(tmp_path,
                                                             monkeypatch):
    """The loop, driven: one pass says the death, the next says nothing, and
    the first pass after a start records the backlog without speaking."""
    from types import SimpleNamespace
    from solus.agent import Solus

    old = _row(str(tmp_path), jid="3-1-1", exit_code=2, cmd="make")
    d = _registry(tmp_path, {"3-1-1": old})
    said = []

    async def _say(text, **kw):
        said.append(text)

    async def _sleep(_n):
        fake._stopping = True       # one pass, then the loop ends

    fake = SimpleNamespace(cfg=SimpleNamespace(data_dir=d), paused=False,
                           _stopping=False, _beat=lambda n: None,
                           _say=_say, trace=lambda *a, **k: None,
                           _loop_waiting=lambda *a, **k: None,
                           _processes_pass=lambda: Solus._processes_pass(fake))
    monkeypatch.setattr("asyncio.sleep", _sleep)
    run = __import__("asyncio").run
    run(Solus._processes_loop(fake))
    # the first pass is the baseline: the backlog is recorded, not announced
    assert said == [], said
    assert bgjob.status("3-1-1", data_dir=d)["ended"]


def test_the_watch_announces_an_ending_it_saw(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from solus.agent import Solus
    import asyncio

    live = _row(str(tmp_path), jid="2-2-2", cmd="sleep 5")
    d = _registry(tmp_path, {"2-2-2": live})
    said = []

    async def _say(text, **kw):
        said.append(text)

    state = {"n": 0}

    async def _sleep(_n):
        # between the baseline pass and the next look, the job dies
        state["n"] += 1
        if state["n"] == 1:
            with open(live["exit_file"], "w", encoding="utf-8") as f:
                f.write("0")
        else:
            fake._stopping = True

    fake = SimpleNamespace(cfg=SimpleNamespace(data_dir=d), paused=False,
                           _stopping=False, _beat=lambda n: None,
                           _say=_say, trace=lambda *a, **k: None,
                           _loop_waiting=lambda *a, **k: None,
                           _processes_pass=lambda: Solus._processes_pass(fake))
    # it is genuinely running on the baseline pass; the pid is a stand-in
    monkeypatch.setattr(bgjob, "_alive",
                        lambda pid, token: state["n"] == 0)
    monkeypatch.setattr("asyncio.sleep", _sleep)
    asyncio.run(Solus._processes_loop(fake))
    assert len(said) == 1 and "#2-2-2 finished" in said[0], said


def test_ps_answers_from_chat(tmp_path):
    """/ps is a chat command, and it answers from the registry."""
    import asyncio
    from test_core import make_app
    from test_file_delivery import _capture_text

    app, srv = make_app(tmp_path, [])
    try:
        said = _capture_text(app)
        asyncio.run(app._command("/ps", {"message_id": 1}))
        assert said, "no answer"
        assert "Nothing has been started" in said[0] or "running" in said[0], \
            said
        assert any(name == "/ps" for name, _u, _d, _m in app.COMMANDS)
    finally:
        srv.stop()
