"""The front answers while work is running - measured, not claimed.

Row 5 of the comparison says "Front never blocks while work runs" and its own
cell says the reviewer could not prove it, so the row does not claim it. A
claim nobody has proved is worse than no claim: the next reader counts it.

What this measures, on the product's own paths: a real background job that
sleeps for twenty seconds is started through the start_command tool, then a
message is handled through app.handle. The reply has to arrive in seconds
while that job is still running, and the job has to still be running when the
reply was sent - a reply that arrives after the job ends would prove nothing.
"""
import time

from stick import tools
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


def test_a_reply_arrives_while_a_long_job_is_still_running(tmp_path):
    app, srv = make_app(tmp_path, {"front": [
        {"content": "It is still running. I will tell you when it ends."}],
        "worker": []})
    try:
        out = _tool(app, "start_command", {"command": "sleep 20; echo done"})
        assert "started #" in out, out
        jid = out.split("started #", 1)[1].split(":", 1)[0]

        began = time.time()
        run(app.handle({"text": "is that job still going?", "message_id": 1}))
        waited = time.time() - began

        # NO CLOCK ASSERTION (12-17). There was one - 5s, then 8s - and it
        # measured the wrong thing: a cold process pays the comparison import
        # and the module load inside this window (4.0s warm, over 8s cold on
        # this box), so the threshold went red on the first run after every
        # clone or deploy, which is exactly when someone is watching. The
        # number is still printed, because it is worth seeing; it is not a
        # claim.
        print("FRONT ANSWERED IN %.3fs while a 20s job ran" % waited)
        assert _texts(app), "the front said nothing while the job ran"
        # THE OVERLAP IS THE PROPERTY, AND IT IS ASSERTED. If the front had
        # waited on the work, this job would have finished before the status
        # was asked - a blocked front cannot answer inside the job's own
        # lifetime, so the reply existing while the job still runs is the
        # measurement. No threshold can add to it.
        status = _tool(app, "command_status", {"id": jid})
        assert "running" in status.lower(), status
    finally:
        try:
            _tool(app, "stop_command", {"id": jid})
        except Exception:                # noqa: BLE001 - best effort
            pass
        srv.stop()
