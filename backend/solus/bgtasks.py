"""Where a background task starts, and where its failure is collected (12-21).

THE DEFECT (#465, #425). A task started and never awaited is a failure with no
owner. asyncio reports it when the task is collected - "Task exception was
never retrieved" - and by then whoever started it has moved on, so the loop's
handler hands the failure to whatever is running then. Measured on main:
`Telegram.poll` raising "Telegram refused the bot token (HTTP 401)" on a
runner with no valid token charged `test_the_answer_path_claims_before_it_speaks`
and `test_the_door_matches_the_offer` on four branches in four separate runs,
and both pass alone; #425 is the same shape with a `_progress_watch` left
running on a partially-built `Solus`, which charged `test_vision_surface`.

THE GUARD IS AT THE POINT OF CREATION, NOT AT THE CALL SITES. `watch(loop)`
installs a task factory on the loop: from then on EVERY task that loop creates
- through `start()` below, through a bare `asyncio.create_task`, through a
library - carries a done callback that reads its exception. So no failure is
left for asyncio to hand to a stranger: it is named (coroutine, error) and
traced by the owner that started it, and a task that ends by cancellation is
not a failure. Two fixes at the two call sites would have left the third one
to be discovered next week, which is how #425 and #465 were found.

WHAT THE LOOP-WIDE FACTORY COSTS, WRITTEN DOWN SO NOBODY IS SURPRISED BY IT
IN SIX WEEKS: a library task that used to die loudly now dies quietly. The
factory covers asyncio's own tasks too, and an unowned task is retrieved in
silence rather than printed at collection time (the reason is in `_retrieve`).
It is still recorded in the sense that matters here - retrieved, so it can no
longer be charged to a stranger - but it no longer reaches stderr. That is the
trade this defect asks for.

`start()` is the same guard for a task the app knows by name, and adds the rule
that goes with it:

    NOTHING THAT CANNOT RUN IS STARTED. `needs` is asked before the task
    exists, and a reason it gives means no task at all: the poller on a box
    with no bot token (#465 - on CI no runner can have one, so a poller there
    only ever puts a 401 in flight), a progress watch on an app that was never
    built (#425). The coroutine is closed on refusal, so the refusal does not
    become the other warning, "coroutine was never awaited".
"""
from __future__ import annotations

import asyncio
import weakref

#: the loops whose task factory is ours; weak, so a test's loop is collectable
_WATCHED = weakref.WeakSet()

#: how much of a failure's text a trace line carries
ERR_MAX = 160


def watch(loop=None) -> None:
    """Make every task this loop creates have its exception retrieved.

    Idempotent, and chained: a factory already installed (by a test, or by a
    library) is kept and called first, so nothing loses behaviour it had.
    Best effort - a loop mid-teardown, or one that will not take a factory,
    leaves the caller exactly as it was.
    """
    if loop is None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
    try:
        if loop in _WATCHED:
            return
        previous = loop.get_task_factory()
        loop.set_task_factory(_factory(previous))
        _WATCHED.add(loop)
    except (AttributeError, TypeError, RuntimeError):
        return


def _factory(previous):
    def make(loop, coro, **kw):
        task = (previous(loop, coro, **kw) if previous is not None
                else _task(loop, coro, **kw))
        _retrieve_later(task)
        return task
    return make


def _task(loop, coro, **kw):
    """A Task with only the keywords this interpreter's Task takes."""
    try:
        return asyncio.Task(coro, loop=loop, **kw)
    except TypeError:           # a keyword a later Python added
        for name in ("context", "eager_start", "name"):
            kw.pop(name, None)
        return asyncio.Task(coro, loop=loop, **kw)


def _retrieve_later(task) -> None:
    """Attach the retrieval callback once, whoever asks for it.

    Called by the factory for every task, and again by `start()` for the task
    it just made: a loop that refuses a task factory would otherwise leave the
    guarded task with nobody reading it, which is the whole defect (#465). The
    marker is what keeps the second call from adding a second callback and
    tracing the same death twice.
    """
    if getattr(task, "solus_watched", False):
        return
    try:
        task.add_done_callback(_retrieve)
        task.solus_watched = True
    except Exception:           # noqa: BLE001 - the task is already started
        return


def _retrieve(task) -> None:
    """Read the task's result, so its death is never left to collection.

    THIS IS THE WHOLE FIX FOR #465: `task.exception()` is what marks the
    exception retrieved. A task that is awaited anyway loses nothing by it -
    the exception stays set and `await task` still raises it (measured) - and a
    cancelled task has no exception to read.

    A TASK WITH NO OWNER IS RETRIEVED IN SILENCE, ON PURPOSE. The factory also
    covers the tasks asyncio makes for itself - the inner task of a `wait_for`,
    each child of a `gather` - and those are read by whoever awaits them, so a
    line here would be noise about a failure that was handled (measured:
    `wait_for`, `gather(return_exceptions=True)` and a bare `gather` all trace
    nothing). Only a task `start()` named carries an owner to be traced to, and
    that is the one whose death nobody else is watching.
    """
    if task.cancelled():
        return
    try:
        exc = task.exception()
    except (asyncio.CancelledError, asyncio.InvalidStateError):
        return
    if exc is None or not getattr(task, "solus_report", True):
        return
    _trace(getattr(task, "solus_owner", None), "bg_task_failed",
           name=_name(task), err=f"{type(exc).__name__}: {exc}"[:ERR_MAX])


def start(coro, *, name: str = "", owner=None, needs=None,
          report: bool = True):
    """Start a background task, or refuse to and say why (None when refused).

    `needs` is the one thing the task depends on: a callable that returns ""
    when the task may run, or the words for why it may not. `report=False` is
    for a task whose failure the caller reports itself (the poll supervisor
    says its own line): the exception is still retrieved, so it is still
    charged to the task and never to a stranger.
    """
    why = _refusal(needs)
    if why:
        _close(coro)
        _trace(owner, "bg_task_not_started", name=name, why=why)
        return None
    watch()
    task = asyncio.ensure_future(coro)
    _retrieve_later(task)       # a no-op when the factory already did it
    if name:
        try:
            task.set_name(name)
        except (AttributeError, TypeError):
            pass
    task.solus_owner = owner
    task.solus_report = report
    return task


def _refusal(needs) -> str:
    if needs is None:
        return ""
    try:
        return str(needs() or "")
    except Exception as e:      # noqa: BLE001 - an unreadable need is a refusal
        return f"its precondition could not be read ({type(e).__name__})"


def _close(coro) -> None:
    """A coroutine that is never started must be closed, not dropped."""
    try:
        coro.close()
    except (AttributeError, RuntimeError):
        pass


def _name(task) -> str:
    try:
        return task.get_name()
    except (AttributeError, TypeError):
        return ""


def _trace(owner, event: str, **kw) -> None:
    trace = getattr(owner, "trace", None)
    if trace is None:
        return
    try:
        trace(event, **kw)
    except Exception:           # noqa: BLE001 - a trace never breaks a task
        pass
