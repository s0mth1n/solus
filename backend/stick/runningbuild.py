"""Which build this process loaded, left where the installer can read it.

A no-op install has to answer a question the files cannot answer about
themselves: is the process that is running the code that is on disk? The app
API answers it when the box has the API on, but the install's own default
config turns it off, so on a default box the only answer left was "restart" -
and a re-run over a working box restarted the agent every time while printing
"already current" above it.

So the process writes its own answer at boot, beside stick.pid: the build it
loaded, its pid, and the kernel's start time for that pid, on one line. The
installer reads it and takes it only when /proc still shows that pid as that
same process, so a record left by a process that has since died - or by a pid
the kernel has handed to something else - is not evidence about anything
running now. Nothing here reads the code on disk: what this process loaded is
the question, and the disk is what it is being compared against.
"""
from __future__ import annotations

import os

NAME = ".running-build"


def path(data_dir: str) -> str:
    return os.path.join(data_dir, NAME)


def start_ticks(pid: int) -> str:
    """The kernel's start time for a pid, in clock ticks since boot.

    Field 22 of /proc/<pid>/stat. Parsed from the last ')' because the command
    name sits in parentheses and may itself contain one. Empty when the process
    is not there or the line cannot be read, which is not a start time.
    """
    try:
        with open("/proc/%d/stat" % int(pid), "rb") as f:
            raw = f.read().decode("utf-8", "replace")
    except (OSError, ValueError, TypeError):
        return ""
    try:
        rest = raw[raw.rindex(")") + 2:]
        return rest.split()[19]
    except (ValueError, IndexError):
        return ""


def write(data_dir: str, pid: int | None = None) -> str:
    """Record this process's build, pid and start time. Returns the line.

    Written with a plain write rather than a rename: it is three tokens on one
    line, the installer refuses anything that is not exactly three, and a torn
    record must not be able to look like a live one.
    """
    from . import buildinfo

    me = os.getpid() if pid is None else int(pid)
    line = "%s %d %s\n" % (buildinfo.sha(), me, start_ticks(me))
    os.makedirs(data_dir, exist_ok=True)
    with open(path(data_dir), "w", encoding="utf-8") as f:
        f.write(line)
    return line.strip()


def read(data_dir: str) -> dict | None:
    """The record, with `live` saying whether /proc still shows that process.

    None when there is no record or it is not three tokens. `live` is the only
    claim made about the running box: the build and pid are what the process
    wrote, not what anything on disk says now.
    """
    try:
        with open(path(data_dir), encoding="utf-8") as f:
            parts = f.read().split()
    except OSError:
        return None
    if len(parts) != 3:
        return None
    build, pid, ticks = parts
    live = False
    try:
        live = start_ticks(int(pid)) == ticks and os.path.isdir("/proc/%d"
                                                               % int(pid))
    except ValueError:
        live = False
    return {"build": build, "pid": pid, "ticks": ticks, "live": live}
