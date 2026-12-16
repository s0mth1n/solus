"""A scheduled wake that fired is visible to the agent through phone_ping.

The app records the fire itself (an alarm that fires invisibly cannot be told
from one that never fired) and answers ping with the facts. The point of these
tests is that those facts reach the model as a sentence, and that an app which
sends none of them still answers "ok" instead of inventing a wake.
"""

import asyncio
import json

from solus.phone import PhoneTools


def run(c):
    return asyncio.run(c)


class FakeApp:
    """App socket that answers ping with a rigged payload."""

    def __init__(self, ping):
        self.ping = ping
        self.srv = None

    async def _h(self, rd, wr):
        req = json.loads(await rd.readline())
        res = self.ping if req["method"] == "ping" else "done"
        wr.write((json.dumps({"id": req["id"], "ok": True, "result": res})
                  + "\n").encode())
        await wr.drain()
        wr.close()

    async def start(self):
        self.srv = await asyncio.start_server(self._h, "127.0.0.1", 0)
        return self.srv.sockets[0].getsockname()[1]


def ping(payload):
    async def main():
        app = FakeApp(payload)
        port = await app.start()
        pt = PhoneTools(token_file="", port=port)
        try:
            return await pt.call("phone_ping")
        finally:
            app.srv.close()
    return run(main())


# 2026-12-17 07:00 and 07:00:12 local, in epoch millis
DUE = 1765935000000
FIRED_ON_TIME = DUE + 12_000
FIRED_LATE = DUE + 25 * 60_000


def test_a_late_wake_says_how_late_it_was():
    out = ping({"alarm_at": DUE, "alarm_fired_at": FIRED_LATE,
                "alarm_outcome": "late", "alarm_count": 3})
    assert out.startswith("ok;"), out
    assert "fired 25 minutes late" in out, out
    assert "3 wakes since install" in out, out


def test_an_on_time_wake_says_so_and_does_not_call_it_late():
    out = ping({"alarm_at": DUE, "alarm_fired_at": FIRED_ON_TIME,
                "alarm_outcome": "on_time", "alarm_count": 1})
    assert "fired on time" in out, out
    assert "late" not in out, out
    assert "1 wake since install" in out, out


def test_what_is_armed_now_is_reported_beside_what_fired():
    out = ping({"alarm_at": DUE, "alarm_fired_at": FIRED_ON_TIME,
                "alarm_outcome": "on_time", "alarm_count": 2,
                "alarm_next": DUE + 24 * 60 * 60_000})
    assert "next armed for" in out, out


def test_an_armed_alarm_that_has_not_fired_says_that():
    out = ping({"alarm_at": DUE + 60 * 60_000, "alarm_count": 0})
    assert "has not fired yet" in out, out


def test_an_app_with_no_alarm_answers_plain_ok():
    # the app from before this existed sends version and sdk only: nothing
    # here may claim a wake happened, and the answer stays the "ok" it was
    assert ping({"version": "0.1.0", "sdk": 33}) == "ok"
