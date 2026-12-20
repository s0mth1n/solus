"""browser_back: the back button as a tool, behind the same address checks as
browser_open (12-19).

B13 on the phone: "then go back to page 1" ran no step, and a model that
reached for browser_back got refused because no such tool existed. Going back
is a navigation, so it is checked like one: the earlier entry before the
browser goes there, the landing after.
"""
import asyncio
import json

import pytest

from solus import browser as B
from test_browser import FakeBridge, with_app

PUB1 = "https://93.184.216.34/page1"
PUB2 = "https://93.184.216.34/page2"
PRIVATE = "http://127.0.0.1/admin"


def test_the_tool_is_offered_on_both_backends():
    for app_only in (False, True):
        names = [t["function"]["name"] for t in B.tools(app_only=app_only)]
        assert "browser_back" in names, app_only


class HistoryBridge(FakeBridge):
    """The WebView fake with a history: open pushes, history.back() pops."""

    def __init__(self):
        super().__init__()
        self.hist = []

    def _do(self, m, p):
        if m == "open":
            res = super()._do(m, p)
            self.page["t"] = "Title of " + self.page["u"]
            self.page["x"] = "Body of " + self.page["u"]
            self.hist.append(dict(self.page))
            return {**res, "title": self.page["t"], "text": self.page["x"]}
        if m == "eval" and "history.back" in p["js"]:
            if len(self.hist) > 1:
                self.hist.pop()
                self.page.update(self.hist[-1])
            return {"value": True}
        return super()._do(m, p)


def _with_history(fn):
    async def inner():
        fb = HistoryBridge()
        await fb.start()
        import os
        import tempfile
        d = tempfile.mkdtemp()
        tf = os.path.join(d, "arc_token")
        with open(tf, "w") as f:
            f.write("tok")
        ab = B.AppBrowser(port=fb.port, token_file=tf)
        try:
            return await fn(fb, ab)
        finally:
            await fb.stop()
    return asyncio.run(inner())


def test_back_in_the_app_browser_returns_the_earlier_page():
    async def go(fb, ab):
        await B.run("browser_open", {"url": PUB1}, ab)
        await B.run("browser_open", {"url": PUB2}, ab)
        out = await B.run("browser_back", {}, ab)
        return out
    out = _with_history(go)
    assert not out.startswith("error"), out
    assert "Body of " + PUB1 in out


def test_back_with_no_earlier_page_says_so():
    async def go(fb, ab):
        await B.run("browser_open", {"url": PUB1}, ab)
        return await B.run("browser_back", {}, ab)
    out = _with_history(go)
    assert out.startswith("error: there is no earlier page"), out


class _FakeCDP:
    def __init__(self, entries, idx):
        self.entries, self.idx = entries, idx
        self.calls = []
        self.href = entries[idx]["url"]

    async def call(self, method, params=None, timeout=15):
        self.calls.append(method)
        if method == "Page.getNavigationHistory":
            return {"currentIndex": self.idx, "entries": self.entries}
        if method == "Page.navigateToHistoryEntry":
            e = next(x for x in self.entries if x["id"] == params["entryId"])
            self.href = e["url"]
            return {}
        if method == "Runtime.evaluate":
            v = self.href if "location.href" in params["expression"] else "T"
            return {"result": {"value": v}}
        return {}

    def expect(self, event):
        # THE RUNNING LOOP, NOT THE AMBIENT ONE (12-19). get_event_loop()
        # borrows the process's loop, which asyncio.run() leaves as None when
        # it exits on 3.10: this passed alone and failed when a file that used
        # asyncio.run ran first, and tests/test_no_test_grabs_the_ambient_loop
        # names this line. expect() is only ever called from the CDP client's
        # coroutines, so there is a running loop to ask for.
        f = asyncio.get_running_loop().create_future()
        f.set_result({})
        return f


def _cdp_browser(fake):
    br = B.Browser(endpoint="ws://unused", autolaunch=False)
    br._cdp = fake

    async def _start():
        return None
    br.start = _start
    return br


def test_back_over_cdp_goes_to_the_previous_entry():
    fake = _FakeCDP([{"id": 1, "url": PUB1}, {"id": 2, "url": PUB2}], 1)
    info = asyncio.run(_cdp_browser(fake).back())
    assert info["url"] == PUB1
    assert "Page.navigateToHistoryEntry" in fake.calls


def test_back_over_cdp_never_reaches_an_address_open_would_refuse():
    fake = _FakeCDP([{"id": 1, "url": PRIVATE}, {"id": 2, "url": PUB2}], 1)
    with pytest.raises(B.BrowserError):
        asyncio.run(_cdp_browser(fake).back())
    assert "Page.navigateToHistoryEntry" not in fake.calls


def test_back_over_cdp_at_the_first_entry_is_none():
    fake = _FakeCDP([{"id": 1, "url": PUB1}], 0)
    assert asyncio.run(_cdp_browser(fake).back()) is None
