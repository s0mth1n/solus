"""A restart the owner did not ask for says why it happened.

systemd restarts Solus with Restart=always and RestartSec=5. The downtime
line needs a five-minute gap, so a crash loop churned in total silence: the
app came back, the pulse was fresh, and nothing said what broke. Nine
restarts in a day then read as an app that is quietly flaky (main 12-16).

A clean stop is a deploy and says nothing. An unclean one names the reason
the dying process left behind, and counts a streak when it keeps happening.
"""

import asyncio
import json
import os
import time

from solus import crashnote
from test_core import make_app, run


def _boot(tmp_path, gap_s, clean=False, note=None, prior=0, said_at=None):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    app.store.kv_set("alive_ts", str(time.time() - gap_s))
    app.store.kv_set("clean_exit", "1" if clean else "0")
    if prior:
        app.store.kv_set("restart_ts", json.dumps(
            [time.time() - 600 * i for i in range(1, prior + 1)]))
    if said_at:
        app.store.kv_set("restart_said_ts", str(said_at))
    if note:
        os.makedirs(app.cfg.data_dir, exist_ok=True)
        with open(os.path.join(app.cfg.data_dir, crashnote.NAME), "w") as fh:
            json.dump(note, fh)

    async def go():
        await app._boot_recovery()
        await asyncio.sleep(0.15)

    try:
        run(go())
        said = [b for k, b in app.tg.sent if k == "text"]
    finally:
        srv.stop()
    return app, said


def test_a_crash_is_named_as_ours_on_the_next_boot(tmp_path):
    # THE WORDING IS THE POINT: it names the exception, and it says the
    # fault is Solus's rather than anything he asked for. Tidying it into
    # "I restarted" alone puts the flakiness back on his side of the table.
    _app, said = _boot(tmp_path, 10, note={
        "ts": time.time() - 8, "type": "AttributeError",
        "msg": "no memguard"})
    assert len(said) == 1, said
    assert "something inside me broke" in said[0], said[0]
    assert "AttributeError" in said[0], said[0]
    assert "fault in Solus" in said[0], said[0]
    assert "not in anything you asked for" in said[0], said[0]


def test_a_kill_with_no_note_still_says_it_was_not_him(tmp_path):
    _app, said = _boot(tmp_path, 10)
    assert len(said) == 1, said
    assert "stopped without warning" in said[0], said[0]
    assert "not anything you asked for" in said[0], said[0]


def test_a_clean_stop_says_nothing(tmp_path):
    # a deploy restarts cleanly; narrating it would be noise he cannot act on
    _app, said = _boot(tmp_path, 10, clean=True)
    assert said == [], said


def test_a_streak_is_counted_in_the_same_line(tmp_path):
    _app, said = _boot(tmp_path, 10, prior=3, note={
        "ts": time.time() - 8, "type": "KeyError", "msg": "loop"})
    assert len(said) == 1, said
    assert "4 restarts in the last hour" in said[0], said[0]


def test_a_crash_loop_is_explained_once_a_quarter_hour(tmp_path):
    # twelve identical messages an hour is not more informative than one
    _app, said = _boot(tmp_path, 10, prior=1,
                       said_at=time.time() - 120)
    assert said == [], said


def test_the_note_round_trips_and_is_cleared(tmp_path):
    args = [str(tmp_path / "config.yaml")]
    try:
        raise AttributeError("no memguard")
    except AttributeError as e:
        path = crashnote.write(args, e)
    note = crashnote.read(os.path.dirname(path))
    assert note and note["type"] == "AttributeError", note
    assert "no memguard" in note["msg"]
    crashnote.clear(os.path.dirname(path))
    assert crashnote.read(os.path.dirname(path)) is None


def test_a_stalled_loop_says_what_it_was_waiting_on(tmp_path):
    # THE LIVE HALF OF THE ANSWER: "it fires the schedules he set" says what
    # the loop is FOR, not what it was doing when it stopped. The wait the
    # loop recorded goes in the same sentence, and is cleared by the next
    # beat so a stale one is never reported (main 12-16).
    import asyncio as _a
    from solus import loops
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        app.__dict__.setdefault("_loop_beats", {})["schedule"] = (
            time.time() - 400)
        loops.waiting(app, "schedule", "the next due time")

        async def go():
            await app._loop_stall_pass()
            await _a.sleep(0.1)
        run(go())
        said = [b for k, b in app.tg.sent if k == "text"]
        assert said and "the last thing it was waiting on was the next due " \
                        "time" in said[-1], said
        # a beat clears it: the next stall report cannot cite an old wait
        app._beat("schedule")
        assert not (app.__dict__.get("_loop_doing") or {}).get("schedule")
    finally:
        srv.stop()


def test_every_loop_that_waits_records_what_it_waits_on():
    # A source-level pin on purpose: these five loops block for minutes at a
    # time, and a loop that loses its recorded wait is a stall line that
    # cannot say what it was doing - the exact defect this row is about. A
    # behavioural test of each would need to sit through its interval.
    import inspect
    from solus import agent as agent_mod
    src = inspect.getsource(agent_mod)
    for name in ("delivery", "schedule", "watch", "heartbeat", "poll"):
        assert f'self._loop_waiting("{name}"' in src, name
