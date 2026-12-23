"""Downloads that arrive on their own.

A file the browser finishes while no turn is running used to sit in
data_dir/downloads, which the delivery path refuses (it is outside his folder)
and the app never listed. So the file existed and he could not get it.

The sweep copies each finished download into his Downloads folder at 0660 with
the shell group - the same copy-and-mark path send_download uses, because two
copy paths are two chances to get the mode wrong - and records what it copied
so a tick is cheap and idempotent. The copy is atomic: a half-written file is
never visible under its real name, whether the sweep or a turn is what copies
it.
"""
import json
import os
import shutil
import tempfile
import time

SETTLE_S = 2.0                     # a file still growing is not finished
PARTIAL = (".crdownload", ".tmp", ".part")
STATE = "downloads_delivered.json"


def dest_dir(workspace_root: str) -> str:
    """His folder's Downloads, where a file he was sent actually lands."""
    return os.path.join(workspace_root, "Downloads")


def copy_into_his_folder(src: str, dest_dir_path: str) -> str:
    """Copy one file in, at the mode that crosses the uid boundary.

    0660 with the shell group, the same posture as a shell artifact: the
    daemon reads it, the shell user reads it, nobody else does. Written under a
    temporary name and renamed, so a reader never sees a partial copy.
    """
    from . import shellrun as _sr
    os.makedirs(dest_dir_path, exist_ok=True)
    _sr.make_scratch(dest_dir_path)
    dest = os.path.join(dest_dir_path, os.path.basename(src))
    # A FIXED TEMPORARY NAME IS A RACE, NOT A GUARD (12-17). `dest +
    # ".part-copy"` meant two copies of the same filename - a sweep and a turn
    # sending the same download - wrote into one temporary file, and whichever
    # renamed second found nothing there to rename. A unique name per copy, in
    # the destination folder so the rename stays on one filesystem, and the
    # temporary is removed on every path out.
    fd, tmp = tempfile.mkstemp(prefix=".part-copy-", dir=dest_dir_path)
    os.close(fd)
    try:
        shutil.copyfile(src, tmp)
        os.chmod(tmp, 0o660)
        name = _sr.shell_user()
        if name:
            try:
                import grp
                os.chown(tmp, -1, grp.getgrnam(name).gr_gid)
            except (KeyError, OSError):
                pass
        os.replace(tmp, dest)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    return dest


def _seen(data_dir: str) -> dict:
    try:
        with open(os.path.join(data_dir, STATE), encoding="utf-8") as f:
            got = json.load(f)
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


def _record(data_dir: str, seen: dict) -> None:
    try:
        path = os.path.join(data_dir, STATE)
        # the same fixed-name race as the copy above: two sweeps wrote into
        # one downloads_delivered.json.tmp and one rename found nothing there
        fd, tmp = tempfile.mkstemp(prefix=".state-", dir=data_dir)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(seen, f)
            os.replace(tmp, path)
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass
    except OSError:
        pass


def finished(downloads_dir: str, now: float | None = None,
             settle: float = SETTLE_S) -> list:
    """Files that are done: not a partial, not still growing."""
    now = time.time() if now is None else now
    out = []
    try:
        names = sorted(os.listdir(downloads_dir))
    except OSError:
        return out
    for name in names:
        if name.startswith(".") or name.lower().endswith(PARTIAL):
            continue
        p = os.path.join(downloads_dir, name)
        try:
            st = os.stat(p)
        except OSError:
            continue
        if not os.path.isfile(p):
            continue
        if now - st.st_mtime < settle:
            continue
        out.append((name, int(st.st_size), int(st.st_mtime)))
    return out


def sweep(data_dir: str, workspace_root: str,
          now: float | None = None) -> list:
    """Copy every finished download into his folder; return what was copied.

    Idempotent: a file already copied at the same size and mtime is skipped,
    so a tick every few seconds costs one listdir. A copy that fails is left
    for the next tick rather than recorded as done.
    """
    src_dir = os.path.join(os.path.abspath(data_dir), "downloads")
    dest = dest_dir(workspace_root)
    seen = _seen(data_dir)
    copied = []
    for name, size, mtime in finished(src_dir, now=now):
        key = f"{name}|{size}|{mtime}"
        if seen.get(name) == key:
            continue
        try:
            path = copy_into_his_folder(os.path.join(src_dir, name), dest)
        except OSError:
            continue
        seen[name] = key
        copied.append({"name": name, "path": path, "size": size})
    if copied:
        _record(data_dir, seen)
    return copied
