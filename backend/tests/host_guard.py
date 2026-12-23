"""What a test run may not do to the box it runs on (12-19).

Three things a full suite run did to the host, all found on a run and not
argued:

1. IT WROTE TO LIVE PATHS. shellrun.workspace_root() defaults to
   /var/lib/stick-work, which on the deployed box is the agent's real shell
   workspace, and it appeared within the first minute of a root run. conftest
   pins STICK_WORKSPACE_ROOT to a path that cannot exist, but a test that
   clears the variable, or a code path that falls back to the default, still
   reached the real one - and as root nothing stops it. So the suite process
   carries an audit hook: any write, create, delete, chmod, rename or child cwd
   under a live path is refused with PermissionError (what a non-root box
   answers anyway) and recorded, and the test that did it fails at teardown
   naming the operation. Reads are allowed: a test asking whether the folder
   exists changes nothing.

2. IT LEFT PROCESSES RUNNING. A score audit started through /score, the pytest
   it started and a `sleep 31337` were all still alive minutes after pytest
   exited. A child that opens its own session is reparented away from the test
   and a ppid check cannot see it, so each test gets a tag in its environment
   instead: every process exec'd from the test inherits it, whatever its
   session, and a process still carrying the tag when the test is over is a
   leftover. It is killed (its group, when that is not ours) and the test fails
   naming its command line. A process started with an environment built from
   nothing does not carry the tag; that is the one thing this cannot see.

3. IT LEFT TASKS RUNNING, AND A LEAKED TASK IS A LOST WRITE (12-21). The
   process arm cannot see this one: a task lives inside this interpreter.
   Measured: conftest closes the app's store at teardown, a task the test left
   parked writes to it afterwards, sqlite3 raises
   `ProgrammingError: Cannot operate on a closed database`, and asyncio hands
   that to the loop's own handler - "Task exception was never retrieved" -
   which pytest never reads. The test that leaked it passes, the write is
   gone, and the next test in the file is the one a reader blames. Two arms,
   because neither sees the whole class:

   - THE SNAPSHOT ARM: `tasks_snapshot()` before a test and
     `tasks_leaked(before)` at its teardown, over `asyncio.all_tasks()` for
     every loop this process has made. A task still running when its test ends
     is named - its coroutine and the frame it is parked on - and cancelled
     BEFORE the store close that would turn it into a lost write.
   - THE HANDLER ARM: every loop made after the run arms carries a handler of
     ours, so a task that dies later with nobody reading it is attributed to
     the test that started it and its exception's own text is the failure.
     That is what the snapshot cannot see: a task on a loop the process no
     longer holds a reference to, and a task that died before teardown.

   Issue #396 is this shape and neither arm claims its cause: store.py's
   `orphaned()` records that the cause of an orphaned connection is still
   open. What these make is the class visible, and attributed to the test that
   did it rather than to whichever test ran next.

Linux only: both process arms read /proc. Elsewhere the process check is
skipped and the audit hook and the task arms still run.
"""
from __future__ import annotations

import asyncio
import os
import signal
import sys
import time
import weakref

#: never written by a test: the live workspace, the live data, the installed
#: code and its config. Prefix match on a path boundary, so /var/lib/stick
#: does not cover /var/lib/stick-workspace-of-someone-else.
LIVE_PATHS = ("/var/lib/stick-work", "/var/lib/stick", "/opt/stick",
              "/etc/stick")

HITS: list = []          # (event, path) - the per-test fixture reads it
_ARMED = [False]
_WRITE_FLAGS = (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC
                | os.O_APPEND)
_ONE_PATH = frozenset({"os.mkdir", "os.remove", "os.rmdir", "os.chmod",
                       "os.chown", "os.truncate", "os.utime",
                       "shutil.rmtree"})
_TWO_PATHS = frozenset({"os.rename", "os.link", "os.symlink",
                        "shutil.copyfile", "shutil.copytree", "shutil.move"})
_EVENTS = _ONE_PATH | _TWO_PATHS | {"open", "subprocess.Popen"}


def live(path) -> str | None:
    """The normalised path when it is under a live path, else None."""
    if path is None or isinstance(path, int):
        return None
    try:
        p = os.fsdecode(os.fspath(path))
    except TypeError:
        return None
    if not p:
        return None
    p = os.path.normpath(p if p.startswith("/") else os.path.abspath(p))
    for root in LIVE_PATHS:
        if p == root or p.startswith(root + "/"):
            return p
    return None


def _audit(event, args):
    if not _ARMED[0] or event not in _EVENTS:
        return
    try:
        if event == "open":
            path, mode, flags = args[0], args[1], args[2]
            writing = bool(mode and any(c in mode for c in "wax+")) or bool(
                isinstance(flags, int) and flags & _WRITE_FLAGS)
            paths = (path,) if writing else ()
        elif event == "subprocess.Popen":
            paths = (args[2],)                 # the child's cwd
        elif event in _TWO_PATHS:
            # a symlink's target is not touched, only the link
            paths = (args[1],) if event == "os.symlink" else (args[0], args[1])
        else:
            paths = (args[0],)
    except (IndexError, TypeError):
        return
    for path in paths:
        hit = live(path)
        if hit:
            HITS.append((event, hit))
            if os.environ.get("HOST_GUARD_TRACE"):      # who did it
                import traceback
                traceback.print_stack(file=sys.stderr)
            raise PermissionError(
                f"the test suite may not touch the live path {hit} ({event}); "
                "set STICK_WORKSPACE_ROOT or a tmp path for this test")


def arm() -> None:
    """Install the hook once per process. It cannot be removed, so it is
    gated, and only a test run arms it.

    The task arms are armed with it, from this one call: conftest's
    pytest_configure is the only place that arms anything, and a second arm
    that has to be remembered at a second call site is one that will be
    forgotten.
    """
    if not getattr(sys, "_stick_host_guard", False):
        sys.addaudithook(_audit)
        sys._stick_host_guard = True
    _ARMED[0] = True
    arm_tasks()


# ------------------------------------------------------------- processes
TAG_VAR = "STICK_TEST_PROCESS_TAG"
_SEQ = [0]


def new_tag() -> str:
    _SEQ[0] += 1
    return f"{os.getpid()}-{_SEQ[0]}-{time.monotonic_ns()}"


def can_see_processes() -> bool:
    return os.path.isdir("/proc/self") and os.path.exists("/proc/self/environ")


def _read_proc(pid: str):
    """(environ, state, flags) of a process, or None when it is gone."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            parts = fh.read().rsplit(b")", 1)[-1].split()
        with open(f"/proc/{pid}/environ", "rb") as fh:
            env = fh.read()
        return env, parts[0], int(parts[6])
    except (OSError, IndexError, ValueError):
        return None


_KTHREAD = 0x00200000            # PF_KTHREAD: a kernel thread, no environ


def tagged(tag: str) -> list:
    """Pids of live processes whose environment carries this tag.

    A process caught in the middle of an exec reads back an empty environ for
    an instant (measured: a `setsid sleep` found by one scan and missed by the
    next), so an empty read from a user process is read again a few times
    before it is passed over."""
    if not can_see_processes():
        return []
    needle = b"\0" + TAG_VAR.encode() + b"=" + tag.encode() + b"\0"
    me = os.getpid()
    out, again = [], []
    for name in os.listdir("/proc"):
        if not name.isdigit() or int(name) == me:
            continue
        got = _read_proc(name)
        if got is None:
            continue
        env, state, flags = got
        if state == b"Z" or flags & _KTHREAD:  # exited / not a user process
            continue
        if not env:
            again.append(name)
        elif needle in b"\0" + env + b"\0":
            out.append(int(name))
    for _ in range(3):
        if not again:
            break
        time.sleep(0.01)
        still = []
        for name in again:
            got = _read_proc(name)
            if got is None or got[1] == b"Z":
                continue
            if not got[0]:
                still.append(name)
            elif needle in b"\0" + got[0] + b"\0":
                out.append(int(name))
        again = still
    return out


def _cmdline(pid: int) -> str:
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            return fh.read().replace(b"\0", b" ").decode(errors="replace")[:200]
    except OSError:
        return "?"


def reap(tag: str, grace: float = 1.0) -> list:
    """Kill what still carries the tag after `grace` seconds; return what was
    there, as "pid cmdline" lines. Its group goes too when the group is not
    this process's own, so a leftover's own children go with it."""
    deadline = time.monotonic() + grace
    pids = tagged(tag)
    while pids and time.monotonic() < deadline:
        time.sleep(0.1)
        pids = tagged(tag)
    if not pids:
        return []
    said = [f"{pid} {_cmdline(pid)}" for pid in pids]
    mine = os.getpgid(0)
    for pid in pids:
        try:
            pg = os.getpgid(pid)
            if pg != mine:
                os.killpg(pg, signal.SIGKILL)
            else:
                os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    # anything tagged that the group kill did not reach
    for pid in tagged(tag):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    return said


# ------------------------------------------------------------------ tasks
#: A TASK A TEST STARTED AND NEVER STOPPED (12-21). The process arm above
#: finds what a test left running outside this interpreter; these two find
#: what it left running inside it, on a loop. The cost when nothing watches is
#: measured rather than argued: conftest closes the app's store at teardown, a
#: task the test left parked writes to it afterwards, sqlite3 raises
#: `ProgrammingError: Cannot operate on a closed database`, and asyncio hands
#: that to the loop's own handler - "Task exception was never retrieved" -
#: which pytest does not read. The write is lost, the test that leaked it
#: passes, and the next test in the file is the one that looks broken.
#:
#: Issue #396 is that shape (a WAL lost, a red nobody owns). This does not
#: claim its cause: store.py's `orphaned()` records that the cause of an
#: orphaned connection is still open, which is why this is an instrument and
#: not a fix. What it makes is the class visible and attributed to the test
#: that did it.
TASKS_VAR = "HOST_GUARD_TASKS"   # "0" turns both arms off: the bite's own
                                 # before-run. Nothing in the suite sets it.
LOOPS: list = []                 # weakrefs to every loop this process made
TASK_TAGS: dict = {}             # id(task) -> (weakref, the tag it ran under)
TASK_FAULTS: list = []           # (tag, where, text) in the order loops said
TAG_TESTS: dict = {}             # tag -> the pytest node id that ran under it
_HANDLERS = weakref.WeakKeyDictionary()   # loop -> the handler there before us
_ARMED_TASKS = [False]


def _is_asyncio_frame(frame) -> bool:
    name = frame.f_code.co_filename.replace("\\", "/")
    return "/asyncio/" in name or name.endswith("/asyncio.py")


def _frame_of(task):
    """The frame to name for a task: the innermost one that is not asyncio's.

    `Task.get_stack()` is ordered oldest first, so its LAST frame is the
    newest - and for a task parked on `await asyncio.sleep(...)` that frame is
    inside asyncio and names nothing a reader can open. The last frame that is
    not asyncio's own is the line the task was parked on, which is the line
    the reader needs to open.
    """
    try:
        stack = list(task.get_stack())
    except Exception:               # noqa: BLE001 - a name is still owed
        stack = []
    for frame in reversed(stack):
        if not _is_asyncio_frame(frame):
            return frame
    return stack[-1] if stack else None


def task_where(task) -> str:
    """The coroutine's name and the frame it is parked on (or was defined at).

    A task that is already done has no stack left, and that is exactly the
    case the handler arm reports, so the fallback names where the coroutine is
    defined rather than nothing.
    """
    try:
        coro = task.get_coro()
    except Exception:               # noqa: BLE001
        return "a task whose coroutine could not be read"
    name = (getattr(coro, "__qualname__", None)
            or getattr(getattr(coro, "cr_code", None), "co_name", None)
            or repr(coro))
    frame = _frame_of(task)
    if frame is not None:
        return (f"{name} at {frame.f_code.co_filename}:{frame.f_lineno}"
                f" (in {frame.f_code.co_name})")
    code = getattr(coro, "cr_code", None)
    if code is not None:
        return (f"{name} at {code.co_filename}:{code.co_firstlineno}"
                f" (in {code.co_name})")
    return name


def _tag_of(task):
    """The tag this task was running under, if the snapshot saw it alive."""
    got = TASK_TAGS.get(id(task)) if task is not None else None
    if got is None:
        return None
    ref, tag = got
    return tag if ref() is task else None


def _record(loop, context) -> None:
    """One loop error, attributed: to the task's own test when it is known,
    else to the test running now (the task died while that one held the tag).

    An error for a task nothing claims and with no test running is kept with
    an empty tag: it is reported at the end of the run rather than pinned on
    whichever test happened to be next.

    ONLY A CONTEXT THAT CARRIES AN EXCEPTION IS RECORDED (12-21). This arm is
    here for the swallowed failure - `ProgrammingError: Cannot operate on a
    closed database` with nobody reading it - and the plan that asked for it
    says exactly that: "a task exception recorded after the test ended fails
    the test with the exception's own text". A loop context with no exception
    is a different thing: `Task was destroyed but it is pending!` is what the
    product's own fire-and-forget receipt task reports when a test's loop is
    torn down under it (stick/agent.py:36350, measured: test_word_sets.py and
    test_turn_review.py, 29 passed with the arms off and reds with them on),
    and the test did not leak that task - it is the app being torn down. A
    task still running at teardown is the snapshot arm's job, and it judges
    that against the test that started it.
    """
    exc = context.get("exception")
    if exc is None:
        return
    # ASYNCIO NAMES A TASK `future`, NOT `task` (12-21): Task.__del__ builds
    # {'message', 'exception', 'future'} for "Task exception was never
    # retrieved", so reading only 'task' left every one of those unattributed
    # and named "-" in the failure. Both keys, because the loop's own
    # call_exception_handler callers use 'task'.
    task = context.get("task") or context.get("future")
    text = f"{type(exc).__name__}: {exc}"
    tag = _tag_of(task)
    if tag is None:
        tag = os.environ.get(TAG_VAR, "")
    TASK_FAULTS.append((tag,
                        task_where(task) if task is not None else "-",
                        text))


def _on_loop_error(loop, context) -> None:
    """Our handler: record, then let the loop behave as it would have.

    The default handler is called when nothing was installed before us, so the
    traceback a reader would have seen on stderr is still printed. A test that
    installs its own handler is chained to, not replaced.
    """
    try:
        _record(loop, context)
    except Exception:               # noqa: BLE001 - a handler never raises
        pass
    prev = _HANDLERS.get(loop)
    if prev is not None and prev is not _on_loop_error:
        try:
            prev(loop, context)
            return
        except Exception:           # noqa: BLE001
            pass
    try:
        loop.default_exception_handler(context)
    except Exception:               # noqa: BLE001
        pass


def _watch(loop) -> None:
    if loop is None or getattr(loop, "is_closed", lambda: True)():
        return
    try:
        if loop.get_exception_handler() is _on_loop_error:
            return
        _HANDLERS.setdefault(loop, loop.get_exception_handler())
        loop.set_exception_handler(_on_loop_error)
    except Exception:               # noqa: BLE001 - a loop mid-teardown
        pass


def _remember(loop) -> None:
    """Track a loop and put the handler on it, once per loop."""
    if loop is None:
        return
    for ref in LOOPS:
        if ref() is loop:
            _watch(loop)
            return
    try:
        LOOPS.append(weakref.ref(loop))
    except TypeError:               # not weak-referenceable: still watched
        pass
    _watch(loop)


def known_loops() -> list:
    """Every loop this process has made, minus the closed ones, plus ours."""
    out, dead = [], []
    for ref in LOOPS:
        loop = ref()
        if loop is None:
            dead.append(ref)
            continue
        try:
            if loop.is_closed():
                continue
        except Exception:           # noqa: BLE001
            continue
        out.append(loop)
    for ref in dead:
        try:
            LOOPS.remove(ref)
        except ValueError:
            pass
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    if running is not None and all(loop is not running for loop in out):
        out.append(running)
    return out


def _tasks_on(loop) -> list:
    """The tasks on one loop, read from outside it.

    A loop in another thread adds and drops tasks while this reads, and the
    WeakSet underneath refuses to be iterated then, so a refusal is read again
    rather than reported as no tasks.
    """
    for _ in range(3):
        try:
            return list(asyncio.all_tasks(loop))
        except RuntimeError:
            time.sleep(0.01)
        except Exception:           # noqa: BLE001 - a closed or alien loop
            return []
    return []


def tasks_snapshot() -> dict:
    """{id(task): (weakref, where)} for every task running on every loop.

    Weak references on purpose: holding a task alive here would stop asyncio
    from reporting its death, which is the handler arm's whole signal.
    """
    out = {}
    tag = os.environ.get(TAG_VAR, "")
    for loop in known_loops():
        for task in _tasks_on(loop):
            if task.done():
                continue
            try:
                out[id(task)] = (weakref.ref(task), task_where(task))
            except TypeError:
                continue
            TASK_TAGS[id(task)] = (weakref.ref(task), tag)
    return out


def tasks_leaked(before: dict) -> list:
    """[(where, task)] for what is running now and was not in `before`."""
    out = []
    for tid, (ref, where) in tasks_snapshot().items():
        if tid in before:
            continue
        task = ref()
        if task is None or task.done():
            continue
        out.append((where, task))
    return out


def cancel(task) -> None:
    """Cancel a task, from the test's thread, whatever thread its loop is on."""
    try:
        loop = task.get_loop()
    except Exception:               # noqa: BLE001
        loop = None
    try:
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(task.cancel)
        else:
            task.cancel()
    except Exception:               # noqa: BLE001 - already gone
        pass


def arm_tasks() -> None:
    """Watch every loop this process makes, once per process.

    A loop is caught where loops are made rather than where tasks are: the
    snapshot needs the loop to ask it for tasks, and the handler needs it
    before anything runs on it. Three ways in, because a loop is made three
    ways here - `BaseEventLoop.__init__` (every selector loop, including the
    policy's own), `asyncio.set_event_loop`, and a loop already running when
    this arms.
    """
    if _ARMED_TASKS[0] or os.environ.get(TASKS_VAR) == "0":
        return
    _ARMED_TASKS[0] = True
    import asyncio.base_events as _be
    init = _be.BaseEventLoop.__init__
    if not getattr(init, "_stick_watch_tasks", False):
        def _init(self, *a, **k):
            init(self, *a, **k)
            try:
                _remember(self)
            except Exception:       # noqa: BLE001
                pass
        _init._stick_watch_tasks = True
        _be.BaseEventLoop.__init__ = _init
    set_loop = asyncio.set_event_loop
    if not getattr(set_loop, "_stick_watch_tasks", False):
        def _set(loop):
            set_loop(loop)
            if loop is not None:
                try:
                    _remember(loop)
                except Exception:   # noqa: BLE001
                    pass
        _set._stick_watch_tasks = True
        asyncio.set_event_loop = _set
    try:
        _remember(asyncio.get_running_loop())
    except RuntimeError:            # armed outside a loop: the usual case
        pass


def note_test(tag: str, nodeid: str) -> None:
    """Say which test a tag belonged to, so a late fault can name it."""
    if tag:
        TAG_TESTS[tag] = nodeid


def task_faults(tag: str) -> list:
    """[(tag, where, text)] a loop reported for this test; taken, not copied."""
    out, keep = [], []
    for row in TASK_FAULTS:
        (out if row[0] == tag else keep).append(row)
    TASK_FAULTS[:] = keep
    return out


def late_faults() -> list:
    """[(node id, where, text)] still unclaimed: named where they can be."""
    out = [(TAG_TESTS.get(tag, "(no test held the tag: a loop outlived its "
                              "own test)"), where, text)
            for tag, where, text in TASK_FAULTS]
    TASK_FAULTS.clear()
    return out
