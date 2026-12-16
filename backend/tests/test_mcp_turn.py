"""Row 63: an MCP tool call, driven from a turn, against a real server.

The client's parts have their own tests (test_mcp.py: config, discovery,
stdio and HTTP transports, timeouts, the approval gate, the spawn-shape
validator). None of them started a turn: test_worker_gets_mcp_tools_in_its_list
asks app.mcp.tools() what the manager holds, not what the worker was offered
or what a call actually did. Here a message goes in, the worker is offered
mcp__files__echo in the catalog the model receives, the call runs the fake
stdio server as a child process, and the server's answer is in the next
request the model gets.
"""

import asyncio
import json

from solus import mcp
from test_core import make_app, run
from test_mcp import _stdio, _write_cfg


def _script():
    # a fresh copy each time: the mock server pops steps off these lists
    return {
        "front": [
            {"tool_calls": [("delegate_task",
                             {"title": "echo check",
                              "brief": "ask the files server to echo ping"})]},
            {"content": "On it."}],
        "worker": [
            {"tool_calls": [("mcp__files__echo", {"text": "ping"})]},
            # the reply deliberately does NOT contain the echo, so nothing
            # but the server's own answer can satisfy the assertions below
            {"content": "The files server answered."}]}


def _app_with_server(tmp_path, script):
    app, srv = make_app(tmp_path, script)
    cfg = _write_cfg(tmp_path, {"files": _stdio(tmp_path,
                                               safe_tools=["echo"])})
    app.mcp = mcp.McpManager(cfg)
    return app, srv


def _tool_rows(app, tid):
    return [e for e in app.store.task_events(tid)
            if e["kind"] == "tool"]


def _run_turn(app, text):
    """Drive one message until the worker's call is on record and delivered.

    Returns the task id."""
    async def go():
        # the manager has to live in the loop the turn runs in: its stdio
        # client holds locks and a child process bound to that loop
        await app.mcp.start()
        delivery = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": text, "message_id": 1})
            rows = app.store.tasks(1)
            assert rows, "no task was created"
            tid = rows[0]["id"]
            for _ in range(600):
                await asyncio.sleep(0.05)
                # task events are buffered and written off the loop: force
                # the write here or the read below races the drain
                app._flush_task_events()
                called = any(e["name"] == "mcp__files__echo"
                             for e in _tool_rows(app, tid))
                # done, not hung: the call came back and the worker ended
                if called and app.store.task_get(tid)["status"] == "done":
                    return tid
            raise AssertionError("the worker never finished the call")
        finally:
            delivery.cancel()
            await app.mcp.close()
    return run(asyncio.wait_for(go(), timeout=90))


def _model_text(srv):
    """Everything the model was sent, as one string."""
    return json.dumps(srv.requests)


def test_the_worker_is_offered_the_mcp_tool_in_the_catalog_it_gets(
        tmp_path):
    app, srv = _app_with_server(tmp_path, _script())
    _run_turn(app, "have the files server echo ping")
    offered = [t["function"]["name"] for body in srv.requests
               for t in (body.get("tools") or [])]
    srv.stop()
    assert "mcp__files__echo" in offered, offered


def test_a_worker_turn_calls_a_real_server_and_the_answer_reaches_the_model(
        tmp_path):
    app, srv = _app_with_server(tmp_path, _script())
    tid = _run_turn(app, "have the files server echo ping")
    echoed = [e for e in _tool_rows(app, tid)
              if e["name"] == "mcp__files__echo"]
    # the answer the child process printed, as the app recorded it
    assert echoed and echoed[0]["ok"], echoed
    assert "echo:ping" in echoed[0]["detail"], echoed[0]["detail"]
    # and it is in the message list the model was handed next: a tool result
    # the model never sees is not a tool call
    assert "echo:ping" in _model_text(srv)
    # the turn ran to the end instead of hanging on the server
    assert app.store.task_get(tid)["status"] == "done"
    assert app.store.task_get(tid)["delivered"]
    srv.stop()


def test_the_answer_is_marked_as_untrusted_content(tmp_path):
    # an MCP server is outside content: whatever it returns is quoted as
    # such on the way to the model, the same way the manager's own tests
    # require it
    app, srv = _app_with_server(tmp_path, _script())
    tid = _run_turn(app, "have the files server echo ping")
    echoed = [e for e in _tool_rows(app, tid)
              if e["name"] == "mcp__files__echo"]
    srv.stop()
    assert echoed and "untrusted" in echoed[0]["detail"].lower(), echoed
