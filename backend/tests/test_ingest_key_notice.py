"""The "that looked like an API key" notice fires whenever his pasted key is
hidden, and never for harmless text (12-19).

scrub_ingest is the step that hides a pasted key before anything is stored and
tells him so. It read only _KEY_SHAPES, while the stored-row redaction
(store.add_message -> redact.redact) also knew the named issuer prefixes
(hf_, glpat-, npm_, shpat_, ...) and labelled values (OPENAI_API_KEY=...,
token: ...). So a Hugging Face or GitLab token pasted in chat was hidden in the
row with no word to him, and went to the model in the turn it arrived in. The
property pinned here: for each key, the stored-row redaction hides it AND the
ingest step counts it (the notice) AND the marker replaces it; for each
harmless line, neither the count nor the text changes.
"""
import asyncio

import pytest

from stick import redact

KEYS = [
    ("hugging face", "hf_AbCdEfGhIjKlMnOpQrStUvWx12"),
    ("gitlab", "glpat-AbCdEfGhIjKlMn1234"),
    ("npm", "npm_AbCdEfGhIjKlMnOpQrSt1234567890ab"),
    ("anthropic", "sk-ant-api03-AbCdEfGh123456"),
    ("github", "ghp_AbCdEfGhIjKlMnOpQrStUvWxYz123456"),
    ("google oauth", "ya29.a0AbCdEfGhIjKlMnOp1234"),
]

LABELLED = [
    ("env line", "OPENAI_API_KEY=Zq8vR2kT9mXw4LpB7nYc", "Zq8vR2kT9mXw4LpB7nYc"),
    ("quoted", 'api_key = "Zq8vR2kT9mXw"', "Zq8vR2kT9mXw"),
    ("token colon", "token: Zq8vR2kT9mXw4LpB7nYc3d", "Zq8vR2kT9mXw4LpB7nYc3d"),
    ("secret colon", "the client secret: Q7wE9rT2yU4iO6pA8sD0",
     "Q7wE9rT2yU4iO6pA8sD0"),
]

HARMLESS = [
    "my gate code is 48291",
    "remind me to renew my npm subscription on friday",
    "skeleton_animation_controller is slow on the phone",
    "the password: it changed yesterday, I'll tell you later",
    "the token for the bus is in my wallet",
    "api_key = os.getenv('OPENAI_API_KEY')",
    "set KEY=CPU in the build",
    "glpat- is gitlab's prefix for personal tokens",
    "hf_ is the hugging face prefix",
    "commit 9f2c4e1a7b3d5f60 broke the build",
]


@pytest.mark.parametrize("name,key", KEYS)
def test_a_pasted_issuer_key_is_hidden_and_counted(name, key):
    text = f"here is my {name} token {key} thanks"
    assert key not in redact.redact(text)            # the row already hides it
    out, n = redact.scrub_ingest(text)
    assert n >= 1, (name, out)                       # so he is told
    assert key not in out and redact.SECRET_MARKER in out, out
    assert out.startswith(f"here is my {name} token "), out


@pytest.mark.parametrize("name,text,value", LABELLED)
def test_a_labelled_key_is_hidden_and_counted(name, text, value):
    assert value not in redact.redact(text)
    out, n = redact.scrub_ingest(text)
    assert n >= 1, (name, out)
    assert value not in out and redact.SECRET_MARKER in out, out


@pytest.mark.parametrize("text", HARMLESS)
def test_harmless_text_gets_no_notice(text):
    out, n = redact.scrub_ingest(text)
    assert n == 0 and out == text, out


def test_the_owner_is_told_when_his_gitlab_token_is_hidden(tmp_path):
    """Through the real inbound path: the notice goes out, the row holds the
    marker, and the token is nowhere - not in the row, not in a reply, not
    in the log."""
    from test_core import make_app, run
    key = "glpat-AbCdEfGhIjKlMn1234"
    app, srv = make_app(tmp_path, {
        "front": [{"content": "Noted."}],
        "memory": [{"content": "remembered"}],
        "supersede": [{"content": "none"}],
        "quick": []})
    app.cfg.burst_debounce = 0
    app.cfg.chain_hold = 0

    async def go():
        await app.handle({"text": f"use this gitlab token {key} for the repo",
                          "message_id": 1})
    try:
        run(asyncio.wait_for(go(), timeout=30))
    finally:
        srv.stop()
    rows = app.store.db.execute("SELECT content FROM messages").fetchall()
    blob = "\n".join(r["content"] for r in rows)
    assert key not in blob, blob
    assert redact.SECRET_MARKER in blob, blob
    sent = [b for k, b in app.tg.sent if k == "text"]
    assert all(key not in b for b in sent), sent
    assert any("looked like an API key" in b for b in sent), sent
    log = open(app._log_path).read()
    assert key not in log
    assert "ingest_secret_scrubbed" in log
