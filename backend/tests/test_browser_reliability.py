"""browser_* failure results are explicit errors: every failure string
starts with "error:" so the agent loop's failure detection (which keys on
that prefix) never reads a failed click/type/wait as a success."""

import pytest

from stick import browser as B


def run(c):
    import asyncio
    return asyncio.run(c)


class StubBrowser:
    """Browser-shaped stub: rig return values, record calls."""

    def __init__(self):
        self.click_ok = True
        self.type_ok = True
        self.fill_res = []
        self.wait_ok = True
        self.upload_ok = True
        self.goto_error = None
        self.calls = []

    async def goto(self, url):
        if self.goto_error:
            raise self.goto_error
        return {"url": url, "title": "t"}

    async def info(self):
        return {"url": "https://x/", "title": "t"}

    async def text(self, limit=8000):
        return "page text"

    async def dismiss(self):
        return []

    async def click(self, selector="", text=""):
        self.calls.append(("click", selector, text))
        return self.click_ok

    async def type(self, selector, value, submit=False):
        return self.type_ok

    async def fill(self, fields, submit=False):
        return self.fill_res

    async def wait_for(self, selector="", text="", gone=False, seconds=10):
        self.calls.append(("wait_for", seconds))
        return self.wait_ok

    async def upload(self, selector, path):
        return self.upload_ok


def test_click_failures_are_errors():
    b = StubBrowser()
    b.click_ok = False
    out = run(B.run("browser_click", {"text": "Buy"}, b))
    assert out.startswith("error:") and "Nothing matched" in out
    # the stale-ref case names the recovery
    out = run(B.run("browser_click", {"id": 7}, b))
    assert out.startswith("error:") and "browser_state" in out


def test_type_and_missing_args_are_errors():
    b = StubBrowser()
    b.type_ok = False
    out = run(B.run("browser_type", {"selector": "#a", "value": "x"}, b))
    assert out.startswith("error:")
    out = run(B.run("browser_type", {"selector": "#a"}, b))
    assert out.startswith("error: Missing argument")
    out = run(B.run("browser_fill", {}, b))
    assert out.startswith("error:")


def test_fill_all_failed_is_an_error_but_partial_is_not():
    b = StubBrowser()
    b.fill_res = [{"k": "#a", "ok": False, "why": "no field"},
                  {"k": "#b", "ok": False, "why": "no field"}]
    out = run(B.run("browser_fill", {"fields": [{"id": 1}, {"id": 2}]}, b))
    assert out.startswith("error:") and out.count("FAILED") == 2
    b.fill_res = [{"k": "#a", "ok": True}, {"k": "#b", "ok": False}]
    out = run(B.run("browser_fill", {"fields": [{"id": 1}, {"id": 2}]}, b))
    assert not out.startswith("error:") and "FAILED #b" in out


def test_wait_timeout_and_bad_seconds_are_errors():
    b = StubBrowser()
    b.wait_ok = False
    out = run(B.run("browser_wait", {"selector": "#x", "seconds": 1}, b))
    assert out.startswith("error: Timed out")
    # a garbage seconds value is explicit, never a ValueError crash
    out = run(B.run("browser_wait", {"selector": "#x", "seconds": "abc"}, b))
    assert out.startswith("error:") and "numeric" in out
    assert ("wait_for", 1) in b.calls and len(b.calls) == 1  # 2nd never ran


def test_upload_and_unknown_tool_are_errors():
    b = StubBrowser()
    b.upload_ok = False
    out = run(B.run("browser_upload", {"selector": "#u", "path": "f.pdf"}, b))
    assert out.startswith("error:")
    out = run(B.run("browser_nope", {}, b))
    assert out.startswith("error:")


def test_browser_exceptions_come_back_as_errors():
    b = StubBrowser()
    b.goto_error = B.BrowserError("navigation failed: ERR_NAME_NOT_RESOLVED")
    out = run(B.run("browser_open", {"url": "https://x/"}, b))
    assert out.startswith("error:") and "ERR_NAME_NOT_RESOLVED" in out
    b.goto_error = ValueError("weird")
    out = run(B.run("browser_open", {"url": "https://x/"}, b))
    assert out.startswith("error:") and "ValueError" in out


def test_worker_failure_detection_catches_every_failure():
    """The worker loop counts out.startswith('error') as a failure: every
    browser failure string must trip it."""
    b = StubBrowser()
    b.click_ok = b.type_ok = b.wait_ok = b.upload_ok = False
    b.fill_res = [{"k": "#a", "ok": False}]
    b.goto_error = B.BrowserError("down")
    outs = [
        run(B.run("browser_click", {"text": "x"}, b)),
        run(B.run("browser_type", {"selector": "#a", "value": "x"}, b)),
        run(B.run("browser_fill", {"fields": [{"id": 1}]}, b)),
        run(B.run("browser_wait", {"seconds": 1}, b)),
        run(B.run("browser_upload", {"path": "f"}, b)),
        run(B.run("browser_open", {"url": "https://x/"}, b)),
    ]
    assert all(o.startswith("error") for o in outs), outs
