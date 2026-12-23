"""Run a code snippet inside the shell's sandbox (stick/sandbox.py,
stick/shellrun.py).

The shell row proved one launcher and one set of limits. execute_code does not
grow a second sandbox: it writes the snippet to a file inside the job's own
workspace and runs it through ``shellrun.run``, so a snippet gets exactly what
a shell command gets -

  - the same proven launcher (``resolve_launcher`` + ``probe``, never PATH),
  - the same workspace bind (his folder at both spellings, a private /tmp),
  - the same scrubbed environment: an allowlist, never the app's own env, so
    no provider or bot key is in the child's reach,
  - the same rlimits (CPU, address space, file size, open files, processes),
  - the same new session, and the same process-group kill on a timeout.

and three things of its own:

  - stdout and stderr come back SEPARATELY, with the exit code and the wall
    time, because that is what a person writing code reads first,
  - the network is unshared unless a network tool was granted to the task, and
    code that names a network library is refused before it runs at all,
  - the output is capped, never a megabyte.

Never root: a box running as root refuses to run code rather than run it with
root's reach, and says so plainly.

Two layers, on purpose. The static checks (a network library named, a path
outside the folder) give a plain reason before anything runs; the sandbox is
what actually holds when code builds its path at runtime or hides an import.
A test that tries to escape has to prove the second layer, not the first.
"""
from __future__ import annotations

import os

from .carddisplay import escape_unsafe as _display_path
import re
import shlex
import shutil
import tempfile
import time

from . import shellrun

DEFAULT_TIMEOUT_S = 60
MAX_TIMEOUT_S = 300
MAX_CODE_BYTES = 64 * 1024
MAX_OUTPUT_CHARS = 20_000
SCRATCH_DIR = ".codeexec"

# language -> (interpreter, file suffix). The interpreter is looked up on the
# system path only, the same rule the launcher gets: a directory the agent can
# write to cannot put its own python3 in front of the real one.
LANGUAGES = {
    "python": ("python3", ".py"),
    "python3": ("python3", ".py"),
    "py": ("python3", ".py"),
    "node": ("node", ".js"),
    "javascript": ("node", ".js"),
    "js": ("node", ".js"),
    "bash": ("bash", ".sh"),
    "sh": ("sh", ".sh"),
    "shell": ("bash", ".sh"),
}


class CodeError(ValueError):
    """A refusal, with the sentence the owner reads (never a stack trace)."""

    def __init__(self, text: str, reason: str = ""):
        super().__init__(text)
        self.text = text
        self.reason = reason or "refused"


def language_of(name: str) -> tuple:
    """(key, interpreter name, suffix) or a refusal naming what is supported."""
    key = str(name or "").strip().lower()
    if key in LANGUAGES:
        return (key, *LANGUAGES[key])
    raise CodeError(
        "I can run python, node or bash code, and "
        f"'{name}' is none of those. Nothing was run.",
        "language")


# WHAT COUNTS AS ASKING FOR THE NETWORK. A static hint only: the netns is the
# enforcement, and a snippet that hides its import still gets an unshared
# network. The point of the list is to refuse in words the model can act on
# before spending a run on a socket that cannot open.
_NET_PY = (
    re.compile(r"\b(?:from|import)\s+(?:socket|urllib|urllib2|urllib3|http|"
               r"httplib|requests|httpx|aiohttp|ftplib|smtplib|imaplib|"
               r"poplib|telnetlib|nntplib|xmlrpc|websocket|websockets|"
               r"paramiko|dns)\b"),
    re.compile(r"\b(?:urlopen|urlretrieve|open_connection|"
               r"create_connection)\s*\("),
)
_NET_NODE = (
    re.compile(r"""require\(\s*['"](?:node:)?(?:http|https|net|tls|dgram|"""
               r"""dns|http2)['"]"""),
    re.compile(r"""from\s+['"](?:node:)?(?:http|https|net|tls|dgram|dns|"""
               r"""http2)['"]"""),
    re.compile(r"""require\(\s*['"](?:axios|got|node-fetch|undici|"""
               r"""superagent)['"]"""),
    re.compile(r"\bfetch\s*\(|\bnew\s+WebSocket\b"),
)
_NET_BASH = (
    re.compile(r"(?<![\w.-])(?:curl|wget|nc|ncat|netcat|socat|ssh|scp|"
               r"sftp|telnet|ftp)\b"),
    re.compile(r"/dev/(?:tcp|udp)/"),
    re.compile(r"(?<![\w.-])(?:python3?|node|perl|ruby)\s+-[ce]\b"),
)
_NET_BY_LANG = {"python3": _NET_PY, "node": _NET_NODE}


def needs_network(language: str, code: str) -> str:
    """The network token this code names, or "" for none.

    The interpreter name decides the family, so "sh" and "shell" both read the
    bash list and "js" reads the node one.
    """
    interp = LANGUAGES.get(str(language or "").strip().lower(), ("", ""))[0]
    patterns = _NET_BY_LANG.get(interp, _NET_BASH)
    for rx in patterns:
        m = rx.search(code or "")
        if m:
            return m.group(0).strip()
    return ""


# PATHS THE CODE NAMES. Only a token that starts a path: a division sign is
# not a path, and a URL is judged by the network rule instead. What this can
# see is refused before the run; what it cannot see (a path built at runtime)
# is the sandbox's job.
_PATH_TOKEN = re.compile(
    r"""(?:^|[\s'"(\[{=,:;+*%<>|&])((?:\.\.?)?/[^\s'")\]};,<>|&\\]*)""")
_PATH_START = re.compile(r"^(?:\.\./|/(?:[\w.@+~%-]))")


def _path_tokens(code: str):
    for m in _PATH_TOKEN.finditer(code or ""):
        tok = m.group(1).rstrip(".:")
        if not tok or tok in ("/", "//"):
            continue
        if "://" in tok:
            continue            # a URL: the network rule's business
        if not _PATH_START.match(tok):
            continue
        yield tok


def _private_tmp(real: str) -> bool:
    """Is this the sandbox's own /tmp? Inside a proven sandbox /tmp is a fresh
    tmpfs, so /tmp/x there is nothing of his; with no sandbox it is the host's
    /tmp and stays out of reach."""
    return (real == "/tmp" or real.startswith("/tmp/")) \
        and shellrun.bwrap_available()


def paths_outside(code: str, cwd: str, confined: bool = True) -> list:
    """[(token, real)] for paths this code names that the run may not touch."""
    out, seen = [], set()
    for tok in _path_tokens(code):
        real, why = shellrun.confine(tok, cwd, write=False, confined=confined)
        if not why:
            continue
        if why == "outside" and _private_tmp(real):
            continue
        if real in seen:
            continue
        seen.add(real)
        out.append((tok, real))
    return out


def _read_capped(f, cap: int) -> str:
    """Both ends of a stream, with the count of what was cut: an error is at
    the end as often as a result is at the start."""
    try:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        f.seek(0)
        if size <= cap:
            return f.read().decode("utf-8", "replace")
        head = f.read(int(cap * 0.75)).decode("utf-8", "replace")
        f.seek(size - int(cap * 0.25))
        tail = f.read().decode("utf-8", "replace")
        cut = size - len(head.encode()) - len(tail.encode())
        return (head + f"\n[... {cut} bytes cut ...]\n" + tail)
    except (OSError, ValueError):
        return ""


def run(language: str, code: str, cwd: str, *,
        timeout: int = DEFAULT_TIMEOUT_S, net: bool = False,
        confined: bool = True, sandbox: bool = True, require: bool = False,
        mem_mb: int = 256, fsize_mb: int = 64, nproc: int = 64,
        env_extra=(), out_cap: int = MAX_OUTPUT_CHARS,
        landlock_allow=None, landlock_deny_network: bool = False,
        data_dir: str) -> dict:
    """Run one snippet; returns exit code, stdout, stderr and the wall time.

    Raises CodeError (with the sentence to show) for anything refused before
    a line of it runs: an unknown language, a missing interpreter, code too
    large, code that needs the network with no grant, a path outside the
    folder, or a box running as root.
    """
    key, interp_name, suffix = language_of(language)
    if not isinstance(code, str) or not code.strip():
        raise CodeError("There is no code to run. Nothing was run.", "empty")
    if os.geteuid() == 0:
        # NEVER ROOT. A sandbox narrows what a process can see; it does not
        # make root safe, so the answer is no rather than a narrower yes.
        raise CodeError(
            "I don't run code as root: this box has Stick running as root, so "
            "nothing was run. Start it as an unprivileged user.", "root")
    size = len(code.encode("utf-8", "replace"))
    if size > MAX_CODE_BYTES:
        raise CodeError(
            f"That snippet is {size} bytes and the limit is "
            f"{MAX_CODE_BYTES}: nothing was run. Split it into smaller "
            "pieces, or write the file and run that.", "too_large")
    interp = shutil.which(interp_name, path=os.defpath)
    if interp is None:
        raise CodeError(
            f"{interp_name} is not installed on this box, so nothing was run. "
            "Use python, node or bash, whichever is there.", "no_interpreter")
    if not net:
        why = needs_network(key, code)
        if why:
            raise CodeError(
                f"That code uses {why}, and this task has no network access "
                "granted: nothing was run. If it really needs the network, "
                "give the task the web toolset, or fetch the page with "
                "web_fetch and pass the text in.", "network")
    bad = paths_outside(code, cwd, confined=confined)
    if bad:
        tok, real = bad[0]
        # the same rule, the same words (#337): a code run is refused by the
        # places it may reach, not by a claim about the machine
        from . import shellrun as _sr
        text = _sr.outside_line(real, tok if tok != real else "",
                                action="run code that touches that",
                                shown=_display_path(real))
        raise CodeError(text + " Nothing was run and nothing was changed.",
                        "path")
    try:
        timeout = int(timeout)
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT_S
    timeout = max(1, min(timeout, MAX_TIMEOUT_S))
    scratch = os.path.join(os.path.abspath(cwd), SCRATCH_DIR)
    os.makedirs(scratch, exist_ok=True)
    os.makedirs(cwd, exist_ok=True)
    # a snippet is a command line in another form: the deny rules read it the
    # same way, before anything is written or run. `open("~/.ssh/id_rsa")` in
    # a snippet named nothing when only the wrapper command was checked.
    try:
        from . import deny as _deny
        _why = _deny.refuse_command(code, None)
    except Exception:          # noqa: BLE001 - a broken rule must not run it
        _why = "denied: the deny rules could not be read, so nothing was run."
    if _why:
        raise CodeError(_why, "denied")
    fd, script = tempfile.mkstemp(prefix="run-", suffix=suffix, dir=scratch)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(code if code.endswith("\n") else code + "\n")
        # THE INTERPRETER RUNS AS THE SHELL USER (main 12-16): the snippet
        # sits in the scratch, which is shared through the shell group, so
        # 0600 here is a file the child cannot open - code execution failed
        # for the same reason a shell command did. Group read and write, and
        # the group of the scratch, still closed to everyone else.
        os.chmod(script, 0o660)
        try:
            import grp
            _name = shellrun.shell_user()
            if _name:
                os.chown(script, -1, grp.getgrnam(_name).gr_gid)
        except (KeyError, AttributeError, OSError):     # noqa: BLE001
            pass
        cmd = f"{shlex.quote(interp)} {shlex.quote(script)}"
        with tempfile.TemporaryFile(prefix="solus-code-out-") as fo, \
                tempfile.TemporaryFile(prefix="solus-code-err-") as fe:
            t0 = time.monotonic()
            rc, note = shellrun.run(
                cmd, cwd, timeout, fo, err_file=fe, env_extra=env_extra,
                env_set={"PYTHONUNBUFFERED": "1",
                         "PYTHONDONTWRITEBYTECODE": "1"},
                mem_mb=mem_mb, fsize_mb=fsize_mb, nproc=nproc,
                sandbox=sandbox, net=net, require=require,
                landlock_allow=landlock_allow,
                landlock_deny_network=landlock_deny_network,
                data_dir=data_dir)
            wall_ms = int((time.monotonic() - t0) * 1000)
            out = _read_capped(fo, out_cap)
            err = _read_capped(fe, out_cap)
    finally:
        try:
            os.unlink(script)
        except OSError:
            pass
        try:
            os.rmdir(scratch)
        except OSError:
            pass              # not empty: another run's file is still there
    return {"language": key, "interpreter": os.path.basename(interp),
            "exit_code": rc, "stdout": out, "stderr": err, "wall_ms": wall_ms,
            "note": (note or "").strip(), "timed_out": rc == 124,
            "network": bool(net)}


def render(res: dict) -> str:
    """The result a model reads: the outcome first, then each stream.

    The shape follows the shell tool's ("exit N ..." on the first line) so a
    reader that already knows how to read a shell result reads this one the
    same way, with stdout and stderr kept apart.
    """
    head = f"exit {res.get('exit_code')} in {res.get('wall_ms')} ms"
    if res.get("note"):
        head += " (" + str(res["note"]).strip(" ()") + ")"
    parts = [head]
    out = (res.get("stdout") or "").rstrip()
    err = (res.get("stderr") or "").rstrip()
    if out:
        parts.append("stdout:\n" + out)
    if err:
        parts.append("stderr:\n" + err)
    if len(parts) == 1:
        parts.append("(no output)")
    return "\n".join(parts)
