"""The worker's verify step, and the done line that cites it.

Comparison row 36: Hermes ahead, gap "worker must run a check command and
attach its output before DONE". It is the same lie as a false "Done." one
layer down: a worker that reports done without running anything.
"""
import asyncio

from test_core import make_app, run

WRITE = {"tool_calls": [("write_file", {"path": "out/answer.txt",
                                        "content": "41"})]}


def _drive(app, worker_script, cond, timeout=40):
    """One message, the real delivery loop running, until cond() holds."""
    async def go():
        delivery = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "write the answer file",
                              "message_id": 1})
            for _ in range(800):
                if cond():
                    return True
                await asyncio.sleep(0.05)
            return False
        finally:
            delivery.cancel()
    return run(asyncio.wait_for(go(), timeout))


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def _verify_rows(app, tid=1):
    return [r for r in app.store.task_events(tid, 200) if r["kind"] == "verify"]


def test_verify_runs_the_check_and_records_it(tmp_path):
    app, srv = make_app(tmp_path, {
        "front": [{"content": "On it."}],
        "worker": [WRITE,
                   {"tool_calls": [("verify", {"command": "echo 41"})]},
                   {"tool_calls": [("file_done", {"path": "out/answer.txt"})]},
                   {"content": "The file says 41.\nSTATUS: DONE"}]})
    ok = _drive(app, None, lambda: any("Checked:" in t for t in _texts(app)))
    srv.stop()
    assert ok, (app.store.task_events(1, 200), app.tg.sent)
    rows = _verify_rows(app)
    assert rows[0]["name"] == "echo 41", rows
    assert rows[0]["ok"] == 1, rows
    assert any("Checked: `echo 41` passed." in t
               for t in _texts(app)), _texts(app)


def test_a_verify_call_satisfies_their_nudge(tmp_path):
    """The loop already bounces a report that claims work it never checked
    ("Verify it first"). A verify call is that check, so it satisfies the
    bounce and the report is accepted first time."""
    app, srv = make_app(tmp_path, {
        "front": [{"content": "On it."}],
        "worker": [WRITE,
                   {"tool_calls": [("verify", {"command": "echo 41"})]},
                   {"content": "The check passed.\nSTATUS: DONE"}]})
    ok = _drive(app, None, lambda: bool(_texts(app)) and
                bool(app.store.task_get(1)))
    srv.stop()
    assert ok, app.tg.sent
    last = srv.requests[-1].get("messages", []) if srv.requests else []
    assert not [m for m in last if m.get("role") == "user"
                and "Verify it first" in (m.get("content") or "")], last


def test_a_failed_check_is_recorded_as_failed(tmp_path):
    app, srv = make_app(tmp_path, {
        "front": [{"content": "On it."}],
        "worker": [{"tool_calls": [("verify", {"command": "exit 3"})]},
                   {"content": "It failed.\nSTATUS: PARTIAL"}]})
    ok = _drive(app, None, lambda: bool(_verify_rows(app)))
    srv.stop()
    assert ok, app.store.task_events(1, 200)
    assert _verify_rows(app)[0]["ok"] == 0, _verify_rows(app)
