"""VISION rule_65: the same tool call twice in one job says "already ran" and does not run again.

A model that loops on a call that already worked would send a second message
or write a file twice. The guard in Stick._worker_run keys each call on its
tool and arguments: a repeat of a call that succeeded gets "You already ran
this exact call" instead of running, and a third one cuts the loop to the
report. An errored call is retried (pinned elsewhere, in
test_fixes.py::test_error_retry_is_not_a_stuck_repeat); this file pins the
successful repeat, which had no test.

Peers: goose crates/goose/src/tool_monitor.rs (Apache-2.0) and ZeptoClaw's
loop guard keep the same rule. Nothing was copied; the guard here predates
this test.
"""
from test_core import make_app, run

WRITE = ("write_file", {"path": "out/a.md", "content": "hello"})
OTHER = ("write_file", {"path": "out/b.md", "content": "hello"})


def _counting(app):
    ran = []

    async def tool(call, ctx, task_id):
        ran.append((call["function"]["name"], call["function"].get("arguments", "")))
        return "ok: wrote " + call["function"]["name"]
    app._worker_tool = tool
    return ran


def _tool_messages(srv):
    msgs = srv.requests[-1].get("messages") or []
    return [m.get("content") or "" for m in msgs if m.get("role") == "tool"]


def test_a_repeated_successful_call_runs_once(tmp_path):
    script = [{"tool_calls": [WRITE]}, {"tool_calls": [WRITE]},
              {"content": "Wrote out/a.md."}]
    app, srv = make_app(tmp_path, {"worker": script, "front": []})
    ran = _counting(app)
    tid = app.store.task_create("write a", "write out/a.md")
    run(app._worker_run(tid, "write a", "write out/a.md"))
    srv.stop()
    assert len(ran) == 1, ran
    told = _tool_messages(srv)
    assert len(told) == 2, told
    assert "already ran" in told[1], told


def test_a_third_repeat_cuts_the_loop_to_the_report(tmp_path):
    script = [{"tool_calls": [WRITE]}, {"tool_calls": [WRITE]},
              {"tool_calls": [WRITE]}, {"content": "Wrote out/a.md."},
              {"content": "Wrote out/a.md."}]
    app, srv = make_app(tmp_path, {"worker": script, "front": []})
    ran = _counting(app)
    tid = app.store.task_create("write a", "write out/a.md")
    run(app._worker_run(tid, "write a", "write out/a.md"))
    srv.stop()
    assert len(ran) == 1, ran
    seen = [m for req in srv.requests for m in (req.get("messages") or [])
            if m.get("role") == "tool"]
    assert any(m.get("content") == "Repeated call blocked." for m in seen), seen
    assert app.store.task_get(tid)["status"] != "running"


def test_changed_arguments_are_not_a_repeat(tmp_path):
    script = [{"tool_calls": [WRITE]}, {"tool_calls": [OTHER]},
              {"content": "Wrote both."}]
    app, srv = make_app(tmp_path, {"worker": script, "front": []})
    ran = _counting(app)
    tid = app.store.task_create("write both", "write out/a.md and out/b.md")
    run(app._worker_run(tid, "write both", "write out/a.md and out/b.md"))
    srv.stop()
    assert len(ran) == 2, ran
    assert not any("already ran" in m for m in _tool_messages(srv))
