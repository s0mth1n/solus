"""Fixtures for scenarios: a real app on a temp dir, a scripted model, a
real HTTP app API on loopback, and a fake phone."""
import asyncio
import json
import os
import sys
import tempfile
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (_ROOT, os.path.join(_ROOT, "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from stick import appapi, mirror  # noqa: E402
from test_appapi import req  # noqa: E402
from test_core import make_app  # noqa: E402


class Skip(Exception):
    """Raised by a scenario that cannot run on this build."""


class Env:
    def __init__(self):
        self.tmp = tempfile.mkdtemp(prefix="solus-eval-")
        self.app = None
        self.srv = None
        self.api = None

    def build(self, script):
        """A real app whose model is the scripted mock, with the HTTP app
        API attached like production (events, approvals, history)."""
        self.app, self.srv = make_app(self.tmp, script)
        self.app.cfg.app_port = 0
        self.api = appapi.register(self.app)
        self.app.appapi = self.api
        self.app.tg = mirror.MirrorTG(self.app.tg, self.api)
        self.app.app_approval = self.app._app_approval
        self.api.on_approval = self.app._app_approval
        self.api.reply_meta = self.app._reply_meta
        return self.app

    def phone(self, labels, pace_gap=0):
        """Switch the phone tools on like production does (approval gate
        wired to the app) and put a fake device behind them."""
        from stick import phone as phone_mod
        self.app.approve = self.app._phone_approve
        pt = phone_mod.register(self.app)
        pt.pace_gap = pace_gap
        pt.sock = FakePhoneSock(labels)
        return pt

    async def worker_tool(self, name, args, task_id=1):
        """Run one tool through the real worker dispatch (the same path a
        model's tool call takes), returning its text."""
        from stick import tools as T
        ctx = getattr(self, "_ctx", None)
        if ctx is None:
            ctx = self._ctx = T.ToolContext(self.app.cfg, self.app.store)
        call = {"id": "c", "function": {"name": name,
                                        "arguments": json.dumps(args)}}
        return await self.app._worker_tool_inner(call, ctx, task_id)

    def approvals(self):
        return [e for e in self.events() if e["type"] == "approval"]

    async def start(self):
        await self.api.start()

    async def call(self, method, path, body=None):
        status, raw = await req(self.api, method, path, body,
                                token=self.api.token)
        try:
            return status, json.loads(raw or b"{}")
        except ValueError:
            return status, {"raw": raw.decode("utf-8", "replace")}

    def events(self, since=0):
        return self.api.events_since(since)

    async def wait_for(self, pred, what, timeout=20.0):
        end = time.time() + timeout
        while time.time() < end:
            got = pred()
            if got:
                return got
            await asyncio.sleep(0.05)
        raise AssertionError(f"timed out waiting for {what}")

    async def close(self):
        for u in getattr(self, "_undo", []):
            u()
        try:
            if self.api is not None:
                await self.api.stop()
        finally:
            if self.srv is not None:
                self.srv.stop()


class FakePhoneSock:
    """Stands in for the accessibility bridge: a screen of buttons, and a
    record of every tap and typed text that reached the 'device'."""

    def __init__(self, labels):
        self.taps, self.texts = [], []
        self.nodes = []
        for i, t in enumerate(labels):
            n = {"class": "Button", "clickable": True,
                 "bounds": [0, 100 * i, 400, 100 * i + 90]}
            n.update(t if isinstance(t, dict) else {"text": t})
            self.nodes.append(n)

    async def call(self, method, params=None):
        if method == "locked":
            return {"locked": False}
        if method == "tree":
            return {"nodes": self.nodes}
        if method == "tap":
            self.taps.append(params)
        if method == "text":
            self.texts.append(params)
        return {"ok": True}
