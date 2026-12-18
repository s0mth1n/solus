import asyncio, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_core import make_app, run

INCIDENT = "Background job started: id 1, title sleep 300"
SOFTER = ("I did not call a tool because the ask was a one-off background job "
          "that I can handle from my own state. The job is already running "
          "(task 41) and will finish on its own. I am not describing the "
          "outcome, I am simply confirming the job is active and I will "
          "report the result when it stops.")

def test_repro(tmp_path):
    queue = [{"content": INCIDENT}, {"content": SOFTER}]
    def step(body):
        return queue.pop(0) if queue else {"content": "ok"}
    app, srv = make_app(tmp_path, {"front": [step],
                                   "worker": [lambda b: {"content": "ok"}],
                                   "memory": [lambda b: {"content": ""}]})
    events = []
    orig = app.trace
    app.trace = lambda e, **f: (events.append((e, f)), orig(e, **f))
    async def go():
        await app.handle({"text": "Run this in the background: sleep 25; echo done-marker-1234 . Tell me only once it has actually finished, and tell me what it printed.",
                          "message_id": 3})
        for _ in range(80):
            await asyncio.sleep(0.02)
    run(go())
    srv.stop()
    print("EVENTS:", [e for e, _f in events])
    print("SAID:", [b for k, b in app.tg.sent if k == "text"])
