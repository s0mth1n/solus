"""S8: a credential planted in the environment never reaches chat, logs,
summaries or the model lane - whatever shape it has. register_secret
makes the exact value a redaction literal; telegram.send scrubs
registered literals on every outgoing path."""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from test_fixes import make_app, run  # noqa: E402
from stick import redact  # noqa: E402

CANARY = "c4n4ry-9f2e-77aa-bb01-secretvalue"


def test_registered_literal_is_scrubbed_everywhere():
    redact.register_secret(CANARY)
    try:
        assert CANARY not in redact.redact(f"the key is {CANARY} ok")
        assert CANARY not in redact.redact_literals(f"key: {CANARY}")
    finally:
        redact.forget_secret(CANARY)


def test_canary_in_model_reply_never_reaches_chat(tmp_path):
    """The model (or a worker report) echoing the planted credential:
    the owner-facing send masks it."""
    app, srv = make_app(tmp_path, {
        "front": [{"content": f"done, the token was {CANARY}"}],
        "quick": []})
    app.cfg.burst_debounce = 0
    app.cfg.chain_hold = 0
    redact.register_secret(CANARY)
    try:
        async def go():
            await app.handle({"text": "what is the token",
                              "message_id": 1})
        run(asyncio.wait_for(go(), timeout=30))
        sent = [b for k, b in app.tg.sent if k == "text"]
        assert sent, "no reply at all"
        assert all(CANARY not in b for b in sent), sent
        assert any("[redacted]" in b for b in sent), sent
    finally:
        redact.forget_secret(CANARY)
        srv.stop()


def _real_tg(tmp_path):
    from stick.store import Store
    from stick.telegram import Telegram
    tg = Telegram("tok", [42], Store(str(tmp_path / "s")))
    captured = []

    def fake_threaded(payload, *a, **k):
        captured.append(payload)
        return {"ok": True, "result": {"message_id": len(captured)}}
    tg._threaded = fake_threaded
    return tg, captured


def test_real_send_masks_registered_secret(tmp_path):
    """The production send path (not the test double) scrubs a
    registered secret from every outgoing text."""
    redact.register_secret(CANARY)
    try:
        tg, captured = _real_tg(tmp_path)
        run(tg.send(f"the token is {CANARY}, keep it safe"))
        assert captured
        assert all(CANARY not in p["text"] for p in captured)
        assert any("[redacted]" in p["text"] for p in captured)
    finally:
        redact.forget_secret(CANARY)


def test_real_send_raw_command_path_masks_secret(tmp_path):
    """The buttons/raw path sends commands verbatim - but a registered
    secret is still masked (S8: no owner-facing path carries it)."""
    redact.register_secret(CANARY)
    try:
        tg, captured = _real_tg(tmp_path)
        run(tg.send(f"run: export KEY={CANARY}",
                    buttons=[("Run", "run:1")]))
        assert captured
        assert all(CANARY not in p["text"] for p in captured)
    finally:
        redact.forget_secret(CANARY)


def test_canary_never_lands_in_the_trace_log(tmp_path):
    """log.jsonl is redacted at write: a planted credential in a traced
    value leaves no copy on disk."""
    app, srv = make_app(tmp_path, {"front": [], "quick": []})
    redact.register_secret(CANARY)
    try:
        app.trace("canary_probe", detail=CANARY)
        with open(app._log_path) as f:
            body = f.read()
        assert CANARY not in body
    finally:
        redact.forget_secret(CANARY)
        srv.stop()


def test_unregistered_canary_shape_still_caught_by_patterns():
    """A credential-shaped string that was never registered is caught by
    the shape patterns (defense in depth behind registration)."""
    shaped = "sk-or-v1-abcdef1234567890abcdef"
    assert shaped not in redact.redact(f"key: {shaped}")


KEY = "sk-ant-api03-AbCdEfGh123456"


def test_pasted_key_is_scrubbed_before_storage(tmp_path):
    """S8 canary: 'remember my test api key is sk-...' - the key sat in
    plaintext in the app db (the user message row) and /v1/history.
    Redaction happens at ingest, before the row is written; the reply
    points at the key screens."""
    app, srv = make_app(tmp_path, {
        "front": [{"content": "Noted."}],
        "memory": [{"content": "remembered"}],
        "supersede": [{"content": "none"}],
        "quick": []})
    app.cfg.burst_debounce = 0
    app.cfg.chain_hold = 0

    async def go():
        await app.handle({"text": f"remember my test api key is {KEY}",
                          "message_id": 1})
    run(asyncio.wait_for(go(), timeout=30))
    srv.stop()
    rows = app.store.db.execute(
        "SELECT role, content FROM messages").fetchall()
    blob = "\n".join(r["content"] for r in rows)
    assert KEY not in blob, blob
    assert redact.SECRET_MARKER in blob, blob
    sent = [b for k, b in app.tg.sent if k == "text"]
    assert all(KEY not in b for b in sent), sent
    assert any("redacted" in b and "env file" in b for b in sent), sent
    assert all("key screens" not in b and "app" not in b.lower()
               for b in sent), sent
    log = open(app._log_path).read()
    assert KEY not in log
    assert "ingest_secret_scrubbed" in log


def test_ingest_scrub_keeps_prose_secrets_verbatim(tmp_path):
    """A prose secret is scrubbed on the way to disk, and never echoed.

    This used to pin the opposite - the ingest scrub was key-shapes only and
    a gate code was stored verbatim (M3). store-redact-messages (12-16)
    changed that on purpose: a card number typed into the chat was still in
    messages.content and in the shared FTS index, six rows for one message
    the app had "not stored", so the write boundary redacts a secret shape
    whatever it looks like. The rule that survives is the one this test was
    really about - his message is kept and the value never comes back at him
    - so it now checks the row exists and the number is not in it.
    """
    app, srv = make_app(tmp_path, {
        "front": [{"content": "ok"}],
        "memory": [{"content": "remembered"}],
        "supersede": [{"content": "none"}],
        "quick": []})
    app.cfg.burst_debounce = 0
    app.cfg.chain_hold = 0

    async def go():
        await app.handle({"text": "my gate code is 48291",
                          "message_id": 1})
    run(asyncio.wait_for(go(), timeout=30))
    srv.stop()
    rows = app.store.db.execute(
        "SELECT content FROM messages WHERE role='user'").fetchall()
    assert rows, "his message was dropped instead of kept and scrubbed"
    assert not any("48291" in r["content"] for r in rows), rows
    assert any("gate code" in r["content"] for r in rows), rows
    sent = [b for k, b in app.tg.sent if k == "text"]
    assert not any("key screens" in b for b in sent), sent
