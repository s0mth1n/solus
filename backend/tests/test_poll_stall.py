"""A wedged poll is detected and escalated; a quiet one is left alone.

Ported from hermes-agent commit a6a2820ad (PR #93185): their long poll could
wedge without ever raising, so updater.running stayed true, getMe stayed
healthy and the queue stayed empty while nothing completed. The fix is a
stamp of the last successful round-trip plus a pure local-state check.

Both halves are asserted here. A detector that never fires leaves the bot
silently deaf; a detector that fires on a quiet night reconnects every night
for nothing.
"""
import asyncio
import time

from test_core import make_app, run


def _app(tmp_path, monkeypatch, stall=0.2):
    app, _srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    # THIS TEST IS ABOUT A POLLER, SO THE APP HAS TO HAVE ONE (#295, #327).
    # `make_app` builds an app whose config has telegram_enabled False, and
    # since #327 a poller the config turned off is not started at all - so
    # `_check_poll_stall` answers "no poller exists, there is nothing to
    # stall" and a wedged poll is never detected, which is correct behaviour
    # for a box with no channel. The stall watch is about a listening app that
    # has gone deaf, so the app here is configured the way a listening one is.
    app.cfg.telegram_on = True
    monkeypatch.setenv(app.cfg.telegram_token_env, "123:test-token")
    monkeypatch.setattr(type(app), "POLL_STALL_S", stall)
    monkeypatch.setattr(type(app), "POLL_BACKOFF", (0.01,) * 5)
    monkeypatch.setattr(type(app), "POLL_MAX_FAILS", 2)
    seen = []
    monkeypatch.setattr(app, "trace", lambda ev, **kw: seen.append(ev))
    return app, seen


def _drive(app, seen, seconds=1.5):
    async def go():
        app._poll_gen_started = time.monotonic()
        app._poll_stall_fired = False
        task = asyncio.ensure_future(app._poll_supervisor())
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            await asyncio.sleep(0.05)
            app._check_poll_stall()
        app._stopping = True
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    run(go())


def test_a_poll_that_never_answers_is_detected_and_escalated(tmp_path,
                                                             monkeypatch):
    app, seen = _app(tmp_path, monkeypatch)

    async def wedged():
        await asyncio.Event().wait()      # accepts and never answers

    monkeypatch.setattr(app.tg, "poll", wedged, raising=False)
    _drive(app, seen)

    assert "poll_stall" in seen, seen
    # and it went through the ladder the poller already has, rather than
    # being retried in silence
    assert app.store.kv_get("poll_fail_streak") not in (None, "", "0"), \
        app.store.kv_get("poll_fail_streak")


def test_a_quiet_poll_is_not_escalated(tmp_path, monkeypatch):
    app, seen = _app(tmp_path, monkeypatch)

    async def quiet():
        await asyncio.sleep(0.01)
        return []                          # a healthy idle long poll

    monkeypatch.setattr(app.tg, "poll", quiet, raising=False)
    _drive(app, seen)

    assert "poll_stall" not in seen, seen
    assert app.store.kv_get("poll_fail_streak") in (None, "", "0")
