"""A deadline that expired says so, and does not blame only the far side.

Row 5 of the sentence inventory. Both web fetch paths said the host was
"unreachable or too slow", which offers two causes on the other end and
leaves out the one we can actually see from here: our own deadline expiring
first. The fact is that nothing came back in time; the rest is a
possibility, and it has to include ours.
"""

import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from solus import tools, webread
from test_core import make_app, run


def test_the_web_fetch_deadline_names_our_own_deadline_too(tmp_path,
                                                           monkeypatch):
    app, srv = make_app(tmp_path, {"front": [{"content": "x"}]})

    async def hang(url, timeout=15):
        await asyncio.sleep(30)

    monkeypatch.setattr(tools, "_get_with_retry", hang)
    monkeypatch.setattr(tools, "_FETCH_DEADLINE", 0.2)
    ctx = tools.ToolContext(app.cfg, app.store)
    try:
        out = run(tools.run_tool("web_fetch", {"url": "http://10.255.255.1/x"},
                                 ctx, app=app))
    finally:
        srv.stop()
    assert "did not answer within" in out
    # the far side is a possibility, not the verdict
    assert "my own deadline" in out, out
    assert "the host is unreachable or too slow" not in out, out


def test_read_page_s_deadline_names_our_own_deadline_too(monkeypatch):
    async def hang(url, timeout=15):
        await asyncio.sleep(30)

    monkeypatch.setattr(webread, "_get", hang)
    monkeypatch.setattr(webread, "FETCH_DEADLINE", 0.05)

    # THE ADDRESS RULE ANSWERS FIRST (12-17): read_page checks egress before
    # it fetches, and 10.255.255.1 is a private address, so the call never
    # reached the patched _get and the reason was the policy's, not ours.
    # This test is about the deadline sentence, so the address is declared -
    # the way a caller declares one it means to reach.
    async def allow(url):
        return ""
    monkeypatch.setattr(webread.egress, "acheck", allow)
    page = run(webread.read_page("http://10.255.255.1/x"))
    assert page.text == ""
    assert "did not answer within" in page.reason
    assert "my own deadline" in page.reason, page.reason
    assert "unreachable or too slow)" not in page.reason, page.reason
