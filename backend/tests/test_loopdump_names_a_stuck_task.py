"""A dump that cannot name a task that is provably stuck is decoration.

Three deploys were diagnosed from a dump written by something outside this
tree, and the numbers in it could not be told apart: no loop id, no thread
id, no clock named, no task's await. This asserts the dump we do have names
the task, the await it is parked on, and the loop it belongs to, using a task
that cannot be anything but stuck - parked on a future nothing completes.
"""
import asyncio
import threading
import time
import types

from solus import agent as agentmod


class _Fake:
    """Just enough of the agent for the dump: it is a method, not a class."""

    def __init__(self, data_dir, loop):
        self.cfg = types.SimpleNamespace(data_dir=str(data_dir))
        self._loop = loop
        self._handler_loop_id = id(loop)
        self.tg = types.SimpleNamespace(_last_poll_ok=time.time() - 3)

    def _awaiting(self, task):
        return agentmod.Solus._awaiting(self, task)


def test_the_dump_names_a_task_parked_on_a_future(tmp_path):
    loop = asyncio.new_event_loop()
    parked = threading.Event()

    async def stuck_worker():
        fut = loop.create_future()        # nothing ever completes this
        parked.set()
        await fut

    tasks = []

    def run():
        tasks.append(loop.create_task(stuck_worker(), name="stuck-worker"))
        loop.run_forever()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        assert parked.wait(5), "the parked task never started"
        text = agentmod.Solus._dump_tasks(_Fake(tmp_path, loop), "test",
                                          loop=loop)
    finally:
        for t in tasks:
            t.cancel()
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.close()

    assert "stuck-worker" in text, text
    # the await it is parked on: the coroutine, then the iterator over the
    # future nothing completes. FutureIter cannot be unwrapped (its
    # __reduce__ raises), so naming it is as far as a dump can honestly go.
    assert "awaiting: stuck_worker -> FutureIter" in text, text
    # the facts three deploys could not answer, in the same block
    assert f"loop: id={id(loop)}" in text, text
    assert "written by thread ident=" in text, text
    assert "clocks: time.time()=" in text and "loop.time()=" in text, text
    assert "telegram poll: answered 3." in text, text
    assert (tmp_path / "loopdump.log").exists()
