"""Health must name what it can see, and say what it looked at when it sees
nothing.

Live 12-18 on his box: health caught the fault exactly - "the agent is writing
to a database file this process cannot see: its descriptor points at
/var/lib/stick/data/stick.db-shm (deleted), ... Restart it." - and then said
"who removes them is not yet named". That sentence is true of a process that
has exited and useless to an operator standing in front of a box: it does not
say whether anything else has the store open now, whether anything was looked
at, or when it happened. A check that cannot name the culprit can still name
its search.
"""

import fcntl
import os
import re
import subprocess
import sys

from stick import health as H
from stick.store import Store

CONFIG = """\
deployment: "test"
telegram:
  enabled: false
  token_env: STICK_TG_TOKEN
  allowed_users: []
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


def _box(tmp_path):
    """A config, a data dir, a store, and a held lock: a box that is up with
    a store whose sides have been removed under it.

    The pid file carries this process, because this process is the one whose
    descriptors point at the deleted files. The lock is held here because
    health reads "up" from either the lock or a live stick process.
    """
    os.environ["HEALTH_TEST_KEY"] = "sk-health-test-value"
    data = tmp_path / "data"
    data.mkdir()
    cfg = tmp_path / "config.yaml"
    cfg.write_text(CONFIG.format(data=data))
    st = Store(str(data))
    st.kv_set("alive_ts", "1")
    for suf in ("-wal", "-shm"):
        p = data / ("stick.db" + suf)
        if p.exists():
            p.unlink()
    (data / "stick.pid").write_text(str(os.getpid()))
    # THE LOCK IS THE STORE'S NOW (12-19): it claims data/stick.lock when it
    # opens, so this fixture does not take a second flock of the same file -
    # two descriptors in one process conflict by design, and the claim that
    # matters is already held by the Store above.
    # a harmless descriptor for the tests that close what the fixture
    # hands back: the claim itself is the Store's
    fd = os.open(os.devnull, os.O_RDONLY)
    return str(cfg), str(data), fd, st


def _problems(cfg):
    h = H.health(cfg, probe_telegram=False)
    return " ".join(h["problems"]), h


def test_health_names_the_other_process_holding_the_store(tmp_path):
    """The operator's read-write connection is the shape of the second writer.
    When one is there, health has to say which process, not that it cannot
    name one."""
    cfg, data, fd, st = _box(tmp_path)
    holder = subprocess.Popen(
        [sys.executable, "-c",
         "import sqlite3,sys,time\n"
         "c=sqlite3.connect(sys.argv[1])\n"
         "try:\n"
         "    c.execute('select 1 from kv').fetchone()\n"
         "except Exception:\n"
         "    pass\n"          # the orphaned store answers nothing: the point
         #                        is the connection and the files it holds open
         "print('holding', flush=True)\n"
         "time.sleep(30)\n", os.path.join(data, "stick.db")],
        stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "holding"
        words, h = _problems(cfg)
        assert "cannot see" in words, (
            "the fixture did not reach the orphan branch: %s" % words)
        assert "pid %d" % holder.pid in words, (
            "health did not name the process holding the store: %s" % words)
        assert "python" in words, words
        assert h["pulse"]["holders"]["others"], h["pulse"]["holders"]
    finally:
        holder.kill()
        holder.wait(timeout=10)
        os.close(fd)


def test_health_says_what_it_checked_when_nothing_else_holds_it(tmp_path):
    """Nobody else has it open: the deleter has exited. That is a fact about
    the search, and it is what health has to print instead of "not yet
    named"."""
    cfg, data, fd, st = _box(tmp_path)
    try:
        words, h = _problems(cfg)
        assert "cannot see" in words, words
        assert "not yet named" not in words, (
            "health still says only that it cannot name the deleter: %s"
            % words)
        assert re.search(r"checked the open files of \d+ processes", words), (
            "health did not say what it looked at: %s" % words)
        assert "the only holder is this agent's own pid %d" % os.getpid() \
            in words, words
        assert h["pulse"]["holders"]["checked"] is True
    finally:
        os.close(fd)


def test_a_store_that_already_reconnected_is_not_reported_as_broken(tmp_path):
    """The fix makes the box repair itself, so the common case after this
    lands is a box whose store was orphaned, recovered, and is fine. Health
    must not keep reporting the old state - and the record of what happened
    must still be readable."""
    cfg, data, fd, st = _box(tmp_path)
    try:
        st.kv_set("alive_ts", "2")          # the write that heals it
        words, h = _problems(cfg)
        assert "cannot see" not in words, (
            "health reported a store that had already reconnected: %s"
            % words)
        assert h["store"].get("orphan_last"), (
            "health dropped the record of the incident the store kept")
    finally:
        os.close(fd)
