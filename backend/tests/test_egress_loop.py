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

import pytest
from http.server import BaseHTTPRequestHandler, HTTPServer

from solus import egress, webread

TICK_S = 0.02
SLOW_S = 0.5          # one blocking resolution
CEILING_S = 0.25      # a frozen loop shows up as a gap >= SLOW_S
# THE BOX ITSELF HAS TO BE MEASURED (12-18). On a starved box the ticker stalls
# with everything else, so a gap proves nothing: the first run of this file
# after a sandbox restart hung past 80s while a `git fetch` in the same box took
# 51s. Three outcomes, and "starved" is not a pass - it is an inconclusive run
# that says so with its numbers, so a real freeze on a busy day cannot hide in
# it.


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


def _verdict(loop_gap: float, box_gap: float) -> str:
    """Which of the three this run is: clear, frozen, or starved.

    The box gap is the discriminator. If a plain thread in this process also
    gapped past the ceiling, the box was unavailable and the loop's gap says
    nothing about the product - the run is inconclusive, not a pass.
    """
    if box_gap >= CEILING_S:
        return "starved"
    if loop_gap >= CEILING_S:
        return "frozen"
    return "clear"


def _report(loop_gap: float, box_gap: float) -> None:
    """Raise the outcome this run earned: skip if starved, fail if frozen."""
    verdict = _verdict(loop_gap, box_gap)
    if verdict == "starved":
        pytest.skip(
            f"inconclusive: a plain thread in this process gapped "
            f"{box_gap:.2f}s while the loop gapped {loop_gap:.2f}s, so the box "
            f"was starved and the loop's gap proves nothing")
    if verdict == "frozen":
        pytest.fail(
            f"the loop was frozen for {loop_gap:.2f}s during one fetch while "
            f"the box itself was healthy ({box_gap:.2f}s); a blocking resolver "
            f"on the loop stalls every other turn on the box")


class _Beat:
    """The loop ticker AND a plain thread, timed the same way."""

    def __init__(self):
        self.ticks: list = []
        self.box: list = []
        self._stop = threading.Event()

    def __enter__(self):
        def beat():
            # timestamps, not gaps: the same _longest_gap measures both lists
            while not self._stop.is_set():
                time.sleep(TICK_S)
                self.box.append(time.monotonic())
        self._thread = threading.Thread(target=beat, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        return False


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
    try:
        with _Beat() as beat:
            r = asyncio.run(_run_watched(
                egress.guarded_get(f"http://127.0.0.1:{port}/page",
                                   allowed=["127.0.0.1"], timeout=5),
                beat.ticks))
    finally:
        srv.shutdown()
    assert r.status_code == 200
    _report(_longest_gap(beat.ticks), _longest_gap(beat.box))


def test_reading_a_page_does_not_freeze_the_loop_while_it_resolves(
        monkeypatch):
    """read_page's pre-check resolves too, and it runs in the research loop
    once per search result."""
    _slow_resolver(monkeypatch)
    with _Beat() as beat:
        page = asyncio.run(_run_watched(
            webread.read_page("http://slow.example/", timeout=5), beat.ticks))
    # the outcome is the address rule's business (a name answering loopback is
    # refused); the property here is that the loop kept running while it was
    # decided
    assert page.ok is False
    _report(_longest_gap(beat.ticks), _longest_gap(beat.box))


# ---- the discriminator itself, because "starved" must never be a pass -----

def test_a_healthy_box_and_a_healthy_loop_is_a_pass():
    assert _verdict(0.10, 0.02) == "clear"
    assert _report(0.10, 0.02) is None


def test_a_frozen_loop_on_a_healthy_box_is_a_failure():
    with pytest.raises(pytest.fail.Exception) as e:
        _report(0.90, 0.02)
    assert "frozen" in str(e.value)


def test_a_starved_box_is_inconclusive_not_a_pass():
    """The one nobody writes: if a plain thread gapped too, the run proves
    nothing either way, and a pass here would let a real freeze through on a
    busy day."""
    assert _verdict(0.90, 0.60) == "starved"
    with pytest.raises(pytest.skip.Exception) as e:
        _report(0.90, 0.60)
    assert "inconclusive" in str(e.value)
