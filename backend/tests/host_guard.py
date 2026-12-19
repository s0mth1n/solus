"""What a test run may not do to the box it runs on (12-19).

Two things a full suite run did to the host, both found on a root run and not
argued:

1. IT WROTE TO LIVE PATHS. shellrun.workspace_root() defaults to
   /var/lib/solus-work, which on the deployed box is the agent's real shell
   workspace, and it appeared within the first minute of a root run. conftest
   pins SOLUS_WORKSPACE_ROOT to a path that cannot exist, but a test that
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

Linux only: both read /proc. Elsewhere the process check is skipped and the
audit hook still runs.
"""
from __future__ import annotations

import os
import signal
import sys
import time

#: never written by a test: the live workspace, the live data, the installed
#: code and its config. Prefix match on a path boundary, so /var/lib/solus
#: does not cover /var/lib/solus-workspace-of-someone-else.
LIVE_PATHS = ("/var/lib/solus-work", "/var/lib/solus", "/opt/solus",
              "/etc/solus")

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
                "set SOLUS_WORKSPACE_ROOT or a tmp path for this test")


def arm() -> None:
    """Install the hook once per process. It cannot be removed, so it is
    gated, and only a test run arms it."""
    if not getattr(sys, "_solus_host_guard", False):
        sys.addaudithook(_audit)
        sys._solus_host_guard = True
    _ARMED[0] = True


# ------------------------------------------------------------- processes
TAG_VAR = "SOLUS_TEST_PROCESS_TAG"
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
