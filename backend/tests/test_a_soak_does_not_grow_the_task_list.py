"""A soak that keeps its task list and its file descriptors flat.

Solus is meant to run for months on a small box, and nothing measured whether
it grows: every other test starts a fresh app and checks one behaviour. This
runs the engine in stick/soak.py for 200 mixed turns and compares the two
things that grow silently - asyncio tasks that are never reaped and file
descriptors that are never closed - against a reading taken once the run has
settled, at turn 20.

The margin is small and fixed on purpose. A leak of one task or one descriptor
per turn is 180 by the end, which is far outside it, and the bound does not
scale with the turn count, so it cannot quietly follow a leak upwards.
"""
import asyncio

from stick import soak
from test_core import make_app, run

BASE_TURN = 20
END_TURN = 200
TASK_MARGIN = 3
FD_MARGIN = 4


def _soak(tmp_path):
    app, srv = make_app(tmp_path, {"front": [soak.front_step],
                                   "worker": [soak.worker_step]})

    async def go():
        delivery = asyncio.create_task(app._delivery_loop())
        try:
            return await soak.drive(app, turns=END_TURN, every=BASE_TURN)
        finally:
            delivery.cancel()
            srv.stop()

    return run(asyncio.wait_for(go(), 180))


def test_a_two_hundred_turn_soak_keeps_tasks_and_descriptors_flat(tmp_path):
    result = _soak(tmp_path)
    assert result["turns"] == END_TURN
    assert result["errors"] == 0, result["errors"]
    samples = {s["turn"]: s for s in result["samples"]}
    base, end = samples[BASE_TURN], samples[END_TURN]
    assert end["tasks"] <= base["tasks"] + TASK_MARGIN, (
        "asyncio tasks grew over the soak", base["tasks"], end["tasks"])
    assert end["fds"] <= base["fds"] + FD_MARGIN, (
        "open file descriptors grew over the soak", base["fds"], end["fds"])
