"""The browser-result boundary: a value typed into a page never comes back.

A form that echoes what it was given - a confirmation line, a "your address is
..." summary, a search box the page copies into its heading - turns the next
read of that page into a channel that hands the value back to the model, and
from there into the transcript. Anything the browser types is registered with
the redactor, and every browser tool result passes through it.

The drive is a real headless Chrome against a page served from this test: open
it, type a known string into its input, and the page copies it into its text.
Both the type result and the later read must come back without the string.
"""
import asyncio
import http.server
import os
import re
import shutil
import socket
import threading

import pytest

from stick import browser as B
from stick import redact as R

CHROME = (os.environ.get("STICK_CHROME") or shutil.which("google-chrome")
          or shutil.which("chromium") or shutil.which("chromium-browser"))

SECRET = "sekrit-value-9f3a1c"     # long enough to clear the redactor's floor

ECHO = b"""<!doctype html><html><head><title>Echo</title></head><body>
<h1>Echo</h1>
<label for="q">Your address</label><input id="q" name="q">
<p id="out">nothing yet</p>
<script>
var q = document.getElementById('q'), out = document.getElementById('out');
q.addEventListener('input', function () {
  out.textContent = 'You typed: ' + q.value;
});
</script>
</body></html>"""


class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(ECHO)))
        self.end_headers()
        self.wfile.write(ECHO)

    def log_message(self, *a):
        pass


def _free_port() -> int:
    """A CDP port nothing else is on (12-20, #304).

    THIS FIXTURE USED TO SAY 9456, and so did the file next to it, on a suite
    that runs -n 4. The second worker's Browser found a live CDP endpoint on
    that port and so never launched one of its own: it drove the other
    worker's browser, read whatever page that one had open - browser_state
    came back with no textbox at all - and its close() killed nothing because
    it had no process of its own, leaving the other test's chrome with no
    owner. Reproduced 3 of 3 times with
    `pytest tests/test_browser_redaction.py tests/test_browser_screenshot_refusal.py -n 2`.
    A port picked per run cannot collide with a worker that is doing the same.
    """
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()


def _textbox(state: str) -> int:
    """The node id of the page's textbox, or a failure that shows the page.

    `re.search(...).group(1)` turned "this browser is not on my page" into
    AttributeError on None, which says nothing about the state that came back
    and reads as a crash rather than as the reading it is.
    """
    m = re.search(r"\[(\d+)\] textbox", state)
    assert m, state
    return int(m.group(1))

def run_site(tmp_path, fn):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    orig = B.check_url
    B.check_url = lambda u: u
    b = B.Browser(endpoint=f"http://127.0.0.1:{_free_port()}", chromium=CHROME,
                  profile_dir=str(tmp_path / "prof"))

    async def go():
        try:
            await fn(b, base)
        finally:
            await b.close()
    try:
        asyncio.run(go())
    finally:
        B.check_url = orig
        srv.shutdown()


pytestmark = pytest.mark.skipif(not CHROME, reason="no Chrome on this box")


def test_a_typed_value_does_not_come_back_in_a_later_read(tmp_path):
    async def go(b, base):
        await B.run("browser_open", {"url": base + "/echo"}, b, str(tmp_path))
        state = await B.run("browser_state", {}, b, str(tmp_path))
        node = _textbox(state)

        out = await B.run("browser_type",
                          {"id": node, "value": SECRET}, b, str(tmp_path))
        assert SECRET not in out, out

        later = await B.run("browser_state", {}, b, str(tmp_path))
        assert SECRET not in later, later
        # the page really did echo it: the boundary hid it, it did not stop it
        assert "You typed" in later, later
    run_site(tmp_path, go)


def test_a_typed_value_is_registered_with_the_shared_redactor(tmp_path):
    # the agent layer scrubs tool results through redact(); a value typed here
    # must be masked there too, not only inside the browser layer
    async def go(b, base):
        await B.run("browser_open", {"url": base + "/echo"}, b, str(tmp_path))
        state = await B.run("browser_state", {}, b, str(tmp_path))
        node = _textbox(state)
        await B.run("browser_type", {"id": node, "value": SECRET},
                    b, str(tmp_path))
        page = "You typed: " + SECRET
        assert SECRET not in R.redact(page)
    run_site(tmp_path, go)


def test_a_short_value_is_not_registered():
    # pin the floor: a two-character value would mask every result that
    # happens to contain those letters, so it stays out of the literal filter
    R.forget_secret("ab")
    R.register_secret("ab")
    assert R.redact("about blank") == "about blank"


def test_a_result_without_a_secret_is_unchanged():
    assert R.redact("the page loaded fine") == "the page loaded fine"
