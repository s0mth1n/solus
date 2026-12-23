"""One exact-origin rule for every browser credential fill.

An independent run on live main found the policy split: browser typing and
the whole-form fill resolved a saved value with the host-only lookup
(`secrets.resolve`), which accepts any scheme and any port for the host,
while browser_vault's fill had always demanded the exact origin. Two paths
enforced, one did not.

Every browser path now asks `_credential_for` -> `secrets.resolve_for_origin`
-> `secrets.resolve_origin`, which is the rule browser_vault already had, so
the vault fill is the reference behaviour rather than a fourth copy. These
tests drive each path on purpose, against two real servers on two ports (two
origins), and the mutation run replaces the choke point with the old
host-only lookup: all of them red.

The legacy-record policy is deliberate and is not evidence: a record that
carries only a host cannot prove the scheme or the port it was saved for, so
it fills only on https for that exact host on the default port. Anything else
is refused with a sentence that names the record, the site it was saved for
and this page, and says to save it again here. A credential that quietly
does not appear is the failure mode this is written against.
"""
import asyncio
import http.server
import os
import shutil
import threading

import pytest

from stick import browser as B
from stick import secrets
import cdp_port  # noqa: E402

CHROME = (os.environ.get("STICK_CHROME") or shutil.which("google-chrome")
          or shutil.which("chromium") or shutil.which("chromium-browser"))

VALUE = "origin-policy-4417"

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
    # a record with only a host: no scheme and no port to check against
    secrets.save("HOST_PW", VALUE + "-h", hosts=["127.0.0.1"])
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


# ---------- the rule itself, without a browser ----------

def test_a_full_origin_record_fills_on_that_origin_and_nowhere_else(tmp_path):
    secrets.configure(str(tmp_path / "data"))
    secrets.save("SITE_PW", VALUE, hosts=["127.0.0.1"],
                 origins=["https://shop.example:8443"])
    got = secrets.resolve_for_origin("{{secret:SITE_PW}}",
                                     "https://shop.example:8443")
    assert got == VALUE
    for other in ("https://shop.example", "http://shop.example:8443",
                  "https://shop.example:9443", "https://evil.example:8443"):
        with pytest.raises(secrets.SecretError) as e:
            secrets.resolve_for_origin("{{secret:SITE_PW}}", other)
        msg = str(e.value)
        assert "SITE_PW" in msg and "https://shop.example:8443" in msg, msg
        assert "save it again" in msg, msg


def test_a_host_only_record_fills_only_on_https_default_port(tmp_path):
    """The compatibility policy, stated as a policy: a host-only record has
    no scheme and no port, so https on the default port is the only origin it
    can be checked against. It is not proof that the record was approved for
    that origin - it is the narrowest reading that keeps the records that
    almost certainly came from a login form working."""
    secrets.configure(str(tmp_path / "data"))
    secrets.save("HOST_PW", VALUE, hosts=["example.com"])
    assert secrets.resolve_for_origin("{{secret:HOST_PW}}",
                                      "https://example.com") == VALUE
    for other in ("http://example.com", "https://example.com:8443",
                  "https://www.example.com"):
        with pytest.raises(secrets.SecretError) as e:
            secrets.resolve_for_origin("{{secret:HOST_PW}}", other)
        msg = str(e.value)
        assert "HOST_PW" in msg and "https://example.com" in msg, msg
        assert "save it again" in msg, msg


def test_an_ordinary_value_is_not_a_credential_and_passes(tmp_path):
    secrets.configure(str(tmp_path / "data"))
    assert secrets.resolve_for_origin("just words", "http://127.0.0.1:1") \
        == "just words"


# ---------- the whole-form fill ----------

def test_the_whole_form_fill_is_bound_to_the_exact_origin(tmp_path):
    async def go(br, origin_a, origin_b, tmp):
        await B.run("browser_open", {"url": origin_a + "/"}, br, str(tmp))
        out = await B.run("browser_fill", {"fields": [
            {"selector": "#pw", "value": "{{secret:SITE_PW}}"}]}, br, str(tmp))
        assert "ok" in out and VALUE not in out, out
        # the other origin: refused, in a sentence, and the field is untouched
        await B.run("browser_open", {"url": origin_b + "/"}, br, str(tmp))
        out = await B.run("browser_fill", {"fields": [
            {"selector": "#pw", "value": "{{secret:SITE_PW}}"}]}, br, str(tmp))
        assert out.startswith("error:"), out
        assert "SITE_PW" in out and origin_a in out and origin_b in out, out
        assert "save it again" in out, out
        assert VALUE not in out
        state = await B.run("browser_state", {}, br, str(tmp))
        assert "nothing yet" in state, state
    run_sites(tmp_path, go)


def test_a_host_only_record_does_not_fill_on_plain_http(tmp_path):
    """End to end, on the legacy shape: the record names the host and the page
    is that host on another scheme, so it is refused - and it says why."""
    async def go(br, origin_a, origin_b, tmp):
        await B.run("browser_open", {"url": origin_a + "/"}, br, str(tmp))
        out = await B.run("browser_fill", {"fields": [
            {"selector": "#pw", "value": "{{secret:HOST_PW}}"}]}, br, str(tmp))
        assert out.startswith("error:"), out
        assert "HOST_PW" in out and "https://127.0.0.1" in out, out
        assert "save it again" in out, out
        state = await B.run("browser_state", {}, br, str(tmp))
        assert "nothing yet" in state, state
    run_sites(tmp_path, go)


# ---------- browser_type on the selector path ----------

def test_typing_a_credential_is_bound_to_the_exact_origin(tmp_path):
    async def go(br, origin_a, origin_b, tmp):
        await B.run("browser_open", {"url": origin_a + "/"}, br, str(tmp))
        out = await B.run("browser_type", {"selector": "#pw",
                                           "value": "{{secret:SITE_PW}}"},
                          br, str(tmp))
        assert "error" not in out.lower(), out
        await B.run("browser_open", {"url": origin_b + "/"}, br, str(tmp))
        out = await B.run("browser_type", {"selector": "#pw",
                                           "value": "{{secret:SITE_PW}}"},
                          br, str(tmp))
        assert out.startswith("error:"), out
        assert "SITE_PW" in out and origin_a in out and origin_b in out, out
        assert VALUE not in out
        state = await B.run("browser_state", {}, br, str(tmp))
        assert "nothing yet" in state, state
    run_sites(tmp_path, go)


# ---------- browser_type on the accessibility path ----------

def test_the_accessibility_typing_path_is_bound_to_the_exact_origin(tmp_path):
    """The path nobody had seen run. browser_type with a node id from
    browser_state goes through _ax_tool, not through the selector filler, so
    it needs its own proof."""
    import re

    async def go(br, origin_a, origin_b, tmp):
        await B.run("browser_open", {"url": origin_a + "/"}, br, str(tmp))
        state = await B.run("browser_state", {}, br, str(tmp))
        m = re.search(r"\[(\d+)\]\s+textbox\s+\"Password\"", state)
        assert m, state
        nid = int(m.group(1))
        out = await B.run("browser_type", {"id": nid,
                                           "value": "{{secret:SITE_PW}}"},
                          br, str(tmp))
        assert "error" not in out.lower(), out
        # the page echoed what it was given; the value itself is scrubbed
        assert "page changed" in out and "echo [redacted]" in out, out
        assert VALUE not in out

        await B.run("browser_open", {"url": origin_b + "/"}, br, str(tmp))
        state = await B.run("browser_state", {}, br, str(tmp))
        m = re.search(r"\[(\d+)\]\s+textbox\s+\"Password\"", state)
        assert m, state
        nid = int(m.group(1))
        out = await B.run("browser_type", {"id": nid,
                                           "value": "{{secret:SITE_PW}}"},
                          br, str(tmp))
        assert out.startswith("error:"), out
        assert "SITE_PW" in out and origin_a in out and origin_b in out, out
        assert VALUE not in out
        state = await B.run("browser_state", {}, br, str(tmp))
        assert "nothing yet" in state, state
    run_sites(tmp_path, go)
