"""What the files that hold his words are created with, and the repair.

Measured on his VPS (12-16): the store was 0644 stick:stick, the log was 0644,
and the data folder was 0750 - so every other user on the device could read
his memory, his conversations and the job log. The doctor said so correctly
and said it every time, which is a warning nobody can act on: a warning that
is always present is one he learns to ignore, the same problem as a check
that never fires.

So the modes are a property of the product, not of the install: 0700 for every
folder under the data folder and 0600 for every file, asserted at start-up and
by `stick doctor --fix`, so a box installed before this is repaired the next
time it runs. The install makes them right in the first place; this makes them
stay right.
"""
from __future__ import annotations

import os

DIR_MODE = 0o700
FILE_MODE = 0o600


def _tighten(path: str, want: int, dry_run: bool = False) -> tuple:
    """(changed, was) for one path. With dry_run the answer is what it would
    be and the mode is left alone, so a listing never repairs."""
    try:
        was = os.stat(path).st_mode & 0o777
    except OSError:
        return False, 0
    if was == want:
        return False, was
    if dry_run:
        return True, was
    try:
        os.chmod(path, want)
    except OSError:
        return False, was
    return True, was


SHARED_FILE_MODE = 0o640      # the shell's own files: group, never world


def _group(path: str) -> int:
    try:
        return os.stat(path).st_gid
    except OSError:
        return -1


def harden(data_dir: str, dry_run: bool = False) -> list:
    """Make the data folder private: 0700 on every folder, 0600 on every file.

    Everything under the data folder carries something of his - the store, the
    log, the memory files, the out folder, the backups, the inbox, a crash
    note - so the rule is the whole tree rather than a list that goes stale the
    next time something new is written.

    ONE EXCEPTION, and it is the shell's: a folder whose group is not the data
    folder's group is shared on purpose - `out/` is the shell user's workspace,
    setgid to the shell's group so what a command writes there is readable by
    the service through that group. Its mode is left alone, and files in it are
    made 0640: group-readable, never world. Forcing 0600 there would break the
    shell (the service could not read its own command's output), which is the
    kind of fix that trades a leak for a bug.

    Symlinks are left alone: chmod follows them, and a link inside the folder
    must not change a mode outside it. Returns [(path, was, now)] for what it
    had to change, so the caller can say it out loud.
    """
    changed = []
    if not data_dir or not os.path.isdir(data_dir):
        return changed
    base_group = _group(data_dir)
    ok, was = _tighten(data_dir, DIR_MODE, dry_run)
    if ok:
        changed.append((data_dir, was, DIR_MODE))
    for root, dirs, files in os.walk(data_dir):
        keep = []
        for name in dirs:
            path = os.path.join(root, name)
            if os.path.islink(path):
                continue
            if _group(path) != base_group:
                keep.append(name)          # shared with the shell user
                continue
            ok, was = _tighten(path, DIR_MODE, dry_run)
            if ok:
                changed.append((path, was, DIR_MODE))
            keep.append(name)
        dirs[:] = keep
        shared = _group(root) != base_group
        for name in files:
            path = os.path.join(root, name)
            if os.path.islink(path):
                continue
            want = SHARED_FILE_MODE if shared else FILE_MODE
            ok, was = _tighten(path, want, dry_run)
            if ok:
                changed.append((path, was, want))
    return changed


def summary(changed: list) -> str:
    """One sentence for the log, with the paths but never a file's contents."""
    if not changed:
        return ""
    return ("made the data folder private: "
            + ", ".join(f"{os.path.basename(p)} {was:03o}->{now:03o}"
                        for p, was, now in changed[:6])
            + (f" and {len(changed) - 6} more" if len(changed) > 6 else ""))
