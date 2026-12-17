"""The address check must not hold the event loop.

`socket.getaddrinfo` is a blocking C call. On the loop, a slow or blackholed
resolver freezes every turn, every reminder, the heartbeat and the Telegram
poll for the length of the resolver's own timeout, and the pinned fetch path
resolves TWICE per hop (the check, then the belt). browser.py already carried
this fix for its own copy of the check (`acheck_url`, the 12-08 loop-freeze
hunt); these tests are the same property for the one predicate everything else
now asks.

Measured 12-17 on the tree that pinned the address, with a resolver taking
0.5s per call: one guarded_get took 1.23s and the loop was frozen for 0.75s.
Both are the defect, and the gap is what these tests measure - the fetch's own
duration is the resolver's, and cannot be avoided; holding the loop is what
must not happen.

The ticker is the measurement: it wakes every 20ms and the longest gap between
two of its wake-ups is how long the loop was unavailable to anything else.
"""
import asyncio
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

from solus import egress, webread

TICK_S = 0.02
SLOW_S = 0.5          # one blocking resolution
CEILING_S = 0.25      # a frozen loop shows up as a gap >= SLOW_S


class _Page(BaseHTTPRequestHandler):
    def do_GET(self):                                  # noqa: N802
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


def _serve():
    srv = HTTPServer(("127.0.0.1", 0), _Page)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


def _slow_resolver(monkeypatch, addresses=("127.0.0.1",)):
    """A resolver that takes SLOW_S and answers `addresses` for any name."""
    real = socket.getaddrinfo

    def slow(host, port, *a, **k):
        time.sleep(SLOW_S)
        if str(host) in ("127.0.0.1", "localhost"):
            return real(host, port, *a, **k)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0 or port))
                for ip in addresses]

    monkeypatch.setattr(socket, "getaddrinfo", slow)
    return slow


def _longest_gap(ticks):
    gaps = [b - a for a, b in zip(ticks, ticks[1:])]
    return max(gaps) if gaps else 0.0


async def _run_watched(coro, ticks):
    async def ticker():
        while True:
            ticks.append(time.monotonic())
            await asyncio.sleep(TICK_S)

    t = asyncio.create_task(ticker())
    await asyncio.sleep(TICK_S * 3)      # let the ticker find its rhythm
    try:
        result = await coro
        # A TICK AFTER THE WORK, or the freeze is invisible: if the blocking
        # call is the last thing the coroutine does, cancelling the ticker the
        # instant it returns leaves no tick on the far side of the block and
        # the gap measured is the one before it (measured: a 0.50s blocking
        # resolver scored a 0.02s gap until this line existed)
        await asyncio.sleep(TICK_S * 3)
        return result
    finally:
        t.cancel()


def test_the_fetch_does_not_freeze_the_loop_while_it_resolves(monkeypatch):
    """The check and the belt both resolve; neither may hold the loop."""
    srv, port = _serve()
    _slow_resolver(monkeypatch)
    ticks: list = []
    try:
        r = asyncio.run(_run_watched(
            egress.guarded_get(f"http://127.0.0.1:{port}/page",
                               allowed=["127.0.0.1"], timeout=10),
            ticks))
    finally:
        srv.shutdown()
    assert r.status_code == 200
    gap = _longest_gap(ticks)
    assert gap < CEILING_S, (
        f"the loop was frozen for {gap:.2f}s during one fetch; a blocking "
        f"resolver on the loop stalls every other turn on the box")


def test_reading_a_page_does_not_freeze_the_loop_while_it_resolves(
        monkeypatch):
    """read_page's pre-check resolves too, and it runs in the research loop
    once per search result."""
    _slow_resolver(monkeypatch)
    ticks: list = []
    page = asyncio.run(_run_watched(
        webread.read_page("http://slow.example/", timeout=5), ticks))
    # the outcome is the address rule's business (a name answering loopback is
    # refused); the property here is that the loop kept running while it was
    # decided
    assert page.ok is False
    gap = _longest_gap(ticks)
    assert gap < CEILING_S, (
        f"the loop was frozen for {gap:.2f}s while one page was checked; a "
        f"blocking resolver on the loop stalls every other turn on the box")
