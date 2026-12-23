"""Worker budgets: a hard per-task time and step budget, and a partial
report is always delivered when a budget hits - never silence."""

import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from test_core import MockLLMServer, make_app, run

import stick.agent as agent_mod


class HangLLM:
    """Server that accepts the request and never answers in time."""

    def __init__(self):
        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                self.rfile.read(n)
                time.sleep(30)

            def log_message(self, *a):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        self.httpd.shutdown()


def _drain_until(app, pred, ticks=400):
    async def go():
        delivery = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "dig into this topic", "message_id": 1})
            for _ in range(ticks):
                if pred():
                    return
                await asyncio.sleep(0.05)
            raise AssertionError(f"no delivery: {app.tg.sent}")
        finally:
            delivery.cancel()

    return go()


def test_step_cap_delivers_partial_report(tmp_path):
    """Worker burns its step budget on tool calls: the forced final report
    still reaches the owner."""
    script = [
        {"tool_calls": [("delegate_task", {"title": "t", "brief": "b"})]},
        {"content": "On it."},
    ]
    for i in range(3):
        script.append({"tool_calls": [("web_search", {"query": f"q{i}"})]})
    script.append({"content": "Found 2 of 5 prices so far; the rest is unverified."})
    app, srv = make_app(tmp_path, script)
    app.cfg.worker_max_steps = 3
    from stick import tools as _tools
    _tools._IMPLS["web_search"] = lambda a, c, ap: "no results"

    run(asyncio.wait_for(_drain_until(
        app, lambda: any("found 2 of 5" in b.lower()
                         for k, b in app.tg.sent if k == "text")),
        timeout=60))
    srv.stop()
    rows = [r for r in app.store.tasks(10) if r["title"] == "t"]
    assert rows and rows[0]["status"] == "failed"   # no file, out of steps


def test_time_cap_delivers_partial_report(tmp_path):
    """Time budget already spent when the worker starts: it goes straight
    to the forced final report instead of silently dying."""
    script = [
        {"tool_calls": [("delegate_task", {"title": "t", "brief": "b"})]},
        {"content": "On it."},
        {"content": "TIME PARTIAL: gathered the specs, not the prices."},
    ]
    app, srv = make_app(tmp_path, script)
    app.cfg.worker_timeout = 0        # deadline is already in the past

    run(asyncio.wait_for(_drain_until(
        app, lambda: any("TIME PARTIAL" in b
                         for k, b in app.tg.sent if k == "text")),
        timeout=60))
    srv.stop()
    rows = [r for r in app.store.tasks(10) if r["title"] == "t"]
    assert rows and rows[0]["status"] == "failed"


def test_hard_time_backstop_still_answers(tmp_path):
    """A wedged provider call cannot hang a task forever: the outer cap
    stops it and tells the owner."""
    hang = HangLLM()
    from stick.config import Provider
    import os
    from test_core import make_cfg
    from stick.agent import Stick
    from stick.llm import LLM
    from stick.store import Store
    from test_core import FakeTG
    os.environ["K1"] = "test"
    cfg = make_cfg(tmp_path, [Provider(name="p1", base_url=hang.url,
                                       api_key_env="K1", model="m1")])
    cfg.require_search = False
    cfg.worker_timeout = 1
    app = Stick(cfg, Store(cfg.data_dir), LLM(cfg), FakeTG())
    old_grace = agent_mod._TIMEOUT_GRACE
    agent_mod._TIMEOUT_GRACE = 0.5

    # start a worker directly: the front's scripted path cannot run
    # against a server that never answers
    async def go():
        delivery = asyncio.create_task(app._delivery_loop())
        try:
            tid = app.store.task_create("t", "b")
            app.workers[tid] = asyncio.create_task(app._worker(tid, "t", "b"))
            for _ in range(200):
                if any(k == "text" and "cap" in b for k, b in app.tg.sent):
                    return
                await asyncio.sleep(0.05)
            raise AssertionError(f"no timeout message: {app.tg.sent}")
        finally:
            delivery.cancel()
            agent_mod._TIMEOUT_GRACE = old_grace

    run(asyncio.wait_for(go(), timeout=60))
    hang.stop()
