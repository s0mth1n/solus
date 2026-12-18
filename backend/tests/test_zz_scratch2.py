import asyncio, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_core import make_app, run

def drive(tmp_path, ask, seed=None, mid=3, front=None):
    queue = list(front or [{"content": "ok"}])
    def step(body):
        return queue.pop(0) if queue else {"content": "ok"}
    app, srv = make_app(tmp_path, {"front": [step],
                                   "worker": [lambda b: {"content": "ok"}],
                                   "memory": [lambda b: {"content": "NOTHING"}],
                                   "supersede": [lambda b: {"content": "no"}]})
    if seed:
        seed(app)
    events = []
    orig = app.trace
    app.trace = lambda e, **f: (events.append((e, f)), orig(e, **f))
    async def go():
        await app.handle({"text": ask, "message_id": mid})
        for _ in range(80):
            await asyncio.sleep(0.02)
    run(go())
    srv.stop()
    rem = [dict(r) for r in app.store.db.execute("SELECT id,text,due,fired FROM reminders").fetchall()]
    sch = [dict(r) for r in app.store.db.execute("SELECT id,text,cron,every_seconds FROM schedules").fetchall()]
    mem = [dict(r) for r in app.store.db.execute("SELECT id,kind,text FROM memory WHERE superseded_by IS NULL").fetchall()]
    said = [b for k, b in app.tg.sent if k == "text"]
    return events, rem, sch, mem, said

def show(tag, events, rem, sch, mem, said):
    print("\n#####", tag)
    print("EVENTS:", [e for e, _f in events])
    print("REMINDERS:", rem)
    print("SCHEDULES:", sch)
    print("MEMORY:", mem)
    print("SAID:", said)

def seed_dentist(app):
    app.store.reminder_add(time.time() + 3600, "call the dentist")

def test_a_cancel_with_a_live_reminder(tmp_path):
    show("A cancel live", *drive(tmp_path, "Cancel the reminder that says to call the dentist", seed=seed_dentist))

def test_b_cancel_nothing(tmp_path):
    show("B cancel none", *drive(tmp_path, "Cancel the reminder that says to call the dentist"))

def test_c_daily(tmp_path):
    show("C daily 12:30am", *drive(tmp_path, "remind me to check the box at 12:30 am every day"))

def test_d_once(tmp_path):
    show("D tomorrow 5pm", *drive(tmp_path, "remind me to call the dentist tomorrow at 5pm"))
