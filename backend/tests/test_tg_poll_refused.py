"""A long poll the Bot API refuses for good says so, instead of looking up.

poll() swallowed every API error and returned an empty batch after a backoff.
For a network blip that is right. For a revoked token (401 Unauthorized), a
malformed one (404 Not Found) or a second process polling the same bot
(409 Conflict) it meant: no log line at all, the supervisor saw a clean empty
round-trip every minute, and /status read "poller: up, last poll 30s ago"
while nothing from Telegram could ever arrive. The ladder that exists to say
"check the network and the bot token" never ran (12-19).

Now a refused token is a poller death the supervisor counts and reports, a
409 that outlasts a restart's overlap is one too, and every distinct failure
is logged once. Driven through httpx.MockTransport, so the real _post reads
the real Bot API bodies.
"""
import asyncio
import time

import httpx
import pytest

from solus import doctor, telegram
from solus.telegram import Telegram
from test_core import make_app


def _answer(code, description):
    def handler(request):
        return httpx.Response(code, json={"ok": False, "error_code": code,
                                          "description": description})
    return handler


def _tg(handler, store=None):
    tg = Telegram("tok", [42], store)
    tg._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return tg


@pytest.fixture
def no_sleep(monkeypatch):
    slept = []

    async def nap(s):
        slept.append(s)

    monkeypatch.setattr(telegram.asyncio, "sleep", nap)
    return slept


def _polls(tg, n):
    """n polls; each result is the batch or the exception it raised."""
    async def go():
        out = []
        try:
            for _ in range(n):
                try:
                    out.append(await tg.poll())
                except RuntimeError as e:
                    out.append(e)
        finally:
            await tg.close()
        return out
    return asyncio.run(go())


@pytest.mark.parametrize("code,desc", [(401, "Unauthorized"),
                                       (404, "Not Found")])
def test_a_refused_token_is_a_death_that_names_the_token(no_sleep, code,
                                                         desc):
    [res] = _polls(_tg(_answer(code, desc)), 1)
    assert isinstance(res, RuntimeError), res
    words = str(res).lower()
    assert "token" in words and str(code) in words, words
    # the supervisor owns the wait between deaths: poll() does not sleep
    # first and then die
    assert no_sleep == [], no_sleep


def test_a_409_during_a_restart_overlap_is_ridden_out(no_sleep):
    """The old process's long poll can hold the bot for up to 30s after a
    restart: a few 409s are the overlap, not a fault."""
    res = _polls(_tg(_answer(409, "Conflict: terminated by other getUpdates "
                                  "request; make sure that only one bot "
                                  "instance is running")), 3)
    assert res == [[], [], []], res


def test_a_409_that_persists_is_a_death_that_says_why(no_sleep):
    res = _polls(_tg(_answer(409, "Conflict: terminated by other getUpdates "
                                  "request")), 6)
    deaths = [r for r in res if isinstance(r, RuntimeError)]
    assert deaths, res
    assert "another" in str(deaths[0]).lower(), deaths[0]


def test_a_transient_failure_still_backs_off_and_is_logged_once(no_sleep,
                                                                capsys):
    tg = _tg(_answer(500, "Internal Server Error"))
    assert _polls(tg, 4) == [[], [], [], []]
    assert len(no_sleep) == 4
    logged = [ln for ln in capsys.readouterr().out.splitlines()
              if "getUpdates" in ln]
    assert len(logged) == 1, logged
    assert "500" in logged[0], logged


def test_status_reads_a_refused_token_instead_of_up(tmp_path, monkeypatch):
    """End to end through the supervisor: the death is counted and /status
    says what is wrong, not "poller: up"."""
    app, srv = make_app(tmp_path, {"worker": [{"content": "done"}]})
    app.tg = _tg(_answer(401, "Unauthorized"), app.store)
    app._stopping = False
    monkeypatch.setattr(type(app), "POLL_BACKOFF", (0.01,) * 5)
    traces = []
    real_trace = app.trace

    def watched(event, **kw):
        traces.append(event)
        return real_trace(event, **kw)

    app.trace = watched
    real_sleep = asyncio.sleep

    async def fast(seconds):
        await real_sleep(0)

    async def go():
        task = asyncio.create_task(app._poll_supervisor())
        deadline = time.time() + 20.0
        try:
            while time.time() < deadline and "poll_died" not in traces:
                await real_sleep(0.01)
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    monkeypatch.setattr(asyncio, "sleep", fast)
    try:
        asyncio.run(go())
    finally:
        monkeypatch.setattr(asyncio, "sleep", real_sleep)
        srv.stop()
    assert "poll_died" in traces, traces
    state = doctor.poller_state(app)
    assert state["state"] != "up", state
    assert "token" in (state.get("last_error") or "").lower(), state
