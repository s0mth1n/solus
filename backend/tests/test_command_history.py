import json
import types

import pytest

from solus import cmdhist
from solus.store import Store


class Fake:
    """A store with only the two calls the record uses."""

    def __init__(self):
        self.kv = {}

    def kv_get(self, k, default=None):
        return self.kv.get(k, default)

    def kv_set(self, k, v):
        self.kv[k] = v


DATA = "/home/sandbox/data"


def _store(tmp_path):
    return Store(str(tmp_path / "data"))


# ---- the record keeps what was run ---------------------------------------

def test_a_run_command_is_in_the_list_in_his_words(tmp_path):
    st = _store(tmp_path)
    cmdhist.record(st, "mkdir -p out/notes", DATA)
    text = cmdhist.render(st)
    assert "puts out/notes in place" in text
    assert "ran" in text


def test_a_refused_command_is_listed_and_marked_not_run(tmp_path):
    st = _store(tmp_path)
    cmdhist.record(st, "rm -rf out/scratch", DATA, outcome=cmdhist.REFUSED,
                   detail="you said no")
    text = cmdhist.render(st)
    assert "deletes out/scratch" in text
    assert "you said no, not run" in text


def test_a_blocked_command_is_listed_too(tmp_path):
    st = _store(tmp_path)
    cmdhist.record(st, "rm -rf /", DATA, outcome=cmdhist.BLOCKED,
                   detail="refused: could destroy data")
    assert "not run" in cmdhist.render(st)


def test_the_list_is_newest_first_and_numbered(tmp_path):
    st = _store(tmp_path)
    for c in ("ls -la", "mkdir -p a", "cat notes.txt"):
        cmdhist.record(st, c, DATA)
    rows = cmdhist.recent(st)
    assert [r["text"] for r in rows] == ["cat notes.txt", "mkdir -p a",
                                        "ls -la"]
    assert cmdhist.render(st).splitlines()[0].startswith("1. reads notes.txt")


def test_an_empty_record_is_an_answer(tmp_path):
    st = _store(tmp_path)
    assert "Nothing has been run yet" in cmdhist.render(st)


# ---- a secret never reaches the record -----------------------------------

def test_a_secret_is_redacted_on_the_way_in(tmp_path):
    st = _store(tmp_path)
    row = cmdhist.record(
        st, "curl -H 'Authorization: Bearer abc123def456' https://x.example",
        DATA)
    assert "abc123def456" not in json.dumps(cmdhist.recent(st))
    assert "<redacted>" in row["text"]
    assert row["redacted"] is True


@pytest.mark.parametrize("command", [
    "git clone https://user:hunter2@github.com/s0mth1n/solus.git",
    "export API_KEY=sk-live-9f8e7d6c5b4a3210",
    "mysql --password=hunter2 -u root",
    "curl -H 'X-Token: ghp_abcdefghijklmnopqrst' https://x.example",
])
def test_each_secret_shape_is_redacted(tmp_path, command):
    st = _store(tmp_path)
    row = cmdhist.record(st, command, DATA)
    for secret in ("hunter2", "9f8e7d6c5b4a3210", "abcdefghijklmnopqrst"):
        assert secret not in row["text"]
    assert row["redacted"] is True


def test_a_command_with_no_secret_is_kept_whole(tmp_path):
    st = _store(tmp_path)
    row = cmdhist.record(st, "mkdir -p out/notes", DATA)
    assert row["text"] == "mkdir -p out/notes"
    assert row["redacted"] is False


# ---- replay --------------------------------------------------------------

def test_replay_returns_the_exact_text(tmp_path):
    st = _store(tmp_path)
    cmdhist.record(st, "mkdir -p out/notes", DATA)
    exact, err = cmdhist.replay(st, "", DATA)
    assert err == ""
    assert exact == "mkdir -p out/notes"


def test_replay_by_number_one_is_the_newest(tmp_path):
    st = _store(tmp_path)
    cmdhist.record(st, "ls -la", DATA)
    cmdhist.record(st, "mkdir -p a", DATA)
    assert cmdhist.replay(st, "1", DATA)[0] == "mkdir -p a"
    assert cmdhist.replay(st, "2", DATA)[0] == "ls -la"


def test_a_redacted_command_is_never_replayed(tmp_path):
    st = _store(tmp_path)
    cmdhist.record(st, "curl -H 'X-Token: ghp_abcdefghijklmnopqrst' x",
                   DATA)
    exact, err = cmdhist.replay(st, "", DATA)
    assert exact == ""
    assert "cannot repeat it safely" in err


def test_replay_of_an_empty_record_says_so(tmp_path):
    st = _store(tmp_path)
    exact, err = cmdhist.replay(st, "", DATA)
    assert exact == ""
    assert "nothing in the record" in err.lower()


# ---- bounded, rolled up by day ------------------------------------------

def test_the_list_is_capped(tmp_path):
    st = _store(tmp_path)
    for i in range(cmdhist.KEEP + 20):
        cmdhist.record(st, "ls -la %d" % i, DATA)
    assert len(cmdhist.recent(st, 999)) == cmdhist.KEEP


def test_counts_are_kept_per_day_and_old_days_are_dropped(tmp_path):
    st = _store(tmp_path)
    cmdhist.record(st, "ls -la", DATA)
    cmdhist.record(st, "rm -rf /", DATA, outcome=cmdhist.BLOCKED)
    d = cmdhist.days(st)
    assert sum(v["ran"] for v in d.values()) == 1
    assert sum(v["not_run"] for v in d.values()) == 1
    # an ancient day is pruned on the next write
    import time as _t
    old = _t.time() - (cmdhist.KEEP_DAYS + 5) * 86400
    cmdhist.record(st, "ls -la", DATA, when=old)
    assert len(cmdhist.days(st)) <= cmdhist.KEEP_DAYS + 1


# ---- the tools -----------------------------------------------------------

def _ctx(tmp_path):
    st = _store(tmp_path)
    return types.SimpleNamespace(store=st,
                                 cfg=types.SimpleNamespace(data_dir=DATA))


def test_the_history_tool_returns_the_list(tmp_path):
    from solus import tools
    ctx = _ctx(tmp_path)
    cmdhist.record(ctx.store, "mkdir -p out/notes", DATA)
    out = _run(tools._command_history({"limit": 5}, ctx, None))
    assert "puts out/notes in place" in out


def _run(coro):
    """One coroutine, one loop of its own.

    The thread's current event loop is whatever an earlier test left behind,
    and a test that ran before this one with asyncio.run() leaves none at all
    - which is how a file that passes on its own failed in a full run.
    """
    import asyncio
    return asyncio.run(coro)


def test_the_helper_runs_after_another_file_emptied_the_loop(tmp_path):
    """The leak this fixes: test_code_verified.py runs a coroutine with
    asyncio.run(), which leaves the thread with no current event loop, and
    this file's helper used to ask the thread for one and get a
    RuntimeError - so the four tests here passed alone and failed in a run
    that put that file first. It now makes its own loop, so order is moot."""
    import asyncio
    from solus import tools

    async def _nothing():
        return None

    asyncio.run(_nothing())          # exactly what the other file does
    ctx = _ctx(tmp_path)
    cmdhist.record(ctx.store, "mkdir -p out/notes", DATA)
    out = _run(tools._command_history({"limit": 5}, ctx, None))
    assert "puts out/notes in place" in out


class _App:
    def __init__(self, grant=True):
        self.grant = grant
        self.cards = []

    async def _ask_request(self, summary, action_key="", park_front=False):
        self.cards.append(summary)
        return self.grant

    def trace(self, *a, **k):
        pass


def test_repeat_command_cards_it_then_runs_the_exact_text(tmp_path,
                                                          monkeypatch):
    from solus import tools
    ctx = _ctx(tmp_path)
    cmdhist.record(ctx.store, "mkdir -p out/notes", DATA)
    ran = []

    async def fake_shell(args, ctx, app):
        ran.append(args["command"])
        cmdhist.record(ctx.store, args["command"], DATA)
        return "exit 0"

    monkeypatch.setattr(tools, "_shell", fake_shell)
    app = _App(grant=True)
    out = _run(tools._repeat_command({}, ctx, app))
    assert out == "exit 0"
    assert ran == ["mkdir -p out/notes"]        # exact, not edited
    assert app.cards and "mkdir -p out/notes" in app.cards[0]


def test_repeat_command_does_not_run_when_he_says_no(tmp_path, monkeypatch):
    from solus import tools
    ctx = _ctx(tmp_path)
    cmdhist.record(ctx.store, "mkdir -p out/notes", DATA)
    ran = []

    async def fake_shell(args, ctx, app):
        ran.append(args["command"])
        return "exit 0"

    monkeypatch.setattr(tools, "_shell", fake_shell)
    out = _run(tools._repeat_command({}, ctx, _App(grant=False)))
    assert ran == []
    assert out.startswith("denied:")
    assert "you said no, not run" in cmdhist.render(ctx.store)


def test_repeat_command_refuses_a_redacted_row(tmp_path, monkeypatch):
    from solus import tools
    ctx = _ctx(tmp_path)
    cmdhist.record(ctx.store, "curl -H 'X-Token: ghp_abcdefghijklmnopqrst' x",
                   DATA)
    ran = []

    async def fake_shell(args, ctx, app):
        ran.append(args["command"])
        return "exit 0"

    monkeypatch.setattr(tools, "_shell", fake_shell)
    out = _run(tools._repeat_command({}, ctx, _App(grant=True)))
    assert ran == []
    assert "cannot repeat it safely" in out


def test_the_shell_records_what_it_ran(tmp_path, monkeypatch):
    """The choke point: every command that runs is recorded there."""
    from solus import tools
    src = open(tools.__file__, encoding="utf-8").read()
    assert "cmdhist as _ch" in src
    assert "outcome=_ch.RAN if rc == 0 else _ch.FAILED" in src
