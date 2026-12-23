"""/status says the poller is up only after Telegram actually answered (12-19).

While the network was down, Telegram.poll() caught the connect error, backed
off and returned an empty batch, and agent._poll_loop stamped _poll_last_ok
for every empty batch alike. So for the whole outage /status read "poller:
up, last poll 5s ago" while nothing from Telegram could arrive. A failed
round-trip and a real empty poll were the same [] to the loop.

Now the client says whether its last poll was answered, the loop stamps
_poll_last_ok only for an answered one, and doctor.poller_state reads a
failing client as "unreachable". A normal empty poll (Telegram answered,
nothing new) still counts as up.

Driven through httpx.MockTransport, so the real _post and poll() run.
"""
import asyncio
import time

import httpx

from stick import doctor
from stick.telegram import Telegram
from test_core import make_app


def _down(request):
    raise httpx.ConnectError("[Errno 101] Network is unreachable",
                             request=request)


def _empty(request):
    return httpx.Response(200, json={"ok": True, "result": []})


class _Switch:
    """A Bot API that is down until `up` is set, counting round-trips."""

    def __init__(self, up=False):
        self.up = up
        self.calls = 0

    def __call__(self, request):
        self.calls += 1
        return _empty(request) if self.up else _down(request)


def _run(app, until, monkeypatch):
    """Run the real supervisor and poll loop until `until()` holds."""
    real_sleep = asyncio.sleep

    async def fast(seconds):
        await real_sleep(0)

    async def go():
        task = asyncio.create_task(app._poll_supervisor())
        deadline = time.time() + 20.0
        try:
            while time.time() < deadline and not until():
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


def _app(tmp_path, api):
    app, srv = make_app(tmp_path, {"worker": [{"content": "done"}]})
    app.tg = Telegram("tok", [42], app.store)
    app.tg._client = httpx.AsyncClient(transport=httpx.MockTransport(api))
    app._stopping = False
    return app, srv


def test_an_outage_is_not_up(tmp_path, monkeypatch):
    api = _Switch(up=False)
    app, srv = _app(tmp_path, api)
    try:
        _run(app, lambda: api.calls >= 4, monkeypatch)
    finally:
        srv.stop()
    assert api.calls >= 4, api.calls
    state = doctor.poller_state(app)
    assert state["state"] != "up", state
    # no getUpdates was ever answered, so there is no "last poll" to show
    assert state["last_ok_s_ago"] is None, state
    line = doctor.poller_line(state)
    assert not line.startswith("poller: up"), line
    # and it says what is wrong, in words he can act on
    assert "ConnectError" in line or "not answering" in line, line


def test_a_normal_empty_poll_is_still_up(tmp_path, monkeypatch):
    api = _Switch(up=True)
    app, srv = _app(tmp_path, api)
    try:
        _run(app, lambda: api.calls >= 3, monkeypatch)
    finally:
        srv.stop()
    state = doctor.poller_state(app)
    assert state["state"] == "up", state
    assert state["last_ok_s_ago"] is not None, state
    assert doctor.poller_line(state).startswith("poller: up, last poll"), \
        doctor.poller_line(state)


def test_up_again_after_the_network_comes_back(tmp_path, monkeypatch):
    api = _Switch(up=False)
    app, srv = _app(tmp_path, api)
    try:
        _run(app, lambda: api.calls >= 3, monkeypatch)
        assert doctor.poller_state(app)["state"] != "up"
        api.up = True
        seen = api.calls
        _run(app, lambda: api.calls >= seen + 2, monkeypatch)
    finally:
        srv.stop()
    state = doctor.poller_state(app)
    assert state["state"] == "up", state
    assert state["last_ok_s_ago"] is not None, state


def test_the_client_says_whether_its_last_poll_was_answered(monkeypatch):
    """The unit under the loop: a failed round-trip is visible on the client,
    and one answered poll clears it."""
    from stick import telegram

    async def nap(s):
        pass
    monkeypatch.setattr(telegram.asyncio, "sleep", nap)
    api = _Switch(up=False)
    tg = Telegram("tok", [42])
    tg._client = httpx.AsyncClient(transport=httpx.MockTransport(api))

    async def go():
        try:
            assert await tg.poll() == []
            failing = tg.poll_failures
            api.up = True
            assert await tg.poll() == []
            return failing, tg.poll_failures
        finally:
            await tg.close()
    failing, after = asyncio.run(go())
    assert failing == 1 and after == 0, (failing, after)
