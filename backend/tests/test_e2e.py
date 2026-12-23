"""End-to-end: real polling loop against a mock Telegram Bot API + mock LLM."""

import asyncio
import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from stick.agent import Stick
from stick.config import Config, Provider
from stick.llm import LLM
from stick.store import Store
from stick.telegram import Telegram

from test_core import MockLLMServer  # noqa


class MockTelegramServer:
    def __init__(self, inbox):
        self.inbox = list(inbox)     # queued user texts
        self.sent = []
        self._lock = threading.Lock()

        outer = self

        class H(BaseHTTPRequestHandler):
            def _reply(self, result):
                data = json.dumps({"ok": True, "result": result}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                raw = self.rfile.read(n)
                method = self.path.split("/")[-1]
                if method == "getUpdates":
                    with outer._lock:
                        if outer.inbox:
                            text = outer.inbox.pop(0)
                            return self._reply([{
                                "update_id": 1000 + len(outer.sent),
                                "message": {"message_id": 7,
                                            "from": {"id": 42},
                                            "chat": {"id": 42},
                                            "text": text}}])
                        self._reply([])
                        return
                if method == "sendMessage":
                    body = json.loads(raw or b"{}")
                    outer.sent.append(("text", body.get("text", "")))
                    return self._reply({"message_id": 1})
                if method == "sendDocument":
                    outer.sent.append(("doc", b"<multipart>"))
                    return self._reply({"message_id": 2})
                if method == "sendChatAction":
                    return self._reply(True)
                self._reply({})

            def log_message(self, *a):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        self.httpd.shutdown()


def test_full_loop(tmp_path, monkeypatch):
    import stick.telegram as tgmod
    llm_srv = MockLLMServer([
        {"content": "Hey. What do you need?"},   # reply to "hi"
    ])
    tg_srv = MockTelegramServer(["hi"])
    monkeypatch.setattr(tgmod, "API", f"http://127.0.0.1:{tg_srv.port}")

    import os
    os.environ["K1"] = "x"
    os.environ["TG"] = "x"
    # THE SWITCH IS WHAT STARTS A POLLER (issue #295): these cases drive the
    # real long poll against a fake Telegram, so the box has to be one with
    # Telegram on - before the guard they passed on a config whose switch was
    # off, which is the bug the guard closes.
    cfg = Config(telegram_token_env="TG", allowed_users=[42], telegram_on=True,
                 providers=[Provider(name="p1", base_url=llm_srv.url,
                                     api_key_env="K1", model="m")],
                 data_dir=str(tmp_path), reminder_poll=1,
                 burst_debounce=0.2, chain_hold=0.1)
    app = Stick(cfg, Store(cfg.data_dir), LLM(cfg),
               Telegram("x", [42]))

    async def go():
        runner = asyncio.create_task(app.run_forever())
        for _ in range(200):
            if any(k == "text" and "Hey" in b for k, b in tg_srv.sent):
                break
            await asyncio.sleep(0.05)
        else:
            raise AssertionError(f"no reply seen: {tg_srv.sent}")
        app._stopping = True
        runner.cancel()

    asyncio.run(asyncio.wait_for(go(), timeout=30))
    assert ("text", "Hey. What do you need?") in tg_srv.sent
    llm_srv.stop()
    tg_srv.stop()


def test_delegate_worker_file_delivery(tmp_path, monkeypatch):
    """Smoke: one owner message travels the whole core - poll, front turn,
    delegate, worker, PDF build, delivery - against mock servers. Must stay
    under a minute so CI can run it on every push."""
    import stick.telegram as tgmod
    llm_srv = MockLLMServer([
        {"tool_calls": [("delegate_task", {"title": "Goa trip PDF",
                                           "brief": "3-day Goa trip plan"})]},
        {"content": "On it."},
        {"tool_calls": [("pdf", {"kind": "prose", "title": "Goa Trip",
                                 "body": "Day 1: Baga. Day 2: Fort Aguada.",
                                 "filename": "goa-trip.pdf"})]},
        {"tool_calls": [("shell", {"command": "python3 -m pytest -q"})]},
        {"content": "Your 3-day Goa plan: Baga on day 1, Fort Aguada on day 2."},
    ])
    # "plan ..." fast-delegates in code now and the worker would eat the
    # scripted front entries; the e2e smoke keeps the scripted path
    tg_srv = MockTelegramServer(["i want my goa trip as a pdf"])
    monkeypatch.setattr(tgmod, "API", f"http://127.0.0.1:{tg_srv.port}")

    import os
    os.environ["K1"] = "x"
    os.environ["TG"] = "x"
    # THE SWITCH IS WHAT STARTS A POLLER (issue #295): these cases drive the
    # real long poll against a fake Telegram, so the box has to be one with
    # Telegram on - before the guard they passed on a config whose switch was
    # off, which is the bug the guard closes.
    cfg = Config(telegram_token_env="TG", allowed_users=[42], telegram_on=True,
                 providers=[Provider(name="p1", base_url=llm_srv.url,
                                     api_key_env="K1", model="m")],
                 data_dir=str(tmp_path), reminder_poll=1, auto_memory=False,
                 heartbeat_minutes=0, burst_debounce=0.2, chain_hold=0.1)
    app = Stick(cfg, Store(cfg.data_dir), LLM(cfg),
               Telegram("x", [42]))

    def _goa_rows():
        return [r for r in app.store.files_sent(limit=50)
                if str(r["path"]).endswith("goa-trip.pdf")]

    async def go():
        runner = asyncio.create_task(app.run_forever())
        try:
            for _ in range(600):
                kinds = [k for k, _ in tg_srv.sent]
                # THE ROW IS WAITED FOR TOO (12-19). The mock server counts the
                # document when the request ARRIVES; the product writes its row
                # only after the transport ANSWERED, which is right (a refused
                # file has no row). Stopping on the first sight of the doc read
                # the table in between, and on a loaded box that was "no row"
                # a few runs in a hundred - the drive measuring its own timing.
                if "doc" in kinds and _goa_rows() and any(
                        "Baga on day 1, Fort Aguada on day 2" in b
                        for k, b in tg_srv.sent if k == "text"):
                    return
                await asyncio.sleep(0.05)
            raise AssertionError(f"chain did not finish: {tg_srv.sent}")
        finally:
            app._stopping = True
            runner.cancel()

    asyncio.run(asyncio.wait_for(go(), timeout=45))
    kinds = [k for k, _ in tg_srv.sent]
    assert kinds.count("doc") == 1                      # the PDF arrived
    # AND THE RECORD AGREES WITH THE CHAT (main 12-18). One doc, one row: the
    # same file used to go out twice - once relayed from the worker's own
    # send_document, once from the delivery of the task's files - whenever the
    # delivery's attach ran after the result landed. That is why this test
    # failed one run in two. Asserting the row as well as the count means a
    # future path that sends without recording, or records without sending,
    # fails here rather than looking like flakiness.
    _rows = _goa_rows()
    assert len(_rows) == 1, [dict(r) for r in _rows]
    texts = [b for k, b in tg_srv.sent if k == "text"]
    # the front acks a delegation by reaction, so the visible trail is the
    # worker's progress and the final report
    assert any("Baga on day 1, Fort Aguada on day 2" in t for t in texts)
    assert not any(t.strip() == "Goa trip PDF, done." for t in texts)
    row = [t for t in app.store.tasks(5)
           if t["title"] == "Goa trip PDF"][0]
    assert row["status"] == "done"                      # task closed clean
    llm_srv.stop()
    tg_srv.stop()


def test_app_api_opens_before_boot_recovery(tmp_path):
    """A slow or stuck boot recovery / queued-turn replay must not keep
    the app API from opening."""
    import os
    from stick.appapi import AppAPI
    os.environ["K1"] = "x"
    os.environ["TG"] = "x"
    # THE SWITCH IS WHAT STARTS A POLLER (issue #295): these cases drive the
    # real long poll against a fake Telegram, so the box has to be one with
    # Telegram on - before the guard they passed on a config whose switch was
    # off, which is the bug the guard closes.
    cfg = Config(telegram_token_env="TG", allowed_users=[42], telegram_on=True,
                 providers=[Provider(name="p1", base_url="http://127.0.0.1:9",
                                     api_key_env="K1", model="m")],
                 data_dir=str(tmp_path), reminder_poll=1,
                 burst_debounce=0.2, chain_hold=0.1)
    st = Store(cfg.data_dir)
    app = Stick(cfg, st, LLM(cfg), Telegram("x", [42]))
    api = AppAPI(st, str(tmp_path), token="tok", port=0,
                 on_message=lambda item: None)
    app.appapi = api

    async def stuck():
        await asyncio.sleep(60)
    app._boot_recovery = stuck

    async def go():
        runner = asyncio.create_task(app.run_forever())
        for _ in range(100):
            if api.port:
                break
            await asyncio.sleep(0.05)
        assert api.port
        r, w = await asyncio.open_connection("127.0.0.1", api.port)
        w.write(b"GET /v1/health HTTP/1.1\r\nHost: x\r\n"
                b"Authorization: Bearer tok\r\n\r\n")
        await w.drain()
        data = await asyncio.wait_for(r.read(200), 5)
        assert b"200" in data.split(b"\r\n")[0]
        w.close()
        runner.cancel()
        await asyncio.gather(runner, return_exceptions=True)
        await api.stop()

    asyncio.run(asyncio.wait_for(go(), timeout=30))
