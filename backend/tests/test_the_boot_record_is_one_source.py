"""#297 follow-up: the boot line and the boot trace come from one record.

The count of cut-off work is the length of the list the line names, and the
downtime is exact after a clean stop (from the stop's own time) and a range
after a kill (between the last pulse and the pulse that never came). Before,
the count took every open turn, including a reply the record showed had
landed, and the downtime was measured from the last pulse, which said 68
seconds for a 40-second outage."""
import asyncio
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))
from test_core import make_app, run  # noqa: E402
from stick import backonline, crashnote, unitrecord  # noqa: E402


def _boot(tmp_path, monkeypatch, pulse_ago, clean_ago=None, task=None,
          turns=(), alive=None):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    now = time.time()
    app.store.kv_set("alive_ts", alive or str(now - pulse_ago))
    app.store.kv_set("clean_exit", "1" if clean_ago is not None else "0")
    if clean_ago is not None:
        crashnote.write_clean(app.cfg.data_dir)
        p = os.path.join(app.cfg.data_dir, crashnote.CLEAN)
        with open(p, "w", encoding="utf-8") as fh:
            json.dump({"ts": now - clean_ago, "reason": "shutdown"}, fh)
    if task:
        app.store.db.execute(
            "INSERT INTO tasks (title, brief, status, created) "
            "VALUES (?, ?, 'running', ?)", (task, task, now - 60))
        app.store.db.commit()
    for t in turns:
        app.store.turn_begin("app", t)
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


def _boot_trace(app):
    with open(app._log_path, encoding="utf-8") as fh:
        rows = [json.loads(ln) for ln in fh if ln.strip().startswith("{")]
    return [r for r in rows if r.get("event") == "boot"][-1]


def test_a_kill_counts_the_work_it_cut_off(tmp_path, monkeypatch):
    app, said = _boot(tmp_path, monkeypatch, 40,
                      task="Compare the three laptops",
                      turns=("book me a cab to the airport at six",))
    named = [s for s in said if "Compare the three laptops" in s
             or "book me a cab" in s]
    tasks_named = sum(s.count("Compare the three laptops") for s in said)
    turns_named = sum(s.count("book me a cab") for s in said)
    assert tasks_named == 1 and turns_named == 1, said
    assert _boot_trace(app)["interrupted"] == 2, (_boot_trace(app), named)


def test_a_turn_whose_reply_landed_is_not_counted(tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    srv.stop()
    # a turn caught mid-send whose reply the record shows was written
    tid = app.store.turn_begin("app", "what time is it in Tokyo")
    app.store.turn_close(tid, "sending")
    app.store.said_add("m-81", None, tid, "It is 9 PM in Tokyo.")
    app2, said = _boot(tmp_path, monkeypatch, 40)
    assert not any("Tokyo" in s for s in said), said
    assert _boot_trace(app2)["interrupted"] == 0, _boot_trace(app2)


def test_downtime_after_a_kill_is_a_range(tmp_path, monkeypatch):
    app, said = _boot(tmp_path, monkeypatch, 50)
    row = _boot_trace(app)
    assert row["prev_exit"] == "killed", row
    assert row["down_s"] == 50 and row["down_least"] == 30, row
    assert backonline.down_words(30, 50) == \
        "under a minute (between 30 and 50 seconds)"
    assert backonline.down_words(55, 75) == "between 55 and 75 seconds"
    # twenty seconds of doubt on a ten-minute outage changes nothing he
    # would act on, so the line keeps one figure
    app, said = _boot(tmp_path / "long", monkeypatch, 610)
    assert any("I was down for 10 minutes." in s for s in said), said
    assert _boot_trace(app)["down_least"] == 590, _boot_trace(app)


def test_downtime_after_a_clean_stop_is_exact(tmp_path, monkeypatch):
    app, said = _boot(tmp_path, monkeypatch, 415, clean_ago=400)
    row = _boot_trace(app)
    assert row["prev_exit"] == "clean", row
    assert row["down_s"] == 400 and row["down_least"] == 400, row
    assert any("I was down for 6 minutes." in s for s in said), said


def test_a_future_stamp_is_not_a_long_outage(tmp_path, monkeypatch):
    app, said = _boot(tmp_path, monkeypatch, 0,
                      alive=str(time.time() + 3600))
    row = _boot_trace(app)
    assert row["down_s"] is None and row["down_least"] is None, row
    assert not any("I was down for" in s for s in said), said
