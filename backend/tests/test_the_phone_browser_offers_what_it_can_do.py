"""B05: the phone's in-app browser is never offered what it cannot do.

The app WebView has no tabs, no file upload and no download list
(browser._APP_UNSUPPORTED). On older builds the front turn on the phone still
called browser_tabs and got an error back. Main hides the three: register()
builds the host's tool list with tools(app_only=True) when the app bridge is
the backend, and both doors judge a call by that list. Only the bare helper was
pinned (test_browser.py::test_app_only_tools_hide_tabs_and_uploads); with the
wiring in register() removed, nothing went red. These tests pin the wiring and
what the model gets back, on the front and in a worker, with the app host
configured the way the Android app configures it (PythonHost.kt writes
services.browser_bridge and leaves browser_backend at auto).
"""
import asyncio
import json
import pathlib

from solus import browser as B, tools
from test_browser import FakeBridge
from test_core import make_app, run

HIDDEN = set(B._APP_UNSUPPORTED)
ASK = ("Open https://quotes.toscrape.com/js/ , tell me the first quote, then "
       "click Next and tell me the first quote on page 2.")


def _names(tool_list):
    return {t["function"]["name"] for t in tool_list}


def test_the_phone_host_is_offered_no_tabs_uploads_or_downloads():
    class Cfg:
        browser_backend = "auto"              # what the app leaves it at
        browser_bridge = "127.0.0.1:7789"     # what PythonHost.kt writes
        data_dir = "/tmp/x"

    class Phone:
        cfg = Cfg()
    phone = Phone()
    B.register(phone)
    assert phone.browser.mode == "app"
    offered = _names(phone.browser_tools)
    assert not offered & HIDDEN, offered & HIDDEN
    assert {"browser_open", "browser_click", "browser_state"} <= offered

    class CdpCfg(Cfg):
        browser_backend = "cdp"
        browser_bridge = ""

    class Box:
        cfg = CdpCfg()
    box = Box()
    B.register(box)
    assert HIDDEN <= _names(box.browser_tools)     # Chromium keeps them


def test_a_phone_page_turn_never_shows_them_and_refuses_a_call(tmp_path):
    async def go():
        fb = FakeBridge()
        await fb.start()
        app, srv = make_app(tmp_path, {
            "front": [{"tool_calls": [("browser_tabs", {"action": "list"})]},
                      {"tool_calls": [("browser_state", {})]},
                      {"content": "The first quote is about the world."}],
            "worker": []})
        (tmp_path / "arc_token").write_text("tok")
        app.cfg.data_dir = str(tmp_path)
        app.cfg.browser_bridge = f"127.0.0.1:{fb.port}"
        B.register(app)
        app._delegated_this_turn = app._seen_this_turn = False
        app._current_msg_id = None
        try:
            out = await app._front_loop(ASK, False)
        finally:
            srv.stop()
            await fb.stop()
        return out, srv.requests, fb.calls
    out, requests, calls = run(go())
    for r in requests:
        sent = _names(r.get("tools") or [])
        assert "browser_open" in sent                  # it is a page turn
        assert not sent & HIDDEN, sent & HIDDEN
    results = [m["content"] for m in requests[-1]["messages"]
               if m.get("role") == "tool"]
    assert "browser_tabs" in results[0] and "nothing ran" in results[0]
    assert any("quotes.toscrape.com" in r for r in results[1:])  # still works
    assert all(m in ("open", "eval", "wait", "click", "type")
               for m, _p in calls), calls
    assert "first quote" in out


def test_a_phone_worker_is_not_given_them_and_cannot_call_them(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.cfg.browser_bridge = "127.0.0.1:1"
    B.register(app)
    app._extra_tools = [t for t in app._extra_tools
                        if not t["function"]["name"].startswith("browser_")] \
        + app.browser_tools
    ctx = tools.ToolContext(app.cfg, app.store)
    ctx.is_worker = True
    ctx.offered = _names(tools.filter_tools(
        tools.worker_catalog(ctx, app._extra_tools), ctx))
    assert "browser_open" in ctx.offered and not ctx.offered & HIDDEN
    reached = []

    async def page(name, args, out_dir="."):
        reached.append(name)
        return "ran"
    app.browser_run = page

    async def go():
        outs = {}
        for name in sorted(HIDDEN):
            outs[name] = await app._worker_tool_inner(
                {"function": {"name": name, "arguments": json.dumps(
                    {"path": "a.txt"} if name == "browser_upload" else {})}},
                ctx, 7)
        return outs
    outs = run(go())
    srv.stop()
    for name, out in outs.items():
        assert out.startswith("error:") and "nothing ran" in out, (name, out)
    assert reached == []
