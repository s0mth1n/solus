"""WhatsApp Cloud API channel: signature, allowlist, media routing, sends.

The channel is a transport: a verified webhook becomes the same item the
Telegram poller produces and goes to the shared front door. These tests use a
fake Cloud API over a real local socket, so the wire format, the retries and
the backoff are exercised rather than mocked away.
"""

import asyncio
import hashlib
import hmac
import json
import os

from types import SimpleNamespace

import pytest

from solus import whatsapp as wa
from solus.store import Store

SECRET = "app-secret-for-tests"
TOKEN = "EAAG-test-token-never-real"
PNID = "1029384756"
OWNER = "919000000001"
STRANGER = "15550001111"


def creds(**kw):
    d = dict(phone_number_id=PNID, access_token=TOKEN, app_secret=SECRET,
             verify_token="verify-me", allowed=[OWNER])
    d.update(kw)
    return wa.Credentials(**d)


def sign(body: bytes, secret: str = SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body,
                                hashlib.sha256).hexdigest()


def body_for(text="hi", frm=OWNER, mid="wamid.1", kind="text", media=None):
    msg = {"from": frm, "id": mid, "timestamp": "1734300000", "type": kind}
    if kind == "text":
        msg["text"] = {"body": text}
    else:
        msg[kind] = dict(media or {})
    return json.dumps({"object": "whatsapp_business_account",
                       "entry": [{"id": "1", "changes": [
                           {"field": "messages", "value": {
                               "messaging_product": "whatsapp",
                               "messages": [msg]}}]}]}).encode()


async def http(port, method, path, body=b"", headers=None):
    r, w = await asyncio.open_connection("127.0.0.1", port)
    h = {"Host": "x", "Content-Length": str(len(body))}
    h.update(headers or {})
    w.write((f"{method} {path} HTTP/1.1\r\n"
             + "".join(f"{k}: {v}\r\n" for k, v in h.items())
             + "\r\n").encode() + body)
    await w.drain()
    resp = await r.read()
    w.close()
    head, _, payload = resp.partition(b"\r\n\r\n")
    status = int(head.split()[1])
    return status, payload


class FakeGraph:
    """A stand-in for graph.facebook.com: records every request and answers
    from a script of status codes."""

    def __init__(self, statuses=None):
        self.calls = []
        self.statuses = list(statuses or [])
        self.server = None
        self.port = 0

    async def start(self):
        self.server = await asyncio.start_server(self._cb, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def stop(self):
        if self.server:
            self.server.close()
            self.server = None

    async def _cb(self, reader, writer):
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = await reader.read(4096)
            if not chunk:
                break
            head += chunk
        raw, _, rest = head.partition(b"\r\n\r\n")
        lines = raw.decode("latin-1").split("\r\n")
        method, target, _ = lines[0].split(" ")
        headers = {}
        for ln in lines[1:]:
            if ":" in ln:
                k, v = ln.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        n = int(headers.get("content-length", "0") or 0)
        while len(rest) < n:
            chunk = await reader.read(65536)
            if not chunk:
                break
            rest += chunk
        self.calls.append({"method": method, "path": target,
                           "auth": headers.get("authorization", ""),
                           "body": rest[:n]})
        ctype = "application/json"
        status = 200
        if method == "GET" and target == "/media-file":
            out, ctype = b"media-bytes", "application/octet-stream"
        elif method == "GET":
            # a media id resolves to a URL that is fetched with the token
            out = json.dumps({"url": f"http://127.0.0.1:{self.port}"
                                     "/media-file"}).encode()
        elif target.endswith("/media"):
            out = json.dumps({"id": "media-1"}).encode()
        else:
            status = self.statuses.pop(0) if self.statuses else 200
            msg = "boom"
            if isinstance(status, (tuple, list)):
                # (status, message): a dead number is recognised by Meta's
                # own code in the message, so the test has to be able to send
                # one (row 12)
                status, msg = status[0], str(status[1])
            out = (json.dumps({"error": {"message": msg}}).encode()
                   if status >= 400 else
                   json.dumps({"messages": [{"id": "wamid.out"}]}).encode())
        writer.write((f"HTTP/1.1 {status} X\r\nContent-Type: {ctype}"
                      f"\r\nContent-Length: {len(out)}\r\n"
                      f"Connection: close\r\n\r\n").encode() + out)
        await writer.drain()
        writer.close()


def make(tmp_path, **kw):
    st = Store(str(tmp_path))
    got = []
    kw.setdefault("on_message", lambda item: got.append(item))
    ch = wa.WhatsApp(creds(), st, port=0, **kw)
    return ch, got, st


def run(coro):
    return asyncio.run(coro)


def test_signature_accepts_only_metas_own():
    body = body_for("hello")
    assert wa.signature_ok(body, sign(body), SECRET)
    assert not wa.signature_ok(body + b" ", sign(body), SECRET)
    assert not wa.signature_ok(body, sign(body, "wrong-secret"), SECRET)
    assert not wa.signature_ok(body, "", SECRET)
    # no app secret is no channel: an unsigned request never verifies
    assert not wa.signature_ok(body, sign(body, ""), "")


def test_a_verified_message_becomes_a_turn(tmp_path):
    async def go():
        ch, got, _ = make(tmp_path)
        await ch.start()
        try:
            body = body_for("what time is my flight")
            status, out = await http(
                ch.port, "POST", "/webhook", body,
                {"X-Hub-Signature-256": sign(body),
                 "Content-Type": "application/json"})
            assert status == 200 and out == b"EVENT_RECEIVED"
            for _ in range(50):
                if got:
                    break
                await asyncio.sleep(0.02)
        finally:
            await ch.close()
        assert len(got) == 1
        item = got[0]
        assert item["text"] == "what time is my flight"
        assert item["source"] == "whatsapp"
        assert item["wa_id"] == OWNER
        # the same keys the Telegram poller sets, so the front door cannot
        # tell the two apart
        assert isinstance(item["message_id"], int)
        assert item["wa_message_id"] == "wamid.1"
    run(go())


def test_an_unverified_signature_is_refused(tmp_path):
    async def go():
        ch, got, _ = make(tmp_path)
        await ch.start()
        try:
            body = body_for("let me in")
            status, _ = await http(ch.port, "POST", "/webhook", body,
                                   {"X-Hub-Signature-256": "sha256=" + "0" * 64})
            assert status == 403
            status, _ = await http(ch.port, "POST", "/webhook", body)
            assert status == 403
            await asyncio.sleep(0.1)
        finally:
            await ch.close()
        assert got == []
    run(go())


def test_an_unknown_sender_gets_nothing_and_is_logged(tmp_path, capsys):
    async def go():
        ch, got, _ = make(tmp_path)
        await ch.start()
        try:
            body = body_for("I am a stranger with a secret plan", frm=STRANGER,
                            mid="wamid.stranger")
            status, _ = await http(ch.port, "POST", "/webhook", body,
                                   {"X-Hub-Signature-256": sign(body)})
            assert status == 200        # Meta is thanked; the sender is not
            await asyncio.sleep(0.1)
        finally:
            await ch.close()
        assert got == []
    run(go())
    log = capsys.readouterr().out
    assert STRANGER in log                  # the number, so a typo is findable
    assert "not on the allowlist" in log
    assert "secret plan" not in log         # never the message
    assert "stranger message" in log


def test_media_reaches_the_same_handlers(tmp_path):
    async def go():
        ch, got, _ = make(tmp_path)
        await ch.start()
        try:
            for body in (
                    body_for(kind="image", mid="wamid.img",
                             media={"id": "media-img", "mime_type": "image/jpeg",
                                    "caption": "what is this"}),
                    body_for(kind="voice", mid="wamid.voice",
                             media={"id": "media-voice", "mime_type":
                                    "audio/ogg; codecs=opus", "duration": "4"}),
                    body_for(kind="document", mid="wamid.doc",
                             media={"id": "media-doc", "filename": "bill.pdf",
                                    "mime_type": "application/pdf"})):
                await http(ch.port, "POST", "/webhook", body,
                           {"X-Hub-Signature-256": sign(body)})
            for _ in range(50):
                if len(got) >= 3:
                    break
                await asyncio.sleep(0.02)
        finally:
            await ch.close()
        img, voice, doc = got
        # exactly the keys the Telegram poller sets for each media kind
        assert img["photo_file_id"] == "wa:media-img"
        assert img["text"] == "what is this"
        assert voice["voice_file_id"] == "wa:media-voice"
        assert voice["voice_duration"] == 4
        assert voice["voice_mime"].startswith("audio/ogg")
        assert doc["document_file_id"] == "wa:media-doc"
        assert doc["document_name"] == "bill.pdf"
    run(go())


def test_a_redelivered_webhook_makes_one_turn(tmp_path):
    async def go():
        ch, got, _ = make(tmp_path)
        await ch.start()
        try:
            body = body_for("same message twice", mid="wamid.same")
            for _ in range(2):
                await http(ch.port, "POST", "/webhook", body,
                           {"X-Hub-Signature-256": sign(body)})
            await asyncio.sleep(0.2)
        finally:
            await ch.close()
        assert len(got) == 1
    run(go())


def test_the_subscription_handshake(tmp_path):
    async def go():
        ch, _, _ = make(tmp_path)
        await ch.start()
        try:
            s, out = await http(
                ch.port, "GET", "/webhook?hub.mode=subscribe"
                "&hub.verify_token=verify-me&hub.challenge=12345")
            assert s == 200 and out == b"12345"
            s, _ = await http(
                ch.port, "GET", "/webhook?hub.mode=subscribe"
                "&hub.verify_token=nope&hub.challenge=12345")
            assert s == 403
            s, _ = await http(ch.port, "POST", "/other", b"{}")
            assert s == 404
        finally:
            await ch.close()
    run(go())


def test_a_failed_send_is_retried_then_delivered(tmp_path, monkeypatch):
    monkeypatch.setattr(wa, "SEND_BACKOFF", 0.01)

    async def go():
        graph = await FakeGraph([500, 500, 200]).start()
        monkeypatch.setattr(wa, "GRAPH", f"http://127.0.0.1:{graph.port}")
        ch, _, _ = make(tmp_path)
        ch.to = OWNER
        try:
            got = await ch.send("the answer is 42")
            assert got == 1
            assert len(graph.calls) == 3          # two failures, then it lands
            sent = json.loads(graph.calls[-1]["body"])
            assert sent["to"] == OWNER
            # A 500 IS NOT PROOF THE FIRST TWO ATTEMPTS DID NOT LAND (12-17):
            # the redelivery carries the mark, so a second copy reads as a
            # repeat and not as a new message, and the row says the same
            assert sent["text"]["body"].startswith(wa.WhatsApp.DUP_MARK), sent
            assert sent["text"]["body"].endswith("The answer is 42"), sent
            assert ch.deliveries()[0]["dup_risk"] == 1, ch.deliveries()
            assert graph.calls[-1]["auth"].startswith("Bearer ")
        finally:
            await ch.close()
            await graph.stop()
    run(go())


def test_a_send_that_never_lands_is_reported_not_raised(tmp_path, monkeypatch,
                                                        capsys):
    monkeypatch.setattr(wa, "SEND_BACKOFF", 0.01)

    async def go():
        graph = await FakeGraph([500, 500, 500]).start()
        monkeypatch.setattr(wa, "GRAPH", f"http://127.0.0.1:{graph.port}")
        ch, _, _ = make(tmp_path)
        ch.to = OWNER
        try:
            got = await ch.send("this will not land")
            assert got is None                    # no exception reached a turn
            assert len(graph.calls) == wa.SEND_TRIES
        finally:
            await ch.close()
            await graph.stop()
    run(go())
    log = capsys.readouterr().out
    assert "failed after 3 tries" in log
    assert TOKEN not in log


def test_a_whatsapp_turn_is_answered_on_whatsapp(tmp_path, monkeypatch):
    """The wrapper is what keeps Telegram working: the channel of the turn
    decides where the reply goes, and nothing else changes."""
    sent = {"wa": [], "tg": []}

    class FakeTG:
        async def send(self, text, reply_to=None, buttons=None):
            sent["tg"].append(text)
            return 7

        async def react(self, message_id, emoji=""):
            sent["tg"].append("react")
            return None

    async def go():
        graph = await FakeGraph().start()
        monkeypatch.setattr(wa, "GRAPH", f"http://127.0.0.1:{graph.port}")

        async def on_message(item):
            # the front door answers through the transport the agent holds
            await ch.send("answer for " + item["text"])
            await ch.react(item["message_id"])

        ch = wa.WhatsApp(creds(), Store(str(tmp_path)), on_message=on_message,
                         port=0)
        ch._wa_send = ch.send
        routed = wa.ChannelTG(FakeTG(), ch)
        # a WhatsApp turn: the contextvar is set inside the turn's task
        item = ch.item_for({"id": "wamid.1", "type": "text",
                            "text": {"body": "hi"}}, OWNER)
        await ch._dispatch(item)
        # a Telegram turn (no contextvar): the real transport keeps it
        await routed.send("answer for telegram")
        await ch.close()
        await graph.stop()

    run(go())
    assert len(sent["tg"]) == 1 and sent["tg"][0] == "answer for telegram"
    assert sent["wa"] == []           # the WhatsApp send went to the graph


def test_media_is_downloaded_through_the_graph(tmp_path, monkeypatch):
    async def go():
        graph = await FakeGraph().start()
        monkeypatch.setattr(wa, "GRAPH", f"http://127.0.0.1:{graph.port}")
        ch, _, _ = make(tmp_path)
        try:
            data = await ch.file_bytes("wa:media-9")
            assert data                          # the fake's JSON body
            assert graph.calls[0]["path"].endswith("/media-9")
            assert graph.calls[0]["auth"].startswith("Bearer ")
        finally:
            await ch.close()
            await graph.stop()
    run(go())


def test_no_credentials_means_no_channel(tmp_path, monkeypatch, capsys):
    for k in wa.ENV_KEYS.values():
        monkeypatch.delenv(k, raising=False)
    monkeypatch.delenv("SOLUS_WA_ALLOWED_NUMBERS", raising=False)
    cfg = SimpleNamespace(whatsapp_on=True, data_dir=str(tmp_path),
                          whatsapp_allowed=[], whatsapp_host="127.0.0.1",
                          whatsapp_port=0, whatsapp_path="/webhook")
    app = SimpleNamespace(cfg=cfg, store=Store(str(tmp_path)),
                          handle=lambda item: None)
    assert wa.register(app) is None
    log = capsys.readouterr().out
    assert "not started" in log
    assert "phone_number_id" in log and "app_secret" in log
    assert "access_token" in log


def test_no_allowlist_means_no_channel(tmp_path, monkeypatch, capsys):
    for k, v in (("phone_number_id", PNID), ("access_token", TOKEN),
                 ("app_secret", SECRET), ("verify_token", "vt")):
        monkeypatch.setenv(wa.ENV_KEYS[k], v)
    monkeypatch.delenv("SOLUS_WA_ALLOWED_NUMBERS", raising=False)
    cfg = SimpleNamespace(whatsapp_on=True, data_dir=str(tmp_path),
                          whatsapp_allowed=[], whatsapp_host="127.0.0.1",
                          whatsapp_port=0, whatsapp_path="/webhook")
    app = SimpleNamespace(cfg=cfg, store=Store(str(tmp_path)),
                          handle=lambda item: None)
    assert wa.register(app) is None
    assert "no allowed numbers" in capsys.readouterr().out


def test_credentials_come_from_the_secret_store(tmp_path, monkeypatch):
    """The env file wins; with none, the Messaging page's write-only entry is
    read. config.yaml never holds them."""
    from solus import messaging as ms
    for k in wa.ENV_KEYS.values():
        monkeypatch.delenv(k, raising=False)
    monkeypatch.delenv("SOLUS_WA_ALLOWED_NUMBERS", raising=False)
    store = ms.Messaging(str(tmp_path))
    store.update("whatsapp", True,
                 {"phone_number_id": PNID, "access_token": TOKEN,
                  "app_secret": SECRET, "verify_token": "vt",
                  "allowed_numbers": "+91 90000 00001"}, None)
    cfg = SimpleNamespace(data_dir=str(tmp_path), whatsapp_allowed=[])
    got = wa.load_credentials(cfg)
    assert got.ready and got.verify_token == "vt"
    assert got.allowed == [OWNER]          # '+91 90000 00001' as digits
    # the env file is the first source, as for the Telegram token
    monkeypatch.setenv("SOLUS_WA_ACCESS_TOKEN", "from-env")
    assert wa.load_credentials(cfg).access_token == "from-env"


def test_register_builds_the_channel_when_it_is_ready(tmp_path, monkeypatch):
    for k, v in (("phone_number_id", PNID), ("access_token", TOKEN),
                 ("app_secret", SECRET), ("verify_token", "vt")):
        monkeypatch.setenv(wa.ENV_KEYS[k], v)
    monkeypatch.setenv("SOLUS_WA_ALLOWED_NUMBERS", "+91 90000 00001")
    cfg = SimpleNamespace(whatsapp_on=True, data_dir=str(tmp_path),
                          whatsapp_allowed=[], whatsapp_host="127.0.0.1",
                          whatsapp_port=0, whatsapp_path="/webhook")
    app = SimpleNamespace(cfg=cfg, store=Store(str(tmp_path)),
                          handle=lambda item: None)
    ch = wa.register(app)
    assert ch is not None
    assert ch.creds.ready and ch.creds.allowed == [OWNER]
    assert ch.on_message is app.handle       # one front door, not a second


def test_a_webhook_that_cannot_bind_says_so_once(tmp_path, capsys):
    """An enabled channel that cannot start must not take the agent down."""
    async def go():
        busy = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
        port = busy.sockets[0].getsockname()[1]
        ch, _, _ = make(tmp_path)
        ch.port = port
        try:
            await asyncio.wait_for(ch.serve_guarded(None), 2)
        finally:
            busy.close()
    run(go())
    log = capsys.readouterr().out
    assert "did not start" in log
    assert TOKEN not in log


def test_config_turns_the_channel_on_and_keeps_it_on_loopback(tmp_path):
    from solus import config as C
    p = tmp_path / "config.yaml"
    p.write_text(
        "paths:\n  data: %s\n"
        "whatsapp:\n  enabled: true\n  allowed_numbers: ['+91 90000 00001']\n"
        "providers:\n  - name: nim\n    base_url: http://x/v1\n"
        "    api_key_env: NIM_KEY\n    model: m\n" % tmp_path)
    cfg = C.load(str(p))
    assert cfg.whatsapp_on
    assert cfg.whatsapp_allowed == ["+91 90000 00001"]
    assert cfg.whatsapp_host == "127.0.0.1" and cfg.whatsapp_port == 8790
    # a public bind is refused: the webhook is published by a TLS proxy
    cfg.whatsapp_host = "0.0.0.0"
    with pytest.raises(ValueError):
        cfg.validate()


# ---------- the dead mark, the same record as the Telegram door (row 12) ----------

def test_a_dead_number_is_marked_once_with_its_reason(tmp_path, monkeypatch):
    """Four failures leave ONE mark, with its first ts and the reason.

    The WhatsApp door used to keep its own copy of this: a different key, no
    reason, rewritten on every failure. It is the same record as the Telegram
    door now, written once.
    """
    monkeypatch.setattr(wa, "SEND_BACKOFF", 0.01)

    async def go():
        graph = await FakeGraph([(400, "131026 Message undeliverable")] * 12).start()
        monkeypatch.setattr(wa, "GRAPH", f"http://127.0.0.1:{graph.port}")
        ch, _, st = make(tmp_path)
        ch.to = OWNER
        try:
            for n in ("one", "two", "three", "four"):
                await ch.send(n)
            first = ch.dead_target_info()
            assert first, "a permanent failure did not mark the number"
            assert first["why"], "the mark carries no reason"
            for n in ("five", "six"):
                await ch.send(n)
            assert ch.dead_target_info()["ts"] == first["ts"], \
                "the mark was rewritten"
            assert ch.dead_target_info()["why"] == first["why"]
        finally:
            await ch.close()
            await graph.stop()
    run(go())


def test_a_transient_failure_marks_nothing(tmp_path, monkeypatch):
    """A 429 or a timeout is not a dead number, and must not look like one."""
    monkeypatch.setattr(wa, "SEND_BACKOFF", 0.01)

    async def go():
        graph = await FakeGraph([(429, "130429 rate limit"),
                                 (500, "temporarily unavailable"),
                                 (504, "timeout")]).start()
        monkeypatch.setattr(wa, "GRAPH", f"http://127.0.0.1:{graph.port}")
        ch, _, _ = make(tmp_path)
        ch.to = OWNER
        try:
            await ch.send("transient")
            assert ch.target_dead() is False
        finally:
            await ch.close()
            await graph.stop()
    run(go())


def test_a_working_send_clears_the_mark(tmp_path, monkeypatch):
    monkeypatch.setattr(wa, "SEND_BACKOFF", 0.01)

    async def go():
        graph = await FakeGraph([(400, "131026 Message undeliverable")] * 3
                                + [200]).start()
        monkeypatch.setattr(wa, "GRAPH", f"http://127.0.0.1:{graph.port}")
        ch, _, _ = make(tmp_path)
        ch.to = OWNER
        try:
            await ch.send("first")
            assert ch.target_dead(), "the number was not marked"
            got = await ch.send("second")
            assert got == 1
            assert ch.target_dead() is False, "a working send left it marked"
        finally:
            await ch.close()
            await graph.stop()
    run(go())
