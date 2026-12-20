"""A restart the owner did not ask for says why it happened - from the record.

systemd restarts Solus with Restart=always and RestartSec=5. The downtime
line needs a five-minute gap, so a crash loop churned in total silence: the
app came back, the pulse was fresh, and nothing said what broke. Nine
restarts in a day then read as an app that is quietly flaky (main 12-16).

A clean stop is a deploy and says nothing. An unclean one names the reason
the record holds, and counts a streak when it keeps happening.

THE RECORD, NOT THE ABSENCE OF A NOTE (main 12-17): a SIGBUS kills the
process outright, so no note is ever written, and the absence of a note used
to be read as "the host took me down" while systemd had recorded a core dump.
The four cases below are the whole rule: a clean stop, a signal death, a
note the dying process left, and a record nobody can read - which must not
assert a cause at all.
"""

import asyncio
import json
import os
import time

from solus import crashnote, unitrecord
from test_core import make_app, run


def _boot(tmp_path, gap_s, clean=False, note=None, prior=0, said_at=None,
          record=None, marker=False, monkeypatch=None):
    """One boot with the last exit set up as asked.

    `record` is what the service manager says about the last main process
    (None means "this box cannot tell me"), and `marker` writes the
    clean-stop file the shutdown leaves behind."""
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
    if marker:
        crashnote.write_clean(app.cfg.data_dir)
    # the unit record is read from the box, so the test states it instead
    stated = record if record is not None else {
        "ok": False, "result": "", "code": "", "status": None,
        "why": "systemctl is not on this box"}
    if monkeypatch is not None:
        monkeypatch.setattr(unitrecord, "read", lambda *a, **k: stated)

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


#: what systemd had recorded when the deployed box died of SIGBUS at 22:04:27
SIGBUS = {"ok": True, "result": "core-dump", "code": "dumped", "status": 7,
          "why": ""}


def test_a_crash_is_named_as_ours_on_the_next_boot(tmp_path, monkeypatch):
    # THE WORDING IS THE POINT: it names the exception, and it says the
    # fault is Solus's rather than anything he asked for. Tidying it into
    # "I restarted" alone puts the flakiness back on his side of the table.
    app, said = _boot(tmp_path, 10, note={
        "ts": time.time() - 8, "type": "AttributeError",
        "msg": "no memguard"}, record=SIGBUS, monkeypatch=monkeypatch)
    assert len(said) == 1, said
    assert "something inside me broke" in said[0], said[0]
    assert "AttributeError" in said[0], said[0]
    assert "fault in Solus" in said[0], said[0]
    assert "not in anything you asked for" in said[0], said[0]
    # the note is the closer evidence: the trace says which one it used
    assert _traced(app, "restart_explained")[-1]["cause"] == "note"


def test_a_signal_death_names_the_signal(tmp_path, monkeypatch):
    # THE LIVE CASE (main 12-17): SIGBUS writes no note, and the boot said
    # "the host took me down" while systemd had recorded code=dumped,
    # status=7, Result=core-dump.
    app, said = _boot(tmp_path, 10, record=SIGBUS, monkeypatch=monkeypatch)
    assert len(said) == 1, said
    assert "signal 7 (SIGBUS)" in said[0], said[0]
    assert "dumped core" in said[0], said[0]
    assert "host" not in said[0], said[0]
    assert "stopped without warning" not in said[0], said[0]
    assert _traced(app, "restart_explained")[-1]["cause"] == "core"


def test_a_plain_kill_names_its_signal_without_calling_it_a_crash(tmp_path, monkeypatch):
    _app, said = _boot(tmp_path, 10, record={
        "ok": True, "result": "signal", "code": "killed", "status": 15,
        "why": ""}, monkeypatch=monkeypatch)
    assert len(said) == 1, said
    assert "signal 15 (SIGTERM)" in said[0], said[0]
    assert "dumped core" not in said[0], said[0]


def test_an_oom_kill_says_the_box_ran_out_of_memory(tmp_path, monkeypatch):
    _app, said = _boot(tmp_path, 10, record={
        "ok": True, "result": "oom-kill", "code": "killed", "status": 9,
        "why": ""}, monkeypatch=monkeypatch)
    assert "ran out of memory" in said[0], said[0]


def test_a_kill_on_a_box_with_no_service_manager_says_killed_from_outside(
        tmp_path, monkeypatch):
    # THE LIVE CASE (issue #297, A34, Termux): kill -9, then start.sh. The
    # boot line said prev_exit: killed and the line he read said it could not
    # find out why, because it went looking for systemctl before it read the
    # record it had just written. Its own record says the shutdown did not
    # run, which is all a phone needs.
    app, said = _boot(tmp_path, 17, record=None, monkeypatch=monkeypatch)
    assert len(said) == 1, said
    assert "killed from outside" in said[0], said[0]
    assert "17 seconds later" in said[0], said[0]
    assert "could not find out" not in said[0], said[0]
    assert "systemctl" not in said[0], said[0]
    assert "service manager" not in said[0], said[0]
    # still no invented cause: it does not call itself crashed, and it does
    # not blame the host
    for claimed in ("host", "crashed", "dumped core"):
        assert claimed not in said[0], (claimed, said[0])
    assert _traced(app, "restart_explained")[-1]["cause"] == "killed"
    assert _traced(app, "restart_cause_from_own_record"), (
        "the trace must say the line came from the box's own record")


def test_the_service_manager_still_wins_where_it_exists(tmp_path, monkeypatch):
    # the more specific source is not thrown away: it is the only one that
    # can name the signal (issue #297 keeps this path as it was)
    app, said = _boot(tmp_path, 10, record=SIGBUS, monkeypatch=monkeypatch)
    assert "signal 7 (SIGBUS)" in said[0], said[0]
    assert _traced(app, "restart_explained")[-1]["cause"] == "core"


def test_the_own_record_line_never_names_a_service_manager():
    # the mapping itself, both sides of it: the wording is what he reads on a
    # box where systemctl does not exist
    assert "killed from outside" in unitrecord.own_line("killed", 5)
    assert "no shutdown ran" in unitrecord.own_line("killed", 5)
    assert "stopped cleanly" in unitrecord.own_line("clean", 5)
    for kind in ("killed", "clean", "first"):
        line = unitrecord.own_line(kind, 5)
        assert "systemctl" not in line and "service manager" not in line, line
    assert unitrecord.own_cause("killed") == "killed"
    assert unitrecord.own_cause("KILLED") == "killed"
    assert unitrecord.own_cause("") == "first"
    # the cut-off line's clause for a kill comes from the same record
    assert "killed from outside" in unitrecord.short_line("killed")


def test_a_clean_stop_says_nothing(tmp_path, monkeypatch):
    # a deploy restarts cleanly; narrating it would be noise he cannot act on
    _app, said = _boot(tmp_path, 10, clean=True, record=SIGBUS, monkeypatch=monkeypatch)
    assert said == [], said


def test_a_clean_stop_is_known_from_the_marker_file_too(tmp_path, monkeypatch):
    # THE MARKER IS THE HALF A BROKEN STORE CANNOT LOSE: the flag lives in
    # the database, and the database is what a SIGBUS takes with it.
    app, said = _boot(tmp_path, 10, marker=True, record=SIGBUS, monkeypatch=monkeypatch)
    assert said == [], said
    assert not os.path.exists(
        os.path.join(app.cfg.data_dir, crashnote.CLEAN))


def test_a_stale_marker_does_not_pass_for_this_stop(tmp_path, monkeypatch):
    # written before the last pulse, so it describes a stop that already
    # happened: this process still died without one
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    app.store.kv_set("alive_ts", str(time.time() - 10))
    app.store.kv_set("clean_exit", "0")
    crashnote.write_clean(app.cfg.data_dir)
    with open(os.path.join(app.cfg.data_dir, crashnote.CLEAN), "w") as fh:
        json.dump({"ts": time.time() - 600, "reason": "shutdown"}, fh)
    monkeypatch.setattr(unitrecord, "read", lambda *a, **k: SIGBUS)
    try:
        run(app._boot_recovery())
        said = [b for k, b in app.tg.sent if k == "text"]
    finally:
        srv.stop()
    assert len(said) == 1 and "signal 7 (SIGBUS)" in said[0], said


def test_a_streak_is_counted_in_the_same_line(tmp_path, monkeypatch):
    _app, said = _boot(tmp_path, 10, prior=3, note={
        "ts": time.time() - 8, "type": "KeyError", "msg": "loop"},
        monkeypatch=monkeypatch)
    assert len(said) == 1, said
    assert "4 restarts in the last hour" in said[0], said[0]


def test_a_crash_loop_is_explained_once_a_quarter_hour(tmp_path, monkeypatch):
    # twelve identical messages an hour is not more informative than one
    _app, said = _boot(tmp_path, 10, prior=1,
                       said_at=time.time() - 120, monkeypatch=monkeypatch)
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


def test_the_unit_record_reader_parses_what_systemctl_prints():
    # the exact shape the acceptance verifier saw on the deployed box
    got = unitrecord.parse(
        "Result=core-dump\nExecMainCode=dumped\nExecMainStatus=7\n")
    assert got == {"Result": "core-dump", "ExecMainCode": "dumped",
                   "ExecMainStatus": "7"}, got
    rec = {"ok": True, "result": got["Result"], "code": got["ExecMainCode"],
           "status": 7, "why": ""}
    cause = unitrecord.cause(rec)
    assert cause["kind"] == "core" and cause["signal"] == 7, cause


def test_a_missing_systemctl_is_an_unreadable_record(monkeypatch):
    # the reader never raises, and its failure is a reason, not a cause
    def boom(*a, **k):
        raise FileNotFoundError("systemctl")
    monkeypatch.setattr(unitrecord.subprocess, "run", boom)
    rec = unitrecord.read()
    assert rec["ok"] is False and "systemctl" in rec["why"], rec
    assert unitrecord.cause(rec)["kind"] == "unknown"
