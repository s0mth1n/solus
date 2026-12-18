"""One writer per data directory, enforced by the filesystem.

THE RULE THE STORE COULD NOT ENFORCE ITSELF (main 12-19). The service has
taken data_dir/solus.lock with flock at startup since early on, and it still
did not stop a second process from opening the same database: a root-side loop
calling a tier explain against /var/lib/solus/data opened the store read-write
every five to ten seconds, replaced the WAL under the running service, and left
three orphan WALs on disk with nothing said about any of them. A lock only
binds the code that takes it, and the only code taking it was `solus` itself.

So the claim moves to where every writer has to pass: the Store. It takes an
exclusive claim before it opens the database, and a second writable Store -
in another process - is refused with the sentence that was already true, now
naming who holds it. Readers take a shared claim and keep working: a backup
reading a live WAL, health reading the kv, the doctor looking at a running
box.

WHY flock AND NOT A PID FILE. The lock is released by the kernel when the
process dies, so a crash cannot leave a store that nothing can open. A pid file
can: the pid stays, the process is gone, and the next start refuses a directory
nobody is using. That failure - a store nobody can open after a crash - is
worse than the orphans this is meant to prevent, which is why the release path
is the kernel's and not ours.

REENTRANCY, which is the part that would otherwise brick a store. flock is per
open file description, not per process, so two Stores in one process on
separate descriptors conflict with each other. The test suite opens many
Stores in one process, and so does the app (a worker, a second Store after a
close). So claims are recorded in a module-level registry keyed by the real
path: the first claim takes the flock and records fd, mode and a refcount;
every later claim in the same process reuses that fd and bumps the count; a
shared request from a process already holding exclusive is satisfied by the
existing exclusive claim, because the holder is the same process. Release
decrements, and the flock is dropped only at zero.

A FILESYSTEM THAT CANNOT LOCK MUST STILL WORK (main 12-19). If flock raises
ENOTSUP or EOPNOTSUPP, the store opens anyway, the reason is written into the
lock file, and the state is reported as "unlocked" so the pulse and the doctor
can say so. Refusing to open would turn a filesystem limitation into the exact
failure this module exists to avoid.
"""
import os
import threading

try:
    import fcntl
except ImportError:                  # not a POSIX host: no lock to take
    fcntl = None

#: the sentence that was already true, and that operators already understand
BUSY = ("another solus process already holds {path}; refusing to start")

#: errno names that mean "this filesystem cannot do flock", not "busy"
_NO_LOCK_ERRNOS = {"ENOTSUP", "EOPNOTSUPP", "ENOSYS", "EINVAL"}

_registry: dict = {}                 # realpath -> {"fd", "exclusive", "refs"}
_registry_lock = threading.Lock()


class StoreBusy(RuntimeError):
    """Another process holds the directory and this claim cannot be granted."""

    def __init__(self, data_dir: str, holder_pid: int | None = None):
        self.data_dir = data_dir
        self.holder_pid = holder_pid
        self.path = os.path.join(data_dir, "solus.lock")
        msg = BUSY.format(path=self.path)
        if holder_pid:
            msg += f" (pid {holder_pid} holds it; stop that process first)"
        super().__init__(msg)


def _lock_path(data_dir: str) -> str:
    return os.path.join(data_dir, "solus.lock")


def _read_pid(path: str) -> int | None:
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read(200)
    except OSError:
        return None
    for tok in text.replace("\n", " ").split():
        if tok.isdigit():
            return int(tok)
    return None


def _write_text(path: str, text: str) -> None:
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
    except OSError:
        pass


def claim(data_dir: str, exclusive: bool = True) -> dict:
    """Take (or reuse) the directory's claim. Returns a token for release().

    Raises StoreBusy when another process holds it and this claim cannot be
    granted. A filesystem without flock yields a token with fd None and
    unlocked set: the store runs, and says so.
    """
    os.makedirs(data_dir, exist_ok=True)
    key = os.path.realpath(data_dir)
    path = _lock_path(data_dir)
    token = {"data_dir": data_dir, "path": path, "key": key, "fd": None,
             "exclusive": bool(exclusive), "unlocked": "", "refs": 0}
    if fcntl is None:
        token["unlocked"] = "no fcntl on this host"
        return token
    with _registry_lock:
        held = _registry.get(key)
        if held is not None:
            # same process: reuse the descriptor, and never take a weaker
            # claim than the one already held
            if exclusive and not held["exclusive"]:
                try:
                    fcntl.flock(held["fd"], fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    raise StoreBusy(data_dir, _read_pid(path)) from None
                held["exclusive"] = True
                _write_text(path, f"pid {os.getpid()}\n")
            held["refs"] += 1
            token.update(fd=held["fd"], exclusive=held["exclusive"],
                         refs=held["refs"], unlocked=held.get("unlocked", ""))
            return token
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
                        | fcntl.LOCK_NB)
        except OSError as e:
            err = getattr(e, "errno", None)
            name = ""
            try:
                import errno as _errno
                name = _errno.errorcode.get(err, "") if err else ""
            except Exception:        # noqa: BLE001 - the name is a nicety
                name = ""
            if name in _NO_LOCK_ERRNOS:
                # A BOX THAT CANNOT LOCK MUST STILL WORK (main 12-19): this is
                # the filesystem, not a second process. Open, and say so where
                # the pulse and the doctor will find it.
                _write_text(path, f"unlocked {name or err} pid {os.getpid()}\n")
                os.close(fd)
                token["unlocked"] = name or str(err)
                _registry[key] = {"fd": None, "exclusive": bool(exclusive),
                                  "refs": 1, "unlocked": token["unlocked"]}
                return token
            os.close(fd)
            if not exclusive:
                # A READER IS NOT A WRITER (main 12-19). flock will not grant a
                # shared lock while another process holds exclusive, so a
                # reader that insisted would be locked out of a live box -
                # exactly the backup and health paths that must keep working.
                # It reads without a claim, read-only, which is what it was
                # going to do anyway; the refusal that matters is the second
                # WRITER's, and that one is raised below.
                token["degraded"] = "a writer holds it; reading without a claim"
                return token
            raise StoreBusy(data_dir, _read_pid(path)) from None
        _write_text(path, f"pid {os.getpid()}\n")
        _registry[key] = {"fd": fd, "exclusive": bool(exclusive), "refs": 1,
                          "unlocked": ""}
        token.update(fd=fd, refs=1)
        return token


def release(token: dict | None) -> None:
    """Drop one claim. The flock goes only when the last claim in the process
    does, so a second Store closing does not unlock the first one's store."""
    if not token:
        return
    key = token.get("key")
    if not key:
        return
    with _registry_lock:
        held = _registry.get(key)
        if held is None:
            return
        held["refs"] -= 1
        if held["refs"] > 0:
            return
        _registry.pop(key, None)
        fd = held.get("fd")
        if fd is None:
            return
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass


def state(data_dir: str) -> str:
    """'held', 'free', 'missing', or 'unlocked <reason>'.

    Read from the lock file itself, so it answers for the whole box and not
    only for this process: a directory whose file says it could not be locked
    is running unlocked whoever is asking.
    """
    path = _lock_path(data_dir)
    if not os.path.exists(path):
        return "missing"
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read(200)
    except OSError:
        return "unknown"
    if text.startswith("unlocked"):
        pid = _read_pid(path)
        if pid is None or _alive(pid):
            return "unlocked " + text.split()[1] if len(text.split()) > 1 \
                else "unlocked"
    if fcntl is None:
        return "unknown"
    try:
        fd = os.open(path, os.O_RDWR)
    except OSError:
        return "unknown"
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return "held"
        fcntl.flock(fd, fcntl.LOCK_UN)
        return "free"
    finally:
        os.close(fd)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False
