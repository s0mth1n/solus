"""Status, diagnostics export and the doctor self-check.

doctor() is read-only and safe to show in the app or attach to a bug report:
errors and config are passed through redact(), key VALUES never appear (only
env var names and whether they are set), and it says what is wrong and how to
fix it without changing anything.

`solus doctor --fix` is the one place that changes something, and only the
checks whose fix cannot lose data: a missing data folder or one of its
subfolders, a mode loosened on the data folder or a secrets file, a stale
stick.pid left by a dead process, and a config value the loader silently
replaced with its default. It prints every change it made. A database, a
backup or a config that does not parse stays report-only."""
import json
import os
import platform
import re
import shutil
import socket
import sys
import time

from . import buildinfo
from .redact import redact
from . import dates as _ds

ERR_WORDS = ("error", "fail", "exception", "timeout", "denied", "crash")
LOG_TAIL_BYTES = 200_000


def _size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


_PATH = re.compile(r"(?:[A-Za-z]:)?(?:/[^\s/\"']+){2,}")


def _words(e: BaseException) -> str:
    """The sentence, not the class name.

    Every string built here is read by him: /status is this module's body, and
    /status is also what acceptance reads to judge whether the box is healthy,
    so a class name in it misleads both readers (main 12-16). "the launcher
    could not be run (TimeoutExpired)" says nothing a person can act on; the
    exception's own sentence does. The class name was never in a log line from
    these sites, so nothing is lost by dropping it.
    """
    return str(e)[:160] or "it did not say why"


def _short_err(v) -> str:
    """A short, redacted error text with file paths and URLs removed."""
    t = redact(str(v or ""))
    t = re.sub(r"\b[a-z][a-z0-9+.-]*://\S+", "<url>", t, flags=re.I)
    return _PATH.sub("<path>", " ".join(t.split()))[:80]


def last_errors(app, limit: int = 10) -> list:
    """Most recent error-like trace events, newest first. Only the event
    name, the task id, ok, the error class and a short redacted error:
    never titles, tool arguments, paths or message text."""
    path = getattr(app, "_log_path", "")
    try:
        with open(path, "rb") as f:
            f.seek(max(0, os.path.getsize(path) - LOG_TAIL_BYTES))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    out = []
    for ln in reversed(lines):
        try:
            ev = json.loads(ln)
        except ValueError:
            continue
        name = str(ev.get("event", ""))
        err = ev.get("err", ev.get("error", ""))
        blob = (name + " " + str(err)).lower()
        if ev.get("ok") is False or any(w in blob for w in ERR_WORDS):
            row = {"ts": ev.get("ts"), "event": name[:60]}
            if isinstance(ev.get("id", ev.get("task")), int):
                row["id"] = ev.get("id", ev.get("task"))
            if "ok" in ev:
                row["ok"] = bool(ev["ok"])
            if err:
                row["err_class"] = re.split(r"[:\s(]", str(err).strip(),
                                            1)[0][:40]
                row["err"] = _short_err(err)
            out.append(row)
            if len(out) >= limit:
                break
    return out


def _sandbox_state(cfg=None) -> dict:
    """Is the shell sandboxed on this host, and is that required?"""
    try:
        rep = confinement_report(cfg)
    except Exception as e:  # noqa: BLE001
        return {"bubblewrap": False, "shell_sandboxed": False,
                "confined": False, "checked": False,
                "reason": "not checked (" + _words(e) + ")",
                "required": shellrun_requires(),
                "workspace_root": _ws_root()}
    facts = rep.get("facts") or {}
    return {"bubblewrap": bool(facts.get("launcher")),
            "shell_sandboxed": bool(rep.get("confined")),
            "confined": bool(rep.get("confined")),
            "checked": not rep.get("unknown"),
            "reason": rep.get("reason") or "",
            "required": shellrun_requires(),
            "workspace_root": _ws_root()}


_ENV_FILE_DEFAULT = "/etc/stick/stick.env"


def _env_file() -> str:
    return (os.environ.get("STICK_ENV_FILE") or _ENV_FILE_DEFAULT).strip()


def _unshare_ok(launcher: str, timeout: int = 10, _sb_ws: str = "") -> tuple:
    """Can this host create the namespaces the sandbox needs?

    Present is not permitted. A box with unprivileged namespaces switched off
    has bubblewrap installed and still confines nothing, and the two need
    different fixes, so the reason is read off the launcher's own error
    rather than assumed from the exit code.
    """
    import subprocess
    from . import sandbox as _sb
    try:
        ws = _sb_ws or os.path.dirname(os.path.abspath(__file__))
        argv = _sb.build_argv("true", ws, ws, launcher=launcher)
    except Exception:  # noqa: BLE001
        argv = [launcher, "--ro-bind", "/", "/", "--unshare-pid",
                "--unshare-net", "--", "true"]
    try:
        p = subprocess.run(argv, capture_output=True, timeout=timeout,
                           env={"PATH": os.defpath})
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, "the launcher could not be run (" + _words(e) + ")"
    if p.returncode == 0:
        return True, ""
    err = (p.stderr or b"").decode("utf-8", "replace").strip().splitlines()
    return False, (err[-1][:160] if err else f"the launcher exited "
                   f"{p.returncode}")


def _env_unreadable_inside(launcher: str, workspace: str, path: str) -> tuple:
    """(status, note): can a sandboxed command read the env file?

    status is "unreadable" (the sandbox held), "readable" (it did not),
    "absent" (the filesystem said the file is not there) or "unknown" (the
    check itself could not be taken). Absent and unknown are NOT the same
    thing: only a positive "this file is not there" may be called absent, and
    a check that raised is a red, because a check nobody could take is not a
    pass (gate, 12-16).
    """
    import shlex
    import subprocess
    if not path:
        return "absent", "no env file is configured on this box"
    if not os.path.exists(path):
        return "absent", f"there is no env file at {path}"
    try:
        from . import sandbox as _sb
        argv = _sb.build_argv(f"test -r {shlex.quote(path)}", workspace,
                              workspace, launcher=launcher)
        p = subprocess.run(argv, capture_output=True, timeout=10,
                           env={"PATH": os.defpath, "HOME": workspace,
                                "LANG": "C.UTF-8"})
    except Exception as e:  # noqa: BLE001
        return "unknown", ("the env file could not be checked ("
                        + _words(e) + ")")
    if p.returncode == 0:
        return "readable", f"a sandboxed command can read {path}"
    return "unreadable", ""


# ONE FIX, WORDED ONCE (main 12-16): the unsafe option is not offered, and
# the targeted profile comes before the global switch we already decided
# against on his box.
_NAMESPACE_FIX = (
    "The kernel or AppArmor is refusing bubblewrap its namespaces or mounts. "
    "Allow it for that one binary - an AppArmor profile for /usr/bin/bwrap - "
    "or, if a profile is not available, set the two sysctls "
    "kernel.apparmor_restrict_unprivileged_userns=0 and "
    "kernel.unprivileged_userns_clone=1. Until it is allowed the shell runs "
    "as the service user with the keys in reach, unconfined.")


_REASON_WORDS = {
    "launcher_missing": "bubblewrap is not installed",
    "agent_writable": "the sandbox binary sits where the agent can rewrite it",
    "unprotected_installation": "the sandbox binary is writable by a non-root "
                                "user",
    "path_not_absolute": "the configured sandbox path is not absolute",
    "path_unavailable": "the configured sandbox path is not there",
    "not_executable": "the configured sandbox path is not executable",
    "probe_leaked": "the sandbox let a test write outside itself",
    "probe_self_contradiction": "the probe contradicted itself: the sandbox "
                                "said its inside write landed and the read of "
                                "that path did not find it, so the two halves "
                                "are measuring different files",
    "probe_could_not_run": "the sandbox probe could not run on this box at "
                           "all, so nothing is known about the shell here: the "
                           "sandbox may be fine and its own test is what did "
                           "not run",
    "probe_no_proc_failed": "the sandbox cannot mount /proc here, with or "
                            "without the private PID namespace",
    "probe_workspace_unwritable": "the sandbox runs, but the folder a command "
                                  "has to write is not writable by the user "
                                  "the shell runs as",
    "probe_no_write": "the sandbox could not write its own scratch folder",
    # THE FIREJAIL RUNG'S OWN LABELS (12-19). It is the third rung, so its
    # failures reach the same line a bubblewrap failure reaches, and a raw
    # token there is the one thing this map exists to prevent.
    "probe_net_open": "firejail was installed and the command still reached "
                      "the network",
    "probe_net_untested": "firejail's jail could not be measured for the "
                          "network, so it is not known to withhold it",
    "probe_timeout": "the sandbox did not answer in time",
    "probe_failed": "the sandbox could not be started",
    "probe_launcher_failed": "the sandbox cannot start on this host",
    "platform_unsupported": "this platform has no sandbox backend",
}


_FIX = {
    "launcher_missing": "Install bubblewrap on the host (apt install "
                        "bubblewrap).",
    "unprotected_installation": "Install bubblewrap from the distribution "
                                "packages so root owns it.",
    "agent_writable": "Point STICK_SANDBOX_LAUNCHER at a root-owned bwrap "
                      "outside the folders the agent can write.",
    "path_unavailable": "Point STICK_SANDBOX_LAUNCHER at a bwrap that exists.",
    "probe_self_contradiction": "Report this: it is a bug in the probe, not "
                                "in the box. Nothing was measured either way.",
    "probe_could_not_run": "Run `solus doctor` as root, or as the shell user, "
                           "so the sandbox can be measured; until then every "
                           "shell command is refused rather than run "
                           "unconfined.",
    "path_not_absolute": "STICK_SANDBOX_LAUNCHER must be an absolute path.",
    "not_executable": "Point STICK_SANDBOX_LAUNCHER at an executable bwrap.",
    "probe_leaked": "The sandbox does not confine: do not run the shell on "
                    "this host until it does.",
    "probe_no_write": "The sandbox cannot write its own scratch folder; check "
                      "the workspace root.",
    "probe_timeout": "The sandbox did not answer; check the host under load.",
    "probe_failed": "The sandbox could not be started; check the kernel's "
                    "namespace support.",
    "probe_launcher_failed": _NAMESPACE_FIX,
    "probe_no_proc_failed": _NAMESPACE_FIX,
    "probe_workspace_unwritable": "The sandbox runs, but the folder a command "
                                  "has to write is not writable by the user "
                                  "the shell runs as: fix the owner or mode of "
                                  "the workspace root, or the shell has "
                                  "nowhere to work.",
    "platform_unsupported": "This platform has no sandbox backend, so the "
                            "shell is not confined here.",
}


_UNITS = ("/etc/systemd/system/stick.service",
          "/lib/systemd/system/stick.service",
          "/usr/lib/systemd/system/stick.service")


def _unit_user() -> tuple:
    """(user, why) from the service's own unit, or ("", "")."""
    import re as _re
    for path in _UNITS:
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                for line in f:
                    m = _re.match(r"\s*User\s*=\s*(\S+)", line)
                    if m:
                        return m.group(1), f"the User= line in {path}"
        except OSError:
            continue
    try:
        import subprocess
        p = subprocess.run(["systemctl", "show", "stick", "-p", "User",
                            "--value"], capture_output=True, timeout=3,
                           text=True)
        name = (p.stdout or "").strip()
        if p.returncode == 0 and name:
            return name, "the solus unit"
    except Exception:  # noqa: BLE001
        pass
    return "", ""


def _service_user(cfg=None) -> tuple:
    """(user, why): who the service runs as, NOT who asked the question.

    A sentence that says root because the doctor was run as root is wrong in
    the direction that makes the box sound worse than it is, and a security
    line that overstates is the one people stop believing. Order: the shell
    user, the unit, the data folder's owner, then nothing - and the caller
    says "the user the service runs as" rather than naming whoever ran the
    check.
    """
    name = (os.environ.get("STICK_SHELL_USER") or "").strip()
    if name:
        return name, "STICK_SHELL_USER"
    name, why = _unit_user()
    if name:
        return name, why
    data_dir = str(getattr(cfg, "data_dir", "") or "")
    if data_dir:
        try:
            import pwd
            st = os.stat(data_dir)
            return pwd.getpwuid(st.st_uid).pw_name, "the owner of the data folder"
        except (OSError, KeyError):
            pass
    return "", ""


def _target_user(cfg=None) -> tuple:
    """(user, why): the user the confinement is measured as.

    A probe run as root proves nothing about a service that runs as solus:
    root is not restricted the way an unprivileged user is, so on a host that
    blocks unprivileged mounts bwrap works for root and fails for the service.
    The answer therefore has to be measured as the user the shell runs as.
    """
    return _service_user(cfg)


def _facts() -> dict:
    """The four facts, measured in THIS process. No user logic here."""
    from . import sandbox as _sb
    from . import shellrun
    ws = shellrun.workspace_root()
    facts = {}
    reason = ""
    unknown = False
    launcher = ""
    try:
        launcher = _sb.resolve_launcher(
            "bwrap", os.environ.get("STICK_SANDBOX_LAUNCHER", ""),
            writable_roots=(ws,))
        facts["launcher"] = True
    except _sb.SandboxError as e:
        facts["launcher"] = False
        reason = e.reason
    except Exception as e:  # noqa: BLE001
        facts["launcher"] = False
        reason = "the sandbox could not be checked (" + _words(e) + ")"
        unknown = True
    if facts["launcher"]:
        ok, why = _unshare_ok(launcher)
        facts["namespace"] = ok
        if not ok:
            reason = reason or why
        try:
            # main's probe answers (confined, reason, detail, tried_without_proc)
            got = _sb.probe(ws, launcher)
            confined, why = got[0], got[1]
            detail = got[2] if len(got) > 2 else ""
            if detail:
                why = detail if why == "probe_launcher_failed" else why
        except Exception as e:  # noqa: BLE001
            confined = False
            why = "the probe could not run (" + _words(e) + ")"
            unknown = True
        facts["probe"] = bool(confined)
        if not confined:
            reason = reason or why
            # a probe that ran and failed is a measured NO (warn, with the
            # reason); a probe that never answered is an unknown (red)
            if why == "probe_timeout":
                unknown = True
        status, note = _env_unreadable_inside(launcher, ws, _env_file())
        facts["env_file"] = status
        facts["env_file_unreadable"] = status == "unreadable"
        if status == "readable":
            reason = reason or note
        elif status == "unknown":
            # A CHECK NOBODY COULD TAKE IS NOT A PASS (gate, 12-16): the first
            # cut treated "the check raised" the same as "there is no env
            # file", and the row said confined on a box where the file exists.
            reason = reason or note
            unknown = True
    return {"facts": facts, "reason": reason, "unknown": unknown,
            "launcher": launcher}


_MEASURE = ("import json, sys; from stick import doctor; "
            "sys.stdout.write(json.dumps(doctor._facts()))")


def _facts_as(user: str) -> tuple:
    """The same measurement, run as `user`. (facts, error)."""
    import subprocess
    pkg = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    argv = ["setpriv", f"--reuid={user}", f"--regid={user}", "--init-groups",
            sys.executable, "-c", _MEASURE]
    try:
        p = subprocess.run(argv, capture_output=True, timeout=60, cwd=pkg,
                           env={"PATH": os.defpath, "HOME": "/tmp",
                                "LANG": "C.UTF-8",
                                "STICK_SANDBOX_LAUNCHER":
                                os.environ.get("STICK_SANDBOX_LAUNCHER", ""),
                                "STICK_ENV_FILE": _env_file()})
    except Exception as e:  # noqa: BLE001
        return None, (f"the check could not be run as {user} "
                      f"({_words(e)})")
    if p.returncode != 0:
        err = (p.stderr or b"").decode("utf-8", "replace").strip().splitlines()
        return None, (f"the check could not be run as {user} "
                      f"({err[-1][:120] if err else p.returncode})")
    try:
        import json as _json
        return _json.loads(p.stdout.decode("utf-8")), ""
    except Exception as e:  # noqa: BLE001
        return None, (f"the check as {user} returned nothing readable "
                      f"({_words(e)})")


def confinement_report(cfg=None) -> dict:
    """Is the shell actually confined on THIS machine? Measured, not read off
    the config.

    Bubblewrap installed is not bubblewrap confining, and a host that blocks
    unprivileged mounts has the binary and confines nothing for the user the
    service runs as. So each fact is measured as that user: the launcher is a
    real binary the agent cannot rewrite, the kernel permits the namespaces,
    the sandbox's own probe leaves a canary outside it untouched, and the env
    file cannot be read from inside. A probe that could not run - or could
    only have run as somebody else - is a red, never a pass: `confined` is
    True only when every fact was measured, as the right user, and held.

    EVERY CALLER MUST PASS cfg. Without a data folder there is no way to know
    which user the shell runs as, and the answer is then about whoever ran
    the check - which on a host that restricts unprivileged users is a
    different, more permissive machine.
    """
    from . import shellrun
    import pwd
    user, why = _target_user(cfg)
    measured = _facts()
    as_user = ""
    could_not_drop = ""
    if user:
        try:
            target_uid = pwd.getpwnam(user).pw_uid
        except KeyError:
            target_uid = None
            measured = {"facts": {"launcher": False},
                        "reason": f"the user the shell runs as ({user}) is not "
                                  "on this box",
                        "unknown": True, "launcher": ""}
        if target_uid is not None and target_uid != os.geteuid():
            if os.geteuid() == 0:
                got, err = _facts_as(user)
            else:
                got, err = None, (f"this check runs as "
                                  f"{pwd.getpwuid(os.geteuid()).pw_name}, not "
                                  f"as {user} ({why})")
                # A CHECK THAT CANNOT RUN IS NOT A FAILURE (main 12-16). At
                # boot the unit runs as solus and the shell runs as
                # stick-shell, so doctor cannot drop and cannot measure; that
                # reported a red self-check and woke him over a shell that
                # was confined. Nothing here is known either way, so the
                # honest answer is a skip, which the boot notice does not
                # count.
                could_not_drop = err
            if got is None:
                measured = {"facts": {"launcher": False}, "reason": err,
                            "unknown": not could_not_drop, "launcher": ""}
            else:
                measured = got
                as_user = user
        elif target_uid is not None:
            as_user = user
    facts = measured.get("facts") or {}
    reason = measured.get("reason") or ""
    unknown = bool(measured.get("unknown"))
    launcher = measured.get("launcher") or ""
    data_dir = str(getattr(cfg, "data_dir", "") or "")
    try:
        ident = shellrun.shell_identity(data_dir)
    except Exception:  # noqa: BLE001
        ident = {}
    facts["shell_user"] = bool(ident.get("runs_as_shell_user"))
    facts["as_user"] = as_user
    service, _why = _service_user(cfg)
    who = as_user or service or "the user the service runs as"
    second = ""
    if not facts.get("probe"):
        second = (" A shell command runs as "
                  + who
                  + (" and cannot read the config, the env file or the data "
                     "dir." if facts["shell_user"]
                     else " - the user that holds the keys - so the separate "
                          "shell user is the only barrier left, and it is "
                          "not in force."))
    if could_not_drop:
        level, confined = "skip", False
        line = ("The shell's confinement could not be checked from here: "
                f"{could_not_drop}. A check that cannot be taken says "
                "nothing about the shell, so this is neither a pass nor a "
                "failure. Run `solus doctor` as root, or as the shell user, "
                "to measure it.")
        fix = ""
    elif (facts.get("launcher") and facts.get("namespace")
            and facts.get("probe")
            and facts.get("env_file") in ("unreadable", "absent")):
        level, confined = "ok", True
        unread = facts.get("env_file") == "unreadable"
        who = f" as {as_user}" if as_user else ""
        line = (f"Shell commands are confined on this machine: {launcher} "
                f"ran{who}, the kernel allowed it, and a sandboxed command "
                "left a canary outside itself untouched."
                + (" The env file could not be read from inside."
                   if unread else
                   " There is no env file on this box to read."))
        fix = ""
    elif unknown:
        level, confined = "fail", False
        line = ("The shell's confinement could not be checked on this "
                f"machine ({_REASON_WORDS.get(reason, reason)}), so it is not "
                "known to be confined." + second)
        fix = _FIX.get(reason, "Run solus doctor again; if it keeps failing, "
                                "treat the shell as unconfined.")
    else:
        level, confined = "warn", False
        line = ("Shell commands are NOT confined on this machine: "
                f"{_REASON_WORDS.get(reason, reason)}."
                + (f" (measured as {as_user})" if as_user else "") + second)
        low = reason.lower()
        if ("namespace" in low or "uid map" in low or "mount" in low
                or "operation not permitted" in low):
            fix = _NAMESPACE_FIX
        else:
            fix = _FIX.get(reason,
                           "Turn the shell off until it can be confined.")
    return {"level": level, "confined": confined, "unknown": unknown,
            "reason": reason, "line": line, "fix": fix, "facts": facts}


_SECRET_NAME = re.compile(r"(TOKEN|KEY|SECRET|PASSWORD|PASSWD|_PAT)$")


def _current_secrets() -> list:
    """[(name, value)] the credentials this box holds right now.

    Read from the places the product keeps them - the environment, the env
    file, the git token file - and never printed. Anything shorter than 12
    characters is skipped: a value that short matches everywhere and would
    make the check cry wolf.
    """
    out = []
    seen = set()

    def add(name, value):
        v = (value or "").strip().strip('"').strip("'")
        if len(v) < 12 or v in seen:
            return
        seen.add(v)
        out.append((name, v))

    for k, v in os.environ.items():
        if _SECRET_NAME.search(k):
            add(k, v)
    try:
        with open(_env_file(), encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, _, v = line.partition("=")
                if _SECRET_NAME.search(k.strip()):
                    add(k.strip(), v)
    except OSError:
        pass
    for path in (os.environ.get("STICK_GIT_TOKEN_FILE"), "/etc/stick/git-token"):
        if not path:
            continue
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                add("git-token", f.read())
        except OSError:
            pass
    return out


def _journal_hits(secrets: list, timeout: int = 30) -> tuple:
    """(hits, window): journal entries whose command line or message carries a
    current secret. This boot only - a 512 MB box should not read its whole
    journal on demand - and the window is reported so the answer says what it
    covered.
    """
    import subprocess
    window = "this boot"
    try:
        p = subprocess.run(["journalctl", "--no-pager", "-o", "json", "-b"],
                           capture_output=True, timeout=timeout)
    except Exception as e:  # noqa: BLE001
        return None, "the journal could not be read (" + _words(e) + ")"
    if p.returncode != 0:
        return None, "the journal could not be read"
    import json as _json
    hits = {}
    for raw in (p.stdout or b"").decode("utf-8", "replace").splitlines():
        if not raw.strip():
            continue
        for name, value in secrets:
            if value not in raw:
                continue
            try:
                d = _json.loads(raw)
            except ValueError:
                continue
            for field in ("_CMDLINE", "MESSAGE"):
                if value in (d.get(field) or ""):
                    where = ("a command line" if field == "_CMDLINE"
                             else "a message")
                    key = f"the journal: {where}"
                    hits[key] = hits.get(key, 0) + 1
            break
    return hits, window


def _file_hits(secrets: list, cfg=None) -> tuple:
    """(hits, window): product files - the log, the store, the out folder and
    the backups - that carry a current secret."""
    data = str(getattr(cfg, "data_dir", "") or "")
    hits = {}
    if not data or not os.path.isdir(data):
        return hits, "no data folder was named, so no product file was read"
    budget = 64 * 1024 * 1024
    used = 0
    store_path = os.path.join(data, "stick.db")
    for root, dirs, files in os.walk(data):
        dirs[:] = [d for d in dirs if d not in ("venv", "__pycache__")]
        for name in files:
            path = os.path.join(root, name)
            # THE LIVE STORE IS NEVER OPENED AS A FILE (#282, 12-23). Reading
            # stick.db, its -wal or its -shm with open() and closing it drops
            # every POSIX lock this process holds on that file - closing ANY
            # descriptor of a file releases them all - and the -shm one is the
            # lock that tells other processes the store is in use. Without it
            # the next process to open the store takes itself for the first,
            # truncates the -shm, and this process dies with SIGBUS in its next
            # commit. Measured: the lock was gone within ten seconds of boot,
            # and this walk was what dropped it. The store is read through
            # sqlite instead, below, which keeps the locks.
            if os.path.normpath(path) in (
                    os.path.normpath(store_path + suf)
                    for suf in ("", "-wal", "-shm", "-journal")):
                continue
            try:
                size = os.path.getsize(path)
            except OSError:
                continue
            if used + size > budget:
                continue
            used += size
            try:
                with open(path, "rb") as f:
                    blob = f.read()
            except OSError:
                continue
            for _n, value in secrets:
                if value.encode("utf-8") in blob:
                    rel = os.path.relpath(path, data)
                    hits[f"{rel}: {1}"] = hits.get(f"{rel}: {1}", 0) + 1
                    break
    if os.path.exists(store_path):
        for table in _store_hits(secrets, store_path):
            hits[f"stick.db ({table}): 1"] = 1
    return hits, "every file in the data folder"


def _store_hits(secrets: list, path: str) -> list:
    """Tables of the live store that carry a current secret, read through a
    read-only sqlite connection: sqlite keeps this process's locks on the
    store when its own connection closes, which a plain open() and close()
    does not (#282). Never raises; a store that cannot be read gives []."""
    import sqlite3
    out = []
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2.0)
    except sqlite3.Error:
        return out
    try:
        tables = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")]
        wanted = [v for _n, v in secrets if v]
        for t in tables:
            try:
                cur = con.execute(f'SELECT * FROM "{t}"')
            except sqlite3.Error:
                continue
            found = False
            for row in cur:
                for cell in row:
                    if isinstance(cell, (str, bytes)):
                        text = cell if isinstance(cell, str) else \
                            cell.decode("utf-8", "replace")
                        if any(v in text for v in wanted):
                            found = True
                            break
                if found:
                    break
            if found:
                out.append(t)
    except sqlite3.Error:
        pass
    finally:
        con.close()
    return out


def secret_exposure(cfg=None) -> dict:
    """Does any current secret value appear somewhere it should not?

    The same question an audit asks by hand, answered on the machine: the
    journal's command lines (where `sudo TOKEN=... bash x.sh` ends up), the
    product's own log, the store, the out folder and the backups. Matched by
    exact substring, so it needs no value in hand, and only the LOCATION is
    reported - never the value, which would put it in the very place this is
    looking for.

    Cheap on demand: the journal window is this boot, and the files are capped.
    A check that could not run is a red, not a pass.
    """
    secrets = _current_secrets()
    if not secrets:
        return {"level": "skip", "found": [], "line":
                "No secret is set in the environment, the env file or the "
                "token file, so there is nothing to look for.", "fix": ""}
    journal, window = _journal_hits(secrets)
    files, fwindow = _file_hits(secrets, cfg)
    found = []
    if journal:
        found += [f"{k} ({v})" for k, v in sorted(journal.items())]
    if files:
        found += [f"{k}" for k in sorted(files)]
    if journal is None:
        return {"level": "warn", "found": found,
                "line": (f"The secrets could not be looked for: {window}, "
                         "so they are not known to be clean."),
                "fix": "Run it again as a user that can read the journal, or "
                       "check by hand; until then this is not known to be "
                       "clean."}
    if found:
        return {"level": "warn", "found": found,
                "line": ("A current secret value is in a place it should "
                         "not be: " + "; ".join(found)
                         + f". Looked at {window} of the journal and "
                           f"{fwindow}."),
                "fix": "Treat the value as recorded: change it, and fix "
                       "whatever put it there (a command line, a log line)."}
    return {"level": "ok", "found": [],
            "line": "No current secret value was found in the journal's "
                    f"command lines or messages ({window}) or in "
                    f"{fwindow}.", "fix": ""}


def shellrun_requires() -> bool:
    import os as _os
    return str(_os.environ.get("STICK_REQUIRE_SANDBOX", "")).strip().lower() \
        in ("1", "true", "yes", "on")


def _ws_root() -> str:
    try:
        from . import shellrun
        return shellrun.workspace_root()
    except Exception:  # noqa: BLE001
        return ""


def poller_state(app) -> dict:
    """What the channel poller is doing, so a flapping one shows.

    A poller that dies, retries and dies again used to look exactly like an
    idle one: the only trace was a printed line. This is the state the
    doctor and /status read (main 12-16)."""
    store = getattr(app, "store", None)

    def kv(k, d=""):
        try:
            return store.kv_get(k, d) if store is not None else d
        except Exception:  # noqa: BLE001 - a status never raises
            return d

    stopped = str(kv("poll_stopped") or "")
    try:
        deaths = int(kv("poll_fail_streak", "0") or 0)
    except (TypeError, ValueError):
        deaths = 0
    last_ok = float(getattr(app, "_poll_last_ok", 0) or 0)
    # A POLL THAT FAILED IS NOT UP (12-19): a network outage is not a death
    # (poll() backs off and returns []), so neither flag above moves and the
    # poller read "up" through it. The client counts its failed round-trips
    # since the last answered one; any is "unreachable" until Telegram
    # answers again.
    _tg = getattr(app, "tg", None)
    _failing = getattr(_tg, "poll_failures", 0)
    _failing = _failing if isinstance(_failing, int) else 0
    _state = "stopped" if stopped else ("restarting" if deaths else (
        "unreachable" if _failing > 0 else "up"))
    if _state == "unreachable":
        _cause = getattr(_tg, "poll_error", "")
        _err = ("getUpdates failed (" + _cause + ")"
                if isinstance(_cause, str) and _cause else "")
    else:
        _err = "" if _state == "up" else str(kv("poll_last_error") or "")
    return {"enabled": bool(getattr(getattr(app, "cfg", None),
                                    "telegram_enabled", False)),
            "state": _state,
            "deaths": deaths,
            # AN UP POLLER CARRIES NO STALE PLAN (12-18). Measured on the box
            # after the poll fix: {"state": "up", "enabled": true, "deaths": 0,
            # "last_ok_s_ago": 25} - correct - sitting beside "next_try_s": 120
            # and "last_error": "no getUpdates round-trip for 440s", both left
            # over from the incident. Nothing acted on them, and a reader was
            # told two different things by one object. A poller that is up has
            # no next try and no current error.
            "last_error": _err,
            "failed_polls": _failing,
            "last_ok_s_ago": int(time.time() - last_ok) if last_ok else None,
            "next_try_s": (0 if _state in ("up", "unreachable")
                           else int(kv("poll_backoff", "0") or 0))}


def poller_line(state: dict) -> str:
    """The poller in one line of his words."""
    st = state.get("state")
    err = state.get("last_error") or "no error recorded"
    if st == "stopped":
        return ("poller: stopped after " + str(state.get("deaths")) +
                " deaths in a row (" + err + "); nothing from Telegram is "
                "arriving until it is fixed")
    if st == "restarting":
        return ("poller: restarting after " + str(state.get("deaths")) +
                " deaths in a row, next try in " +
                str(state.get("next_try_s")) + "s (" + err + ")")
    ago = state.get("last_ok_s_ago")
    if st == "unreachable":
        return ("poller: Telegram is not answering (" + err + "), " +
                str(state.get("failed_polls")) + " failed polls in a row, "
                "retrying with backoff; " +
                ("no poll has been answered yet" if ago is None
                 else "last answered poll " + str(ago) + "s ago"))
    if ago is None:
        return "poller: up, no poll has completed yet"
    return "poller: up, last poll " + str(ago) + "s ago"


def status(app) -> dict:
    cfg = app.cfg
    data = cfg.data_dir
    running = [t for t, w in app.workers.items() if not w.done()]
    try:
        pending_tasks = app.store.db.execute(
            "SELECT COUNT(*) c FROM tasks WHERE status='running'"
        ).fetchone()["c"]
    except Exception:
        pending_tasks = None
    llm = app.llm
    from . import releases
    _new = releases.entries()[:1]
    return {
        "version": _version(),
        "build": buildinfo.sha(),
        "release": {"version": releases.version(),
                    "entry": (_new[0] if _new else None)},
        "python": sys.version.split()[0],
        "platform": platform.system().lower(),
        "uptime_s": int(time.time() - getattr(app, "_boot_ts", time.time())),
        # AN UNSANDBOXED INSTANCE MUST BE VISIBLE (main 12-12, item B): the
        # only mention used to be a preflight note that exits 0, so a deploy
        # passed without anyone knowing the shell had no sandbox.
        "sandbox": _sandbox_state(cfg),
        "paused": app.paused,
        "providers": llm.provider_states(),
        # how many keys each pool has usable, and why the rest are out
        "keys": (llm.key_report() if hasattr(llm, "key_report") else ""),
        # the memory guard's state: nothing may claim work is running while
        # the box is paused for memory
        "backup": (__import__("stick.backupcheck", fromlist=["x"]).line(
            __import__("stick.backupcheck", fromlist=["x"]).verify(
                cfg.data_dir)) if cfg.data_dir else ""),
        "memory": (app.memguard.sample()[0]
                   if getattr(app, "memguard", None) else ""),
        "pinned": llm.pinned(),
        "last_served": getattr(llm, "last_served", None),
        "queue": {"running_workers": len(running),
                  "waiting_for_slot": len(getattr(app, "_waiting", ())),
                  "tasks_running": pending_tasks,
                  "worker_slots": getattr(app, "n_workers", None),
                  "pending_approvals": len(
                      getattr(app, "pending_approvals", {}))},
        "storage": {"db_bytes": _size(os.path.join(data, "stick.db")),
                    "log_bytes": _size(os.path.join(data, "log.jsonl")),
                    "disk_free_bytes": _free(data)},
        "heartbeat_minutes": cfg.heartbeat_minutes,
        "pollers": poller_state(app),
        "last_errors": last_errors(app),
    }


def _version() -> str:
    from .appapi import VERSION
    return VERSION


def _free(path: str):
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return None


def _bound_hosts(api):
    """Addresses the app API socket is really bound to (what matters, not
    what the config says). None when the server object is not inspectable."""
    srv = getattr(api, "_server", None)
    if srv is None:
        return None
    try:
        return sorted({sk.getsockname()[0] for sk in srv.sockets})
    except Exception:
        return None


def _port_open(host: str, port: int) -> bool:
    try:
        socket.create_connection((host, port), 1.0).close()
        return True
    except OSError:
        return False


# secrets: readable by others is a failure
_PRIVATE_FILES = ("app_token", "arc_token", ".env", "secrets.json",
                  "secrets.key", "telegram_pairing.json")
# private data that nothing creates 0600 by default: a warning only
_PRIVATE_WARN = ("stick.db", "log.jsonl")


def _mode_ok(path: str) -> bool | None:
    """True when the file's own mode keeps it private, False when it does not,
    None when the mode could not be read at all.

    A CHECK THAT COULD NOT RUN IS NOT A PASS (12-19). This returned True on
    any OSError, on the reasoning that a missing file is not a permissions
    problem - but OSError also covers a stat that failed for another reason (a
    parent directory the app cannot search, a loop, a file deleted between the
    caller's exists() and this call), and a secrets file whose mode was never
    read was reported as private. Missing is the caller's own case (it tests
    os.path.exists first); everything else is None, and both callers say so
    instead of adding an "ok" line about a check that did not happen."""
    try:
        return (os.stat(path).st_mode & 0o077) == 0
    except FileNotFoundError:
        return True            # missing is not a permissions problem
    except OSError:
        return None


_APPROVAL = ("smart", "manual", "off")
_PORT_KEYS = (("services", "app_port", 8787), ("gateway", "port", 8788))


def doctor(app, cfg_path: str = "") -> dict:
    """List of checks: level ok | warn | fail, a message, and the fix.
    `cfg_path` is the config file to read raw values from (a value the
    loader replaced with its default is gone from cfg, not from the
    file); the running app's own path is used when it is not given."""
    cfg = app.cfg
    checks = []

    def add(cid, level, msg, fix=""):
        checks.append({"id": cid, "level": level, "message": msg,
                       "fix": fix})

    # EXISTING SECRETS SHORTER THAN THE RELIABLE THRESHOLD (main 12-16).
    # This reports on entries that are ALREADY STORED; it does not judge new
    # ones. The store refuses a value under REDACT_MIN (8) now, so nothing new
    # can arrive here - but anything saved before that floor landed can still
    # be in the file, and protection is not uniform for it: SCRUB_MIN (4) is
    # what scrub() replaces in a process that has opened the store, while
    # REDACT_MIN (8) is the length at which protection holds on every path.
    # A value in between is masked by some processes and printed in the clear
    # by others, which is why the line says replace it. The 6 in redact.py's
    # labelled-key pattern is a different thing again - the minimum length of
    # a value after "api_key:" - and it is not either floor. A COUNT, never a name: this is normal
    # doctor output, the CLI does not check operator identity, and stdout can
    # be captured or forwarded, so the name of a secret - which is itself
    # information about what he has - is not printed.
    try:
        from . import secrets as _secrets
        _short = _secrets.short_values()
        if _short:
            add("secrets_short", "warn",
                f"{_short} stored secret"
                + ("" if _short == 1 else "s")
                + f" shorter than {_secrets.REDACT_MIN} characters, the "
                "length at which redaction is reliable in every process. "
                "Shorter values are protected only some of the time: masked "
                "by a process that has opened the store, and not masked at "
                "all by one that has not, so anything stored before this "
                "check existed may be partially protected or unprotected "
                "depending on its length and on what printed it. Replace "
                "each one. Names are not listed here on purpose: this "
                "output can be captured or forwarded, and the name of a "
                "secret is itself information about what is stored.",
                "Replace each one with a value of at least "
                f"{_secrets.REDACT_MIN} characters (Settings, or `solus "
                "secrets set NAME`). The doctor counts them so the names "
                "stay out of the log.")
    except Exception as e:      # noqa: BLE001 - a check never breaks doctor
        add("secrets_short", "warn",
            "the stored secrets could not be read (" + _words(e) + ").",
            "Check that the data folder is readable by the service user.")

    # the data folder and what must exist inside it: nothing else here can
    # work without them, and `--fix` can make them
    if not os.path.isdir(cfg.data_dir):
        add("data_dir", "fail", f"The data folder {cfg.data_dir} does not "
            "exist, so nothing can be saved.",
            f"Create it 0700 (solus doctor --fix does): mkdir -p -m 700 "
            f"{cfg.data_dir}")
    else:
        for sub in ("out", "backups"):
            if not os.path.isdir(os.path.join(cfg.data_dir, sub)):
                add(f"dir:{sub}", "warn",
                    f"{os.path.join(cfg.data_dir, sub)} is missing; "
                    + ("job files have nowhere to go." if sub == "out"
                       else "the weekly backup has nowhere to go."),
                    "Create it (solus doctor --fix does).")
    # THE SCHEMA VERSION, WHAT THE LAST START DID, AND WHAT IS STILL MISSING
    # (live 12-16). A version on its own is not a check on his data: a store
    # can record this build's version and be missing a column it writes,
    # which is exactly the state that took his box down. Two facts fix that,
    # and both work on the read-only store `solus doctor` opens against a
    # stopped instance:
    #   * what the stored tables are missing RIGHT NOW, asked of the tables
    #     (PRAGMA table_info), not of the version;
    #   * what the last start that added anything added, read from kv, so a
    #     column adopted yesterday is still visible today. The in-process dict
    #     `store.migration` only exists in the process that did the adding,
    #     which is why the doctor used to see the present and nothing else.
    try:
        from . import migrations as _mig
        from .store import SCHEMA as _SCHEMA
        st = getattr(app, "store", None)
        if st is not None:
            v = _mig.version(st.db)
            missing = _mig.missing_columns(st.db, _SCHEMA)
            mig = getattr(st, "migration", None) or {}
            last = None
            try:
                raw = st.kv_get("schema_columns_added", "")
                last = json.loads(raw) if raw else None
            except Exception:   # noqa: BLE001
                last = None
            if not last and mig.get("columns_added"):
                last = {"columns": mig["columns_added"]}
            said = (f"The store is at schema version {v}, which is the "
                    f"version this build writes.")
            if mig.get("applied"):
                said += (f" The last start brought it from {mig['from']} to "
                         f"{mig['to']}.")
            if last and last.get("columns"):
                said += (" Columns added on an earlier start: "
                         + ", ".join(last["columns"]) + ".")
            if missing:
                add("schema", "warn",
                    said + " The stored tables are missing "
                    + ", ".join(missing) + ", which this build writes.",
                    "The next start adds them; if it does not, the reason is "
                    "in data/log.jsonl. Until then the calls that use those "
                    "columns fail.")
            elif mig.get("failed"):
                add("schema", "fail",
                    said + " A migration failed at the last start: "
                    + str((mig["failed"] or {}).get("error", ""))[:200],
                    "Fix the reason in data/log.jsonl and restart: the "
                    "migration runs again on every start until it completes.")
            else:
                add("schema", "ok", said)
    except Exception as e:      # noqa: BLE001 - a check never breaks doctor
        add("schema", "warn",
            "the schema version could not be read (" + _words(e) + ").")

    # the data-dir lock: held by a live agent, free, or left behind by a
    # process that died (the stale one --fix clears)
    try:
        from . import health
        state = health.lock_state(cfg.data_dir)
        pid = _read_pid(cfg.data_dir)
        if state.startswith("unlocked"):
            # THE PERSON RUNNING THE DOCTOR NEEDS THIS ONE (main 12-19): the
            # store opened, and the one-writer rule is not being enforced on
            # this filesystem. Same sentence as health's problem list, because
            # two wordings for one fact is how they drift apart.
            add("lock", "warn",
                "The store is running without its directory lock ("
                + state.split(" ", 1)[-1] + "), so a second process could open "
                "the same database and replace its write-ahead log. The data "
                "is fine; the one-writer rule is not being enforced on this "
                "filesystem.",
                "Nothing to fix in the store: this filesystem does not support "
                "flock. Run it on one that does if a second writer is possible "
                "here.")
        elif state == "held":
            add("lock", "ok", "The data folder is in use"
                + (f" by pid {pid}" if pid else "") + ".")
        elif state == "free" and pid and not _pid_alive(pid):
            add("lock", "warn", f"Stale lock: stick.pid says {pid}, but no "
                "process is running, so the last run was killed.",
                "Remove the stale stick.pid (solus doctor --fix does).")
        elif state == "free":
            add("lock", "ok", "The data folder is not in use.")
    except Exception:      # noqa: BLE001 - a check never fails the report
        pass
    # the config file parses: the running process has a config, so this is
    # about the file a restart will read
    path = cfg_path or getattr(cfg, "_loaded_from", "")
    if path:
        raw = _raw_config(path)
        if raw is None:
            add("config_parse", "fail", f"{os.path.basename(path)} does not "
                "parse, so the next start will not read it.",
                "Fix the syntax the loader reports; the file was not touched.")
        else:
            add("config_parse", "ok", f"{os.path.basename(path)} parses.")
    else:
        add("config_parse", "skip", "There is no config file to check (this "
            "instance was built in code).", "Nothing to fix.")
    # the store opens and its pages are readable
    db = os.path.join(cfg.data_dir, "stick.db")
    if not os.path.exists(db):
        add("store", "skip", "No database yet: the first start makes it.",
            "Nothing to fix.")
    else:
        try:
            import sqlite3
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2.0)
            try:
                row = con.execute("PRAGMA quick_check(1)").fetchone()
            finally:
                con.close()
            verdict = str(row[0]) if row else "unknown"
            if verdict.lower() == "ok":
                add("store", "ok", "The database opens and its pages check "
                    "out.")
            else:
                add("store", "fail", f"The database reports {verdict[:80]!r} "
                    "when opened read-only: some of his history may not read "
                    "back.", "Restore the newest backup (data/backups); the "
                    "doctor does not edit a store.")
        except Exception as e:      # noqa: BLE001
            # A PERMISSION IS NOT A VERDICT ON HIS DATA (12-17). sqlite says
            # "unable to open database file" for a file this account may not
            # read, and the same words were used for a damaged one. The
            # remedy differs, so the sentence names which it is.
            try:
                _st = os.stat(db)
                _readable = os.access(db, os.R_OK)
            except OSError:
                _st, _readable = None, False
            if _st is not None and not _readable:
                add("store", "fail",
                    "The database cannot be read by the account this check "
                    f"runs as (owned by uid {_st.st_uid}, mode "
                    f"{oct(_st.st_mode & 0o777)}). That is a permission, not "
                    "damage: give it to the account the app runs as, or run "
                    "this check as that account.",
                    "chown the file to the app's user; the doctor does not "
                    "edit a store.")
            else:
                add("store", "fail", "The database will not open: "
                    + _words(e) + ".", "Restore the newest backup "
                    "(data/backups); the doctor does not edit a store.")
    # the audit trail is readable and well formed (this build keeps no hash
    # chain, and the check says so instead of passing)
    try:
        import sqlite3
        if os.path.exists(db):
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2.0)
            try:
                rows = con.execute(
                    "SELECT COUNT(*), SUM(actor IS NULL OR actor=''), "
                    "SUM(action IS NULL OR action='') FROM audit"
                ).fetchone()
            finally:
                con.close()
            total, no_actor, no_action = (int(x or 0) for x in rows)
            if no_actor or no_action:
                add("audit", "fail", f"{no_actor + no_action} of {total} "
                    "audit rows are missing who did it or what was done.",
                    "Leave the table alone and report it; the audit log is "
                    "his evidence.")
            else:
                add("audit", "ok", f"{total} audit rows, every one with an "
                    "actor and an action.")
        else:
            add("audit", "skip", "No database yet, so no audit trail.",
                "Nothing to fix.")
    except Exception as e:      # noqa: BLE001
        add("audit", "fail", "The audit trail will not read: "
            + _words(e) + ".", "Report it; the doctor does not edit the "
            "store.")
    # the hash chain: verified when the chain columns are present (the
    # audit-chain branch), and a plain skip when this build has none - a
    # check that cannot run says so instead of passing. The verification is
    # watch.chain_state() so the self-monitor runs the same check.
    from .watch import chain_state
    state, detail = chain_state(db)
    if state == "ok":
        add("audit_chain", "ok", detail[0].upper() + detail[1:] + ".")
    elif state == "fail":
        add("audit_chain", "fail", detail[0].upper() + detail[1:] + ".",
            "Keep the log as evidence and report it; the doctor does not "
            "rewrite history.")
    elif state == "skip":
        add("audit_chain", "skip", detail[0].upper() + detail[1:] + ".",
            "Nothing to fix.")
    else:
        add("audit_chain", "skip", f"The audit chain could not be checked "
            f"({detail}).", "Nothing to fix.")
    # the decoders a document or a voice note needs
    try:
        from . import docread  # noqa: F401
        try:
            import pypdf  # noqa: F401
            add("decoders", "ok", "PDF text extraction is available (pypdf).")
        except Exception:       # noqa: BLE001
            add("decoders", "warn", "PDF text extraction needs pypdf, so a "
                "PDF he sends is read as a picture only.",
                "Install pypdf in the venv: pip install pypdf.")
    except Exception:           # noqa: BLE001
        add("decoders", "skip", "The document reader is not in this build.",
            "Nothing to fix.")
    # the speech engines a voice reply needs
    try:
        from . import tts
        eng = tts.engine(cfg)
        if eng:
            add("tts", "ok", f"Voice replies can speak ({eng}).")
        else:
            add("tts", "skip", "No speech engine is set up, so a voice reply "
                "falls back to text.", "Nothing to fix.")
    except Exception as e:      # noqa: BLE001
        add("tts", "skip", "The speech engine could not be checked "
            "(" + _words(e) + ").", "Nothing to fix.")
    # the sandbox a shell command runs in: measured on this machine, not
    # read off the config. A probe that could not run is a red, not a pass.
    try:
        rep = confinement_report(cfg)
        add("sandbox", rep["level"], rep["line"], rep["fix"])
    except Exception as e:      # noqa: BLE001
        add("sandbox", "fail",
            "The shell's confinement could not be checked "
            "(" + _words(e) + "), so it is not known to be confined.",
            "Run solus doctor again; if it keeps failing, treat the shell as "
            "unconfined.")

    # WHAT CODE IS ON THIS BOX (main 12-16): three deploys landed a commit
    # nobody named and the box never said so.
    try:
        rep = code_state("", os.environ.get("STICK_BRANCH", ""))
        add("code", rep["level"], rep["line"], rep["fix"])
    except Exception as e:      # noqa: BLE001 - a check never breaks doctor
        add("code", "warn",
            "The code on this box could not be read "
            "(" + _words(e) + "), so which commit is running is not known.",
            "Install from a checkout so the box can say what it runs.")

    # THE WORKER'S CEILING IS MEASURED, NOT READ OFF THE CONFIG (issue #300,
    # main 12-20). worker_mem_mb used to become RLIMIT_AS, and on bionic a
    # 384 MB cap stopped every background job existing: a limit that lives
    # only in a file is worse than a stated absence, so this says which
    # ceiling this box really has.
    try:
        from . import agent as _ag
        _pkg = os.path.dirname(os.path.abspath(_ag.__file__))
        _cap = int(getattr(cfg, "worker_mem_mb", 384) or 384)
        _cv = _ag.child_vmsize_mb(
            {"PYTHONPATH": _ag._child_pythonpath(sys.path, _pkg)})
        _as, _why = _ag.worker_as_cap_mb(_cap, _cv)
        if _cap <= 0:
            add("worker_mem", "warn",
                "worker_mem_mb is 0, so a background worker has no memory "
                "ceiling at all.", "Set limits.worker_mem_mb.")
        elif _as:
            add("worker_mem", "ok",
                f"A background worker is capped at {_cap} MB, as resident "
                f"memory and as address space.")
        else:
            add("worker_mem", "warn",
                f"A background worker is capped at {_cap} MB of resident "
                f"memory, which the worker enforces itself. No "
                f"address-space cap is applied here: {_why}.",
                "Nothing to fix: the resident ceiling still holds. A "
                "larger worker_mem_mb also gets the address-space cap "
                "back.")
    except Exception as e:      # noqa: BLE001 - a check never breaks doctor
        add("worker_mem", "warn",
            "The worker's memory ceiling could not be checked "
            "(" + _words(e) + ").", "Nothing to fix.")

    # a current secret in the journal, the log, the store or the backups
    try:
        rep = secret_exposure(cfg)
        if rep["level"] == "skip":
            add("secrets_exposure", "skip", rep["line"], "")
        else:
            add("secrets_exposure", rep["level"], rep["line"], rep["fix"])
    except Exception as e:      # noqa: BLE001
        add("secrets_exposure", "warn",
            "The secrets could not be looked for (" + _words(e) + "), so "
            "they are not known to be out of the open.",
            "Run solus doctor again; until it runs this is unchecked.")

    # providers and keys
    unkeyed = cfg.unkeyed()
    if not cfg.any_usable():
        add("providers", "fail", "No provider can be used: none is enabled "
            "with a key.", "Set an API key env var for a provider, or enable "
            "a keyless one.")
    else:
        add("providers", "ok", "At least one provider is usable.")
    for p in unkeyed:
        add(f"key:{p.name}", "warn",
            f"Provider {p.name} is enabled but {p.api_key_env} is not set, "
            "so it is skipped.", f"Set {p.api_key_env} or disable {p.name}.")
    # A WINDOW THAT IS NOT DECLARED IS A GUARD THAT IS NOT THERE (12-19).
    # Every provider that declares context gets its system message fitted: the
    # drop order, the refusal and the trace all need that number. A provider
    # with context: 0 is not fitted at all, which looks exactly like a provider
    # with plenty of room. That is the shell gate's shape - a capability that
    # is silently absent - so it is a fact about the box, said where the other
    # facts about the box are.
    _nowin = [p.name for p in cfg.providers
              if p.enabled and not int(getattr(p, "context", 0) or 0)]
    if _nowin:
        add("window", "warn",
            "No context window is declared for "
            + ", ".join(_nowin)
            + ", so the system message is not fitted to it: the drop order, "
            "the refusal and the trace all need that number, and a zero reads "
            "the same as a big one.",
            "Add `context: <tokens>` to that provider in config.yaml.")
    else:
        add("window", "ok", "Every enabled provider declares its context "
            "window, so the system message is fitted to it.")
    states = app.llm.provider_states()
    cool = [s["name"] for s in states if s["state"] == "cooldown"]
    if cool and len(cool) == sum(1 for s in states if s["state"] != "disabled"):
        add("cooldown", "warn", "Every enabled provider is cooling off "
            "after errors.", "Wait, or check the keys and quotas.")
    # heartbeat
    if cfg.heartbeat_minutes <= 0:
        add("heartbeat", "warn", "Heartbeat is off, so Stick never checks in "
            "or reviews things by itself.",
            "Set heartbeat_minutes (for example 60) in config.")
    else:
        add("heartbeat", "ok", f"Heartbeat every {cfg.heartbeat_minutes} min.")
    # restore points (survey 12): nothing that could be put back, or nothing
    # in the last 8 days. A copy taken before a data migration counts: it is
    # a copy of his database, and it is the one he needs when a migration is
    # what went wrong (12-16)
    from . import backupcheck
    from .unreadable import Unreadable
    try:
        points = backupcheck.restore_points(cfg.data_dir)
    except Unreadable as e:
        add("backup", "warn", f"Could not read {e.what}, so the backup state "
            "is unknown.", "Check the data folder's permissions and owner.")
        points = None
    if points is None:
        pass
    elif not points:
        add("backup", "warn", "No restore point yet; the weekly job makes "
            "the first one.", "Keep the weekly_backup job enabled.")
    else:
        newest = points[0]
        what = ("a weekly snapshot" if newest["kind"] == "snapshot"
                else "a pre-migration copy (taken before "
                     f"{newest['tag'] or 'a migration'})")
        when = _ds.owner_str(newest["at"] or 0, "%d %b")
        age = time.time() - (newest["at"] or 0)
        if age > 8 * 86400:
            add("backup", "warn", f"No recent restore point: the newest is "
                f"{what} from {when}.", "Check the weekly_backup job.")
        else:
            add("backup", "ok", f"Newest restore point is {what} from "
                f"{when}, {len(points)} kept.")
    # the channel poller: a flapping one must not look idle
    try:
        _ps = poller_state(app)
        if _ps["enabled"]:
            if _ps["state"] == "up":
                add("poller", "ok", poller_line(_ps))
            else:
                add("poller", "warn", poller_line(_ps),
                    "Check the network and the bot token, then restart "
                    "Stick.")
    except Exception:  # noqa: BLE001 - the doctor keeps going
        pass
    # activity (survey 16): the last 7 days from the daily rollup
    try:
        from . import rollup
        add("activity", "ok", rollup.summary(app.store, 7))
    except Exception:
        pass
    # front door and bind
    if not cfg.app_api and not cfg.telegram_enabled:
        add("front_door", "fail", "No front door is enabled.",
            "Turn on services.app_api or set up Telegram.")
    api = getattr(app, "appapi", None)
    if api is not None:
        bound = _bound_hosts(api)
        loop = ("127.0.0.1", "::1")
        if bound is not None and not bound:
            add("app_bind", "warn", "The app API is not listening yet.")
        elif any(h not in loop for h in (bound if bound is not None
                                         else [getattr(api, "host", "")])):
            shown = ", ".join(bound) if bound else api.host
            add("app_bind", "fail", f"The app API listens on {shown}, not "
                "loopback, so other devices can reach it.",
                "Bind to 127.0.0.1.")
        else:
            add("app_bind", "ok", "The app API is bound to loopback.")
    if cfg.telegram_on and not cfg.telegram_token:
        add("telegram_token", "warn", "Telegram is enabled but no bot token "
            "is set.", f"Set {cfg.telegram_token_env}.")
    # voice replies (survey 8): a local voice is the one that needs no key
    try:
        from . import tts as _tts
        have = _tts.engines(cfg)
        if "local" in have:
            add("voice", "ok", "Voice replies speak locally from "
                f"{_tts.local_dir(cfg)}.")
        elif have:
            add("voice", "warn", f"Voice replies use {have[0]}, which needs "
                "the network.", "Install the local voice: "
                "backend/scripts/get_voice.py, plus ffmpeg for the encoder.")
        else:
            add("voice", "warn", "No speech engine, so replies stay text.",
                "Run backend/scripts/get_voice.py and pip install sherpa-onnx, "
                "and install ffmpeg for the ogg/opus encoder.")
    except Exception:
        pass
    # THE TRANSLITERATOR IS DECLARED, AND A BOX CAN STILL BE WITHOUT IT (#316).
    # stick/translit.py imports it lazily and reports AVAILABLE/MISSING, which
    # is what keeps the app booting when it is gone - but booting is not the
    # whole of it: without the library every voice note reaches the turn in
    # Devanagari, so the names and dates the Latin parsers look for are simply
    # not in the text, and nothing in the reply says why. This is the surface
    # he reads, so the absence is a warn with the one-line fix, not a silence.
    try:
        from . import translit as _translit
        if getattr(_translit, "AVAILABLE", True):
            add("translit", "ok",
                "Voice notes are transliterated from Devanagari to Latin.")
        else:
            add("translit", "warn",
                "Voice notes stay in Devanagari: the transliterator is not "
                "installed, so a Hinglish note's names and dates are missed "
                "by the parsers that read Latin. Text notes are unaffected.",
                "pip install indic-transliteration, or reinstall from "
                "backend/requirements.txt.")
    except Exception as e:      # noqa: BLE001 - a check never breaks doctor
        add("translit", "warn",
            "the transliterator could not be checked (" + _words(e) + ").",
            "Reinstall from backend/requirements.txt.")
    # phone accessibility bridge
    if cfg.phone_enabled:
        from . import phone
        host = getattr(app.phone, "host", phone.SOCK_HOST) if getattr(
            app, "phone", None) else phone.SOCK_HOST
        port = getattr(app.phone, "port", phone.SOCK_PORT) if getattr(
            app, "phone", None) else phone.SOCK_PORT
        if host not in ("127.0.0.1", "::1", "localhost"):
            add("accessibility_bind", "fail", f"The accessibility bridge is "
                f"set to {host}, not loopback.", "Use 127.0.0.1.")
        elif _port_open(host, port):
            add("accessibility", "ok", "The accessibility service answers on "
                "loopback.")
        else:
            add("accessibility", "warn", "Phone control is on but the "
                "accessibility service is not answering.",
                "Turn on the Stick accessibility service in Android "
                "settings.")
    # config pins: files the agent trusts at start-up
    mcp = getattr(app, "mcp", None)
    if mcp is not None and getattr(mcp, "locked", False):
        add("mcp_pin", "warn", "mcp.json is not approved (new or changed), "
            "so no MCP servers are running.",
            "Review it in the app and approve it.")
    elif mcp is not None:
        add("mcp_pin", "ok", "mcp.json matches the approved pin.")
    # secrets files readable by others
    # SAY WHAT IS TRUE, NOT WHAT SOUNDS WORSE (main 12-16). Measured on his
    # box: every one of these files was 0644 while the folder above them was
    # 0750, so no other user could actually reach them - the mode is open, the
    # reachability is what the folder decides, and the folder is one chmod from
    # changing. A warning that overstates is the one people stop believing.
    for name in _PRIVATE_FILES + _PRIVATE_WARN:
        p = os.path.join(cfg.data_dir, name)
        _mode = _mode_ok(p)
        if os.path.exists(p) and _mode is False:
            mode = os.stat(p).st_mode & 0o777
            add(f"perm:{name}", "fail" if name in _PRIVATE_FILES else "warn",
                f"{name} is readable by anyone who can reach this folder - its "
                f"own mode is 0{mode:03o}, and only the folder's permissions "
                "keep it private.", f"chmod 600 {p}")
        elif _mode is None:
            add(f"perm:{name}", "warn",
                f"I could not read {name}'s mode, so I cannot say whether it "
                "is private.", f"chmod 600 {p}")
    try:
        mode = os.stat(cfg.data_dir).st_mode & 0o777
        if mode & 0o007:
            add("perm:data_dir", "warn",
                f"The data folder's own mode is 0{mode:03o}, so anyone who can "
                "reach it can enter it. What keeps it private today is the "
                "folder above it.", f"chmod 700 {cfg.data_dir}")
    except OSError:
        pass
    # storage
    free = _free(cfg.data_dir)
    if free is not None and free < 200 * 1024 * 1024:
        add("disk", "warn", f"Only {free // (1024 * 1024)} MB free.",
            "Free some space.")
    db = _size(os.path.join(cfg.data_dir, "stick.db"))
    if db > 500 * 1024 * 1024:
        add("db_size", "warn", f"The database is {db // (1024 * 1024)} MB.",
            "Delete old history in the app.")
    if getattr(app, "paused", False):
        add("paused", "warn", "Automatic work is paused.",
            "Resume from the app.")
    # values the loader silently replaced with a default, or that will break
    # at run time: they are still in the file even when Config no longer
    # shows them, so the raw file is what gets checked
    raw = _raw_config(cfg_path or getattr(cfg, "_loaded_from", ""))
    if raw is not None:
        mode = raw.get("approval_mode")
        if mode is not None and str(mode).strip().lower() not in _APPROVAL:
            add("config:approval_mode", "warn",
                f"approval_mode is {str(mode)[:20]!r}, which is not smart, "
                "manual or off, so every approval runs as smart.",
                "Set approval_mode: smart (solus doctor --fix writes it).")
        for sec, key, default in _PORT_KEYS:
            block = raw.get(sec)
            if not isinstance(block, dict) or key not in block:
                continue
            v = block[key]
            if isinstance(v, bool) or not isinstance(v, int) \
                    or not 1 <= v <= 65535:
                add(f"config:{sec}.{key}", "warn",
                    f"{sec}.{key} is {str(v)[:20]!r}, not a port number, so "
                    "the server cannot listen on it.",
                    f"Set {sec}.{key}: {default} "
                    "(solus doctor --fix writes it).")
        tz = raw.get("timezone")
        if isinstance(tz, str) and tz.strip() and not _valid_zone(tz):
            add("config:timezone", "warn",
                f"timezone {tz[:40]!r} is not an IANA zone, so times fall "
                "back to the host's zone.",
                "Set timezone to a zone name like Asia/Kolkata.")
    # THE SHELL GATE, WHEN ITS PARSER IS NOT THERE (12-19). risk.py catches
    # the ImportError and lets the older tiers stand, which is right - a box
    # must not refuse to start because a parser is missing - and it was
    # invisible: on a machine where the tree-sitter wheels did not install,
    # the product ran with the weaker gate and said nothing about it. A gate
    # that is silently absent is the failure the rest of this work removed,
    # so it is a fact about the box, reported where the other facts about the
    # box are: not a warning on every turn and not a sentence in chat.
    try:
        from . import shellgate          # noqa: F401 - the import IS the test
        add("shell_gate", "ok", "The shell gate reads commands with the "
            "shell's own grammar.")
    except Exception as e:                # noqa: BLE001 - a report, not a raise
        add("shell_gate", "warn",
            "The shell gate is degraded: its parser cannot be imported ("
            + _words(e) + "), so commands are read by the older tiers only, "
            "which catch less.",
            "Install it: pip install tree-sitter tree-sitter-bash, then "
            "restart.")
    levels = [c["level"] for c in checks]
    return {"ok": "fail" not in levels,
            "summary": {"fail": levels.count("fail"),
                        "warn": levels.count("warn"),
                        "ok": levels.count("ok"),
                        "skip": levels.count("skip")},
            "checks": checks}


# ---- what a repair needs to look at -------------------------------------

def _read_pid(data_dir: str) -> int | None:
    try:
        with open(os.path.join(data_dir, "stick.pid")) as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return None


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True        # someone's process: not ours to declare dead
    return True


def _valid_zone(name: str) -> bool:
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo(name)
        return True
    except Exception:      # noqa: BLE001 - any failure means unusable
        return False


def _git_out(repo: str, *args) -> tuple:
    """(returncode, first line of output or error). Never raises."""
    import subprocess
    try:
        p = subprocess.run(["git", "-C", repo, *args], capture_output=True,
                           text=True, timeout=15)
    except (OSError, subprocess.SubprocessError) as e:
        return 127, _words(e)
    said = (p.stdout or "").strip() or (p.stderr or "").strip()
    return p.returncode, said.splitlines()[0] if said else ""


def _repo_root() -> str:
    """The checkout this doctor is running out of (/opt/stick on a box)."""
    return os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))


def code_state(repo: str = "", branch: str = "") -> dict:
    """What code is on this box, and whether it is the current tip.

    Three deploys landed a commit nobody named and the box never said so: it
    was found by reading install logs and comparing shas by hand. This is the
    one line that answers it (main 12-16).

    The tip is read from the local origin/<branch> ref, which is as fresh as
    the last fetch, and the line says "as last fetched" for that reason. It
    never reads as fine when it cannot tell: no checkout, no git, no
    origin ref, or a git that fails all give a line that says so.
    """
    repo = repo or _repo_root()
    out = {"level": "ok", "sha": "", "branch": branch, "behind": None,
           "dirty": False, "line": "", "fix": ""}
    rc, sha = _git_out(repo, "rev-parse", "--short", "HEAD")
    if rc != 0 or not sha:
        out["level"] = "warn"
        out["line"] = ("The code on this box could not be read, so which "
                       "commit is running cannot be told from here: "
                       f"{sha or 'git said nothing'}.")
        out["fix"] = ("Install from a checkout so the box can say what it is "
                      "running, or record the version by hand.")
        return out
    out["sha"] = sha
    if not branch:
        rc_b, name = _git_out(repo, "rev-parse", "--abbrev-ref", "HEAD")
        branch = name if rc_b == 0 and name and name != "HEAD" else ""
    out["branch"] = branch
    rc_s, porcelain = _git_out(repo, "status", "--porcelain")
    out["dirty"] = rc_s == 0 and bool(porcelain)
    tip = ""
    if branch:
        rc_t, tip = _git_out(repo, "rev-parse", "--verify", "--quiet",
                             f"origin/{branch}")
        if rc_t != 0:
            tip = ""
    if not branch:
        out["line"] = (f"The code on this box is {sha}, but it is not on a "
                       "branch, so there is no tip to compare it with.")
        out["level"] = "warn"
    elif not tip:
        out["line"] = (f"The code on this box is {sha} on {branch}. The tip "
                       f"could not be read (no origin/{branch} ref here), so "
                       "whether this is the current tip cannot be told.")
        out["level"] = "warn"
    else:
        rc_n, count = _git_out(repo, "rev-list", "--count",
                               f"HEAD..origin/{branch}")
        try:
            out["behind"] = int(count) if rc_n == 0 else None
        except ValueError:
            out["behind"] = None
        if out["behind"] is None:
            out["line"] = (f"The code on this box is {sha} on {branch}, and "
                           f"whether it is the tip of origin/{branch} could "
                           "not be counted.")
            out["level"] = "warn"
        elif out["behind"] == 0:
            out["line"] = (f"The code on this box is {sha} on {branch}: on "
                           f"the tip of origin/{branch} as last fetched.")
        else:
            n = out["behind"]
            out["line"] = (f"The code on this box is {sha} on {branch}: "
                           f"behind the tip by {n} commit"
                           + ("" if n == 1 else "s")
                           + f" of origin/{branch} as last fetched.")
            out["level"] = "warn"
            out["fix"] = "Deploy the tip, or pin the commit you mean to run."
    if out["dirty"]:
        out["level"] = "warn"
        out["line"] += (" The tree has local changes, so what runs is not "
                        "exactly that commit.")
        out["fix"] = out["fix"] or "Revert the local changes or commit them."
    return out


def _raw_config(path: str):
    """The config file as written, or None. Checks that only the file can
    show use it: the loader replaces an invalid approval_mode with smart
    and leaves no trace in Config."""
    if not path:
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return None
    try:
        if path.endswith(".json") or text.lstrip().startswith("{"):
            raw = json.loads(text)
        else:
            import yaml
            raw = yaml.safe_load(text)
    except Exception:      # noqa: BLE001 - an unparseable file is reported
        return None        # by the loader, not here
    return raw if isinstance(raw, dict) else None


def _set_scalar(text: str, section: str | None, key: str, value) -> str | None:
    """Rewrite ONE scalar in a config file and leave every other line as it
    was: comments, order and quoting survive, so the repair cannot cost the
    owner anything he wrote. JSON (the app writes it) goes through json and
    comes back re-indented; YAML is edited line by line. None when the key
    is not found."""
    if text.lstrip().startswith("{"):
        try:
            obj = json.loads(text)
        except ValueError:
            return None
        node = obj if section is None else obj.get(section)
        if not isinstance(node, dict) or key not in node:
            return None
        node[key] = value
        return json.dumps(obj, indent=2, ensure_ascii=False) + "\n"
    lines = text.splitlines(keepends=True)
    start, end, indent = 0, len(lines), 0
    if section:
        si = None
        for i, ln in enumerate(lines):
            if re.match(rf"^{re.escape(section)}:\s*(#.*)?$", ln):
                si = i
                break
        if si is None:
            return None
        indent = None
        for ln in lines[si + 1:]:
            if not ln.strip() or ln.strip().startswith("#"):
                continue
            indent = len(ln) - len(ln.lstrip())
            break
        if not indent:
            return None
        start = si + 1
        end = len(lines)
        for j in range(start, len(lines)):
            ln = lines[j]
            if ln.strip() and not ln.strip().startswith("#") \
                    and len(ln) - len(ln.lstrip()) == 0:
                end = j
                break
    pat = re.compile(rf"^(\s*){re.escape(key)}:(\s*)([^#\n]*?)(\s*#.*)?(\n?)$")
    for j in range(start, end):
        m = pat.match(lines[j])
        if m and len(m.group(1)) == indent:
            lines[j] = (f"{' ' * indent}{key}: {value}"
                        f"{m.group(4) or ''}{m.group(5) or ''}")
            return "".join(lines)
    return None


def _db_file(db, data_dir: str) -> str:
    """The file the connection has open, read from the connection itself.

    THE BACKUP IS OF THE DATABASE THAT IS MIGRATED (#160, 12-19): the schema
    repair read the version through app.store.db and then handed migrations
    a path rebuilt from cfg.data_dir, so a store open anywhere else had its
    pre-migration copy taken from another file, or from none. The path is the
    one SQLite reports for the main schema; only a connection that reports
    none (an in-memory store) falls back to the configured one."""
    try:
        for row in db.execute("PRAGMA database_list").fetchall():
            if row[1] == "main" and row[2]:
                return str(row[2])
    except Exception:           # noqa: BLE001 - fall back, the caller reports
        pass
    return os.path.join(data_dir, "stick.db")


def repair(app, cfg_path: str = "", dry_run: bool = False) -> list[dict]:
    """Fix the safe problems doctor() reports, and only those: a missing
    data folder or subfolder, a mode loosened on the data folder or a
    secrets file, a stale stick.pid from a dead process, a schema version
    behind this build, and a temp file a crash left behind. Every entry says
    what changed. The database's contents, the
    backups and a config that will not parse are never touched here.

    A DRY RUN IS A LISTING, NOT A REPAIR (row 99, 12-19): with dry_run=True
    every entry says what it would do and no mutation runs, so the operator
    can see the whole plan before saying yes to it. The two store repairs are
    the ones this matters most for, so they are read through the same
    connection the checks used and only written on the real pass."""
    cfg = app.cfg
    cfg_path = cfg_path or getattr(cfg, "_loaded_from", "")
    done = []

    def ok(cid, action):
        done.append({"id": cid, "action": action, "ok": True})

    def bad(cid, err):
        done.append({"id": cid, "action": "", "ok": False,
                     "error": str(err)[:160]})

    def do(cid, action, fn, would=None):
        """One repair: do it, or say what it would do and change nothing.

        The action is what the real pass says, in the past tense, because
        that is what happened; the would form is the same change as a plan,
        so a dry run reads as a plan and not as a report of something that
        did not happen."""
        if dry_run:
            ok(cid, would or ("would " + action))
            return
        try:
            fn()
            ok(cid, action)
        except Exception as e:      # noqa: BLE001 - the entry is the report
            bad(cid, e)

    if not os.path.isdir(cfg.data_dir):
        do("data_dir", f"created {cfg.data_dir} (0700)",
           lambda: (os.makedirs(cfg.data_dir, mode=0o700, exist_ok=True),
                    os.chmod(cfg.data_dir, 0o700)),
           would=f"would create {cfg.data_dir} (0700)")
    for sub in ("out", "backups"):
        p = os.path.join(cfg.data_dir, sub)
        if os.path.isdir(cfg.data_dir) and not os.path.isdir(p):
            do(f"dir:{sub}", f"created {p} (0700)",
               lambda p=p: (os.makedirs(p, mode=0o700, exist_ok=True)),
               would=f"would create {p} (0700)")
    # A DRY RUN MODELS THE FOLDER THE REAL PASS WOULD HAVE MADE (row 99,
    # 12-19): when the data folder does not exist yet, the real pass creates
    # it and then judges it. A listing that stats the absent folder reports
    # two failures that will not exist, and a plan that cries wolf is a plan
    # the operator learns to ignore, so nothing below runs until there is a
    # folder to judge.
    present = os.path.isdir(cfg.data_dir)
    if present:
        try:
            mode = os.stat(cfg.data_dir).st_mode & 0o777
            if mode & 0o077:
                do("perm:data_dir", f"chmod 700 {cfg.data_dir} (was {mode:03o})",
                   lambda: os.chmod(cfg.data_dir, 0o700),
                   would=f"would chmod 700 {cfg.data_dir} (was {mode:03o})")
        except OSError as e:
            bad("perm:data_dir", e)
    # the whole data folder, not a list of names: everything under it holds
    # something of his, and a list goes stale the next time a file is added
    try:
        from . import modes as _modes
        for path, was, now in _modes.harden(cfg.data_dir, dry_run=dry_run):
            ok(f"perm:{os.path.relpath(path, cfg.data_dir)}",
               f"{'would c' if dry_run else 'c'}hmod {now:03o} {path} "
               f"(was {was:03o})")
    except Exception as e:      # noqa: BLE001
        bad("perm:data_dir: " + _words(e))
    for name in _PRIVATE_FILES + _PRIVATE_WARN:
        p = os.path.join(cfg.data_dir, name)
        _mode = _mode_ok(p)
        try:
            if os.path.exists(p) and _mode is False:
                mode = os.stat(p).st_mode & 0o777
                do(f"perm:{name}", f"chmod 600 {p} (was {mode:03o})",
                   lambda p=p: os.chmod(p, 0o600),
                   would=f"would chmod 600 {p} (was {mode:03o})")
            elif _mode is None:
                bad(f"perm:{name}",
                    "its mode could not be read, so it was not changed")
        except OSError as e:
            bad(f"perm:{name}", e)
    # a stale lock: only when nobody holds it and its pid is gone
    try:
        from . import health
        pid = _read_pid(cfg.data_dir)
        if health.lock_state(cfg.data_dir) == "free" and pid \
                and not _pid_alive(pid):
            do("lock",
               f"removed stale stick.pid (pid {pid} is not running)",
               lambda: os.remove(os.path.join(cfg.data_dir, "stick.pid")),
               would=f"would remove stale stick.pid (pid {pid} is not running)")
    except OSError as e:
        bad("lock", e)
    # THE STORE'S OWN REPAIRS (row 99, 12-19): an index that no longer matches
    # the rows it indexes, and a schema version behind this build. Both are
    # read first and only written on the real pass, and both are repairs the
    # store itself knows how to make - nothing here rewrites a row.
    try:
        from . import migrations as _mig
        db = getattr(getattr(app, "store", None), "db", None)
        if db is not None:
            found = _mig.version(db)
            if found < _mig.CURRENT:
                schema = getattr(__import__("stick.store", fromlist=["SCHEMA"]),
                                 "SCHEMA", "")
                do("schema",
                   f"applied migrations {found} -> {_mig.CURRENT}",
                   lambda: _mig.apply(db, _db_file(db, cfg.data_dir),
                                      cfg.data_dir, schema),
                   would=f"would apply migrations {found} -> {_mig.CURRENT}")
    except Exception as e:      # noqa: BLE001 - the store is not repaired here
        bad("store", e)
    # stale temp files a crash left behind: provably ours, provably safe
    # (every writer here writes <name>.tmp then renames it). Only when there
    # is a folder: a listing must not report the absent one as a failure.
    if present:
        try:
            cut = time.time() - 86400
            for name in os.listdir(cfg.data_dir):
                if not name.endswith((".tmp", ".setting-tmp", ".doctor-tmp")):
                    continue
                p = os.path.join(cfg.data_dir, name)
                try:
                    if os.path.isfile(p) and os.path.getmtime(p) < cut:
                        do("tmp:" + name, f"removed stale {name}",
                           lambda p=p: os.remove(p),
                           would=f"would remove stale {name}")
                except OSError as e:
                    bad("tmp:" + name, e)
        except OSError as e:
            bad("tmp", e)
    return done

class _ProviderView:
    """provider_states()/pinned() for a standalone doctor: what the config
    says (ready, no_key, disabled). A stopped instance has no cooldowns or
    learned pace to report, and doctor only asks for those states."""

    def __init__(self, cfg):
        self.cfg = cfg

    def provider_states(self) -> list:
        out = []
        for p in self.cfg.providers:
            if not p.enabled and not p.catalog:
                state = "disabled"
            elif not p.api_key() and not p.keyless:
                state = "no_key"
            else:
                state = "ready"
            out.append({"name": p.name, "model": p.model, "state": state,
                        "light": p.light, "catalog": p.catalog,
                        "worker_ok": bool(p.api_key() or p.keyless),
                        "key_env": p.api_key_env, "pinned": False,
                        "served_last": False})
        return out

    def pinned(self):
        return None


class _ReadOnlyStore:
    """stick.db opened read-only, enough of a Store for the checks that
    read it (the 7-day activity line, the task count). `solus doctor` is
    an inspection: it must not migrate, prune or otherwise write to an
    install it is only looking at."""

    def __init__(self, data_dir: str):
        import sqlite3
        self.data_dir = data_dir
        self.db = None
        path = os.path.join(data_dir, "stick.db")
        if os.path.exists(path):
            try:
                con = sqlite3.connect(f"file:{path}?mode=ro", uri=True,
                                      timeout=2.0)
                con.row_factory = sqlite3.Row
                self.db = con
            except sqlite3.Error:
                self.db = None

    def kv_get(self, k: str, default=None):
        if self.db is None:
            return default
        try:
            r = self.db.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        except Exception:  # noqa: BLE001
            return default
        return r[0] if r else default

    def close(self) -> None:
        try:
            if self.db is not None:
                self.db.close()
        except Exception:  # noqa: BLE001
            pass


class _Probe:
    """The parts of a running agent that doctor() reads, for a standalone
    `solus doctor` on a stopped instance."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.llm = _ProviderView(cfg)
        self.store = _ReadOnlyStore(cfg.data_dir) \
            if os.path.isdir(cfg.data_dir) else None
        self.workers: dict = {}
        self.paused = False
        self.appapi = None
        self.phone = None
        self.mcp = None
        self._boot_ts = time.time()
        self._log_path = os.path.join(cfg.data_dir, "log.jsonl")


def main(cfg_path: str = "config.yaml", fix: bool = False,
         as_json: bool = False, dry_run: bool = False) -> int:
    """`solus doctor [config] [--fix] [--json]`: print the checks, and with
    --fix repair the safe ones and print what changed. Exit 0 when nothing
    fails, 1 when something still does."""
    from . import config as config_mod
    try:
        cfg = config_mod.load(cfg_path)
    except Exception as e:      # noqa: BLE001 - this is the report
        msg = redact(_words(e))[:300]
        if as_json:
            print(json.dumps({"ok": False, "error": msg}, indent=2))
        else:
            print(f"config: {msg}")
            print("A config that does not load is not repaired: fix the "
                  "value named above by hand.")
        return 1
    probe = _Probe(cfg)
    try:
        report = doctor(probe, cfg_path)
        repairs = (repair(probe, cfg_path, dry_run=dry_run)
                   if (fix or dry_run) else [])
        if repairs:
            # re-read the world the repairs changed (the data folder may
            # exist now, and its database with it)
            if probe.store is not None:
                probe.store.close()
            probe = _Probe(cfg)
            report = doctor(probe, cfg_path)
    finally:
        if probe.store is not None:
            probe.store.close()
    if as_json:
        print(json.dumps({**report, "repaired": repairs}, indent=2))
        return 0 if report["ok"] else 1
    for c in report["checks"]:
        print(f"{c['level']:4} {c['id']}: {c['message']}")
        if c["fix"]:
            print(f"     fix: {c['fix']}")
    s = report["summary"]
    print(f"\n{s['fail']} fail, {s['warn']} warn, {s['ok']} ok"
          + ("" if report["ok"] else " - see the fails above"))
    if repairs:
        if any(r["id"].startswith("config:") for r in repairs):
            try:
                from . import health
                if health.lock_state(cfg.data_dir) == "held":
                    print("\nnote: the running agent keeps the config it "
                          "loaded; restart it for the repaired values.")
            except Exception:      # noqa: BLE001
                pass
        print("\nrepaired:")
        for r in repairs:
            print(f"  {r['id']}: {r['action']}" if r["ok"]
                  else f"  {r['id']}: not repaired: {r.get('error', '')}")
    elif not fix:
        print("Run `solus doctor --fix` to repair the safe ones.")
    return 0 if report["ok"] else 1


def _bare_url(u: str) -> str:
    """scheme://host[:port]/path only: no userinfo, query or fragment."""
    from urllib.parse import urlsplit
    try:
        x = urlsplit(u or "")
        host = x.hostname or ""
        if ":" in host:
            host = f"[{host}]"
        port = f":{x.port}" if x.port else ""
        return f"{x.scheme}://{host}{port}{x.path}"[:200]
    except ValueError:
        return "<unparseable>"


def _mask_config(cfg) -> dict:
    return {
        "providers": [{"name": p.name, "model": p.model,
                       "enabled": p.enabled, "key_env": p.api_key_env,
                       "key_set": bool(p.api_key() or p.keyless),
                       "base_url": _bare_url(p.base_url)}
                      for p in cfg.providers],
        "heartbeat_minutes": cfg.heartbeat_minutes,
        "approval_mode": getattr(cfg, "approval_mode", None),
        "app_api": cfg.app_api, "telegram": cfg.telegram_enabled,
        "phone": cfg.phone_enabled,
        "max_workers": cfg.max_workers,
    }


def diagnostics(app) -> dict:
    """One JSON document for a bug report. No keys, tokens or message text."""
    return {"generated": time.time(), "status": status(app),
            "doctor": doctor(app), "config": _mask_config(app.cfg),
            "errors": last_errors(app, 50)}
