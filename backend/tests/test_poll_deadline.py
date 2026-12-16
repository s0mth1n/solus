"""A Bot API request has a total deadline, so a stalled read cannot hang the poll.

On a live deploy the process sat for minutes with one established TLS
connection to Telegram, zero bytes in flight, no timer the loop wanted to
fire, and tg_last_poll never advancing. The client's timeouts are per
operation, and a read that never returns never raises, so nothing ended the
request (main 12-16).
"""

import asyncio
import socket
import threading

import httpx
import pytest

from solus.store import Store
from solus.telegram import Telegram


@pytest.fixture()
def silent_server():
    """Accepts a connection and never says a word."""
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(5)
    held = []
    stop = threading.Event()

    def accept_forever():
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
                held.append(conn)
            except OSError:
                return

    threading.Thread(target=accept_forever, daemon=True).start()
    try:
        yield srv.getsockname()[1]
    finally:
        stop.set()
        for c in held:
            c.close()
        srv.close()


def _tg(tmp_path, port, total_s):
    tg = Telegram("1:abc", [1], Store(str(tmp_path)))
    # a per-operation timeout long enough that only the total deadline ends it
    tg._client = httpx.AsyncClient(timeout=httpx.Timeout(600.0, connect=5.0))
    tg._url = lambda m: f"http://127.0.0.1:{port}/{m}"
    tg.POLL_TOTAL_S = total_s
    return tg


def test_a_read_that_never_returns_is_cut_by_the_total_deadline(
        tmp_path, silent_server):
    tg = _tg(tmp_path, silent_server, 0.5)

    async def go():
        loop = asyncio.get_running_loop()
        started = loop.time()
        updates = await tg.poll()
        return updates, loop.time() - started

    updates, took = asyncio.run(go())
    assert updates == []
    # the 0.5s deadline plus the 5s first-failure backoff, not the 600s read
    assert took < 8.0, took
    assert tg._fails == 1


def test_the_other_tasks_keep_running_while_the_read_hangs(
        tmp_path, silent_server):
    """The measurement the row asked for: one hung await does not freeze the
    loop, so the app's own freeze was not this socket alone."""
    tg = _tg(tmp_path, silent_server, 30.0)
    ticks = []

    async def go():
        async def ticker():
            for _ in range(30):
                ticks.append(1)
                await asyncio.sleep(0.05)

        poll = asyncio.ensure_future(tg.poll())
        tick = asyncio.ensure_future(ticker())
        await asyncio.wait({tick}, timeout=3.0)
        assert not poll.done(), "the read finished; the server said something"
        poll.cancel()
        try:
            await poll
        except asyncio.CancelledError:
            pass

    asyncio.run(go())
    assert len(ticks) >= 20, len(ticks)
