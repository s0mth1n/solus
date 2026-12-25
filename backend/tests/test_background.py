"""A long command does not hold the turn.

A real sleep-and-print script, a restart, and a runaway output case. What is
asserted is what he is told: that it started and where the output is going,
how it is going (last lines, still running), and how it ended when stopped.
"""
import os
import time

from stick import bgjob, tools
from test_core import make_app, run


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def _ctx(app):
    ctx = tools.ToolContext(app.cfg, app.store)
    ctx.is_worker = False
    return ctx


def _tool(app, name, args):
    import asyncio
    return asyncio.run(tools.run_tool(name, args, _ctx(app), app=app))


def _start(app, command):
    out = _tool(app, "start_command", {"command": command})
    assert "started #" in out, out
    return out.split("started #", 1)[1].split(":", 1)[0], out


def _wait_for(text, app, jid, seconds=8.0):
    deadline = time.time() + seconds
    while time.time() < deadline:
        out = _tool(app, "command_status", {"id": jid})
        if text in out:
            return out
        time.sleep(0.1)
    raise AssertionError(f"{text!r} never appeared: {out}")


def test_start_progress_and_stop_through_the_front_door(tmp_path):
    app, srv = make_app(tmp_path, [])
    jid, started = _start(
        app, "sh -c 'echo tick one; sleep 1; echo tick two; sleep 1; "
             "echo tick three; sleep 5'")
    assert "output goes to" in started
    assert "keeps running after this turn" in started
    # progress: still running, and the last lines are its output
    out = _wait_for("tick one", app, jid)
    assert "Still running" in out and "tick one" in out
    # stop it: the line says stopped, and it is not running any more
    stopped = _tool(app, "stop_command", {"id": jid})
    assert "Stopped" in stopped or "Finished" in stopped
    time.sleep(0.3)
    after = _tool(app, "command_status", {"id": jid})
    assert "Still running" not in after
    srv.stop()


def test_the_job_survives_the_turn_and_is_reconciled_after_a_restart(
        tmp_path):
    app, srv = make_app(tmp_path, [])
    jid, _ = _start(app, "sh -c 'echo working; sleep 30'")
    srv.stop()
    # the turn is over: a NEW app on the same data dir is the restart
    app2, srv2 = make_app(tmp_path, [])
    still = _tool(app2, "command_status", {"id": jid})
    assert "Still running" in still          # it outlived the first app
    # now the box goes away underneath it: kill the process, then reconcile
    row = bgjob.status(jid, data_dir=str(tmp_path))
    os.killpg(int(row["pid"]), 9)
    time.sleep(0.3)
    bgjob.reconcile(str(tmp_path))
    after = _tool(app2, "command_status", {"id": jid})
    assert "Still running" not in after
    assert "Finished" in after or "did not leave an exit status" in after
    srv2.stop()


def test_a_runaway_command_does_not_fill_the_disk(tmp_path):
    app, srv = make_app(tmp_path, [])
    jid, _ = _start(app, "sh -c 'yes stick-runaway-test'")
    deadline = time.time() + 40
    res = {}
    while time.time() < deadline:
        res = bgjob.status(jid, data_dir=str(tmp_path))
        if not res.get("running"):
            break
        time.sleep(0.2)
    _tool(app, "stop_command", {"id": jid})
    res = bgjob.status(jid, data_dir=str(tmp_path))
    cap = bgjob.OUTPUT_CAP_MB * 1024 * 1024
    assert res["bytes"] <= cap + (2 * 1024 * 1024)
    line = bgjob.render(res)
    assert f"{bgjob.OUTPUT_CAP_MB} MB cap" in line
    assert not res.get("running")
    srv.stop()


def test_the_sandbox_rules_are_the_turns_rules(tmp_path):
    app, srv = make_app(tmp_path, [])
    jid, _ = _start(app, "sh -c 'echo inside; ls . >/dev/null && echo ok'")
    out = _wait_for("ok", app, jid, seconds=10)
    assert "Ran inside the sandbox" in out
    srv.stop()


def test_a_destructive_command_is_refused_before_it_starts(tmp_path):
    app, srv = make_app(tmp_path, [])
    out = _tool(app, "start_command", {"command": "rm -rf /"})
    assert "denied" in out and "never run" in out
    assert not bgjob.listing(str(tmp_path))
    srv.stop()
