"""A poller the config turned off is not started, and a fault in our own
code is not narrated to him (issue #295).

Found on the A34 with `telegram.enabled: false` and no bot token in the
environment: the poller started anyway, over the app-only NullTG whose poll()
is a sleep. The stall watchdog called that sleep a wedged socket, cancelled
it, and the handler that was meant to explain the cancellation died on
`AttributeError: 'Solus' object has no attribute '_poll_last_ok_mono'`. Three
messages reached him in four minutes about a channel he is not using.

Two faults, both pinned here: a poller that is off is not started (and its
registry entry is not a stuck loop either), and a death caused by a fault in
this code goes to the log once instead of into his chat.
"""

import asyncio
import json
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

from stick import loops as loopsmod  # noqa: E402
from test_core import make_app  # noqa: E402


class _Stop(Exception):
    pass


def _traces(app, event):
    out = []
    try:
        with open(app._log_path, encoding="utf-8") as fh:
            for line in fh:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if row.get("event") == event:
                    out.append(row)
    except OSError:
        pass
    return out


def _off(app, monkeypatch):
    """The box in the issue: the switch is false and there is no token."""
    app.cfg.telegram_on = False
    monkeypatch.delenv(app.cfg.telegram_token_env, raising=False)


def _on(app, monkeypatch):
    app.cfg.telegram_on = True
    monkeypatch.setenv(app.cfg.telegram_token_env, "1:test-token")


def test_boot_starts_no_poller_when_telegram_is_off(tmp_path, monkeypatch):
    # THE BUG, DRIVEN THROUGH THE REAL BOOT PATH: run_forever builds the loop
    # list, and the poller used to be appended there unconditionally. Halted
    # at the loop straight after it, so removing the guard puts a supervisor
    # in _named_tasks and a Telegram line in his chat.
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    _off(app, monkeypatch)

    async def _nothing():
        return None

    async def _halt():
        raise _Stop()

    app._boot_recovery = _nothing
    app._say_handback_orphans = _nothing
    app._loop_stall_watch = _halt
    try:
        with pytest.raises(_Stop):
            asyncio.run(app.run_forever())
        assert "loop:poll" not in (app.__dict__.get("_named_tasks") or {}), (
            "a poller was started on a box whose Telegram switch is off")
        said = [t for k, t in app.tg.sent if k == "text"]
        about = [t for t in said if "Telegram" in t or "poller" in t.lower()]
        assert not about, about
        assert not _traces(app, "poll_died"), _traces(app, "poll_died")
    finally:
        srv.stop()


def test_a_poller_is_started_only_when_telegram_is_on(tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    _off(app, monkeypatch)

    async def go():
        assert app._start_poller() is None
        assert "loop:poll" not in (app.__dict__.get("_named_tasks") or {})
        _on(app, monkeypatch)
        task = app._start_poller()
        assert task is not None, "no poller on a box that has Telegram on"
        assert task.get_name() == "loop:poll"
        assert app._start_poller() is None, (
            "a second supervisor on one bot is the getUpdates fight")
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    try:
        asyncio.run(go())
    finally:
        srv.stop()


def test_the_stall_watch_says_nothing_about_a_poller_that_is_off(
        tmp_path, monkeypatch):
    # The same box, three minutes in: the stall watchdog used to see a
    # generation that had never completed a round trip and speak.
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    _off(app, monkeypatch)
    app._poll_gen_started = time.monotonic() - 1000
    app._poll_last_ok_mono = 0.0

    async def go():
        app._check_poll_stall()
        await asyncio.sleep(0.1)        # _say_soon schedules its line
    try:
        asyncio.run(go())
        assert app.tg.sent == [], app.tg.sent
        assert not app.__dict__.get("_poll_stall_fired")
        assert not _traces(app, "poll_stall"), _traces(app, "poll_stall")
    finally:
        srv.stop()


def test_a_fault_in_our_own_code_is_logged_not_said(tmp_path, monkeypatch):
    # THE SECOND FAULT: the crash the report saw. It is ours, not the
    # channel's, so it goes to the log once - and nothing at all reaches him.
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    _on(app, monkeypatch)
    monkeypatch.setattr(type(app), "POLL_BACKOFF", (0.01, 0.01, 0.01,
                                                    0.01, 0.01))

    async def broken():
        raise AttributeError(
            "'Solus' object has no attribute '_poll_last_ok_mono'")

    app.tg.poll = broken

    async def go():
        sup = asyncio.create_task(app._poll_supervisor())
        for _ in range(300):
            if _traces(app, "poll_fault_in_our_code"):
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.1)        # give a wrong line time to go out
        sup.cancel()
        try:
            await sup
        except asyncio.CancelledError:
            pass
    try:
        asyncio.run(go())
        assert app.tg.sent == [], app.tg.sent
        faults = _traces(app, "poll_fault_in_our_code")
        assert len(faults) == 1, faults          # once, not once per death
        # poll_last_error is the sentence /status pastes, not the type: the
        # type is in the trace line beside it (main 12-16)
        assert "_poll_last_ok_mono" in app.store.kv_get("poll_last_error")
        assert app.store.kv_get("poll_fail_streak")
        # the truth is still where a reader looks for it
        assert app.store.kv_get("poll_down") == "1"
    finally:
        srv.stop()


def test_the_loop_registry_leaves_a_switched_off_poller_out(tmp_path,
                                                            monkeypatch):
    # A loop the config turned off is not a stuck loop: the registry listed
    # the poller on every box, so the stall watcher paged him about a poller
    # that was never started.
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    _off(app, monkeypatch)
    try:
        assert loopsmod.runs(app, loopsmod.LOOPS["poll"]) is False
        assert "poll" not in [r["name"] for r in loopsmod.state(app)]
        _on(app, monkeypatch)
        assert loopsmod.runs(app, loopsmod.LOOPS["poll"]) is True
    finally:
        srv.stop()


def test_a_stall_before_the_first_round_trip_is_a_stall_not_a_crash(
        tmp_path, monkeypatch):
    # THE CRASH ITSELF: the stall watchdog cancels a poll that has never
    # completed a round trip, so nothing has stamped _poll_last_ok_mono, and
    # the handler that explains the cancellation read it as a plain attribute
    # and died of AttributeError - which is what the supervisor then counted
    # as a death and said out loud. The stamp is initialised for every
    # generation and the read tolerates its absence; what comes out of a
    # stalled generation is PollStalled, the exception the supervisor's ladder
    # is built for.
    from stick.agent import PollStalled
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    _on(app, monkeypatch)

    async def wedged():
        await asyncio.sleep(3600)
        return []

    app.tg.poll = wedged

    async def go():
        app._stopping = False
        app._poll_stall_fired = False
        app.__dict__.pop("_poll_last_ok_mono", None)   # no round trip yet

        async def _watchdog():
            await asyncio.sleep(0.05)
            app._poll_stall_fired = True
            app._poll_task.cancel()

        w = asyncio.create_task(_watchdog())
        try:
            with pytest.raises(PollStalled):
                await app._poll_loop()
        finally:
            w.cancel()
    try:
        asyncio.run(go())
    finally:
        srv.stop()
