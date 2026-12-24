"""A Chromium that takes longer than ten seconds to answer on its debugging
port is waited for while it is alive, and one that exits is reported at once.
The first browser test of a CI run failed with "Chromium did not start" in 6
runs: the cold start on a loaded box went past the old ten-second wait."""
import asyncio
import os
import stat
import sys
import textwrap
import time

from stick import browser as B
import cdp_port

SLOW = textwrap.dedent("""\
    #!{py}
    import http.server, json, sys, time
    port = int([a for a in sys.argv if a.startswith("--remote-debugging-port=")][0].split("=")[1])
    time.sleep({delay})
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({{"Browser": "fake"}}).encode()
            self.send_response(200); self.end_headers(); self.wfile.write(body)
        def log_message(self, *a): pass
    http.server.HTTPServer(("127.0.0.1", port), H).serve_forever()
""")


def _fake(tmp_path, body):
    p = tmp_path / "chromium"
    p.write_text(body)
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return str(p)


def test_a_start_slower_than_ten_seconds_is_waited_for(tmp_path):
    exe = _fake(tmp_path, SLOW.format(py=sys.executable, delay=12))
    b = B.Browser(endpoint=cdp_port.endpoint(), chromium=exe)

    async def go():
        try:
            await b.start()
        except B.BrowserError as e:
            return str(e)
        except Exception as e:      # the fake has no tab to open: past the wait
            return "past the wait: " + type(e).__name__
        finally:
            if b._proc and b._proc.returncode is None:
                b._proc.kill()
        return "started"
    got = asyncio.run(go())
    assert "did not start" not in got and "exited" not in got, got


def test_a_chromium_that_exits_is_reported_at_once(tmp_path):
    exe = _fake(tmp_path, "#!/bin/sh\nexit 3\n")
    b = B.Browser(endpoint=cdp_port.endpoint(), chromium=exe)
    t0 = time.monotonic()

    async def go():
        try:
            await b.start()
        except B.BrowserError as e:
            return str(e)
        return "started"
    got = asyncio.run(go())
    assert "exited while starting (exit 3)" in got, got
    assert time.monotonic() - t0 < 8, "it waited for a process that was gone"
