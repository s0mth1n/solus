"""A hard kill is said as a kill, and the gap does not change the cause (#297).

Two restarts of the same app on the same store, both after a `kill -9`, told
the owner two different things and neither named the kill:

  down 46 s    -> "I restarted without warning and I could not find out why"
                  (cause unknown: it went looking in systemctl, and a Termux
                  box has none, while its own boot record said prev_exit
                  killed)
  down 1289 s  -> "I was down for 21 minutes. Nothing came in while I was
                  away." (the long gap has its own line, and that line did
                  not carry the cause)

The record in both boots said prev_exit: killed. The cause of a kill does not
depend on how long the box stayed down, so neither may the sentence.

`interrupted: 0` was wrong in both for the same reason: it counted background
tasks only, so a kill in the middle of a chat turn reported nothing
interrupted while the same boot closed that turn as interrupted.
"""
import asyncio
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))
from test_core import make_app, run  # noqa: E402
from solus import unitrecord  # noqa: E402

#: the sentence the box's own record produces, and the one both lines carry
KILLED = ("I was killed from outside: my last run was cut off before it "
          "could shut down and it left no crash note")


def _boot(tmp_path, gap_s, monkeypatch, turn=False):
    """One boot after a kill, `gap_s` seconds after the last pulse."""
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    app.store.kv_set("alive_ts", str(time.time() - gap_s))
    app.store.kv_set("clean_exit", "0")
    if turn:
        app.store.turn_begin("app", "book me a cab to the airport at six")
    # this box has no systemd, which is the Termux case in the issue
    monkeypatch.setattr(unitrecord, "read", lambda *a, **k: {
        "ok": False, "result": "", "code": "", "status": None,
        "why": "systemctl is not on this box"})

    async def go():
        await app._boot_recovery()
        await asyncio.sleep(0.15)
    try:
        run(go())
        said = [b for k, b in app.tg.sent if k == "text"]
    finally:
        srv.stop()
    return app, said


def _traced(app, event):
    out = []
    try:
        with open(app._log_path, encoding="utf-8") as fh:
            for line in fh:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if row.get("event") == event:
                    out.append(row)
    except OSError:
        pass
    return out


def test_a_short_kill_says_it_was_killed(tmp_path, monkeypatch):
    """The 46-second case: the line named no cause while its own boot record
    did."""
    app, said = _boot(tmp_path, 46, monkeypatch)
    assert len(said) == 1, said
    assert KILLED in said[0], said[0]
    assert "could not find out why" not in said[0], said[0]
    # how long it was away, in the same line
    assert "down for 46 seconds" in said[0], said[0]
    assert _traced(app, "restart_explained")[-1]["cause"] == "killed"


def test_a_long_kill_says_the_same_cause(tmp_path, monkeypatch):
    """The 21-minute case: the downtime line reported the gap and nothing
    else. The cause is the same event, so it is the same sentence."""
    app, said = _boot(tmp_path, 1289, monkeypatch)
    assert len(said) == 1, said
    assert KILLED in said[0], said[0]
    assert "down for 21 minutes" in said[0], said[0]
    # it is the downtime line that spoke, and it was told the cause
    assert _traced(app, "boot_downtime_said"), "the downtime line did not run"


def test_the_cause_does_not_change_with_the_gap(tmp_path, monkeypatch):
    """THE BUG IN ONE SENTENCE: same record, same cause, two gaps."""
    _a, short = _boot(tmp_path / "short", 46, monkeypatch)
    _b, long = _boot(tmp_path / "long", 1289, monkeypatch)
    assert len(short) == 1 and len(long) == 1, (short, long)
    assert KILLED in short[0], short[0]
    assert KILLED in long[0], long[0]


def test_interrupted_counts_a_turn_the_kill_cut(tmp_path, monkeypatch):
    """`interrupted: 0` on a hard kill was the second half of the issue: it
    counted background tasks, and a chat turn in flight is not one."""
    app, _said = _boot(tmp_path, 46, monkeypatch, turn=True)
    boots = _traced(app, "boot")
    assert boots, "no boot record"
    assert boots[-1]["interrupted"] >= 1, boots[-1]
