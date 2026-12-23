"""The recovery path, driven end to end without touching the box.

Three of the four acceptance checks on the poll fix passed on the deployed box
and the fourth could not: `poll_back` only logs when the loop comes back from a
`poll_down` outage, and provoking that means killing a healthy poll on his live
box. A fix whose recovery branch has never executed is not yet evidence, so the
whole cycle is driven here - five deaths past the give-up threshold, the notice,
the 300 s re-arm, a poll that succeeds, `poll_back`, the flags cleared, and
/status reading up again.

The transport is a fake with one switch: `ok` False raises the same
`PollStalled` the real one does, True returns an empty batch.
"""
import asyncio
import time

from stick import doctor
from test_core import make_app


class _Polling:
    """A transport whose poll can be switched from failing to working."""

    has_message_ids = True
    chat_id = 1

    def __init__(self):
        self.ok = False
        self.rounds = 0
        self.said = []

    async def poll(self, *a, **k):
        if not self.ok:
            raise RuntimeError("no getUpdates round-trip for 440s")
        self.rounds += 1
        await asyncio.sleep(0)
        return []

    async def send(self, text, reply_to=None, buttons=None, chat_id=None):
        self.said.append(text)
        return 1

    async def send_proactive(self, text, **kw):
        self.said.append(text)
        return 1

    async def close(self):
        pass

    def rollback_offset(self):
        pass


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}] * 3,
                                   "worker": [{"content": "done"}]})
    traces = []
    real = app.trace

    def watched(event, **kw):
        traces.append(event)
        return real(event, **kw)

    app.trace = watched
    return app, srv, traces



def test_five_deaths_then_a_rearm_then_the_poller_comes_back(tmp_path,
                                                             monkeypatch):
    app, srv, traces = _app(tmp_path)
    tg = _Polling()
    app.tg = tg
    app._stopping = False
    monkeypatch.setattr(type(app), "POLL_BACKOFF",
                        (0.01, 0.01, 0.01, 0.01, 0.01))
    real_sleep = asyncio.sleep
    waits = []

    async def counted(seconds):
        waits.append(seconds)
        # the re-arm is the moment the network comes back
        if seconds >= app.POLL_REARM_S:
            tg.ok = True
        await real_sleep(0)

    async def go():
        task = asyncio.create_task(app._poll_supervisor())
        deadline = time.time() + 20.0
        try:
            while time.time() < deadline:
                if "poll_back" in traces:
                    break
                await real_sleep(0.01)
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    monkeypatch.setattr(asyncio, "sleep", counted)
    try:
        asyncio.run(go())
    finally:
        monkeypatch.setattr(asyncio, "sleep", real_sleep)
        srv.stop()

    assert "poll_died" in traces, traces
    assert "poll_gave_up" in traces, traces
    assert "poll_rearm_in" in traces, traces
    assert "poll_back" in traces, traces
    assert app.POLL_REARM_S in waits, waits
    # the give-up notice was said, and then the recovery line
    assert any("stopped on its own" in t or "still trying" in t
               for t in tg.said), tg.said
    assert any("polling is back" in t.lower() for t in tg.said), tg.said
    # the flags a working poller must not carry
    assert not app.store.kv_get("poll_stopped"), \
        app.store.kv_get("poll_stopped")
    assert not app.store.kv_get("poll_down"), app.store.kv_get("poll_down")
    assert int(app.store.kv_get("poll_fail_streak") or 0) == 0, \
        app.store.kv_get("poll_fail_streak")
    # and /status agrees: up, with no stale plan beside it
    state = doctor.poller_state(app)
    assert state["state"] == "up", state
    assert state["next_try_s"] == 0, state
    assert state["last_error"] == "", state
    assert doctor.poller_line(state).startswith("poller: up"), state


def test_an_up_poller_carries_no_stale_next_try_or_error(tmp_path):
    """/status said two different things in one object.

    Measured on the box after the fix: {"state": "up", "enabled": true,
    "deaths": 0, "last_ok_s_ago": 25} beside "next_try_s": 120 and
    "last_error": "no getUpdates round-trip for 440s", both left over from the
    incident. Nothing acted on them; a reader was told the poller was up and
    that it would try again in 120 s with an error.
    """
    app, srv = make_app(tmp_path, {   # no front lane: this test reads /status,
                                   "worker": [{"content": "done"}]})
    try:
        app.store.kv_set("poll_backoff", "120")
        app.store.kv_set("poll_last_error",
                         "no getUpdates round-trip for 440s")
        app.store.kv_set("poll_fail_streak", "0")
        app.store.kv_set("poll_stopped", "")
        app._poll_last_ok = time.time() - 25
        st = doctor.poller_state(app)
        assert st["state"] == "up", st
        assert st["next_try_s"] == 0, st
        assert st["last_error"] == "", st
        assert doctor.poller_line(st) == "poller: up, last poll 25s ago", st
    finally:
        srv.stop()
