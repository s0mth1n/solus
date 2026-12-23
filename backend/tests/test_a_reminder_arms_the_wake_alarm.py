"""A reminder arms the app's exact alarm (#507).

The app's half of this was complete and tested - `Alarms.kt` arms
`setExactAndAllowWhileIdle` with a `setAndAllowWhileIdle` fallback,
`AlarmReceiver` records the fire then re-arms, `BootReceiver` re-arms from the
time in `Prefs` - and nothing in the backend ever called it: `"arm"` appeared
only in the `AppSocket.METHODS` allowlist. So a reminder waited for whatever
else happened to wake the process, and on a dozing phone that is minutes or
hours late (issue #507).

These tests speak the app's own wire: a socket server that records the method
and params of every call it is sent, and the real set and fire paths driving
it. They assert the call, not that some code path exists - the wiring test
that pins the Kotlin half passed all along precisely because the missing piece
was the call.
"""

import asyncio
import json
import time

from stick.phone import PhoneTools

from test_core import make_app, run


class FakeApp:
    """The app's command socket, recording every call it is sent.

    One JSON line in, one JSON line out, the same as `AppSocket` speaks. The
    reply to `arm` is the app's own shape (armed, and the time it took), so a
    test can tell "asked for the right time" from "asked at all".
    """

    def __init__(self):
        self.calls = []
        self.srv = None
        self.port = None

    async def _h(self, rd, wr):
        req = json.loads(await rd.readline())
        method = req.get("method")
        params = req.get("params") or {}
        self.calls.append((method, params))
        if method == "arm":
            at = params.get("at")
            res = {"armed": isinstance(at, int) and at > 0}
            if res["armed"]:
                res["at"] = at
        elif method == "ping":
            res = {"version": "0.2.0", "sdk": 33}
        else:
            res = "done"
        wr.write((json.dumps({"id": req.get("id"), "ok": True,
                              "result": res}) + "\n").encode())
        await wr.drain()
        wr.close()

    async def start(self):
        self.srv = await asyncio.start_server(self._h, "127.0.0.1", 0)
        self.port = self.srv.sockets[0].getsockname()[1]
        return self.port

    def stop(self):
        if self.srv is not None:
            self.srv.close()
            self.srv = None

    def arms(self):
        return [p for m, p in self.calls if m == "arm"]


def _ms(when: float) -> int:
    return int(round(float(when) * 1000.0))


def test_setting_a_reminder_arms_the_alarm_for_its_due_time(tmp_path):
    """Input: "remind me in 30 minutes to call Sam".
    Pass: the backend sends the app one arm call, for that reminder's own due
    time in epoch millis - the time the OS has to wake the process for. A
    backend that arms nothing fails here even though every other half works.
    """
    script = {"front": [
        {"tool_calls": [("set_reminder", {"text": "call Sam",
                                          "minutes": 30})]},
        {"content": "Reminder set for 30 minutes from now."}],
        "memory": [], "supersede": []}
    app, srv = make_app(tmp_path, script)
    app.cfg.burst_debounce = 0.0
    fake = FakeApp()

    async def go():
        await fake.start()
        app.phone = PhoneTools(token_file="", port=fake.port)
        await app._front_turn("remind me in 30 minutes to call Sam", None, 1)

    try:
        run(asyncio.wait_for(go(), timeout=25))
        rows = app.store.reminders_upcoming(limit=1)
        assert rows, "the reminder was not set at all"
        due_ms = _ms(rows[0]["due"])
        arms = fake.arms()
        assert arms, ("setting a reminder sent the app no arm call, so "
                      "nothing wakes the phone for it (#507)")
        assert len(arms) == 1, arms
        assert arms[0].get("at") == due_ms, (arms[0], due_ms)
    finally:
        fake.stop()
        srv.stop()


def test_a_fire_re_arms_the_alarm_for_the_next_reminder(tmp_path):
    """Two reminders pending, the first one fires.
    Pass: the backend arms the app for the second one's due time, so the
    wake after this one is scheduled instead of waiting for something else to
    wake the process (#507).
    """
    app, srv = make_app(tmp_path, [])
    fake = FakeApp()
    now = time.time()

    async def go():
        await fake.start()
        app.phone = PhoneTools(token_file="", port=fake.port)
        first = app.store.reminder_add(now + 60, "call Sam")
        app.store.reminder_add(now + 45 * 60, "stretch")
        fake.calls.clear()
        due = [r for r in app.store.reminders_due(now + 61)
               if r["id"] == first][0]
        await app._fire_reminder(due, now + 61)

    try:
        run(asyncio.wait_for(go(), timeout=25))
        arms = fake.arms()
        assert arms, ("a fired reminder sent the app no arm call, so the "
                      "next reminder waits for whatever wakes the phone "
                      "(#507)")
        assert arms[0].get("at") == _ms(now + 45 * 60), arms[0]
    finally:
        fake.stop()
        srv.stop()


def test_a_reminder_more_than_a_day_out_is_not_armed_and_says_why(tmp_path):
    """AlarmPlan.MAX_AHEAD_MS is 24 hours: a time further out is dropped on
    the phone, so the backend must not ask for it and must not treat that as
    a failure. Pass: no arm call, and one trace line saying why."""
    app, srv = make_app(tmp_path, [])
    fake = FakeApp()
    now = time.time()
    events = []
    orig = app.trace
    app.trace = lambda e, **f: (events.append((e, f)), orig(e, **f))

    async def go():
        await fake.start()
        app.phone = PhoneTools(token_file="", port=fake.port)
        app.store.reminder_add(now + 3 * 24 * 3600, "renew the insurance")
        await app._arm_next_wake("test")

    try:
        run(asyncio.wait_for(go(), timeout=25))
        assert fake.arms() == [], "a time the app would drop was sent anyway"
        assert any(e == "wake_not_armed"
                   and f.get("reason") == "beyond a day"
                   for e, f in events), events
    finally:
        fake.stop()
        srv.stop()


def test_an_arm_that_could_not_be_sent_is_retried_on_a_later_pass(tmp_path):
    """The app is not running when the reminder is set: nothing listens on
    the socket. Pass: the failure is recorded, not taken as armed, and the
    next scheduler pass arms the same time once the app is up - an arming
    skipped because the socket was down would be the bug again (#507)."""
    app, srv = make_app(tmp_path, [])
    now = time.time()
    app.store.reminder_add(now + 30 * 60, "call Sam")
    app.phone = PhoneTools(token_file="", port=1)     # nothing listens there

    run(asyncio.wait_for(app._arm_next_wake("test"), timeout=10))
    assert app._wake_armed_ms is None, \
        "a call that never landed was recorded as armed"
    fake = FakeApp()

    async def go():
        await fake.start()
        app.phone = PhoneTools(token_file="", port=fake.port)
        app._wake_try_at = 0.0                        # the retry window passed
        app._wake_check()                             # spawns the send
        for _ in range(100):                          # and it lands
            if fake.arms():
                break
            await asyncio.sleep(0.02)

    try:
        run(asyncio.wait_for(go(), timeout=10))
        arms = fake.arms()
        assert arms, "the retry never armed the alarm"
        assert arms[0].get("at") == _ms(now + 30 * 60), arms[0]
        fake.calls.clear()

        async def again():
            app._wake_check()
            await asyncio.sleep(0.2)     # time for a spawned attempt to land

        run(asyncio.wait_for(again(), timeout=10))
        assert fake.arms() == [], "a pass re-armed a time already armed"
    finally:
        fake.stop()
        srv.stop()
