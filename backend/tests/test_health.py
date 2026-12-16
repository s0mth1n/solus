"""The deploy health check: process, providers, Telegram - and nothing that
leaks a key or a token."""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from solus import health as H

CONFIG = """\
deployment: "test"
telegram:
  enabled: {tg}
  token_env: SOLUS_TG_TOKEN
  allowed_users: {ids}
services:
  app_api: true
providers:
  - name: p1
    base_url: http://127.0.0.1:9/v1
    api_key_env: HEALTH_TEST_KEY
    model: m1
paths:
  data: {data}
"""


def _cfg(tmp_path, tg="false", ids="[]"):
    os.environ["HEALTH_TEST_KEY"] = "sk-health-test-value"
    p = tmp_path / "config.yaml"
    p.write_text(CONFIG.format(tg=tg, ids=ids, data=tmp_path / "data"))
    return str(p)


def test_down_process_and_provider_count(tmp_path):
    h = H.health(_cfg(tmp_path), probe_telegram=False)
    assert h["ok"] is False
    assert h["process"]["state"] == "down"
    assert "not running" in " ".join(h["problems"])
    assert h["providers"]["with_key"] == 1
    # a key is reported as set, never echoed
    assert h["providers"]["items"][0]["key"] == "set"
    assert "sk-health-test-value" not in str(h["providers"])


def test_up_when_the_lock_is_held(tmp_path):
    path = _cfg(tmp_path)
    os.makedirs(tmp_path / "data", exist_ok=True)
    lock = tmp_path / "data" / "solus.lock"
    lock.write_text("")
    import fcntl
    fd = os.open(lock, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        h = H.health(path, probe_telegram=False)
        assert h["process"]["state"] == "up"
        assert h["ok"] is True, h["problems"]
    finally:
        os.close(fd)


def test_empty_allowlist_with_silent_strangers_is_a_problem(tmp_path):
    os.environ["SOLUS_TG_TOKEN"] = "123:abc"
    try:
        h = H.health(_cfg(tmp_path, tg="true", ids="[]"), probe_telegram=False)
        assert any("allowlist is empty" in p for p in h["problems"])
        assert h["telegram"]["token"] == "set"
        assert "123:abc" not in str(h)
    finally:
        os.environ.pop("SOLUS_TG_TOKEN", None)


def test_token_file_is_read_when_the_env_is_empty(tmp_path):
    from solus.config import load
    p = _cfg(tmp_path)
    data = tmp_path / "data"
    os.makedirs(data, exist_ok=True)
    (data / "telegram_token").write_text("999:from-the-file\n")
    os.chmod(data / "telegram_token", 0o600)
    os.environ.pop("SOLUS_TG_TOKEN", None)
    assert load(p).telegram_token == "999:from-the-file"


def test_render_never_prints_the_token(tmp_path):
    os.environ["SOLUS_TG_TOKEN"] = "123:secret-token-value"
    try:
        h = H.health(_cfg(tmp_path, tg="true", ids="[42]"),
                     probe_telegram=False)
        text = H.render(h)
        assert "123:secret-token-value" not in text
        assert "token set" in text
        assert "allowlist 1" in text
    finally:
        os.environ.pop("SOLUS_TG_TOKEN", None)


@pytest.mark.timeout(60)
def test_unknown_sender_is_silent_in_a_deploy():
    """The Telegram client drops a stranger without a reply when the mode is
    silent, and still greets them only when pairing is asked for."""
    import asyncio
    from solus.telegram import Telegram

    sent = []

    class Store:
        def kv_get(self, k, d=None):
            return d

        def kv_set(self, k, v):
            pass

    tg = Telegram("123:abc", [42], Store(), pairing=None, unknown="silent")
    monkey = []

    async def fake_post_quiet(method, **kw):
        monkey.append((method, kw))
        return {"message_id": 1}

    tg._post_quiet = fake_post_quiet
    stranger = {"from": {"id": 7, "first_name": "Someone"},
                "chat": {"id": 7, "type": "private"}, "text": "hi"}
    asyncio.run(tg._pair_greeting(stranger))
    assert monkey == []
    assert sent == []


@pytest.mark.timeout(60)
def test_stranger_message_is_logged_with_its_id_and_ignored(capsys):
    """A silent bot must still leave a trace: the id that messaged, so a
    wrong allowlist number is one log line away from being fixed."""
    import asyncio
    from solus.telegram import Telegram

    class Store:
        def kv_get(self, k, d=None):
            return d

        def kv_set(self, k, v):
            pass

    tg = Telegram("123:abc", [9122631700], Store(), pairing=None,
                  unknown="silent")
    sent = []

    async def post(method, **kw):
        if method == "getUpdates":
            return [{"update_id": 1, "message": {
                "message_id": 1, "text": "let me in",
                "from": {"id": 555000111, "first_name": "Eve"},
                "chat": {"id": 555000111, "type": "private"}}}]
        if method == "sendMessage":
            sent.append(kw["json"]["text"])
            return {"message_id": 2}
        raise AssertionError(method)

    tg._post = post
    assert asyncio.run(tg.poll()) == []
    asyncio.run(tg.close())
    assert sent == []                      # nothing is sent to a stranger
    out = capsys.readouterr().out
    assert "id=555000111" in out
    assert "at=" in out
    assert "let me in" not in out          # the id and the time, nothing else
