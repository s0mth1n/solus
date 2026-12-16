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
               extra_rw=()) -> list[str]:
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
    argv += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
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


def probe(workspace: str, launcher: str, *, timeout: int = PROBE_TIMEOUT,
          use_cache: bool = True) -> tuple[bool, str]:
    """(confined, reason). Runs the real argv against a canary outside it.

    A sandbox that cannot be shown to confine is not reported as confined:
    the caller then says so, or refuses, instead of promising protection it
    has not measured.
    """
    key = (os.path.realpath(workspace or "."), launcher)
    if use_cache and key in _PROBE:
        return _PROBE[key]
    result = (False, "probe_failed")
    try:
        with tempfile.TemporaryDirectory(prefix="solus-sandbox-probe-") as d:
            root = os.path.realpath(d)
            # THE REAL WORKSPACE (main 12-16). Probing a private temp folder
            # proved that bwrap can confine *something*: on the proof box it
            # passed while a real command in /var/lib/solus-work could read the
            # keys, reach the network and write into /root. The probe now runs
            # the argv a real command gets, in the folder a real command gets,
            # with the canary outside it.
            ws = os.path.realpath(workspace) if os.path.isdir(workspace) \
                else os.path.join(root, "workspace")
            os.makedirs(ws, exist_ok=True)
            canary = os.path.join(root, "outside")
            with open(canary, "w", encoding="utf-8") as f:
                f.write("unchanged")
            secret = (os.environ.get("SOLUS_ENV_FILE") or "").strip()
            if secret and not os.path.exists(secret):
                secret = ""
            argv = build_argv(_probe_script(canary, secret), ws, ws,
                              launcher=launcher,
                              shell=shutil.which("bash", path=os.defpath)
                              or "/bin/sh")
            env = {"PATH": os.defpath, "HOME": ws, "LANG": "C.UTF-8"}
            p = subprocess.run(argv, env=env, capture_output=True,
                               timeout=timeout)
            inside = os.path.join(ws, "inside")
            try:
                os.remove(inside)          # it is his folder, not ours to litter
            except OSError:
                pass
            wrote_inside = False
            try:
                with open(inside, encoding="utf-8") as f:
                    wrote_inside = f.read() == "checked"
            except OSError:
                wrote_inside = False
            with open(canary, encoding="utf-8") as f:
                canary_text = f.read()
            if p.returncode == 0 and wrote_inside and canary_text == "unchanged":
                result = (True, "")
            elif canary_text != "unchanged":
                result = (False, "probe_leaked")
            elif not wrote_inside:
                result = (False, "probe_no_write")
            else:
                result = (False, "probe_failed")
    except subprocess.TimeoutExpired:
        result = (False, "probe_timeout")
    except (OSError, ValueError):
        result = (False, "probe_failed")
    if use_cache:
        _PROBE[key] = result
    return result


def state(workspace: str, custom: str = "", writable_roots=(),
          use_cache: bool = True) -> dict:
    """{'state': passed|unavailable|unsupported, 'reason': str, 'launcher': str}"""
    backend = supported_backend()
    if backend is None:
        return {"state": "unsupported", "reason": "platform_unsupported",
                "launcher": ""}
    roots = (workspace, *(writable_roots or ()))
    try:
        launcher = resolve_launcher(backend, custom, writable_roots=roots)
    except SandboxError as e:
        return {"state": "unavailable", "reason": e.reason, "launcher": ""}
    ok, why = probe(workspace, launcher, use_cache=use_cache)
    return {"state": "passed" if ok else "unavailable",
            "reason": "" if ok else why, "launcher": launcher}


def reset_cache() -> None:
    """For tests and for a box whose launcher changed under us."""
    _PROBE.clear()
