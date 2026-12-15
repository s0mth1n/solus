"""A correction to a task that has just finished is not a fragment of the
conversation that produced it: it starts its own turn at once, the way
Temporal's Signal-with-Start delivers to the running execution if there
is one and starts a new one otherwise (MIT,
https://docs.temporal.io/design-patterns/signal-with-start)."""
import asyncio
import time

from test_core import make_app, run


def _seed_finished_task(app, ago: float) -> None:
    now = time.time()
    app.store.db.execute(
        "INSERT INTO tasks (title, brief, status, created, finished) "
        "VALUES ('pune weather', 'check the weather in pune', 'done', ?, ?)",
        (now - ago - 30, now - ago))
    app.store.db.commit()


def _front_calls(srv, needle: str) -> list:
    out = []
    for r in srv.requests:
        blob = " ".join(str(m.get("content", ""))
                        for m in (r.get("messages") or []))
        if needle in blob:
            out.append(blob)
    return out


def test_a_correction_after_a_finished_task_starts_its_own_turn(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "got it"}] * 4,
                                   "worker": [{"content": "done"}]})
    app.cfg.burst_debounce = 5          # production windows: a correction
    app.cfg.chain_hold = 14             # used to sit in these for 19s
    app.cfg.chain_max_hold = 90
    _seed_finished_task(app, ago=2.0)

    async def go():
        t0 = time.time()
        await app._route({"text": "actually i meant bangalore",
                          "message_id": 1})
        while time.time() - t0 < 3.0:
            if _front_calls(srv, "bangalore"):
                return
            await asyncio.sleep(0.05)
        raise AssertionError(f"the correction sat in the merge window: "
                             f"{srv.requests}")

    run(go())
    srv.stop()
