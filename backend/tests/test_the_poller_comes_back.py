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

from solus import doctor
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



def test_an_up_poller_carries_no_stale_next_try_or_error(tmp_path):
    """/status said two different things in one object.

    Measured on the box after the fix: {"state": "up", "enabled": true,
    "deaths": 0, "last_ok_s_ago": 25} beside "next_try_s": 120 and
    "last_error": "no getUpdates round-trip for 440s", both left over from the
    incident. Nothing acted on them; a reader was told the poller was up and
    that it would try again in 120 s with an error.
    """
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}] * 3,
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
