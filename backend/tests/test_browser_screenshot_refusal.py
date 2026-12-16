"""A screenshot of a page this session typed into is refused, not scrubbed.

The redaction boundary is text: every browser tool result passes through the
redactor, and a value the browser typed is registered there. A screenshot is
pixels, and the redactor cannot reach it, so a page that displays a value the
session typed would come back as a picture of that value. Scrubbing pixels
needs OCR of the region and a scrubber that misses one is worse than a refusal
because it looks safe.

So the tool refuses while the session has typed anything, says why, and points
at the read that does pass through the boundary.
"""
import asyncio
import http.server
import os
import re
import shutil
import threading

import pytest

from solus import browser as B

CHROME = (os.environ.get("SOLUS_CHROME") or shutil.which("google-chrome")
          or shutil.which("chromium") or shutil.which("chromium-browser"))

SECRET = "sekrit-value-9f3a1c"

PAGE = b"""<!doctype html><html><head><title>Form</title></head><body>
<h1>Form</h1>
<label for="q">Your address</label><input id="q" name="q">
<p id="out">nothing yet</p>
</body></html>"""


class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(PAGE)))
        self.end_headers()
        self.wfile.write(PAGE)

    def log_message(self, *a):
        pass


def run_site(tmp_path, fn):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    orig = B.check_url
    B.check_url = lambda u: u
    b = B.Browser(endpoint="http://127.0.0.1:9456", chromium=CHROME,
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


def test_a_screenshot_before_anything_is_typed_is_allowed(tmp_path):
    async def go(b, base):
        await B.run("browser_open", {"url": base + "/form"}, b, str(tmp_path))
        out = await B.run("browser_screenshot", {}, b, str(tmp_path))
        assert out.endswith(".png"), out
        assert os.path.isfile(os.path.join(str(tmp_path), out)), out
    run_site(tmp_path, go)


def test_a_screenshot_after_typing_is_refused_and_writes_nothing(tmp_path):
    async def go(b, base):
        await B.run("browser_open", {"url": base + "/form"}, b, str(tmp_path))
        state = await B.run("browser_state", {}, b, str(tmp_path))
        node = int(re.search(r"\[(\d+)\] textbox", state).group(1))
        await B.run("browser_type", {"id": node, "value": SECRET},
                    b, str(tmp_path))

        out = await B.run("browser_screenshot", {}, b, str(tmp_path))
        assert out.startswith("refusing to screenshot"), out
        assert "browser_state" in out, out
        # nothing was captured: no file, so there is no picture to leak
        assert [f for f in os.listdir(str(tmp_path)) if f.endswith(".png")] == []
    run_site(tmp_path, go)


def test_the_refusal_names_the_reason_not_a_generic_error(tmp_path):
    async def go(b, base):
        await B.run("browser_open", {"url": base + "/form"}, b, str(tmp_path))
        state = await B.run("browser_state", {}, b, str(tmp_path))
        node = int(re.search(r"\[(\d+)\] textbox", state).group(1))
        await B.run("browser_type", {"id": node, "value": SECRET},
                    b, str(tmp_path))
        out = await B.run("browser_screenshot", {}, b, str(tmp_path))
        assert "pixels" in out and "redactor" in out, out
        assert SECRET not in out, out
    run_site(tmp_path, go)


def test_the_refusal_has_a_way_forward_and_it_works(tmp_path):
    """Type, refuse, reset, and the screenshot is taken again.

    Without this the refusal was a dead end: nothing cleared the memory, so
    every screenshot after the first type was refused for the rest of the
    process and the sentence offering a fresh session promised nothing."""
    async def go(b, base):
        await B.run("browser_open", {"url": base + "/form"}, b, str(tmp_path))
        state = await B.run("browser_state", {}, b, str(tmp_path))
        node = int(re.search(r"\[(\d+)\] textbox", state).group(1))
        await B.run("browser_type", {"id": node, "value": SECRET},
                    b, str(tmp_path))
        assert (await B.run("browser_screenshot", {}, b,
                            str(tmp_path))).startswith("refusing")

        said = await B.run("browser_reset", {}, b, str(tmp_path))
        assert "reset" in said, said

        # the page is gone, so open it again and the picture is allowed
        await B.run("browser_open", {"url": base + "/form"}, b, str(tmp_path))
        out = await B.run("browser_screenshot", {}, b, str(tmp_path))
        assert out.endswith(".png"), out
        assert os.path.isfile(os.path.join(str(tmp_path), out)), out
    run_site(tmp_path, go)


def test_the_refusal_names_the_tool_that_clears_it(tmp_path):
    async def go(b, base):
        await B.run("browser_open", {"url": base + "/form"}, b, str(tmp_path))
        state = await B.run("browser_state", {}, b, str(tmp_path))
        node = int(re.search(r"\[(\d+)\] textbox", state).group(1))
        await B.run("browser_type", {"id": node, "value": SECRET},
                    b, str(tmp_path))
        out = await B.run("browser_screenshot", {}, b, str(tmp_path))
        assert "browser_reset" in out, out
    run_site(tmp_path, go)
