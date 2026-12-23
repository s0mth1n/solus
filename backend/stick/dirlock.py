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
import errno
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


def _errname(e: OSError) -> str:
    try:
        import errno as _errno
        return _errno.errorcode.get(getattr(e, "errno", None), "") \
            or type(e).__name__
    except Exception:        # noqa: BLE001 - the name is a nicety
        return type(e).__name__


def _lock_path(data_dir: str) -> str:
    return os.path.join(data_dir, "solus.lock")


def _read_pid(path: str) -> int | None:
    """The pid written in the lock file, for naming the holder in a message.

    THE TEXT IS A LABEL, NOT THE TRUTH (measured 12-19). After a SIGKILL the
    file still read "pid 1304" while the claim state was "free", because the
    kernel released the flock when the process died and nothing rewrote the
    file. So: never read this to decide whether the directory is held - call
    state(), which asks the kernel - and never tell someone the store is held
    because the file names a pid. The pid here is only good enough to print in
    a refusal, where a stale number is better than no number.
    """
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


#: the environment the parent hands a child: the claim it already holds, so the
#: child inherits one claim instead of being refused by a second one
ENV_FD = "STICK_DIRLOCK_FD"
ENV_DIR = "STICK_DIRLOCK_DIR"


def fd_for(data_dir: str) -> int | None:
    """The descriptor this process holds for the directory, for a child to
    inherit. None when nothing is held (or when the filesystem cannot lock)."""
    with _registry_lock:
        held = _registry.get(os.path.realpath(data_dir))
        return None if not held else held.get("fd")


def adopt(data_dir: str, fd: int) -> dict:
    """Take an inherited claim as this process's own.

    THE WORKER IS FAMILY (main 12-19). stick/workerd.py opens a second writable
    Store in its own process for every background task, so a claim that refuses
    it breaks every job - and it is the process most likely to be writing while
    the agent writes. The parent passes its descriptor instead (pass_fds), and
    this adopts it: same open file description, same flock, so it is one claim
    across the family and still one across everything else.

    An adopted claim is never unlocked on release: flock belongs to the open
    file description, and LOCK_UN here would release the parent's claim too.
    Releasing closes this process's copy of the descriptor and nothing else.
    """
    key = os.path.realpath(data_dir)
    token = {"data_dir": data_dir, "path": _lock_path(data_dir), "key": key,
             "fd": fd, "exclusive": True, "unlocked": "", "refs": 0,
             "inherited": True}
    with _registry_lock:
        held = _registry.get(key)
        if held is not None:
            held["refs"] += 1
            token.update(fd=held.get("fd"), refs=held["refs"],
                         inherited=held.get("inherited", False),
                         unlocked=held.get("unlocked", ""))
            return token
        _registry[key] = {"fd": fd, "exclusive": True, "refs": 1,
                          "unlocked": "", "inherited": True}
        token["refs"] = 1
        return token


def claim(data_dir: str, exclusive: bool = True) -> dict:
    """Take (or reuse) the directory's claim. Returns a token for release().

    Raises StoreBusy when another process holds it and this claim cannot be
    granted. A filesystem without flock yields a token with fd None and
    unlocked set: the store runs, and says so.
    """
    try:
        os.makedirs(data_dir, exist_ok=True)
    except OSError:
        # a data dir that cannot be created is the store's problem to report,
        # not the lock's to crash on; the open below will fail and say why
        pass
    key = os.path.realpath(data_dir)
    path = _lock_path(data_dir)
    token = {"data_dir": data_dir, "path": path, "key": key, "fd": None,
             "exclusive": bool(exclusive), "unlocked": "", "refs": 0}
    if fcntl is None:
        token["unlocked"] = "no fcntl on this host"
        return token
    # AN INHERITED CLAIM IS THIS PROCESS'S CLAIM (main 12-19): a worker started
    # by the agent gets the parent's descriptor and must not take a second one.
    _inh = os.environ.get(ENV_FD)
    if _inh and os.environ.get(ENV_DIR) and \
            os.path.realpath(os.environ[ENV_DIR]) == key:
        try:
            fd_in = int(_inh)
            os.fstat(fd_in)          # it must be a real descriptor here
        except (ValueError, OSError):
            fd_in = None
        if fd_in is not None:
            return adopt(data_dir, fd_in)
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
        try:
            fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        except OSError as e:
            # A LOCK FILE THAT CANNOT BE OPENED MUST NOT STOP A START (main
            # 12-19): a read-only data dir, a lock file owned by someone else,
            # a directory with the wrong mode. The store runs, unlocked, and
            # the reason is written where health and the doctor read it - if
            # it can be written at all, which on a read-only dir it cannot, so
            # the state falls back to reading the errno from the file's
            # absence.
            name = _errname(e)
            _write_text(path, f"unlocked {name} pid {os.getpid()}\n")
            token["unlocked"] = name
            _registry[key] = {"fd": None, "exclusive": bool(exclusive),
                              "refs": 1, "unlocked": name}
            return token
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
            if name in ("EAGAIN", "EWOULDBLOCK"):
                # someone holds it: a reader degrades and reads read-only (see
                # below), a writer is refused
                if not exclusive:
                    token["degraded"] = (
                        "a writer holds it; reading without a claim")
                    os.close(fd)
                    return token
                os.close(fd)
                # the pid is read for the sentence only: the flock is what
                # said no, and the file's text is not evidence (see _read_pid)
                raise StoreBusy(data_dir, _read_pid(path)) from None
            # NOT "SOMEONE HOLDS IT": flock failed for a reason this code does
            # not know - ENOTSUP on a filesystem without locks, EACCES on a
            # lock file it may not touch, ENOSYS. A store that cannot lock must
            # still work, so it runs unlocked and says why (main 12-19).
            _write_text(path, f"unlocked {name or err} pid {os.getpid()}\n")
            os.close(fd)
            token["unlocked"] = name or str(err)
            _registry[key] = {"fd": None, "exclusive": bool(exclusive),
                              "refs": 1, "unlocked": token["unlocked"]}
            return token
        # ONLY A WRITER WRITES ITS PID (12-19): the pid in this file is how a
        # refusal names the holder, so a shared claim - an inspection, health -
        # must not overwrite it with its own. It also keeps a read-only open
        # from touching the data dir at all, which is the property that makes
        # it an inspection.
        if exclusive:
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
        if held.get("inherited"):
            # closing our copy, never unlocking: the flock is the parent's and
            # LOCK_UN here would release the whole family's claim
            try:
                os.close(fd)
            except OSError:
                pass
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
    # THE FLOCK IS THE ANSWER, NOT THE TEXT (12-19): a killed holder leaves its
    # pid in this file, and a reader that trusted the text would call a free
    # directory held for ever. Everything below asks the kernel.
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
        except OSError as e:
            # A LOCK WE COULD NOT TAKE IS NOT A LOCK SOMEONE HOLDS (12-19).
            # Any OSError was read as "held", and "held" is how health decides
            # the process is up - so a flock that failed for its own reason
            # (no locks on this filesystem, a bad descriptor, an interrupt)
            # reported a live agent on the strength of a call that never
            # answered. Only the codes that mean another process holds it say
            # held; anything else is "unknown", which every caller already
            # treats as not evidence of up.
            if e.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
                return "held"
            return "unknown"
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
