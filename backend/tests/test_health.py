"""The deploy health check: process, providers, Telegram - and nothing that
leaks a key or a token."""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from stick import health as H


@pytest.fixture(autouse=True)
def _provider_keys(monkeypatch):
    """The provider key this file names is set here, not inherited from
    the shell (tests/test_test_env_hygiene.py, 12-19)."""
    monkeypatch.setenv("K", "x")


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


def _running(tmp_path, *, db=True, listen=None):
    """A held lock, a store that opens, and optionally something on the
    app api port: the three things a live process should show."""
    path = _cfg(tmp_path)
    data = tmp_path / "data"
    os.makedirs(data, exist_ok=True)
    if db:
        import sqlite3
        con = sqlite3.connect(data / "solus.db")
        con.execute("CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT)")
        con.commit()
        con.close()
    return path, data


def test_up_when_the_lock_is_held(tmp_path):
    import fcntl
    import socket
    path, data = _running(tmp_path)
    lock = data / "solus.lock"
    lock.write_text("")
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    fd = os.open(lock, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # the store opens; the channel is the one thing still missing, and
        # that is exactly what the check has to say
        h = H.health(path, probe_telegram=False)
        assert h["process"]["state"] == "up"
        assert h["store"]["ok"] is True
        assert h["ok"] is False
        assert any("no channel can reach it" in p for p in h["problems"])
        # with the app api listening, everything it can check is true
        from stick.config import load
        port = load(path).app_port
        srv.bind(("127.0.0.1", port))
        srv.listen(5)
        h = H.health(path, probe_telegram=False)
        assert h["channel"]["ok"] is True, h["channel"]
        assert h["ok"] is True, h["problems"]
    finally:
        srv.close()
        os.close(fd)


def test_a_store_that_will_not_open_is_a_problem(tmp_path):
    import fcntl
    path, data = _running(tmp_path, db=False)
    (data / "solus.db").write_text("not a database")
    lock = data / "solus.lock"
    lock.write_text("")
    fd = os.open(lock, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        h = H.health(path, probe_telegram=False)
        assert h["store"]["ok"] is False
        assert any("store will not open" in p for p in h["problems"])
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
    from stick.config import load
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
    from stick.telegram import Telegram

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
    from stick.telegram import Telegram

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


def test_a_live_process_is_up_even_without_the_lock_file(tmp_path):
    """The proof box said "process is down (data-dir lock missing)" while the
    process was active and had just said "solus up". The lock is one way to see
    a live process; the pid file and the process behind it are the other."""
    import os
    import subprocess
    import sys
    from stick import health

    data = tmp_path / "data"
    data.mkdir()
    # a real, live process whose command line says solus
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)",
                             "stick"], )
    try:
        (data / "solus.pid").write_text(str(proc.pid))
        assert health.lock_state(str(data)) == "missing"
        assert health._alive(proc.pid) is True
    finally:
        proc.terminate()
        proc.wait(timeout=10)
    # and a pid that is gone is not up, however recently the file was written
    assert health._alive(proc.pid) is False
    assert health._alive(None) is False


def test_a_working_agent_with_no_channel_is_degraded_not_failed(tmp_path):
    """His box: the process is up and the store opens, and no channel can
    reach it because the token is his to replace. The one line a person reads
    to ask "is this healthy" said FAILED about a box that works."""
    import fcntl
    path, data = _running(tmp_path)
    lock = data / "solus.lock"
    lock.write_text("")
    fd = os.open(lock, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        h = H.health(path, probe_telegram=False)
    finally:
        os.close(fd)
    text = H.render(h)
    assert h["ok"] is False, h["problems"]
    assert h["process"]["state"] == "up", text
    assert h["store"]["ok"], text
    line = [ln for ln in text.splitlines() if ln.startswith("status:")][0]
    assert "degraded" in line, line
    assert "FAILED" not in line, line
    # and it says which fact failed
    assert "agent is up" in line, line


def test_a_broken_agent_is_still_failed(tmp_path):
    """The other direction: nothing is degraded about a process that is not
    there."""
    path = _cfg(tmp_path)
    h = H.health(path, probe_telegram=False)
    text = H.render(h)
    line = [ln for ln in text.splitlines() if ln.startswith("status:")][0]
    assert "FAILED" in line, line
    assert "degraded" not in line, line


def test_a_healthy_box_still_reads_ok(tmp_path):
    """The other end of the same line: everything true must read ok. Without
    this, a change that made every box read degraded would stay green."""
    import fcntl
    import socket
    from stick.config import load

    path, data = _running(tmp_path)
    lock = data / "solus.lock"
    lock.write_text("")
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    fd = os.open(lock, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        srv.bind(("127.0.0.1", load(path).app_port))
        srv.listen(5)
        h = H.health(path, probe_telegram=False)
    finally:
        srv.close()
        os.close(fd)
    assert h["ok"] is True, h["problems"]
    line = [ln for ln in H.render(h).splitlines() if ln.startswith("status:")][0]
    assert line == "status:    ok", line


def test_up_with_a_broken_store_is_failed_not_degraded(tmp_path):
    """Up, but the store will not open: the agent is not working, so the line
    must not soften it."""
    import fcntl
    path, data = _running(tmp_path, db=False)
    (data / "solus.db").write_text("not a database")
    lock = data / "solus.lock"
    lock.write_text("")
    fd = os.open(lock, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        h = H.health(path, probe_telegram=False)
    finally:
        os.close(fd)
    assert h["process"]["state"] == "up"
    assert h["store"]["ok"] is False
    line = [ln for ln in H.render(h).splitlines() if ln.startswith("status:")][0]
    assert "FAILED" in line, line
    assert "degraded" not in line, line


def test_a_degraded_line_never_contradicts_a_reachable_channel(tmp_path):
    """Row 138: the closing block said "no channel can reach it" two lines
    under "channel: reachable (telegram getMe answered)"."""
    path, data = _running(tmp_path)
    h = H.health(path, probe_telegram=False)
    h["ok"] = False
    h["problems"] = []
    h["process"]["state"] = "up"
    h["store"]["ok"] = True
    h["channel"] = {"ok": True, "kind": "telegram",
                    "detail": "telegram getMe answered"}
    text = H.render(h)
    assert "channel:   reachable (telegram getMe answered)" in text, text
    line = [ln for ln in text.splitlines() if ln.startswith("status:")][0]
    assert "no channel can reach it" not in line, line
    assert "degraded" in line, line


def test_a_degraded_line_still_names_an_unreachable_channel(tmp_path):
    """The other half: when the channel read says unreachable, say so."""
    path, data = _running(tmp_path)
    h = H.health(path, probe_telegram=False)
    h["ok"] = False
    h["problems"] = []
    h["process"]["state"] = "up"
    h["store"]["ok"] = True
    h["channel"] = {"ok": False, "kind": "telegram", "detail": "getMe refused"}
    line = [ln for ln in H.render(h).splitlines() if ln.startswith("status:")][0]
    assert "no channel can reach it: getMe refused" in line, line


def test_a_provider_with_no_declared_window_is_named_on_the_line(tmp_path):
    """A zero window is not a big one (12-19): with no declared context the
    system message is never fitted, and the providers line said nothing."""
    from types import SimpleNamespace
    from stick import health

    def _prov(name, ctx):
        return SimpleNamespace(name=name, model="m", api_key_env="K",
                               context=ctx, enabled=True, keyless=True,
                               api_key=lambda: "x")

    cfg = SimpleNamespace(providers=[_prov("nim-main", 131072),
                                     _prov("groq", 0)])
    items = health._providers(cfg)
    assert [i["window"] for i in items] == [131072, 0]
    h = {"process": {"state": "up", "pid": 1, "data_dir": str(tmp_path)},
         "store": {"ok": True}, "channel": {"ok": True, "detail": "x"},
         "providers": {"count": 2, "with_key": 2, "items": items},
         "telegram": {"enabled": False}, "whatsapp": {"enabled": False},
         "loops": {}, "problems": [], "ok": True, "version": "1", "build": "b"}
    line = health.render(h)
    assert "no declared window for groq" in line, line
    assert "no declared window for nim-main" not in line, line
