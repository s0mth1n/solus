"""Every file the agent writes for him is his alone.

The data folder was made private once (backups 755 -> 700, the memory files
644 -> 600, and so on), which fixed the files that existed. What it did not
fix is the next file: a downloaded attachment, a split part of a delivery, an
exported document, a saved photo, a scratch file. Those land with whatever
the process umask says, so the same problem comes back one file at a time the
moment anything writes outside a folder that is already private.

Set at creation, never chmod-ed afterwards: an after-the-fact chmod leaves the
window open, and the next write site added has to remember to call it. The
umask is the one place that every path goes through.
"""
from __future__ import annotations

import os

PRIVATE = 0o077          # rwx for the owner, nothing for anyone else


def harden() -> None:
    """Make this process's new files and folders private. Idempotent, and it
    is a no-op if the platform refuses (a umask is not worth a crash)."""
    try:
        os.umask(PRIVATE)
    except OSError:      # noqa: BLE001 - a umask never blocks the app
        pass


def private_open(path: str, mode: str = "w"):
    """For a file created where the umask cannot be relied on (an fd or a
    mode the caller chose): create it 0600 and hand back the file object."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    if "a" in mode:
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
    fd = os.open(str(path), flags, 0o600)
    return os.fdopen(fd, mode)


def private_dir(path: str, mode: int = 0o700) -> str:
    """A folder the agent makes for him is his too.

    The umask makes a new folder 0700, but a folder that already exists keeps
    whatever mode it had - and a 0600 file in a world-readable folder still
    leaks its name, its size and its existence. Where the agent creates its
    own folders, it says so rather than hoping."""
    os.makedirs(str(path), exist_ok=True)
    try:
        os.chmod(str(path), mode)
    except OSError:      # noqa: BLE001 - a mode we cannot set never blocks
        pass
    return str(path)
