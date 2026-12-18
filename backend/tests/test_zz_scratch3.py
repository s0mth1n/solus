import asyncio, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_core import make_app, run

def drive(tmp_path, ask, front=None, mid=3):
    queue = list(front or [{"content": "ok"}])
    def step(body):
        return queue.pop(0) if queue else {"content": "ok"}
    app, srv = make_app(tmp_path, {"front": [step],
                                   "worker": [lambda b: {"content": "ok"}],
                                   "memory": [lambda b: {"content": "NOTHING"}],
                                   "supersede": [lambda b: {"content": "no"}]})
    events = []
    orig = app.trace
    app.trace = lambda e, **f: (events.append((e, f)), orig(e, **f))
    async def go():
        await app.handle({"text": ask, "message_id": mid})
        for _ in range(80):
            await asyncio.sleep(0.02)
    run(go())
    srv.stop()
    rem = [dict(r) for r in app.store.db.execute("SELECT text,due FROM reminders").fetchall()]
    sch = [dict(r) for r in app.store.db.execute("SELECT text,cron FROM schedules").fetchall()]
    mem = [dict(r) for r in app.store.db.execute("SELECT kind,text FROM memory WHERE superseded_by IS NULL").fetchall()]
    said = [b for k, b in app.tg.sent if k == "text"]
    print("\n#####", ask)
    print("EV:", [e for e, _f in events])
    print("REM:", rem, "SCH:", sch, "MEM:", mem)
    print("SAID:", said)

ASK_VARIANTS = [
    "remind me daily at 12:30 am to check the box",
    "set a daily reminder at 12:30 am to check the box",
    "remind me to check the box daily at 12:30 am",
    "a daily reminder at 12:30 am to check the box",
]

def test_variants(tmp_path):
    for i, ask in enumerate(ASK_VARIANTS):
        drive(tmp_path / f"v{i}", ask)

def test_variants_model_remembers(tmp_path):
    for i, ask in enumerate(ASK_VARIANTS):
        drive(tmp_path / f"m{i}", ask,
              front=[{"tool_calls": [("remember", {"text": ask})]},
                     {"content": "Got it."}])
