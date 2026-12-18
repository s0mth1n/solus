"""Health answers what the control plane says, not what the app hopes (12-19).

The box lane reports "health ok" in every deploy and it has been read as a
clean signal. It was not: /v1/health built {"ok": True} unconditionally and
only marked "partial" underneath when the control call raised, so a box whose
control plane was dead answered ok, and the install check's readiness wait read
that ok - "the app reported ready after 0.0s" on a box that could not be asked
anything. A status that cannot fail is not a check.

These pin the derivation: the control call is the thing being asked, a control
call that raises is not a healthy box, and a build with no control hook to ask
says so rather than implying it looked.
"""
import asyncio
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from solus import appapi, installcheck      # noqa: E402
from solus.store import Store               # noqa: E402


def _health(tmp_path, control):
    store = Store(str(tmp_path))
    tok = appapi.load_token(str(tmp_path))

    async def on_message(item):
        return {"ok": True}

    api = appapi.AppAPI(store, str(tmp_path), on_message=on_message,
                        token=tok, port=0, on_control=control)
    ready = threading.Event()
    box = {}

    def serve():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        loop.run_until_complete(api.start())
        box["loop"] = loop
        ready.set()
        loop.run_forever()

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    assert ready.wait(5), "the API never started"
    try:
        return installcheck._call("/v1/health", tok,
                                  base="http://127.0.0.1:%d" % api.port)
    finally:
        box["loop"].call_soon_threadsafe(box["loop"].stop)
        t.join(5)


def test_a_control_plane_that_does_not_answer_is_not_a_healthy_box(tmp_path):
    def control(action):
        raise RuntimeError("daemon gone")

    body = _health(tmp_path, control)
    assert body["ok"] is False, body
    assert body.get("partial") is True, body
    assert "daemon gone" in body.get("status_error", ""), body
    assert body.get("why"), body


def test_a_control_plane_that_answers_is_a_healthy_box(tmp_path):
    def control(action):
        return {"paused": False}

    body = _health(tmp_path, control)
    assert body["ok"] is True, body
    assert "partial" not in body, body
    assert body.get("paused") is False, body


def test_a_build_with_no_control_hook_says_so_instead_of_implying_it_looked(
        tmp_path):
    body = _health(tmp_path, None)
    assert body["ok"] is True, body
    assert body.get("no_status") is True, body
