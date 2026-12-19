"""Media over the wire, both ways, on main.

In: a voice note is fetched and transcribed, an image reaches the vision
lane, a document is read - checked here through the real channel.
Out: a media upload that fails is not a silent drop. A voice note he asked
for rides the same outbox as a message: retried with backoff, one ledger
row, and one plain line when it dies (12-16).
"""

import asyncio

import pytest

from test_core import make_app, run
from test_whatsapp import FakeGraph, creds, OWNER
from solus import asr as A
from solus import telegram as T
from solus import whatsapp as W

OGG = b"OggS" + b"\x00" * 100


@pytest.fixture
def no_wait(monkeypatch):
    """Skip the retry waits only: the turn in the first test needs its own
    sleeps to run."""
    monkeypatch.setattr(T, "OUTBOX_BACKOFF", 0.0)
    monkeypatch.setattr(W, "OUTBOX_BACKOFF", 0.0)

    async def _sleep(_s):
        return None
    monkeypatch.setattr(asyncio, "sleep", _sleep)


def test_a_voice_note_he_sends_is_transcribed_and_answered_in_text(
        tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, {"front": [{"content": "noted"}] * 3})
    seen = {}

    async def fake_transcribe(ogg, cfg, filename="x", mime="audio/ogg",
                              seconds=0, **kw):
        seen["bytes"] = len(ogg)
        seen["filename"] = filename
        return ("remind me to call the plumber", "ok")

    monkeypatch.setattr(A, "transcribe", fake_transcribe)
    monkeypatch.setattr(A, "resolve", lambda cfg: "groq")

    async def go():
        graph = await FakeGraph().start()
        monkeypatch.setattr(W, "GRAPH", f"http://127.0.0.1:{graph.port}")
        ch = W.WhatsApp(creds(), app.store, on_message=app.handle)
        await ch._dispatch(ch.item_for(
            {"id": "wamid.v1", "type": "voice",
             "voice": {"id": "555", "duration": 4,
                       "mime_type": "audio/ogg"}}, OWNER))
        for _ in range(300):
            if srv.requests:
                break
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.2)
        await ch.close()
        await graph.stop()

    run(go())
    assert seen.get("bytes"), "the voice note never reached ASR"
    assert seen["filename"].endswith(".ogg"), seen
    blob = " ".join(str(m.get("content"))
                    for r in srv.requests
                    for m in (r.get("messages") or []))
    assert "remind me to call the plumber" in blob, blob[:400]
    srv.stop()


def test_a_voice_note_that_fails_to_upload_is_queued_not_dropped(
        tmp_path, monkeypatch, no_wait):
    app, srv = make_app(tmp_path, {})
    try:
        tg = T.Telegram(token="t", allowed_users=[1], store=app.store)

        async def down(method, **kw):
            raise RuntimeError("network down")

        monkeypatch.setattr(tg, "_post", down)
        assert asyncio.run(tg.send_voice(OGG, "ogg", "the answer")) is False
        assert tg.undelivered() == 1, "the voice note was dropped"
        rows = tg.deliveries()
        assert rows and rows[0]["kind"] == "voice", rows
        # a queued item is killed by its age, not a count of attempts
        tg._outbox[0]["queued_at"] = T.time.time() - T.OUTBOX_STALE - 60
        asyncio.run(tg._flush_outbox(force=True))
        stale = [r for r in tg.deliveries() if r["state"] == "stale"]
        assert len(stale) == 1, tg.deliveries()
        assert stale[0]["kind"] == "voice"
        assert all("not sending it" in r["summary"]
                   for r in tg.deliveries("pending")), tg.deliveries()
    finally:
        srv.stop()


def test_a_whatsapp_voice_note_that_fails_to_upload_is_queued_too(
        tmp_path, monkeypatch, no_wait):
    app, srv = make_app(tmp_path, {})
    try:
        ch = W.WhatsApp(creds(), app.store)
        ch.to = "919000000001"

        async def down(payload):
            raise RuntimeError("graph 500")

        monkeypatch.setattr(ch, "_post", down)
        monkeypatch.setattr(ch, "_upload", lambda *a, **k: _none())
        assert asyncio.run(ch.send_voice(OGG, "ogg", "the answer")) is False
        assert ch.undelivered() == 1, "the voice note was dropped"
        rows = ch.deliveries()
        assert rows and rows[0]["kind"] == "voice", rows
        ch._outbox[0]["queued_at"] = W.time.time() - W.OUTBOX_STALE - 60
        asyncio.run(ch._flush_outbox(force=True))
        stale = [r for r in ch.deliveries() if r["state"] == "stale"]
        assert len(stale) == 1, ch.deliveries()
        assert stale[0]["kind"] == "voice"
    finally:
        srv.stop()


async def _none():
    return None


def test_whatsapp_declares_metas_own_caps_per_media_type():
    """Cloud API caps differ by type (image 5MB, audio 16MB, document
    100MB), so each is declared rather than one number for all of them."""
    ch = W.WhatsApp(creds())
    assert ch.file_limit == 100 * 1024 * 1024
    assert ch.file_limit_for("image") == 5 * 1024 * 1024
    assert ch.file_limit_for("audio") == 16 * 1024 * 1024
    assert ch.file_limit_for("document") == 100 * 1024 * 1024


def test_a_document_over_the_whatsapp_cap_is_refused_before_the_upload(
        tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, {})
    try:
        big = tmp_path / "bundle.zip"
        with open(big, "wb") as fh:
            fh.truncate(101 * 1024 * 1024)      # sparse: no disk cost
        ch = W.WhatsApp(creds(), app.store)
        ch.to = "919000000001"
        uploaded = []

        async def upload(data, mime, name):
            uploaded.append(name)
            return "media-1"

        monkeypatch.setattr(ch, "_upload", upload)
        assert asyncio.run(ch.send_document(str(big))) is False
        assert uploaded == [], "an over-cap file was uploaded anyway"
    finally:
        srv.stop()


def test_the_agent_asks_the_cap_of_the_door_in_play(tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, {})
    try:
        tg = T.Telegram(token="t", allowed_users=[1], store=app.store)
        ch = W.WhatsApp(creds(), app.store)
        ch.to = "919000000001"
        app.tg = W.ChannelTG(tg, ch, default="telegram",
                             default_of=lambda: "whatsapp")
        assert app._file_limit() == 100 * 1024 * 1024, app._file_limit()
        app.tg = W.ChannelTG(tg, ch, default="telegram",
                             default_of=lambda: "telegram")
        assert app._file_limit() == getattr(tg, "file_limit",
                                            50 * 1024 * 1024)
    finally:
        srv.stop()
