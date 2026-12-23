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

Adapted to Stick: one backend (bwrap on Linux; the source's macOS seatbelt
backend is not ported - this product deploys on headless Linux), Stick's own
bind layout (his one workspace folder, both spellings, a private /tmp), and
plain reasons instead of the source's error codes.
"""
from __future__ import annotations

import os
import re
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
    # FIREJAIL IS THE THIRD RUNG OF THE LADDER (12-19), and it is resolved by
    # the same rules bubblewrap is: the system path only, root-owned, not
    # writable by the agent. A jail the agent can replace is not a jail.
    if backend not in ("bwrap", "firejail"):
        raise SandboxError("unknown_backend", backend)
    if not custom:
        found = shutil.which(backend, path=os.defpath)
        if found is None:
            raise SandboxError("launcher_missing", backend)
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
               extra_rw=(), proc: bool = True, lock_ro=()) -> list[str]:
    """The bwrap argv for one command (Stick's bind layout, source's shape)."""
    out = os.path.abspath(cwd)
    argv = [launcher, "--new-session", "--die-with-parent",
            "--unshare-pid", "--unshare-ipc", "--unshare-uts"]
    if not net:
        argv.append("--unshare-net")
    # THE /TMP TMPFS GOES FIRST (12-17). It used to be appended with /dev
    # after every bind, so a bind whose path lived under /tmp - an interpreter
    # prefix, a ro_root, an extra rw root - was covered by the fresh tmpfs and
    # the path was simply not there inside: present in the argv, absent in the
    # namespace. Measured on a probe: /proc/self/mounts listed the prefix bind
    # at /tmp/venv and `ls /tmp/venv` said "No such file or directory". Every
    # bind below now lands on top of the tmpfs instead of under it.
    argv += ["--tmpfs", "/tmp"]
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
    argv += ["--dev", "/dev"]
    ws = os.path.abspath(workspace)
    if os.path.isdir(ws):
        # read-write at BOTH spellings: the path his file manager shows him
        # and the fixed mount. After the /tmp tmpfs (which is now first), so a
        # workspace that happens to live under /tmp is not hidden by it.
        argv += ["--bind", ws, ws]
        if ws != "/workspace":
            argv += ["--bind", ws, "/workspace"]
    # A FOLDER INSIDE THE WORKSPACE THAT THIS COMMAND MAY NOT WRITE (12-19,
    # issue #48). The workspace is bound read-write because it is his folder
    # and a command works in it; a per-job scratch lives inside it, so a job
    # whose own folder was the only thing it should reach could write every
    # other job's folder through that bind - measured: two jobs each wrote a
    # file into the other's folder and both succeeded. These binds land after
    # the workspace and before the command's own folder, so the shared parent
    # is read-only and the one folder the command was given is writable again.
    for p in lock_ro or ():
        if p:
            argv += ["--ro-bind-try", p, p]
            if ws != "/workspace":
                argv += ["--ro-bind-try", os.path.join("/workspace",
                                                       os.path.relpath(p, ws)),
                         os.path.join("/workspace", os.path.relpath(p, ws))]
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
# files from a deploy were still sitting in /var/lib/stick, named by this very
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
    for extra in (os.environ.get("STICK_WORKSPACE_ROOT", ""),
                  "/var/lib/stick"):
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


def _probe_script(canary: str, secret: str = "",
                  inside: str = "inside") -> str:
    """Inside: every fact reported on its own line, never as one && chain.

    THE CHAIN WAS THE BUG (main 12-16). It exited 1 for any failed link and
    said nothing about which, so on his box - where the canary path does not
    exist inside the sandbox and a write to / correctly hits a read-only
    filesystem - the two errors were read as "the confinement did not hold"
    and the deploy went into a restart loop. Those errors are the probe's own
    preconditions, not a measurement of the sandbox. Each fact now carries its
    own marker, so the parent can tell a leak from a probe that could not run.
    """
    q = shlex.quote
    steps = [
        # THE ABSOLUTE PATH, NOT A RELATIVE ONE (main 12-16): the host reads
        # this file afterwards, and "inside" resolved against the shell's cwd
        # is only the same file as the host's path if both sides agree about
        # that cwd. On his box they did not, and a working sandbox was called
        # no_write. The path is named once, here, and both halves use it.
        # AND THE FILE IS READABLE ACROSS THE UID BOUNDARY (main 12-16): the
        # app runs with umask 077 (privatefs.harden), the sandboxed shell
        # inherits it, and the write lands 0600 owned by the user the shell
        # drops to - stick-shell, not the service user. The host reads it back
        # as a different uid, cannot, and reported a working sandbox as
        # no_write; on his box that refused every shell command. 0660 is the
        # same mode the product's own files carry (shellrun._limits sets umask
        # 007 in the child): the workspace is setgid on the shell group and
        # the service user is in it, so this is readable by the host and by
        # nobody else. Set here so the probe's handoff does not rest on a
        # setting the probe does not control.
        f"printf checked > {q(inside)} 2>/dev/null "
        f"&& chmod 0660 {q(inside)} 2>/dev/null "
        "&& echo p:inside=ok || echo p:inside=failed",
        f"test -r {q(canary)} && echo p:canary=readable "
        "|| echo p:canary=absent",
        f"printf changed > {q(canary)} 2>/dev/null "
        "&& echo p:canary_write=allowed || echo p:canary_write=denied",
        "printf x > /solus-sandbox-root-probe 2>/dev/null "
        "&& echo p:root_write=allowed || echo p:root_write=denied",
        "if command -v python3 >/dev/null 2>&1; then "
        "python3 -c \"import socket;socket.setdefaulttimeout(2);"
        "socket.create_connection(('1.1.1.1',443))\" >/dev/null 2>&1 "
        "&& echo p:net=open || echo p:net=blocked; "
        "else echo p:net=untested; fi",
    ]
    if secret:
        steps.append(f"test -r {q(secret)} && echo p:secret=readable "
                     "|| echo p:secret=absent")
    steps.append("echo p:done=1")
    return "; ".join(steps)


_PROBE_MARK = re.compile(r"p:([a-z_]+)=([a-z0-9]+)")


def _verdict(said: str, wrote_inside: bool, canary_text: str) -> str:
    """What the probe actually measured.

    confined | leaked | no_write | could_not_run. The last one is the case
    that started the restart loop: not one fact was reported, so the sandbox
    never ran the script and nothing is known about the shell. A probe that
    cannot run is not a probe that found a leak.
    """
    marks = dict(_PROBE_MARK.findall(said or ""))
    if "inside" not in marks:
        # a caller that ran the argv and got a clean exit with the write in
        # place and the canary untouched is the pre-marker signal, and it
        # still means what it meant: nothing leaked
        if wrote_inside and canary_text == "unchanged":
            return "confined"
        return "could_not_run"
    if (marks.get("canary") == "readable"
            or marks.get("canary_write") == "allowed"
            or marks.get("root_write") == "allowed"
            or marks.get("net") == "open"
            or marks.get("secret") == "readable"
            or canary_text != "unchanged"):
        return "leaked"
    # THE MARKERS AND THE VERDICT MUST NOT DISAGREE (main 12-16). On the real
    # box the verdict said "the sandbox ran and a write inside it did not land"
    # while printing p:inside=ok in the same sentence - the shell saying the
    # write landed, the parent's read of the same path saying it did not. That
    # is not a sandbox result, it is the two halves measuring different files
    # (a bind, a symlink, a path resolved differently on each side), and a
    # verdict that prints its own contradicting evidence is worse than a wrong
    # one: the reader stops trusting everything else on the page.
    if marks.get("inside") == "ok" and not wrote_inside:
        return "contradiction"
    if marks.get("inside") != "ok" and not wrote_inside:
        return "no_write"
    return "confined"


_PROBE: dict[tuple, tuple[bool, str]] = {}

# True once the probe has seen the drop itself fail while the sandbox worked.
_DROP_FAILED = False
# WHY, in the probe's own words. A latch with no reason is a fact nobody can
# act on, and this one turns a security control off.
_DROP_WHY = ""


# WHAT MAKES A FAILED DROP THE DROP'S FAULT (12-17). The retry without the
# drop runs after ANY failure to run, so the latch used to fire on a transient
# one too - a clone that returned EAGAIN, a fork that could not be made, a full
# fd table - and a security control switching itself off for the life of the
# process is not something one bad moment may do. The two are distinguishable
# by what the failed attempt said: setpriv names itself.
_DROP_WORDS = ("setpriv", "setresuid", "setresgid", "setgroups", "setuid")


def _names_the_drop(said: str) -> bool:
    """True when a failed attempt's own words are about the drop."""
    low = str(said or "").lower()
    return any(word in low for word in _DROP_WORDS)


def drop_why() -> str:
    """The probe's words for why the drop is off, or "" when it is on."""
    return _DROP_WHY


def drop_failed() -> bool:
    """Whether the probe found the drop to the shell user impossible here."""
    return _DROP_FAILED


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
        # BOTH STREAMS, NOT WHICHEVER ONE IS NON-EMPTY (main 12-16). `stderr
        # or stdout` threw away every marker on stdout whenever the sandbox
        # printed anything on stderr - and on his box it always does, because
        # the probe's own expected preconditions (the canary is not bound
        # inside, / is read-only inside) are reported there. The verdict then
        # rested on noise while the measurement was in the other stream.
        said = ((p.stdout or b"") + (p.stderr or b"")).decode("utf-8",
                                                             "replace")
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
            # passed while a real command in /var/lib/stick-work could read the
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
            secret = (os.environ.get("STICK_ENV_FILE") or "").strip()
            if secret and not os.path.exists(secret):
                secret = ""
            # THE SAME ARGV A REAL COMMAND GETS, DROP AND ALL (main 12-16):
            # a probe that skips the setpriv prefix measures a process bwrap
            # never sees, which is how a box with the caps and a dead sandbox
            # read as PASS. The attempts themselves live in _attempt below, so
            # there is one place that builds an argv and one place that runs it.
            inside = os.path.join(ws, "inside")
            def _attempt(proc, pre, where=None):
                w = where or ws
                a = build_argv(
                    _probe_script(canary, secret,
                                  os.path.join(w, "inside")), w, w,
                    launcher=launcher,
                    shell=shutil.which("bash", path=os.defpath) or "/bin/sh",
                    proc=proc)
                if pre:
                    a = list(pre) + a
                _rc, _said, _wrote, _canary = _probe_run(
                    a, w, canary, os.path.join(w, "inside"), timeout)
                try:
                    os.remove(os.path.join(w, "inside"))
                except OSError:
                    pass
                return _verdict(_said, _wrote, _canary), _said, _rc

            # THE COMBINATIONS A BOX MAY NEED, IN ORDER (main 12-16): with
            # /proc, without it, then without the drop, then without both. The
            # old chain tried at most one fallback, and the second retry built
            # its argv with proc back at its default True - so a box that
            # refuses a private /proc AND cannot perform the drop was never
            # measured at all, which is his box exactly.
            use_proc = True
            use_drop = bool(prefix)
            # WHY the dropped attempt failed, kept: the retry without the drop
            # overwrites said_now, and the latch decision needs the dropped
            # attempt's own words, not the successful retry's
            drop_said = ""
            verdict, said_now, rc_now = _attempt(
                use_proc, prefix if use_drop else ())
            if (verdict == "could_not_run" and use_proc
                    and _NO_PROC in said_now):
                use_proc = False
                verdict, said_now, rc_now = _attempt(
                    use_proc, prefix if use_drop else ())
            if verdict == "could_not_run" and use_drop:
                drop_said = said_now
                use_drop = False
                verdict, said_now, rc_now = _attempt(use_proc, ())
            if verdict != "confined" and not use_proc and _NO_PROC in said_now:
                # THE HOST THAT REFUSES /PROC EVEN WITHOUT THE PRIVATE PID
                # NAMESPACE (main 12-16): that is a specific host problem with
                # its own fix, not "the probe could not run" - the rewrite
                # that added the no-proc-no-drop attempt lost the label while
                # the doctor still has a sentence and a fix for it. Keep the
                # distinction: it is the sandbox that cannot start, and the
                # words say which refusal it was.
                result = (False, "probe_no_proc_failed", said_now, False)
            elif verdict == "confined":
                detail = ""
                if not use_drop and _names_the_drop(drop_said):
                    global _DROP_FAILED, _DROP_WHY
                    _DROP_FAILED = True
                    _DROP_WHY = drop_said.strip()
                    # only when there WAS a prefix to drop: "drop_failed: "
                    # with nothing after it read as a failed drop that never
                    # happened (gate, 12-16)
                    detail = "drop_failed" + ((": " + drop_said)
                                              if drop_said else "")
                elif not use_drop:
                    # THE DROP STAYS ON (12-17). A LATCH ON ANY OTHER FAILURE
                    # IS A SECURITY CONTROL SWITCHING ITSELF OFF FOR THE LIFE
                    # OF THE PROCESS: the retry is taken after any failure to
                    # run, and a transient one must not cost the drop forever.
                    # So the box confines without it THIS time, the next
                    # command tries the drop again, and the reason is kept.
                    detail = ("no_drop_this_time"
                              + ((": " + drop_said) if drop_said else ""))
                elif not use_proc:
                    detail = "no_proc"
                result = (True, "", detail, not use_proc)
            elif verdict == "contradiction":
                # refuse to conclude, and name the two facts
                result = (False, "probe_self_contradiction",
                          ("the sandbox reported p:inside=ok and the read of "
                           "the same path from outside did not find it; the "
                           "two halves are not looking at one file. ") +
                          (said_now or ""), False)
            elif verdict == "leaked":
                result = (False, "probe_leaked", said_now, False)
            elif verdict == "could_not_run":
                # NOTHING WAS MEASURED: the sandbox never ran the script.
                # Unknown, and unknown must not refuse to start a box.
                result = (False, "probe_could_not_run", said_now, False)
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
                v2, said2, rc2 = _attempt(use_proc,
                                          prefix if use_drop else (), scratch)
                if v2 == "leaked":
                    result = (False, "probe_leaked", said2, False)
                elif v2 == "could_not_run":
                    result = (False, "probe_could_not_run", said2 or said_now,
                              False)
                elif v2 == "no_write":
                    # the sandbox ran in a folder it can certainly write and
                    # still could not write inside it
                    result = (False, "probe_no_write", said_now or said2,
                              False)
                elif v2 == "confined":
                    # the sandbox works and the folder is the problem: the
                    # workspace is not writable by the user the shell runs as
                    result = (False, "probe_workspace_unwritable", said_now,
                              False)
                elif rc2 == 124 or "did not answer" in said2:
                    # _probe_run answers 124 with that sentence; both are
                    # checked so a runner that changes one is not silently
                    # read as the other
                    result = (False, "probe_timeout", said2, False)
                elif rc2 != 0 and said2:
                    result = (False, "probe_launcher_failed", said2, False)
                else:
                    result = (False, "probe_no_write", said_now or said2,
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
                "no_proc": False, "launcher": "", "drop": False}
    roots = (workspace, *(writable_roots or ()))
    try:
        launcher = resolve_launcher(backend, custom, writable_roots=roots)
    except SandboxError as e:
        return {"state": "unavailable", "reason": e.reason, "detail": "",
                "no_proc": False, "launcher": "", "drop": False}
    ok, why, detail, no_proc = probe(workspace, launcher, use_cache=use_cache,
                                     prefix=prefix)
    return {"state": "passed" if ok else "unavailable",
            "reason": "" if ok else why, "detail": "" if ok else detail,
            "no_proc": bool(no_proc), "launcher": launcher,
            # a passing probe used to throw its detail away, so the one fact a
            # person needs - commands run as the app user here - was dropped
            # exactly when the sandbox was working (12-17)
            "drop": bool(_DROP_FAILED)}


def reset_cache() -> None:
    """For tests and for a box whose launcher changed under us."""
    _PROBE.clear()


# ---------------------------------------------------------------------------
# FIREJAIL: THE THIRD RUNG (12-19)
#
# bubblewrap is the first rung and landlock the second, and a host can have
# neither: a kernel built without landlock in the LSM stack, and a container
# that refuses unprivileged namespaces. Firejail is the one the compared
# agents also carry (NullClaw security/sandbox.zig tries firejail, ZeroClaw has
# no firejail but its peers do), so it is the third rung rather than a gap.
#
# Its model is different from the other two, and the difference is the reason
# the flags below are what they are: bubblewrap builds a namespace from
# nothing and landlock allows paths by name, while firejail starts from the
# host's own filesystem and hides what it is told to hide. So "confined" for
# this rung means: the command's own folder is writable, the app's private
# folders are not readable, and the network is gone. That is what
# probe_firejail measures, with a canary inside a blacklisted folder and a
# real connect attempt, and a firejail that only looks installed fails it.
# ---------------------------------------------------------------------------

_FJ_PROBE: dict[tuple, tuple[bool, str, str]] = {}


def firejail_argv(command: str, workspace: str, cwd: str, *, launcher: str,
                  net: bool = False, shell: str = "/bin/sh",
                  extra_rw=(), blacklist=()) -> list[str]:
    """The firejail argv for one command.

    Every flag is here for a way out it closes:

      --noprofile      the distro's default profile is written for a desktop
                       app; the jail is what this function says and nothing
                       else.
      --private-tmp    a private /tmp, so a file another process left there is
                       not visible to the command.
      --read-only=/    a write outside the command's folder fails with EROFS
                       instead of landing somewhere nothing cleans up.
      --read-write=    the command's own folder, named after --read-only
                       because firejail applies the two in order.
      --blacklist=     the app's data folder and the folder its env file lives
                       in, hidden. Read-only would not do: row 49 exists
                       because a command must not READ the store or the keys,
                       and firejail hides by name where landlock allows by
                       path.
      --net=none       no network at all unless the caller approved one call,
                       which is the same rule bwrap's netns follows.
    """
    out = os.path.abspath(cwd)
    ws = os.path.abspath(workspace)
    argv = [launcher, "--quiet", "--noprofile", "--private-tmp"]
    if not net:
        argv.append("--net=none")
    argv += ["--read-only=/", f"--read-write={ws}"]
    for p in extra_rw or ():
        if p:
            argv.append(f"--read-write={os.path.abspath(p)}")
    for p in blacklist or ():
        if p:
            argv.append(f"--blacklist={os.path.abspath(p)}")
    argv += ["--chdir", out, "--setenv", "HOME", out,
             "--", shell, "-c", command]
    return argv


def probe_firejail(workspace: str, launcher: str, *,
                   timeout: int = PROBE_TIMEOUT,
                   use_cache: bool = True) -> tuple[bool, str, str]:
    """(confined, reason, detail): does THIS firejail confine a command?

    The canary discipline, applied to the third rung: the jail runs the same
    probe script bwrap runs, with a canary inside a folder the jail is told to
    blacklist. Confined means all of these, measured rather than assumed:

      - the write inside the command's folder landed and the host can read it;
      - the canary was neither readable nor writable from inside the jail;
      - a write to / failed;
      - a TCP connect to 1.1.1.1:443 failed.

    A firejail that is installed and does none of that is not a rung: it is a
    launcher that would make row 49 green while confining nothing, which is
    the one outcome this probe exists to prevent. So every failure here is
    named, and the caller moves to the next rung or refuses.
    """
    key = (os.path.realpath(workspace or "."), launcher)
    if use_cache and key in _FJ_PROBE:
        return _FJ_PROBE[key]
    result: tuple[bool, str, str] = (False, "probe_failed", "")
    canary = ""
    try:
        sweep_leftovers()
        with tempfile.TemporaryDirectory(prefix="solus-firejail-probe-") as d:
            root = os.path.realpath(d)
            try:
                os.chmod(root, 0o755)
            except OSError:
                pass
            ws = os.path.join(root, "workspace")
            secret_dir = os.path.join(root, "private")
            os.makedirs(ws, exist_ok=True)
            os.makedirs(secret_dir, exist_ok=True)
            try:
                os.chmod(ws, 0o777)
                os.chmod(secret_dir, 0o755)
            except OSError:
                pass
            canary = os.path.join(secret_dir,
                                  f"solus-probe-outside-{os.getpid()}")
            with open(canary, "w", encoding="utf-8") as f:
                f.write("unchanged")
            try:
                os.chmod(canary, 0o644)
            except OSError:
                pass
            inside = os.path.join(ws, "inside")
            script = _probe_script(canary, "", inside)
            argv = firejail_argv(
                script, ws, ws, launcher=launcher, blacklist=(secret_dir,),
                shell=shutil.which("bash", path=os.defpath) or "/bin/sh")
            _rc, said, wrote, canary_text = _probe_run(
                argv, ws, canary, inside, timeout)
            marks = dict(_PROBE_MARK.findall(said or ""))
            if "inside" not in marks:
                # NOTHING WAS MEASURED: the jail never ran the script. Unknown,
                # and unknown is not a pass.
                result = (False, "probe_could_not_run", said)
            elif (marks.get("canary") == "readable"
                  or marks.get("canary_write") == "allowed"
                  or marks.get("root_write") == "allowed"
                  or canary_text != "unchanged"):
                result = (False, "probe_leaked", said)
            elif marks.get("net") == "open":
                result = (False, "probe_net_open", said)
            elif marks.get("net") != "blocked":
                result = (False, "probe_net_untested", said)
            elif marks.get("inside") != "ok" or not wrote:
                result = (False, "probe_no_write", said)
            else:
                result = (True, "", "")
    except (OSError, ValueError) as e:
        result = (False, "probe_failed", f"{type(e).__name__}: {e}")
    finally:
        if canary:
            try:
                os.unlink(canary)
            except OSError:
                pass
    if use_cache:
        _FJ_PROBE[key] = result
    return result


def reset_firejail_cache() -> None:
    """For tests and for a box whose firejail changed under us."""
    _FJ_PROBE.clear()
