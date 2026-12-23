"""Phone tools never fail silently or wrongly: app-level failures, empty
results and bad arguments all come back as explicit "error: ..." strings."""

import asyncio
import json

from stick.phone import PhoneTools


def run(c):
    return asyncio.run(c)


TREE = {"nodes": [
    {"class": "android.widget.Button", "text": "Send", "clickable": True,
     "bounds": [800, 1800, 1000, 1900]},
]}


class FakeApp:
    """App socket whose per-method results can be rigged."""

    def __init__(self, results=None):
        self.results = results or {}
        self.calls = []
        self.srv = None

    async def _h(self, rd, wr):
        req = json.loads(await rd.readline())
        self.calls.append((req["method"], req["params"]))
        res = self.results.get(req["method"], "done")
        out = {"id": req["id"], "ok": True, "result": res}
        wr.write((json.dumps(out) + "\n").encode())
        await wr.drain()
        wr.close()

    async def start(self):
        self.srv = await asyncio.start_server(self._h, "127.0.0.1", 0)
        return self.srv.sockets[0].getsockname()[1]


def with_app(coro_fn, results=None):
    async def main():
        app = FakeApp(results)
        port = await app.start()
        pt = PhoneTools(token_file="", port=port)
        try:
            return await coro_fn(pt, app)
        finally:
            app.srv.close()
    return run(main())


def test_ping_null_result_is_an_error():
    async def go(pt, app):
        out = await pt.call("phone_ping")
        assert out.startswith("error:"), out
    with_app(go, {"ping": None})


def test_tree_null_result_is_an_error_not_a_crash():
    async def go(pt, app):
        out = await pt.call("phone_tree")
        assert out.startswith("error:"), out
        assert "tree" in out
    with_app(go, {"tree": None})
    with_app(go, {"tree": "garbage"})


def test_screenshot_empty_result_is_an_error():
    async def go(pt, app):
        out = await pt.call("phone_screenshot")
        assert out.startswith("error:"), out
    with_app(go, {"screenshot": None})
    with_app(go, {"screenshot": ""})


def test_launch_app_level_failure_is_reported():
    async def go(pt, app):
        out = await pt.call("phone_launch", {"package": "com.fake.app"})
        assert out.startswith("error:"), out
        assert "not installed" in out
    with_app(go, {"launch": {"success": False, "error": "not installed"}})


def test_swipe_and_global_failures_are_reported():
    async def go(pt, app):
        out = await pt.call("phone_swipe",
                            {"x1": 1, "y1": 2, "x2": 3, "y2": 4})
        assert out.startswith("error:"), out
        out = await pt.call("phone_global", {"action": "back"})
        assert out.startswith("error:"), out
        assert "did back" not in out
    with_app(go, {"swipe": {"success": False, "error": "input rejected"},
                  "global": {"ok": False}})


def test_bad_arguments_are_explicit_errors_not_exceptions():
    async def go(pt, app):
        out = await pt.call("phone_swipe", {"x1": 1, "y1": "a", "x2": 3})
        assert out.startswith("error:"), out
        assert "KeyError" not in out and "ValueError" not in out
        out = await pt.call("phone_tap", {"x": "no", "y": 5})
        assert out.startswith("error:"), out
        assert "ValueError" not in out
        out = await pt.call("phone_text", {"text": ""})
        assert out.startswith("error:"), out
        # none of the bad calls reached the phone
        assert all(m not in ("swipe", "tap", "text") for m, _ in app.calls)
    with_app(go)


def test_text_result_failure_is_reported():
    async def go(pt, app):
        out = await pt.call("phone_text", {"text": "hello"})
        assert out.startswith("error:"), out
    with_app(go, {"text": {"success": False, "error": "no field focused"}})


def test_healthy_results_still_pass_through():
    async def go(pt, app):
        assert await pt.call("phone_ping") == "ok"
        assert await pt.call("phone_swipe",
                             {"x1": 1, "y1": 2, "x2": 3, "y2": 4}) == "swiped"
        assert await pt.call("phone_global", {"action": "back"}) == "did back"
        out = await pt.call("phone_launch", {"package": "com.fake.app"})
        assert out == "launch com.fake.app"
        out = await pt.call("phone_text", {"text": "hi"})
        assert out == "typed 2 chars"
    with_app(go, {"tree": TREE})
