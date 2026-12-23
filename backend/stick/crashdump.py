"""A fatal signal leaves a stack, not only a core.

Measured 12-21: the agent died with SIGBUS inside the SQLite commit that
records the poll offset (#282), and every reading was blind. A fatal signal
kills the process before any handler in this program can write, a core is the
only record, and the host pipes cores to apport, which is not installed - so
there was nothing to read, five times, and each reading cost a theory.

`faulthandler` is the one thing that runs early enough: it is armed before the
crash and writes every thread's stack from inside the signal. It was already
imported in agent.py, but only the loop watchdog used it, and the watchdog
writes when it *notices* a stall - never when the process dies.

THE WORKER IS A PROCESS OF ITS OWN (main 12-21). Arming the app alone would
leave the child blind, and the child's environment is built by
shellrun.scrub_env(), which keeps only ENV_ALLOW and what it is handed - so
anything the app sets for itself is dropped. That is the #535 shape, a setting
the app has and the child does not inherit, and it is answered here by not
depending on the environment at all: the worker arms this itself.

Setting SOLUS_FAULTHANDLER to "0" turns it off, which is what a rehearsal
needs - to reproduce a death with the default handler, or to compare the two.
Unset, or any other value, means on. The default is on, because a crash nobody
could read is the thing this exists to stop.
"""
from __future__ import annotations

import faulthandler
import json
import os
import time

from . import privatefs

ENV = "SOLUS_FAULTHANDLER"
NAME = "crash.log"

# The file objects faulthandler writes through. A dump needs a real file
# descriptor, and a file object that is garbage-collected closes its
# descriptor - so the reference is held here for the life of the process.
_HELD: list = []


def wanted() -> bool:
    """Whether a fatal signal should leave a stack here."""
    said = (os.environ.get(ENV) or "").strip().lower()
    return said not in ("0", "false", "no", "off")


def arm(data_dir: str, who: str) -> str:
    """Arm the fatal-signal dump; return the path it writes to, or "".

    `who` goes on the header line with the pid, because two processes append
    to the same file: without it, two dumps that run together read as one and
    the second crash looks like part of the first.
    """
    if not wanted():
        return ""
    path = os.path.join(str(data_dir), NAME)
    try:
        # HIS ALONE (12-16): a crash dump is stack traces with file paths in
        # them, so it is created private rather than inheriting the umask. On
        # a box that already has the folder this is a no-op; the first start
        # on a fresh one is when it is not.
        privatefs.private_dir(str(data_dir))
        f = privatefs.private_open(path, "a", encoding="utf-8")
    except OSError:
        return ""
    try:
        f.write(json.dumps({"ts": time.time(), "event": "crashdump_armed",
                            "pid": os.getpid(), "who": who}) + "\n")
        f.flush()
        # all_threads: the frame that raised is rarely on the main thread, and
        # a dump of one thread is how a crash gets read as the wrong cause.
        faulthandler.enable(file=f, all_threads=True)
    except (OSError, ValueError):
        try:
            f.close()
        except OSError:
            pass
        return ""
    _HELD.append(f)
    return path
