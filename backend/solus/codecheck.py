"""A script he asks for is proven before it is handed over.

Solus could write a script and deliver it without ever running it. The
difference that matters to him is whether it works, so a script is run before
delivery:

  - IN A TEMPORARY COPY. The check runs against a copy of the working folder
    in a temp directory, never his real files: a script that deletes or
    rewrites something during the check touches the copy.
  - IN THE SANDBOX. The run goes through solus/codeexec.py, so it gets the
    same proven launcher, the same rlimits, the same process-group kill and
    no network unless the task was granted one.
  - WITH WHAT IT NEEDS TO RUN SAID OUT LOUD: the exact command, and any
    third-party module the script imports.

A failure is a fixable fact, not a verdict: the caller re-runs it after a
change, up to ATTEMPT_CAP times, and a script that still fails is delivered
with a line saying it was not verified and what failed - never quietly, and
never as if it had run.
"""
from __future__ import annotations

import os
import re
import shutil
import sys
import tempfile

from . import codeexec

# the interpreter for each script suffix: what he would type himself
INTERPRETERS = {".py": "python3", ".sh": "bash", ".js": "node",
                ".mjs": "node"}
ATTEMPT_CAP = 3
CHECK_TIMEOUT = 20
COPY_MAX_FILES = 40
COPY_MAX_BYTES = 2 * 1024 * 1024


def is_script(path: str) -> bool:
    return os.path.splitext(str(path or ""))[1].lower() in INTERPRETERS


def language_of(path: str) -> str:
    return {".py": "python", ".sh": "bash", ".js": "node",
            ".mjs": "node"}.get(os.path.splitext(str(path or ""))[1].lower(),
                                "")


def command_for(path: str) -> str:
    """The exact command that runs this script, as he would type it."""
    name = os.path.basename(str(path or ""))
    interp = INTERPRETERS.get(os.path.splitext(name)[1].lower(), "")
    return f"{interp} {name}".strip()


_IMPORT = re.compile(r"(?m)^\s*(?:import|from)\s+([A-Za-z_][\w.]*)")


def deps_of(code: str, path: str = "") -> list:
    """Third-party modules the script imports, named so he knows what to
    install. Stdlib and local names are not dependencies."""
    if os.path.splitext(str(path or ""))[1].lower() != ".py":
        return []
    std = set(getattr(sys, "stdlib_module_names", ()))
    out = []
    for name in _IMPORT.findall(code or ""):
        top = name.split(".")[0]
        if not top or top in std or top in ("__future__",) or top in out:
            continue
        out.append(top)
    return out


def _copy_tree(src: str, dst: str) -> int:
    """Copy the working folder (bounded) so the check never touches his
    files. Returns how many files came along."""
    n = 0
    total = 0
    try:
        names = sorted(os.listdir(src))
    except OSError:
        return 0
    for name in names:
        if n >= COPY_MAX_FILES or total >= COPY_MAX_BYTES:
            break
        s = os.path.join(src, name)
        d = os.path.join(dst, name)
        try:
            if os.path.islink(s):
                continue
            if os.path.isdir(s):
                continue          # one level: the script and its neighbours
            size = os.path.getsize(s)
            if total + size > COPY_MAX_BYTES:
                continue
            shutil.copy2(s, d)
            total += size
            n += 1
        except OSError:
            continue
    return n


def run_check(path: str, *, timeout: int = CHECK_TIMEOUT, sandbox: bool = True,
              require: bool = False, mem_mb: int = 256,
              nproc: int = 64, data_dir: str) -> dict:
    """Run the script in a temp copy of its folder, in the sandbox.

    Returns {'ok', 'exit_code', 'stdout', 'stderr', 'wall_ms', 'command',
    'deps', 'reason'}. `reason` is the plain line for a person: why it did
    not run, or '' when it did.
    """
    path = os.path.abspath(str(path or ""))
    lang = language_of(path)
    command = command_for(path)
    out = {"ok": False, "exit_code": None, "stdout": "", "stderr": "",
           "wall_ms": 0, "command": command, "deps": [], "reason": ""}
    if not lang:
        out["reason"] = ("that is not a script I can run (python, bash or "
                         "node)")
        return out
    if not os.path.isfile(path):
        out["reason"] = "there is no file at that path"
        return out
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            code = f.read()
    except OSError:
        code = ""
    out["deps"] = deps_of(code, path)
    work = tempfile.mkdtemp(prefix="solus-check-")
    try:
        _copy_tree(os.path.dirname(path), work)
        target = os.path.join(work, os.path.basename(path))
        if not os.path.exists(target):
            shutil.copy2(path, target)
        res = codeexec.run(language_of(path), code, work, timeout=timeout,
                           net=False, sandbox=sandbox, require=require,
                           mem_mb=mem_mb, nproc=nproc, data_dir=data_dir)
        out.update(exit_code=res["exit_code"], stdout=res["stdout"],
                   stderr=res["stderr"], wall_ms=res["wall_ms"])
        out["ok"] = res["exit_code"] == 0
        if not out["ok"]:
            out["reason"] = _why_failed(res)
    except codeexec.CodeError as e:
        out["reason"] = e.text
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return out


def _why_failed(res: dict) -> str:
    """The plain reason a run failed: the last meaningful stderr line, or the
    exit code when the script said nothing."""
    text = (res.get("stderr") or "").strip()
    if text:
        lines = [ln for ln in text.splitlines() if ln.strip()]
        tail = lines[-1].strip()
        return tail[:200]
    return f"it exited {res.get('exit_code')} without saying why"


def verdict(res: dict, attempts: int = 1) -> str:
    """The line that travels with the script, in the same shape every time."""
    cmd = res.get("command") or ""
    deps = res.get("deps") or []
    needs = ("Needs: " + ", ".join(deps)) if deps else \
        "Needs: nothing beyond the standard library"
    if res.get("ok"):
        return (f"Verified: it ran in the sandbox, exit 0 in "
                f"{res.get('wall_ms')} ms. Run it with: {cmd}. {needs}.")
    # NO COUNT HERE. The number of attempts is the worker's own record (its
    # verify_code calls are in the audit trail); a count this line cannot
    # vouch for would be the line guessing, and a guess in the one sentence
    # that says "not verified" is the wrong place to be wrong.
    return (f"Not verified: it failed "
            f"({res.get('reason') or 'it did not run'}). Run it with: {cmd}. "
            f"{needs}.")
