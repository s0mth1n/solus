"""Change one line of his code without breaking the file.

An edit here is not "write this text to the path". It is: here is the region
I expect to find, and here is what replaces it. If that region is not in the
file, or is in it more than once, the edit refuses - it does not guess a line
number and it does not overwrite blind.

After a write the file is checked: python compiles in-process, javascript and
shell go through their own syntax check, and a file that no longer parses is
put back exactly as it was. If a test command was named or found, it runs and
its result is reported. A failing test leaves the change in place and says
plainly that it failed - the change is his to judge, not ours to hide.

NOTHING HERE TOUCHES GIT. No add, no commit, no push, no stash: committing
is his call, so this module has no git verb in it at all, and a test command
that would write to git is refused rather than run.
"""
from __future__ import annotations

import difflib
import os
import re
import subprocess

from . import repo

MAX_BYTES = 2_000_000          # a file this size is not a small edit
TEST_TIMEOUT = 300

_GIT_WRITE = re.compile(
    r"\bgit\b[^;&|]*\s(add|commit|push|stash|tag|reset|checkout|switch|"
    r"merge|rebase|cherry-pick|revert|am|apply|clean|rm|mv|restore)\b")

LANG_BY_EXT = {
    ".py": "python", ".pyi": "python",
    ".js": "node", ".mjs": "node", ".cjs": "node", ".jsx": "node",
    ".ts": "node", ".tsx": "node",
    ".sh": "bash", ".bash": "bash",
}


class EditError(Exception):
    """The edit was not made, and this is why - in his words."""


def language_of(path: str) -> str:
    return LANG_BY_EXT.get(os.path.splitext(path)[1].lower(), "")


def _read(path: str) -> str:
    if not os.path.isfile(path):
        raise EditError("there is no file at %s, so there is nothing to edit"
                        % os.path.basename(path))
    size = os.path.getsize(path)
    if size > MAX_BYTES:
        raise EditError("that file is too big for a small edit (%d bytes); "
                        "this is for one change in one file" % size)
    # newline="" keeps the file's own line endings: universal newlines would
    # turn a CRLF file into LF on the way back out, rewriting every line of a
    # file he asked me to change one line of
    with open(path, encoding="utf-8", errors="surrogateescape",
              newline="") as fh:
        return fh.read()


def locate(text: str, old: str) -> tuple:
    """(start, end) of the region, or EditError. Never a guess."""
    if not old or not old.strip():
        raise EditError("the region to replace is empty, so I cannot tell "
                        "what to change")
    hits = []
    start = 0
    while True:
        i = text.find(old, start)
        if i < 0:
            break
        hits.append(i)
        start = i + 1
    if not hits:
        raise EditError("the code I was told to replace is not in the file "
                        "as it is now, so I have not changed anything. "
                        "Nothing was written.")
    if len(hits) > 1:
        raise EditError("that code appears %d times in the file, so I cannot "
                        "tell which one you mean. Nothing was written."
                        % len(hits))
    return hits[0], hits[0] + len(old)


def diff(path: str, before: str, after: str) -> str:
    """A unified diff he can read: what changes, with the lines around it."""
    name = os.path.basename(path)
    return "".join(difflib.unified_diff(
        before.splitlines(keepends=True), after.splitlines(keepends=True),
        fromfile="a/" + name, tofile="b/" + name, n=3))


def plan(path: str, old: str, new: str) -> dict:
    """What the edit would do, without doing it: the diff and the new text."""
    before = _read(path)
    start, end = locate(before, old)
    bad = repo.indent_ok(before, old, new)
    if bad:
        raise EditError(bad + ". Nothing was written.")
    after = before[:start] + new + before[end:]
    return {"path": path, "before": before, "after": after,
            "diff": diff(path, before, after), "start": start}


def syntax_error(path: str, text: str) -> str:
    """Empty when it parses, else the reason. Only languages it knows."""
    lang = language_of(path)
    if lang == "python":
        try:
            compile(text, path, "exec")
        except SyntaxError as e:
            return "%s line %s: %s" % (type(e).__name__, e.lineno, e.msg)
        except ValueError as e:
            return str(e)
        return ""
    if lang in ("node", "bash"):
        exe = "node" if lang == "node" else "bash"
        flag = "--check" if lang == "node" else "-n"
        try:
            res = subprocess.run([exe, flag, path], capture_output=True,
                                 text=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            return ""             # no checker here: say nothing rather than lie
        if res.returncode != 0:
            return (res.stderr or res.stdout or "").strip()[:400] or \
                "%s rejected the file" % exe
    return ""


def _remember(keep: str, path: str, root: str = "") -> None:
    """Record what the file holds after our write. Never raises: a ledger
    that could not be written must not undo an edit that landed."""
    try:
        from . import checkpoints
        checkpoints.record_write(keep, path, root=root or keep)
    except Exception:                     # noqa: BLE001 - see the docstring
        pass


def _write(path: str, text: str) -> None:
    """Write beside the file and swap it in: a half-written file is worse
    than no edit."""
    tmp = path + ".solus-edit"
    with open(tmp, "w", encoding="utf-8", errors="surrogateescape",
              newline="") as fh:
        fh.write(text)
    os.replace(tmp, path)


def apply(path: str, old: str, new: str, keep: str = "",
          root: str = "") -> dict:
    """Make the change. On a syntax failure the original goes back.

    `keep` is where a copy of the file as it was is put before the write (a
    data dir); without it nothing is kept, which is what every caller did
    before there was a way to put a file back (12-16). The result carries the
    reference as "kept" so a caller can name it later.

    Returns {"ok", "diff", "reverted", "why", "path", "kept"}. `ok` is False
    when the edit was refused or reverted; `why` says which in his words.
    """
    got = plan(path, old, new)
    kept = ""
    if keep:
        from . import checkpoints
        kept = checkpoints.snapshot(keep, path, root=root or keep)
    _write(path, got["after"])
    # THE LEDGER, AFTER THE WRITE (row 76, 12-17). A kept version is the
    # content the write replaced, so the store alone cannot say whether what
    # is on disk now is what this edit left. That is the one question a
    # put-back has to answer, and this is the record of it.
    if keep:
        _remember(keep, path, root)
    err = syntax_error(path, got["after"])
    if err:
        _write(path, got["before"])
        if keep:
            _remember(keep, path, root)
        return {"ok": False, "diff": got["diff"], "reverted": True,
                "why": "that would have left %s not parsing (%s), so I put "
                       "the file back as it was"
                       % (os.path.basename(path), err),
                "path": path, "kept": kept}
    return {"ok": True, "diff": got["diff"], "reverted": False, "why": "",
            "path": path, "kept": kept}


def conventions_for(path: str, root: str = "") -> dict:
    """The repo this file is in, and what it says about its own tests."""
    return repo.conventions(root or repo.find_root(path))


def test_command(path: str, named: str = "", root: str = "") -> str:
    """His command if he named one, else the repo's own declaration."""
    if named:
        return named.strip()
    return conventions_for(path, root).get("test", "")


def run_tests(command: str, cwd: str = "") -> dict:
    """Run the test command. A git write inside it is refused, not run."""
    if not command:
        return {"ran": False, "ok": False, "why": "no test command was named "
                "or found near the file", "output": ""}
    if _GIT_WRITE.search(command):
        return {"ran": False, "ok": False, "output": "",
                "why": "that test command writes to git, and committing is "
                       "your call, so I have not run it"}
    try:
        res = subprocess.run(command, shell=True, cwd=cwd or None,
                             capture_output=True, text=True,
                             timeout=TEST_TIMEOUT)
    except subprocess.TimeoutExpired:
        return {"ran": True, "ok": False, "output": "",
                "why": "the tests did not finish within %d seconds"
                       % TEST_TIMEOUT}
    except OSError as e:
        return {"ran": False, "ok": False, "output": "",
                "why": "I could not start the tests: %s" % e}
    out = ((res.stdout or "") + (res.stderr or "")).strip()
    # A MISSING RUNNER IS NOT A FAILING TEST (main 12-16). "No module named
    # pytest" says nothing about his code, and reporting it as a failure
    # would send him looking for a bug that is not there.
    if re.search(r"No module named (pytest|jest|vitest)|"
                 r"command not found|is not recognized as an internal",
                 out, re.I):
        return {"ran": False, "ok": False, "output": out[-4000:],
                "why": "the test runner is not available here, so the tests "
                       "did not run"}
    return {"ran": True, "ok": res.returncode == 0, "output": out[-4000:],
            "why": "" if res.returncode == 0 else
            "the tests failed (exit %d)" % res.returncode}


def edit(path: str, old: str, new: str, test: str = "",
         cwd: str = "") -> dict:
    """The whole thing: plan, apply, check, test, and report."""
    got = plan(path, old, new)                 # raises EditError if refused
    done = apply(path, old, new)
    said = {"path": path, "diff": done["diff"], "applied": done["ok"],
            "reverted": done["reverted"], "why": done["why"],
            "tests": {"ran": False, "ok": False, "why": "", "output": ""}}
    if not done["ok"]:
        return said                            # reverted: nothing to test
    conv = conventions_for(path, cwd)
    said["conventions"] = conv
    cmd = test.strip() if test else conv.get("test", "")
    said["test_source"] = ("the command you gave me" if test
                           else conv.get("test_source", ""))
    if cmd:
        where = conv.get("cwd") or conv.get("root") or os.path.dirname(path)
        scoped = repo.scoped_test(cmd, [path], where)
        said["tests"] = run_tests(scoped, where)
        said["tests"]["command"] = scoped
    return said


def render(said: dict) -> str:
    """What he reads: the diff, then what happened to it."""
    lines = [said["diff"].rstrip() or "(no change)"]
    if said.get("reverted"):
        lines.append("")
        lines.append(said["why"] + ". Nothing was changed.")
        return "\n".join(lines)
    lines.append("")
    lines.append("Changed %s." % os.path.basename(said["path"]))
    t = said.get("tests") or {}
    conv = said.get("conventions") or {}
    if t.get("command"):
        lines.append("Test command: %s (from %s)."
                     % (t["command"], said.get("test_source") or "you"))
    if not t.get("ran") and not t.get("why") and not conv.get("test"):
        lines.append(repo.describe(conv))
    elif not t.get("ran"):
        lines.append("I did not run the tests: %s." % t["why"])
    elif t.get("ok"):
        lines.append("The tests passed.")
    else:
        lines.append("The tests failed, and the change is still in place for "
                     "you to look at.")
    if t.get("ran") and t.get("output"):
        lines.append("")
        lines.append(t["output"])
    return "\n".join(lines)
