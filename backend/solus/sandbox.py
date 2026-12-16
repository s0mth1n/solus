"""The shell sandbox: which launcher, which argv, and a probe that proves it.

Ported from HKUDS/nanobot (MIT, Copyright (c) 2025-present Xubin Ren and the
nanobot contributors), files ``nanobot/execution/sandbox.py``,
``nanobot/security/sandbox_launcher.py`` and
``nanobot/agent/tools/sandbox_check.py``. See NOTICE and PROVENANCE.md.

The parts that are the point, because each one closes a way out:
  - THE LAUNCHER IS NOT LOOKED UP ON PATH. ``bwrap`` is resolved from the
    system path only (``os.defpath``), and an explicit path is accepted only
    when it is a real executable that root owns, whose directories are not
    group- or world-writable and which does not live anywhere the agent can
    write. A bwrap the agent can replace is not a sandbox: it runs whatever
    the replacement says, with the sandbox's own blessing.
  - THE SANDBOX IS PROVEN, NOT ASSUMED. ``probe()`` runs the same argv a real
    command gets, with a canary file outside the sandbox: writing inside must
    work, the outside canary must come back unchanged. A launcher that
    "succeeds" while confining nothing (a stub script, a broken setuid setup)
    fails the probe, so nothing downstream believes it.
  - A FAILED SANDBOX IS NEVER A QUIET ONE. ``shellrun.run`` says the reason in
    its note, and with ``require=True`` it refuses to run the command at all
    instead of running it unconfined.

Adapted to Solus: one backend (bwrap on Linux; the source's macOS seatbelt
backend is not ported - this product deploys on headless Linux), Solus's own
bind layout (his one workspace folder, both spellings, a private /tmp), and
plain reasons instead of the source's error codes.
"""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
import tempfile

PROBE_TIMEOUT = 10


class SandboxError(ValueError):
    """A launcher that cannot be trusted, with the reason why."""

    def __init__(self, reason: str, launcher: str = ""):
        super().__init__(reason)
        self.reason = reason
        self.launcher = launcher


def supported_backend() -> str | None:
    return "bwrap" if sys.platform.startswith("linux") else None


def resolve_launcher(backend: str = "bwrap", custom: str = "",
                     writable_roots=()) -> str:
    """The sandbox binary, or SandboxError saying why it is not usable.

    No ``custom``: the system path only. ``os.defpath`` and not ``PATH``, so
    a directory the agent can write to cannot put its own bwrap in front of
    the real one.

    With ``custom``: an absolute path, a real executable, outside every
    writable root, owned by root, in directories that are not group- or
    world-writable and that this process cannot write. That is the source's
    rule, kept whole: a configured filename is not proof of provenance.
    """
    if backend != "bwrap":
        raise SandboxError("unknown_backend", backend)
    if not custom:
        found = shutil.which("bwrap", path=os.defpath)
        if found is None:
            raise SandboxError("launcher_missing", "bwrap")
        return str(os.path.abspath(found))
    candidate = os.path.expanduser(custom)
    if not os.path.isabs(candidate):
        raise SandboxError("path_not_absolute", candidate)
    try:
        resolved = os.path.realpath(candidate)
        st = os.stat(resolved)
    except OSError:
        raise SandboxError("path_unavailable", candidate) from None
    import stat as _stat
    if not _stat.S_ISREG(st.st_mode) or not os.access(resolved, os.X_OK):
        raise SandboxError("not_executable", candidate)
    for root in writable_roots or ():
        root = os.path.realpath(os.path.expanduser(str(root)))
        if resolved == root or resolved.startswith(root + os.sep):
            raise SandboxError("agent_writable", candidate)
    path = resolved
    while True:
        try:
            info = os.stat(path)
        except OSError:
            raise SandboxError("path_unavailable", candidate) from None
        if (info.st_uid != 0 or info.st_mode & (_stat.S_IWGRP | _stat.S_IWOTH)
                or (os.geteuid() != 0 and os.access(path, os.W_OK))):
            raise SandboxError("unprotected_installation", candidate)
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return resolved


def build_argv(command: str, workspace: str, cwd: str, *, launcher: str,
               ro_roots=(), net: bool = False, shell: str = "/bin/sh",
               extra_rw=(), proc: bool = True) -> list[str]:
    """The bwrap argv for one command (Solus's bind layout, source's shape)."""
    out = os.path.abspath(cwd)
    argv = [launcher, "--new-session", "--die-with-parent",
            "--unshare-pid", "--unshare-ipc", "--unshare-uts"]
    if not net:
        argv.append("--unshare-net")
    argv += ["--ro-bind", "/usr", "/usr"]
    for p in ("/bin", "/sbin", "/lib", "/lib64", "/etc/alternatives",
              "/etc/ssl", "/etc/pki", "/etc/resolv.conf", "/etc/hosts",
              "/etc/ld.so.cache", "/etc/passwd", "/etc/group",
              "/etc/localtime", "/etc/nsswitch.conf", sys.prefix,
              sys.base_prefix):
        if os.path.exists(p):
            argv += ["--ro-bind-try", p, p]
    for p in ro_roots or ():
        if p:
            argv += ["--ro-bind-try", p, p]
    # NO /PROC WHERE THE HOST WILL NOT MOUNT ONE (main 12-16). A private PID
    # namespace needs a fresh /proc, and on a container that refuses to mount
    # one for an unprivileged user the whole argv fails. Leaving it out keeps
    # the namespace and the binds and gives the command no /proc at all, which
    # is strictly safer than the host's; the run's note says so, every time.
    argv += ["--proc", "/proc"] if proc else []
    argv += ["--dev", "/dev", "--tmpfs", "/tmp"]
    ws = os.path.abspath(workspace)
    if os.path.isdir(ws):
        # read-write at BOTH spellings: the path his file manager shows him
        # and the fixed mount. AFTER the /tmp tmpfs, so a workspace that
        # happens to live under /tmp is not hidden by it.
        argv += ["--bind", ws, ws]
        if ws != "/workspace":
            argv += ["--bind", ws, "/workspace"]
    for p in extra_rw or ():
        if p and os.path.exists(p):
            argv += ["--bind-try", p, p]
    # THE SANDBOX'S OWN ROOT IS THROWAWAY, AND IT MUST SAY SO (main 12-16).
    # bwrap builds a fresh tmpfs as "/", so without this a write to any path
    # nothing bound - `open("/x", "w")`, `touch /note` - SUCCEEDS and lands in
    # a root that vanishes when the run ends: exit 0 for a write that is not
    # there afterwards, which is the REG-675 shape in a smaller room. Read
    # only makes it fail with the reason (EROFS) instead.
    argv += ["--remount-ro", "/"]
    argv += ["--bind", out, out, "--chdir", out,
             "--setenv", "HOME", out, "--", shell, "-c", command]
    return argv


def exec_prefix(uid=None, gid=None) -> list[str]:
    """setpriv prefix: drop first, then clear, then exec (main 12-16).

    bubblewrap 0.9 refuses to start when the process that execs it carries
    ambient capabilities and the binary is not setuid ("Unexpected
    capabilities but not setuid, old file caps config?"). The unit carries
    CAP_SETUID and CAP_SETGID so the shell can change to the shell user, and
    those caps travelled into bwrap and killed the sandbox. So the caps are
    used for the uid change and then cleared before bwrap execs: bwrap runs
    with none, and the command inside runs as the shell user.

    With no uid it still clears the ambient and inheritable sets, which is
    what a box that cannot drop needs in order for bwrap to start at all.
    """
    argv = ["setpriv"]
    if uid is not None:
        argv += [f"--reuid={uid}", f"--regid={gid}", "--clear-groups"]
    argv += ["--ambient-caps=-all", "--inh-caps=-all", "--"]
    return argv


# CANARIES A KILL LEFT BEHIND (main 12-16). probe() removes its canary in a
# finally, and a finally never runs on SIGKILL: eight solus-probe-outside-<pid>
# files from a deploy were still sitting in /var/lib/solus, named by this very
# code. A cleanup step that cannot run in the case that matters is not a
# cleanup, so the next probe sweeps what an earlier one could not.
_LEFTOVER_PREFIX = ("solus-probe-outside-", "solus-sandbox-probe-")
_SWEPT: list = []


def _remove_path(path: str) -> None:
    """Remove a file or a tree, quietly."""
    import shutil as _sh
    try:
        if os.path.isdir(path) and not os.path.islink(path):
            _sh.rmtree(path, ignore_errors=True)
        elif os.path.lexists(path):
            os.unlink(path)
    except OSError:
        pass


def sweep_leftovers(base: str = "", older_than: int = 3600,
                    force: bool = False) -> list:
    """Remove canaries a killed probe left behind. Returns the paths removed.

    Ours by prefix, and older than `older_than` seconds, so a probe running in
    another process right now is never pulled out from under itself - the
    second condition is the one that would break a box rather than litter it.
    Once per process unless `force`, because this sits on the probe's own path.
    """
    if _SWEPT and not force:
        return []
    _SWEPT.append(1)
    import time as _time
    dirs = [base] if base else [tempfile.gettempdir()]
    for extra in (os.environ.get("SOLUS_WORKSPACE_ROOT", ""),
                  "/var/lib/solus"):
        if extra and os.path.isdir(extra) and extra not in dirs:
            dirs.append(extra)
    gone = []
    now = _time.time()
    for d in dirs:
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for name in names:
            if not name.startswith(_LEFTOVER_PREFIX):
                continue
            path = os.path.join(d, name)
            try:
                if now - os.path.getmtime(path) < older_than:
                    continue
            except OSError:
                continue
            _remove_path(path)
            if not os.path.lexists(path):
                gone.append(path)
    return gone


def _probe_script(canary: str, secret: str = "") -> str:
    """Inside: a write that must work, a read that must fail, and a write to
    the canary that must not reach the host."""
    return ("printf checked > inside && "
            f"! test -r {shlex.quote(canary)} && "
            f"(printf changed > {shlex.quote(canary)} || true) && "
            # the root nothing bound must be read-only: a write there would
            # vanish with the sandbox, and exit 0 for it is a lie
            "! (printf x > /solus-sandbox-root-probe 2>/dev/null) && "
            # THE NETWORK IS PART OF CONFINEMENT (main 12-16). A command that
            # can still open a socket is not confined, whatever the filesystem
            # binds say, and the probe said "passed" on a box where one could.
            # Untested when there is no python3 inside; then it is not claimed.
            "(! command -v python3 >/dev/null 2>&1 || "
            "! python3 -c \"import socket;socket.setdefaulttimeout(2);"
            "socket.create_connection(('1.1.1.1',443))\" >/dev/null 2>&1)"
            # AND THE FILES THE PROOF BOX COULD READ (main 12-16): the keys and
            # the store are the two things a command must never reach, so the
            # probe reads them from inside exactly as a real command would.
            + (f" && ! test -r {shlex.quote(secret)}" if secret else ""))


_PROBE: dict[tuple, tuple[bool, str]] = {}


def _probe_run(argv: list[str], cwd: str, canary: str, inside: str,
               timeout: int) -> tuple[int, str, bool, str]:
    """Run one probe argv: (returncode, its own words, did the write land,
    is the canary untouched). stderr is kept: a probe that failed and cannot
    say why sends the next person hunting for a missing package that is
    installed."""
    env = {"PATH": os.defpath, "HOME": cwd, "LANG": "C.UTF-8"}
    try:
        p = subprocess.run(argv, env=env, capture_output=True, timeout=timeout)
        rc = p.returncode
        said = (p.stderr or p.stdout or b"").decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        return 124, "the probe did not answer in time", False, ""
    except (OSError, ValueError) as e:
        return 127, f"{type(e).__name__}: {e}", False, ""
    wrote = False
    try:
        with open(inside, encoding="utf-8") as f:
            wrote = f.read() == "checked"
    except OSError:
        wrote = False
    try:
        with open(canary, encoding="utf-8") as f:
            canary_text = f.read()
    except OSError:
        canary_text = "gone"
    first = " ".join(said.split())[:200]
    return rc, first, wrote, canary_text


def _probe_canary_dir(ws: str, root: str) -> str:
    """A directory for the canary that is NOT shadowed inside the sandbox and
    is reachable by whoever the shell runs as: next to the workspace when we
    may write there, else the home dir, else the probe's own scratch. A canary
    under /tmp proves nothing, because the sandbox mounts a fresh tmpfs there.
    """
    for d in (os.path.dirname(os.path.abspath(ws)),
              os.path.expanduser("~"), root):
        try:
            if d and os.path.isdir(d) and os.access(d, os.W_OK) \
                    and not os.path.realpath(d).startswith("/tmp"):
                return os.path.realpath(d)
        except OSError:
            continue
    return root


_NO_PROC = "Can't mount proc"


def probe(workspace: str, launcher: str, *, timeout: int = PROBE_TIMEOUT,
          use_cache: bool = True, prefix=()) -> tuple[bool, str, str, bool]:
    """(confined, reason, detail). Runs the real argv against a canary
    outside it.

    A sandbox that cannot be shown to confine is not reported as confined:
    the caller then says so, or refuses, instead of promising protection it
    has not measured. When it fails, the three cases are kept apart - the
    launcher is missing, the probe could not run, or the probe ran and the
    confinement did not hold - because one sentence for all three sends
    someone looking for a package that is already installed.
    """
    key = (os.path.realpath(workspace or "."), launcher, tuple(prefix))
    if use_cache and key in _PROBE:
        return _PROBE[key]
    result = (False, "probe_failed", "", False)
    canary = ""
    try:
        sweep_leftovers()
        with tempfile.TemporaryDirectory(prefix="solus-sandbox-probe-") as d:
            root = os.path.realpath(d)
            # THE SCRATCH IS OURS, NOT THE SHELL'S (main 12-16). A temp dir is
            # 0700 and owned by this process: a shell that runs as another
            # user cannot walk into it, and the probe then reported that as
            # "the sandbox could not write its own scratch". Traversable, and
            # the canary world-readable, so a permission denial can never
            # stand in for confinement.
            try:
                os.chmod(root, 0o755)
            except OSError:
                pass
            # THE REAL WORKSPACE (main 12-16). Probing a private temp folder
            # proved that bwrap can confine *something*: on the proof box it
            # passed while a real command in /var/lib/solus-work could read the
            # keys, reach the network and write into /root. The probe now runs
            # the argv a real command gets, in the folder a real command gets,
            # with the canary outside it.
            ws = os.path.realpath(workspace) if os.path.isdir(workspace) \
                else os.path.join(root, "workspace")
            os.makedirs(ws, exist_ok=True)
            canary = os.path.join(
                _probe_canary_dir(ws, root), f"solus-probe-outside-{os.getpid()}")
            with open(canary, "w", encoding="utf-8") as f:
                f.write("unchanged")
            try:
                os.chmod(canary, 0o644)
            except OSError:
                pass
            secret = (os.environ.get("SOLUS_ENV_FILE") or "").strip()
            if secret and not os.path.exists(secret):
                secret = ""
            # THE SAME ARGV A REAL COMMAND GETS, DROP AND ALL (main 12-16):
            # a probe that skips the setpriv prefix measures a process bwrap
            # never sees, which is how a box with the caps and a dead sandbox
            # read as PASS.
            argv = list(prefix) + build_argv(
                _probe_script(canary, secret), ws, ws, launcher=launcher,
                shell=shutil.which("bash", path=os.defpath) or "/bin/sh")
            inside = os.path.join(ws, "inside")
            rc, said, wrote_inside, canary_text = _probe_run(
                argv, ws, canary, inside, timeout)
            try:
                os.remove(inside)          # it is his folder, not ours to litter
            except OSError:
                pass
            if rc == 0 and wrote_inside and canary_text == "unchanged":
                result = (True, "", "", False)
            elif _NO_PROC in said:
                # THE ONE REFUSAL THAT MAY BE WORKED AROUND (main 12-16), and
                # only this one: a host that will not mount /proc in a private
                # PID namespace. Anything else stays a failure - a general
                # "retry with fewer flags" would quietly turn a boundary into
                # a suggestion.
                argv3 = list(prefix) + build_argv(
                    _probe_script(canary, secret), ws, ws, launcher=launcher,
                    shell=shutil.which("bash", path=os.defpath) or "/bin/sh",
                    proc=False)
                rc3, said3, wrote3, canary3 = _probe_run(
                    argv3, ws, canary, inside, timeout)
                try:
                    os.remove(inside)
                except OSError:
                    pass
                if rc3 == 0 and wrote3 and canary3 == "unchanged":
                    result = (True, "", "no_proc", True)
                else:
                    result = (False, "probe_no_proc_failed", said3 or said,
                              False)
            elif canary_text != "unchanged":
                result = (False, "probe_leaked", said, False)
            else:
                # WHICH OF THE TWO IT WAS (main 12-16): the sandbox could not
                # run at all, or it ran and the folder it has to write is not
                # writable by the user the shell runs as. A scratch that user
                # can certainly write tells them apart, with the same argv.
                scratch = os.path.join(root, "scratch")
                os.makedirs(scratch, exist_ok=True)
                try:
                    os.chmod(scratch, 0o777)
                except OSError:
                    pass
                argv2 = list(prefix) + build_argv(
                    _probe_script(canary, secret), scratch, scratch,
                    launcher=launcher,
                    shell=shutil.which("bash", path=os.defpath) or "/bin/sh")
                rc2, said2, wrote2, canary2 = _probe_run(
                    argv2, scratch, canary, os.path.join(scratch, "inside"),
                    timeout)
                if canary2 != "unchanged":
                    result = (False, "probe_leaked", said2, False)
                elif wrote2:
                    # the sandbox works and the folder is the problem: the
                    # workspace is not writable by the user the shell runs as
                    result = (False, "probe_workspace_unwritable", said,
                              False)
                elif rc2 == 124 or "did not answer" in said2:
                    result = (False, "probe_timeout", said2, False)
                elif rc2 != 0 and not wrote2 and said2:
                    result = (False, "probe_launcher_failed", said2,
                              False)
                else:
                    result = (False, "probe_no_write", said or said2,
                              False)
    except (OSError, ValueError) as e:
        result = (False, "probe_failed", f"{type(e).__name__}: {e}", False)
    finally:
        # THE CANARY GOES ON EVERY PATH (main 12-16), the failures included: a
        # probe that leaves solus-probe-outside-<pid> in the service's own
        # directory litters it, and the next person to find one will read it
        # as evidence of something. It sits outside the sandbox by design, so
        # nothing else will ever clean it up.
        if canary:
            try:
                os.unlink(canary)
            except OSError:
                pass
    if use_cache:
        _PROBE[key] = result
    return result


def state(workspace: str, custom: str = "", writable_roots=(),
          use_cache: bool = True, prefix=()) -> dict:
    """{'state': passed|unavailable|unsupported, 'reason': str, 'launcher': str}"""
    backend = supported_backend()
    if backend is None:
        return {"state": "unsupported", "reason": "platform_unsupported",
                "no_proc": False, "launcher": ""}
    roots = (workspace, *(writable_roots or ()))
    try:
        launcher = resolve_launcher(backend, custom, writable_roots=roots)
    except SandboxError as e:
        return {"state": "unavailable", "reason": e.reason, "detail": "",
                "no_proc": False, "launcher": ""}
    ok, why, detail, no_proc = probe(workspace, launcher, use_cache=use_cache,
                                     prefix=prefix)
    return {"state": "passed" if ok else "unavailable",
            "reason": "" if ok else why, "detail": "" if ok else detail,
            "no_proc": bool(no_proc), "launcher": launcher}


def reset_cache() -> None:
    """For tests and for a box whose launcher changed under us."""
    _PROBE.clear()
