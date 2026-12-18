import asyncio, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_core import make_app, run

def drive(tmp_path, ask, front=None, seed=None, mem=None, mid=3):
    queue = list(front or [{"content": "ok"}])
    def step(body):
        return queue.pop(0) if queue else {"content": "ok"}
    mq = list(mem or [{"content": "NOTHING"}])
    def mstep(body):
        return mq.pop(0) if mq else {"content": "NOTHING"}
    app, srv = make_app(tmp_path, {"front": [step],
                                   "worker": [lambda b: {"content": "ok"}],
                                   "memory": [mstep],
                                   "supersede": [lambda b: {"content": "no"}]})
    app.cfg.auto_memory = True
    if seed:
        seed(app)
    events = []
    orig = app.trace
    app.trace = lambda e, **f: (events.append((e, f)), orig(e, **f))
    async def go():
        await app.handle({"text": ask, "message_id": mid})
        for _ in range(120):
            await asyncio.sleep(0.02)
    run(go())
    srv.stop()
    rem = [dict(r) for r in app.store.db.execute("SELECT text,due FROM reminders").fetchall()]
    sch = [dict(r) for r in app.store.db.execute("SELECT text,cron FROM schedules").fetchall()]
    mm = [dict(r) for r in app.store.db.execute("SELECT kind,text FROM memory WHERE superseded_by IS NULL").fetchall()]
    said = [b for k, b in app.tg.sent if k == "text"]
    print("\n#####", ask)
    print("EV:", [e for e, _f in events])
    print("REM:", rem, "SCH:", sch, "MEM:", mm)
    print("SAID:", said)

def seed_dentist(app):
    app.store.reminder_add(time.time() + 3600, "call the dentist")

def test_cancel_live_auto_memory(tmp_path):
    drive(tmp_path, "Cancel the reminder that says to call the dentist",
          seed=seed_dentist, mem=[{"content": "fact: cancel the reminder that says to call the dentist"}])

def test_cancel_no_target_auto_memory(tmp_path):
    drive(tmp_path, "Cancel the reminder that says to call the dentist",
          mem=[{"content": "fact: cancel the reminder that says to call the dentist"}])

def test_daily_auto_memory(tmp_path):
    drive(tmp_path, "remind me to check the box at 12:30 am every day",
          mem=[{"content": "fact: daily reminder at 12:30 am to check the box"}])

def test_cancel_loose_phrasing(tmp_path):
    drive(tmp_path, "I want to cancel the reminder that says to call the dentist",
          seed=seed_dentist,
          front=[{"tool_calls": [("set_reminder", {"text": "cancel the reminder that says to call the dentist", "when": "in 1 hour"})]},
                 {"content": "Done."}],
          mem=[{"content": "fact: cancel the reminder that says to call the dentist"}])
