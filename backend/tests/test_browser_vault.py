"""browser_vault: fill a saved credential without the model ever seeing it.

The value is resolved in this process, checked against the item's exact bound
origin, and typed by a script that re-asserts the origin inside the page. The
result says how many fields were filled, never the value. A screenshot of a
page that now holds one is refused, because pixels cannot be scrubbed.

Driven with a real headless Chrome against two servers on two ports, which are
two different origins.
"""
import asyncio
import http.server
import json
import os
import shutil
import threading

import pytest

from stick import browser as B
from stick import secrets
import cdp_port  # noqa: E402

CHROME = (os.environ.get("STICK_CHROME") or shutil.which("google-chrome")
          or shutil.which("chromium") or shutil.which("chromium-browser"))

VALUE = "vault-value-7731"

PAGE = b"""<!doctype html><html><head><title>Sign in</title></head><body>
<h1>Sign in</h1>
<label for="pw">Password</label><input id="pw" name="pw">
<p id="out">nothing yet</p>
<script>
var pw = document.getElementById('pw'), out = document.getElementById('out');
pw.addEventListener('input', function () { out.textContent = 'echo ' + pw.value; });
</script>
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


def _serve():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def run_sites(tmp_path, fn):
    a, origin_a = _serve()
    b, origin_b = _serve()
    orig = B.check_url
    B.check_url = lambda u: u
    secrets.configure(str(tmp_path / "data"))
    secrets.save("SITE_PW", VALUE, hosts=["127.0.0.1"], origins=[origin_a])
    br = B.Browser(endpoint=cdp_port.endpoint(), chromium=CHROME,
                   profile_dir=str(tmp_path / "prof"))

    async def go():
        try:
            await fn(br, origin_a, origin_b, tmp_path)
        finally:
            await br.close()
    try:
        asyncio.run(go())
    finally:
        B.check_url = orig
        a.shutdown()
        b.shutdown()


pytestmark = pytest.mark.skipif(not CHROME, reason="no Chrome on this box")


def _j(out):
    return json.loads(out)


def test_a_fill_on_the_bound_origin_types_it_and_never_returns_it(tmp_path):
    async def go(br, origin_a, origin_b, tmp):
        await B.run("browser_open", {"url": origin_a + "/"}, br, str(tmp))
        out = await B.run("browser_vault",
                          {"action": "fill", "name": "SITE_PW",
                           "selector": "#pw"}, br, str(tmp))
        got = _j(out)
        assert got["success"] is True and got["filled_fields"] == 1
        assert got["origin"] == origin_a
        assert got["kind"] == "login"
        assert set(got) == {"filled_fields", "kind", "origin", "success", "why"}
        assert VALUE not in out
    run_sites(tmp_path, go)


def test_a_fill_on_another_origin_is_refused(tmp_path):
    async def go(br, origin_a, origin_b, tmp):
        await B.run("browser_open", {"url": origin_b + "/"}, br, str(tmp))
        out = await B.run("browser_vault",
                          {"action": "fill", "name": "SITE_PW",
                           "selector": "#pw"}, br, str(tmp))
        assert out.startswith("error:") or "success" in out
        assert VALUE not in out
        # the refusal is a sentence that names the record, the site it was
        # saved for and this page, and says how to make it work here
        assert "SITE_PW" in out and origin_a in out and origin_b in out, out
        assert "saved for" in out and "save it again" in out, out
        # nothing was typed: the field is still empty
        state = await B.run("browser_state", {}, br, str(tmp))
        assert "nothing yet" in state
    run_sites(tmp_path, go)


def test_a_later_read_does_not_give_the_value_back(tmp_path):
    async def go(br, origin_a, origin_b, tmp):
        await B.run("browser_open", {"url": origin_a + "/"}, br, str(tmp))
        await B.run("browser_vault",
                    {"action": "fill", "name": "SITE_PW", "selector": "#pw"},
                    br, str(tmp))
        state = await B.run("browser_state", {}, br, str(tmp))
        assert VALUE not in state
        assert "echo" in state          # the page really echoed it
    run_sites(tmp_path, go)


def test_a_screenshot_after_a_fill_is_refused(tmp_path):
    async def go(br, origin_a, origin_b, tmp):
        await B.run("browser_open", {"url": origin_a + "/"}, br, str(tmp))
        await B.run("browser_vault",
                    {"action": "fill", "name": "SITE_PW", "selector": "#pw"},
                    br, str(tmp))
        out = await B.run("browser_screenshot", {}, br, str(tmp))
        assert out.startswith("refusing") and "saved credential" in out
        assert "browser_open" in out
        assert not [f for f in os.listdir(str(tmp)) if f.endswith(".png")]
        # a new page clears the vault hold, and the session-wide typed-value
        # rule takes over: the value is still in this session's set
        await B.run("browser_open", {"url": origin_a + "/?again"}, br, str(tmp))
        again = await B.run("browser_screenshot", {}, br, str(tmp))
        assert again.startswith("refusing") and "browser_reset" in again
        # and a reset ends it
        await B.run("browser_reset", {}, br, str(tmp))
        shot = await B.run("browser_screenshot", {}, br, str(tmp))
        assert shot.endswith(".png")
    run_sites(tmp_path, go)


def test_list_names_items_and_their_origins(tmp_path):
    async def go(br, origin_a, origin_b, tmp):
        out = await B.run("browser_vault", {"action": "list"}, br, str(tmp))
        got = _j(out)
        assert got["items"] == [{"name": "SITE_PW", "kind": "login",
                                 "origins": [origin_a]}]
        assert VALUE not in out
    run_sites(tmp_path, go)


def test_the_tool_path_works_through_an_autobrowser(tmp_path):
    # the wiring lesson from the profiles row: drive the tool path the way
    # production reaches it, not the class directly
    async def go():
        srv, origin = _serve()
        orig = B.check_url
        B.check_url = lambda u: u
        secrets.configure(str(tmp_path / "data"))
        secrets.save("SITE_PW", VALUE, hosts=["127.0.0.1"], origins=[origin])
        cdp = B.Browser(endpoint=cdp_port.endpoint(), chromium=CHROME,
                        profile_dir=str(tmp_path / "prof2"))

        class App:
            async def _call(self, name, args):
                raise B.BrowserError("no app socket")
        auto = B.AutoBrowser(App(), cdp, mode="cdp")
        try:
            await B.run("browser_open", {"url": origin + "/"}, auto,
                        str(tmp_path))
            out = await B.run("browser_vault",
                              {"action": "fill", "name": "SITE_PW",
                               "selector": "#pw"}, auto, str(tmp_path))
            assert _j(out)["success"] is True, out
            assert VALUE not in out
        finally:
            await cdp.close()
            B.check_url = orig
            srv.shutdown()
    asyncio.run(go())

def test_the_in_page_origin_check_is_what_stops_a_redirect(tmp_path):
    # the script is the only thing between the in-process check and the write:
    # a page that navigates in that gap is caught here, and nothing is typed
    async def go(br, origin_a, origin_b, tmp):
        await B.run("browser_open", {"url": origin_a + "/"}, br, str(tmp))
        script = B._FILL_JS % (json.dumps("https://elsewhere.example"),
                               json.dumps("#pw"), json.dumps(VALUE))
        out = await br._eval(script)
        assert out == "origin-moved", out
        state = await B.run("browser_state", {}, br, str(tmp))
        assert "nothing yet" in state          # the field was never written
    run_sites(tmp_path, go)

def test_a_reset_alone_ends_the_vault_hold(tmp_path):
    # the hold must not outlive the session that produced it: fill, reset,
    # screenshot, with no page opened in between. Opening another page clears
    # it too, which is why the other test cannot see this line go missing.
    async def go(br, origin_a, origin_b, tmp):
        await B.run("browser_open", {"url": origin_a + "/"}, br, str(tmp))
        await B.run("browser_vault",
                    {"action": "fill", "name": "SITE_PW", "selector": "#pw"},
                    br, str(tmp))
        held = await B.run("browser_screenshot", {}, br, str(tmp))
        assert held.startswith("refusing"), held
        await B.run("browser_reset", {}, br, str(tmp))
        shot = await B.run("browser_screenshot", {}, br, str(tmp))
        assert shot.endswith(".png"), shot
    run_sites(tmp_path, go)
