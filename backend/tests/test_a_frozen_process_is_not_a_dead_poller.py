"""A frozen process is not a dead poller, and a give-up is not the end.

Measured on the box (12-18): 141 seconds in which the app logged nothing at all
- no processes_pass, a 10 s heartbeat, no downloads_pass - while sshd failed two
banner handshakes in the same window. The process was starved, not the socket.
What the ladder did with that: the stall watch cancelled the poll, the
supervisor counted five deaths inside the freeze (199s, 207s, 222s, 267s,
440s), gave up at 05:42, and the loop returned. The 300 s rung never ran. He was
deaf for eleven minutes and the notice that would have told him failed with a
ReadError, because the only channel it had was the one that was dead.

So: the heartbeat decides whether a silence is a freeze; a give-up re-arms
instead of ending; the notice reaches the app even when Telegram cannot; and
health says "deaf" when the poll age says so, however healthy the loop looks.
"""
import asyncio
import os
import time

from stick import health as H
from test_core import make_app


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}] * 3,
                                   "worker": [{"content": "done"}]})
    # A POLLER EXISTS ONLY WHEN TELEGRAM DOES (issue #295): the stall watch
    # does nothing on a box with no poller, so the box these cases describe
    # has to be one with Telegram on.
    app.cfg.telegram_on = True
    os.environ[app.cfg.telegram_token_env] = "1:test-token"
    traces = []
    real = app.trace
    app.trace = lambda event, **kw: (traces.append((event, kw)),
                                     real(event, **kw))[1]
    return app, srv, traces


def test_a_late_heartbeat_makes_the_stall_a_freeze_and_resets_the_streak(
        tmp_path):
    app, srv, traces = _app(tmp_path)
    try:
        app.store.kv_set("poll_fail_streak", "3")
        app._poll_last_ok_mono = time.monotonic() - 400.0   # nothing completed
        app._loop_hb = time.monotonic() - 120.0             # the beat is late
        app._check_poll_stall()
        assert app.store.kv_get("poll_fail_streak") == "0", \
            "a starved process advanced the poller's failure streak"
        assert app.__dict__.get("_poll_freeze_at"), "no freeze recorded"
        assert any(ev == "poll_stall_was_a_freeze" for ev, _ in traces), traces
    finally:
        srv.stop()


def test_a_death_inside_a_freeze_does_not_advance_the_streak(tmp_path):
    app, srv, traces = _app(tmp_path)
    try:
        app.store.kv_set("poll_fail_streak", "2")
        app._poll_freeze_at = time.monotonic()      # the freeze just happened
        app._poll_last_ok = 0.0

        async def dies():
            raise RuntimeError("PollStalled")

        app._poll_loop = dies
        calls = {"n": 0}
        real_sleep = asyncio.sleep

        async def counted(seconds):
            calls["n"] += 1
            if calls["n"] > 2:
                app._stopping = True
            await real_sleep(0)

        asyncio.sleep = counted
        try:
            asyncio.run(app._poll_supervisor())
        finally:
            asyncio.sleep = real_sleep
        assert any(ev == "poll_death_was_a_freeze" for ev, _ in traces), traces
        assert not any(ev == "poll_gave_up" for ev, _ in traces), traces
    finally:
        srv.stop()


def test_a_given_up_poller_re_arms_instead_of_returning(tmp_path):
    """Five deaths in a row used to end the loop for good. The box stayed deaf
    from 05:42 until a human noticed."""
    app, srv, traces = _app(tmp_path)
    try:
        app._poll_last_ok = 0.0

        async def dies():
            raise RuntimeError("PollStalled")

        app._poll_loop = dies
        slept = []
        real_sleep = asyncio.sleep

        async def counted(seconds):
            slept.append(seconds)
            if seconds >= app.POLL_REARM_S:
                app._stopping = True
            await real_sleep(0)

        asyncio.sleep = counted
        try:
            asyncio.run(app._poll_supervisor())
        finally:
            asyncio.sleep = real_sleep
        assert any(ev == "poll_gave_up" for ev, _ in traces), traces
        assert any(ev == "poll_rearm_in" for ev, _ in traces), \
            "it gave up without re-arming"
        assert app.POLL_REARM_S in slept, slept
    finally:
        srv.stop()


def test_the_give_up_notice_reaches_the_app_when_telegram_cannot(tmp_path):
    app, srv, traces = _app(tmp_path)
    try:
        class Api:
            def __init__(self):
                self.events = []

            def emit(self, type_, **kw):
                self.events.append((type_, kw.get("text")))

        api = Api()
        app.appapi = api

        async def dead(text, *a, **k):
            raise RuntimeError("ReadError")

        app._say = dead
        asyncio.run(app._poll_say("The Telegram poller has died 5 times."))
        assert any("poller" in (t or "") for _k, t in api.events), api.events
    finally:
        srv.stop()


def test_health_is_unhealthy_when_the_poll_is_stale(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "deployment: \"test\"\ntelegram:\n  enabled: true\n"
        "  token_env: SOLUS_TG_TOKEN\n  allowed_users: [1]\n"
        "services:\n  app_api: true\n"
        "providers:\n  - name: p1\n    base_url: http://127.0.0.1:9/v1\n"
        "    api_key_env: HEALTH_POLL_KEY\n    model: m1\n"
        f"paths:\n  data: {data}\n")
    os.environ["HEALTH_POLL_KEY"] = "sk-test"
    os.environ["SOLUS_TG_TOKEN"] = "123:test-token"
    monkeypatch.setattr(H, "_alive", lambda pid: True)
    monkeypatch.setattr(H, "_last_poll", lambda d: time.time() - 400.0)
    monkeypatch.setattr(H, "lock_state", lambda d: "held")
    h = H.health(str(cfg), probe_telegram=False)
    joined = " ".join(h["problems"])
    assert "has not completed a round trip" in joined, h["problems"]
    assert h["ok"] is False, h


def test_health_is_unhealthy_when_the_poller_gave_up(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "deployment: \"test\"\ntelegram:\n  enabled: true\n"
        "  token_env: SOLUS_TG_TOKEN\n  allowed_users: [1]\n"
        "services:\n  app_api: true\n"
        "providers:\n  - name: p1\n    base_url: http://127.0.0.1:9/v1\n"
        "    api_key_env: HEALTH_POLL_KEY\n    model: m1\n"
        f"paths:\n  data: {data}\n")
    os.environ["HEALTH_POLL_KEY"] = "sk-test"
    os.environ["SOLUS_TG_TOKEN"] = "123:test-token"
    monkeypatch.setattr(H, "_alive", lambda pid: True)
    monkeypatch.setattr(H, "_last_poll", lambda d: time.time() - 10.0)
    monkeypatch.setattr(H, "lock_state", lambda d: "held")
    monkeypatch.setattr(H, "_kv_str",
                        lambda d, k: "PollStalled: it stopped" if k ==
                        "poll_stopped" else "")
    h = H.health(str(cfg), probe_telegram=False)
    assert "gave up" in " ".join(h["problems"]), h["problems"]


def test_a_stale_give_up_flag_does_not_survive_the_restart(tmp_path):
    """The flag that disabled the watchdog for good.

    `poll_stopped` is read by `_check_poll_stall` as "the ladder gave up: do not
    loop", and nothing in the tree ever set it back to empty - not the restart
    path, not doctor, and the app API has no kv write route. So the flag a dead
    process left behind disabled the stall watchdog on every later boot, and
    /status reported a working poller as stopped.
    """
    app, srv = make_app(tmp_path, {   # no front lane: this test reads the watchdog flag,
                                   "worker": [{"content": "done"}]})
    try:
        app.store.kv_set("poll_stopped", "PollStalled: it stopped at 05:42")

        async def one_pass_then_stop():
            app._stopping = True

        app._poll_loop = one_pass_then_stop
        asyncio.run(app._poll_supervisor())
        assert not app.store.kv_get("poll_stopped"), \
            "a stale give-up flag survived the boot"
    finally:
        srv.stop()
