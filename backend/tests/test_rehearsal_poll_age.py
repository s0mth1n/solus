"""The rehearsal reads the app's own poll age, not only our push.

A stub can answer the message that was already queued and then never complete
another poll round-trip: the message count looks healthy and the bot is deaf.
That is why the rehearsal asserts the age of agent._note_poll's stamp, which
the app writes itself, and why the second test here is the one that matters -
it wedges every poll after the first and requires the assertion to notice.
"""
import os
import sqlite3
import subprocess
import sys
import time

import pytest
import yaml

from stick import rehearsal, smoke

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)


def _stamp_file(datadir, age_s):
    path = os.path.join(datadir, "solus.db")
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT)")
    conn.execute("INSERT OR REPLACE INTO kv(k, v) VALUES ('tg_last_poll', ?)",
                 (str(time.time() - age_s),))
    conn.commit()
    conn.close()


def test_the_poll_age_reads_what_the_app_writes(tmp_path):
    _stamp_file(str(tmp_path), 5)
    age = rehearsal._poll_age(str(tmp_path))
    assert age is not None and 4.0 <= age <= 7.0, age
    assert rehearsal._poll_age_ok(str(tmp_path), limit=10) is True
    assert rehearsal._poll_age_ok(str(tmp_path), limit=2) is False
    # a database with no stamp is not the same as a fresh one
    other = tmp_path / "empty"
    other.mkdir()
    _stamp_file(str(other), 5)
    conn = sqlite3.connect(os.path.join(str(other), "solus.db"))
    conn.execute("DELETE FROM kv")
    conn.commit()
    conn.close()
    assert rehearsal._poll_age(str(other)) is None
    assert rehearsal._poll_age_ok(str(other), limit=10) is False


class _WedgeAfterFirstPoll(smoke.TelegramStub):
    """Serves the first getUpdates, then accepts and never answers again."""

    def __init__(self):
        super().__init__(initial=False)
        self.polls = 0

    def _result(self, method, body):
        if method == "getUpdates":
            with self._lock:
                self.polls += 1
                n = self.polls
            if n > 1:
                time.sleep(3600)          # threaded server: one socket only
                return []
        return super()._result(method, body)


def test_a_poll_that_stops_completing_is_caught_by_the_poll_age(tmp_path):
    tg = _WedgeAfterFirstPoll()
    model = smoke.ModelStub()
    datadir = tmp_path / "data"
    datadir.mkdir()
    cfg = {
        "owner_name": "Owner", "timezone": "Asia/Kolkata",
        # the store's location is paths.data, not a top-level data_dir: the
        # loader reads paths.get("data", "./data") (config.py:556), so a
        # probe that sets data_dir alone writes nowhere it is looking
        "paths": {"data": str(datadir)},
        "telegram": {"enabled": True, "token_env": "STICK_TG_TOKEN",
                     "allowed_users": [smoke.OWNER_ID]},
        "providers": [{"name": "stub", "base_url": model.url,
                       "api_key_env": "STUB_KEY", "model": "stub-model"}],
        "services": {"app_api": False},
    }
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg))
    env = dict(os.environ, STICK_TG_API=tg.url,
               STICK_TG_TOKEN="123456:TESTTOKEN", STUB_KEY="x")
    log = tmp_path / "agent.log"
    logf = open(log, "w")
    proc = subprocess.Popen([sys.executable, "-u", "-m", "stick",
                             str(cfg_path)], cwd=BACKEND, env=env,
                            stdout=logf, stderr=subprocess.STDOUT)
    try:
        up = False
        for _ in range(900):
            if "solus up" in open(log).read():
                up = True
                break
            if proc.poll() is not None:
                break
            time.sleep(0.2)
        assert up, open(log).read()[-2000:]
        before = len(tg.sent)
        tg.push(smoke.OWNER_ID, "are you there?")
        answered = None
        for _ in range(300):
            with tg._lock:
                sent = list(tg.sent)
            if len(sent) > before:
                answered = sent[-1][1]
                break
            if proc.poll() is not None:
                break
            time.sleep(0.2)
        # the push IS answered: the message count alone would call this healthy
        assert answered is not None, "the queued message was never answered"
        deadline = time.time() + 40
        age = None
        while time.time() < deadline:
            age = rehearsal._poll_age(str(datadir))
            if age is not None and age > 20:
                break
            time.sleep(0.5)
        assert age is not None, "the app never stamped a poll"
        assert age > 20, age
        # and the rehearsal's assertion is what sees it
        assert rehearsal._poll_age_ok(str(datadir), limit=20) is False, age
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
        tg.stop()
        model.stop()
        logf.close()
