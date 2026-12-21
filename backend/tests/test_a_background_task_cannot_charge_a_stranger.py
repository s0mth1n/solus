"""A background task's death is charged to the task, never to the next test.

#465: something starts a `Telegram.poll` task, the poller raises
`RuntimeError: Telegram refused the bot token (HTTP 401)` on a runner with no
valid token, nobody awaits it, and asyncio reports "Task exception was never
retrieved" when the task is collected - which is after the test that started it
has ended, so the loop's handler hands the failure to whichever test is running
then. Measured on main: `test_the_answer_path_claims_before_it_speaks` and
`test_the_door_matches_the_offer` charged on four branches in four separate
runs, and both pass alone. #425 is the same shape with a `_progress_watch` left
running on a partially-built `Solus`.

Two halves, and both are asked here:

  * a runner that cannot poll starts no poller at all
    (`test_a_runner_that_cannot_poll_starts_no_poller`), which is the half that
    keeps CI - where no runner can have a bot token - from putting a 401 in
    flight in the first place;
  * a poller that does start has its death retrieved, so nothing is left for
    asyncio to hand to a stranger
    (`test_a_dead_poller_is_charged_to_the_poller_not_the_next_test`), driven
    the way the failing runs did it: the supervisor started and cancelled the
    way a test ends.

THE BITE, MEASURED: on the tree before `solus/bgtasks.py`, 59 of the 60 cycles
in the second test left an unread 401 (every cycle on the runs tried), and the
first test reds on the assertion that no poll was ever attempted.
"""
import asyncio
import gc

import httpx

from solus.telegram import Telegram
from test_core import make_app


def _refuse_401(request):
    """The Bot API's answer to a token that is not a bot's."""
    return httpx.Response(401, json={"ok": False, "error_code": 401,
                                     "description": "Unauthorized"})


class _NoToken:
    """A transport that says what CI knows: there is no token to poll with."""

    has_message_ids = True

    def __init__(self):
        self.polled = 0

    def can_poll(self):
        return False

    async def poll(self):
        self.polled += 1
        raise AssertionError("a poller with no token was started")

    async def send(self, *a, **k):
        return 1

    async def close(self):
        pass


def _watched(app):
    """(trace pairs, app.trace) with every trace line kept for the asserts."""
    seen = []
    real = app.trace

    def watched(event, **kw):
        seen.append((event, kw))
        return real(event, **kw)

    app.trace = watched
    return seen


def test_a_runner_that_cannot_poll_starts_no_poller(tmp_path):
    """No token, no poller: the loop waits instead of dying on a 401.

    The poller is what put the unread 401 in flight on CI, and a runner there
    cannot have a token, so the only thing starting one ever does is fail. The
    supervisor must not call it either: a client that cannot poll is not a
    death to count, retry and report.
    """
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    app.tg = _NoToken()
    app._stopping = False
    seen = _watched(app)

    async def go():
        sup = asyncio.create_task(app._poll_supervisor())
        try:
            await asyncio.sleep(0.1)     # long enough for a poller to start
            assert app.tg.polled == 0, (
                "a poller was started on a runner that cannot poll")
        finally:
            sup.cancel()
            try:
                await sup
            except asyncio.CancelledError:
                pass

    try:
        asyncio.run(go())
    finally:
        srv.stop()
    events = [e for e, _ in seen]
    assert "poll_not_started" in events, events
    assert "poll_died" not in events, (
        "a client that cannot poll was counted as a death: " + str(events))


def test_a_dead_poller_is_charged_to_the_poller_not_the_next_test(tmp_path):
    """THE LEAK, in the shape the runs that charged innocent tests had.

    A poller with a token the API refuses, the supervisor cancelled the way a
    test ends. Before the guard the poll task was left holding an unread 401
    and asyncio handed it to whatever ran next; here the failure must be
    retrieved, named as the poller's, and the unrelated work that follows must
    come through untouched.
    """
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    app.tg = Telegram("tok", [42], app.store)
    app.tg._client = httpx.AsyncClient(
        transport=httpx.MockTransport(_refuse_401))
    seen = _watched(app)
    reported = []

    async def unrelated():
        """The test that would have been charged: nothing to do with Telegram."""
        await asyncio.sleep(0.01)
        return "ok"

    async def go():
        loop = asyncio.get_running_loop()
        loop.set_exception_handler(lambda _l, ctx: reported.append(ctx))
        for _ in range(60):
            app._stopping = False
            sup = asyncio.create_task(app._poll_supervisor())
            await asyncio.sleep(0)      # the poll task exists and has run
            sup.cancel()                # ... and the test ends here
            try:
                await sup
            except asyncio.CancelledError:
                pass
            await asyncio.sleep(0)
        assert await unrelated() == "ok"

    try:
        asyncio.run(go())
    finally:
        srv.stop()
    # collection is what used to print "Task exception was never retrieved":
    # the task is dropped after its loop is gone, and the loop's handler - this
    # test's recorder - is where it surfaced, under whichever test ran then
    gc.collect()
    never = [c for c in reported
             if "never retrieved" in str(c.get("message", ""))]
    assert not never, (
        "a dead poller was left for asyncio to hand to the next test: "
        + repr(never[:1]))
    charged = [kw for event, kw in seen
               if event == "bg_task_failed" and kw.get("name") == "telegram:poll"]
    assert charged, (
        "nothing named the poller's failure, so retrieving it silenced it "
        "instead of charging it: " + repr([e for e, _ in seen][-5:]))
    assert "401" in charged[0].get("err", ""), charged[0]


def test_a_task_that_cannot_run_is_never_created(tmp_path):
    """The guard itself: a refusal creates no task and leaves no coroutine."""
    from solus import bgtasks
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    seen = _watched(app)

    async def work():
        raise AssertionError("this task should never have been started")

    async def go():
        coro = work()
        task = bgtasks.start(coro, name="refused:test", owner=app,
                             needs=lambda: "no reason to run")
        assert task is None, task
        assert coro.cr_frame is None, (
            "the refused coroutine was left open, which is the other warning "
            "(\"coroutine was never awaited\")")
        await asyncio.sleep(0)

    try:
        asyncio.run(go())
    finally:
        srv.stop()
    events = [e for e, _ in seen]
    assert "bg_task_not_started" in events, events


def test_a_loop_that_refuses_a_factory_still_has_its_task_retrieved(tmp_path):
    """THE FALLBACK: the guard has two independent paths.

    `watch()` installs a factory, and a loop can refuse that - a harness that
    swaps the loop policy, a future Python, a test that keeps its own. If the
    factory were the only path, a refused one would put the defect straight
    back. `start()` therefore attaches its own callback as well, and this is
    the loop that proves it: no factory, and the failure is still retrieved and
    still named.
    """
    from solus import bgtasks
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    seen = _watched(app)
    reported = []

    async def dies():
        raise RuntimeError("no factory on this loop")

    async def go():
        loop = asyncio.get_running_loop()
        loop.set_exception_handler(lambda _l, ctx: reported.append(ctx))

        def _refuse(factory):
            raise AttributeError("this loop takes no task factory")

        loop.set_task_factory = _refuse      # the refusal, made real
        task = bgtasks.start(dies(), name="guard:no-factory", owner=app)
        assert task is not None
        await asyncio.sleep(0.05)

    try:
        asyncio.run(go())
    finally:
        srv.stop()
    gc.collect()
    assert not [c for c in reported
                if "never retrieved" in str(c.get("message", ""))], reported
    failed = [kw for event, kw in seen if event == "bg_task_failed"]
    assert failed and failed[0].get("name") == "guard:no-factory", seen
    assert "no factory on this loop" in failed[0].get("err", ""), failed[0]


def test_a_task_that_dies_is_named_and_retrieved(tmp_path):
    """A started task that raises is retrieved, and its failure is named."""
    from solus import bgtasks
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    seen = _watched(app)
    reported = []

    async def dies():
        raise RuntimeError("the guard's own error")

    async def go():
        loop = asyncio.get_running_loop()
        loop.set_exception_handler(lambda _l, ctx: reported.append(ctx))
        task = bgtasks.start(dies(), name="guard:test", owner=app)
        assert task is not None
        await asyncio.sleep(0.05)

    try:
        asyncio.run(go())
    finally:
        srv.stop()
    gc.collect()
    assert not [c for c in reported
                if "never retrieved" in str(c.get("message", ""))], reported
    failed = [kw for event, kw in seen if event == "bg_task_failed"]
    assert failed and failed[0].get("name") == "guard:test", seen
    assert "the guard's own error" in failed[0].get("err", ""), failed[0]
