"""Every file the agent writes for him is his alone.

The data folder was made private once (backups 755 -> 700, the memory files
644 -> 600, and so on), which fixed the files that existed. What it did not
fix is the next file: a downloaded attachment, a split part of a delivery, an
exported document, a saved photo, a scratch file. Those land with whatever
the process umask says, so the same problem comes back one file at a time the
moment anything writes outside a folder that is already private.

Set at creation, never chmod-ed afterwards: an after-the-fact chmod leaves the
window open, and the next write site added has to remember to call it.

WHO OWNS THE UMASK (12-19, row 140). The umask is the process's, not the
app's. It used to be set from the app object's constructor, so constructing
the agent changed the mode of every file anything else in the process wrote
from then on: in an embedded host (the Android app runs the agent on a thread
inside its own process) that was the host's files, and in a test run it was
every test that came after. So the two halves are split:

  harden() is for a program that owns its whole process - `python -m stick`
  and the task worker - and is called once, first, before anything exists.
  The app object and its turns never call it.

  A file the agent writes for him is created private by its own mode
  (private_open, private_dir), so it is private whatever umask the process
  it runs in happens to have.
"""
from __future__ import annotations

import os

PRIVATE = 0o077          # rwx for the owner, nothing for anyone else


def harden() -> None:
    """Make this process's new files and folders private. Idempotent, and it
    is a no-op if the platform refuses (a umask is not worth a crash).

    Only for a process entry point that owns the process (see the module
    note): never from the app object, a turn, or anything a host imports."""
    try:
        os.umask(PRIVATE)
    except OSError:      # noqa: BLE001 - a umask never blocks the app
        pass


def private_open(path: str, mode: str = "w", **kw):
    """Create (or truncate) a file 0600 and hand back the file object. The
    mode is the file's own, so it holds under any process umask. A file that
    already existed with a looser mode is brought to 0600 before a byte is
    written. Keyword arguments (encoding=...) go to the file object."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    if "a" in mode:
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
    elif "x" in mode:                    # create only, never an existing file
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    fd = os.open(str(path), flags, 0o600)
    try:
        os.fchmod(fd, 0o600)
    except (OSError, AttributeError):    # noqa: BLE001 - never blocks a write
        pass
    return os.fdopen(fd, mode.replace("x", "w"), **kw)


def private_dir(path: str, mode: int = 0o700) -> str:
    """A folder the agent makes for him is his too.

    A new folder is made 0700 by its own mode; a folder that already exists
    keeps whatever mode it had - and a 0600 file in a world-readable folder
    still leaks its name, its size and its existence. Where the agent creates its
    own folders, it says so rather than hoping."""
    os.makedirs(str(path), mode=mode, exist_ok=True)
    try:
        os.chmod(str(path), mode)
    except OSError:      # noqa: BLE001 - a mode we cannot set never blocks
        pass
    return str(path)
