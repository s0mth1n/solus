"""A change across several files, planned first and applied all-or-none.

One file at a time is safe but it is not how a real change looks: a rename
or a new argument touches the definition, the caller and the test, and a
card per file is a dozen cards he cannot hold in his head.

So a set is planned before anything is written. Every file goes through the
same exact-match locate the single edit uses (codepatch.locate), never a
re-implementation, so the rules cannot drift apart. The plan is one combined
diff with a section per file and a count of changed lines, and it is what the
card shows.

Applying is all-or-none. The originals are journalled beside the work before
the first write; any failure - a syntax check, an exception, a crash - puts
every file back. A journal left behind by a process that died mid-set is
rolled back the next time this module is entered, so a killed run cannot
leave half a change in his repo.

Nothing here touches git: no add, commit, push or stash, and a test command
that would write to git is refused rather than run.
"""
from __future__ import annotations

import json
import os
import shutil
import time

from . import codepatch
from . import repo

MAX_FILES = 12                 # a bigger set is not a card, it is a wall
JOURNAL = ".solus-editset"     # beside the work, removed on success


class SetError(Exception):
    """The set was refused, and this is why - in his words."""


def _journal_dir(root: str) -> str:
    return os.path.join(root, JOURNAL)


def _new_journal(root: str) -> str:
    stamp = "%s-%d" % (time.strftime("%Y%m%d-%H%M%S"), os.getpid())
    d = os.path.join(_journal_dir(root), stamp)
    os.makedirs(d, exist_ok=True)
    return d


def plan(edits: list, root: str = "", max_files: int = MAX_FILES) -> dict:
    """The whole set, checked, before anything is written.

    `edits` is [{"path": ..., "old": ..., "new": ...}, ...]. Every region is
    located in the file as it is now; a file that fails refuses the set
    before any of it is written.
    """
    if not edits:
        raise SetError("there is nothing to change: give me at least one "
                       "file and the text to change in it")
    if len(edits) > max_files:
        raise SetError("that is %d files and the most I will change in one "
                       "set is %d, so I have not touched anything. Split it "
                       "into sets of %d or fewer."
                       % (len(edits), max_files, max_files))
    seen, parts, files = set(), [], []
    for e in edits:
        path = str(e.get("path") or "")
        if not path:
            raise SetError("one of the changes has no file, so I have not "
                           "touched anything")
        if path in seen:
            raise SetError("%s appears twice in this set. Two changes to one "
                           "file have to be one change, or I cannot show you "
                           "what the file will look like."
                           % os.path.basename(path))
        seen.add(path)
        try:
            got = codepatch.plan(path, str(e.get("old") or ""),
                                 str(e.get("new") or ""))
        except codepatch.EditError as err:
            raise SetError("%s: %s" % (os.path.basename(path), err))
        parts.append(got)
        files.append(path)
    changed = 0
    for p in parts:
        for line in p["diff"].splitlines():
            if line[:1] in ("+", "-") and not line.startswith(("+++", "---")):
                changed += 1
    return {"files": files, "parts": parts, "changed_lines": changed,
            "diff": "\n".join(p["diff"].rstrip() for p in parts),
            "root": root}


def render(plan_got: dict) -> str:
    """What the card shows: the size first, then a section per file."""
    n = len(plan_got["files"])
    lines = ["%d file%s, %d changed line%s:" % (
        n, "" if n == 1 else "s", plan_got["changed_lines"],
        "" if plan_got["changed_lines"] == 1 else "s")]
    for p in plan_got["parts"]:
        lines.append("  " + os.path.basename(p["path"]))
    lines.append("")
    lines.append(plan_got["diff"])
    return "\n".join(lines)


def recover(root: str) -> list:
    """Roll back any journal a dead process left behind. Returns the files
    it put back, so the answer can say so."""
    base = _journal_dir(root)
    if not os.path.isdir(base):
        return []
    restored = []
    for name in sorted(os.listdir(base)):
        d = os.path.join(base, name)
        man = os.path.join(d, "manifest.json")
        if not os.path.isfile(man):
            shutil.rmtree(d, ignore_errors=True)
            continue
        try:
            with open(man, encoding="utf-8") as fh:
                entries = json.load(fh)
        except (ValueError, OSError):
            shutil.rmtree(d, ignore_errors=True)
            continue
        for i, ent in enumerate(entries):
            orig = os.path.join(d, "%d.orig" % i)
            if os.path.isfile(orig):
                try:
                    shutil.copyfile(orig, ent["path"])
                    restored.append(ent["path"])
                except OSError:
                    pass
        shutil.rmtree(d, ignore_errors=True)
    try:
        os.rmdir(base)
    except OSError:
        pass
    return restored


def apply(plan_got: dict) -> dict:
    """Write the whole set, or none of it.

    The journal is written and flushed before the first file is touched, so
    a process that dies anywhere in here leaves a rollback on disk rather
    than half a change.
    """
    root = plan_got.get("root") or os.path.dirname(
        plan_got["files"][0] if plan_got["files"] else ".") or "."
    recover(root)                       # anything left by a dead run, first
    jd = _new_journal(root)
    entries = [{"path": p["path"]} for p in plan_got["parts"]]
    try:
        for i, p in enumerate(plan_got["parts"]):
            with open(os.path.join(jd, "%d.orig" % i), "w",
                      encoding="utf-8", errors="surrogateescape") as fh:
                fh.write(p["before"])
                fh.flush()
                os.fsync(fh.fileno())
        with open(os.path.join(jd, "manifest.json"), "w",
                  encoding="utf-8") as fh:
            json.dump(entries, fh)
            fh.flush()
            os.fsync(fh.fileno())
    except OSError as e:
        shutil.rmtree(jd, ignore_errors=True)
        return {"ok": False, "reverted": True, "files": [],
                "why": "I could not make room to undo a change before "
                       "starting, so I did not start: %s" % e}

    written = []
    try:
        for p in plan_got["parts"]:
            codepatch._write(p["path"], p["after"])
            written.append(p["path"])
            err = codepatch.syntax_error(p["path"], p["after"])
            if err:
                raise SetError("%s would not parse (%s)"
                               % (os.path.basename(p["path"]), err))
    except Exception as e:      # noqa: BLE001 - any failure rolls it all back
        back = _rollback(jd)
        return {"ok": False, "reverted": True, "files": back,
                "why": "%s, so I put all %d file%s back as they were"
                       % (e, len(back), "" if len(back) == 1 else "s")}
    shutil.rmtree(jd, ignore_errors=True)
    try:
        os.rmdir(_journal_dir(root))
    except OSError:
        pass
    return {"ok": True, "reverted": False, "files": written, "why": ""}


def _rollback(jd: str) -> list:
    back = []
    man = os.path.join(jd, "manifest.json")
    try:
        with open(man, encoding="utf-8") as fh:
            entries = json.load(fh)
    except (ValueError, OSError):
        return back
    for i, ent in enumerate(entries):
        orig = os.path.join(jd, "%d.orig" % i)
        if os.path.isfile(orig):
            try:
                shutil.copyfile(orig, ent["path"])
                back.append(ent["path"])
            except OSError:
                pass
    shutil.rmtree(jd, ignore_errors=True)
    return back


def per_file(output: str, files: list) -> dict:
    """Which of the set's files the test output named, when it names any."""
    got = {}
    for f in files:
        name = os.path.basename(f)
        hits = [ln for ln in (output or "").splitlines() if name in ln]
        if hits:
            bad = any(("FAIL" in ln.upper() or "ERROR" in ln.upper())
                      for ln in hits)
            got[name] = "failed" if bad else "named in the test output"
    return got


def edit_set(edits: list, test: str = "", root: str = "",
             max_files: int = MAX_FILES) -> dict:
    """Plan, apply all-or-none, then test once for the whole set."""
    got = plan(edits, root, max_files)
    done = apply(got)
    said = {"plan": got, "applied": done["ok"], "reverted": done["reverted"],
            "why": done["why"], "diff": got["diff"],
            "files": got["files"], "changed_lines": got["changed_lines"],
            "tests": {"ran": False, "ok": False, "why": "", "output": ""},
            "per_file": {}}
    if not done["ok"]:
        return said
    first = got["files"][0]
    conv = codepatch.conventions_for(first, root)
    said["conventions"] = conv
    cmd = test.strip() if test else conv.get("test", "")
    said["test_source"] = ("the command you gave me" if test
                           else conv.get("test_source", ""))
    if cmd:
        where = conv.get("cwd") or conv.get("root") or os.path.dirname(first)
        scoped = repo.scoped_test(cmd, got["files"], where)
        said["tests"] = codepatch.run_tests(scoped, where)
        said["tests"]["command"] = scoped
        said["per_file"] = per_file(said["tests"].get("output", ""),
                                    got["files"])
    return said


def render_result(said: dict) -> str:
    """The diff, then what happened to the set as a whole."""
    lines = [said["diff"].rstrip() or "(no change)"]
    lines.append("")
    if said["reverted"]:
        lines.append(said["why"] + ". Nothing was changed.")
        return "\n".join(lines)
    n = len(said["files"])
    lines.append("Changed %d file%s, %d line%s." % (
        n, "" if n == 1 else "s", said["changed_lines"],
        "" if said["changed_lines"] == 1 else "s"))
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
        lines.append("The tests passed for the whole set.")
    else:
        lines.append("The tests failed, and the changes are still in place "
                     "for you to look at.")
    for name, state in (said.get("per_file") or {}).items():
        lines.append("  %s: %s" % (name, state))
    if t.get("ran") and t.get("output"):
        lines.append("")
        lines.append(t["output"])
    return "\n".join(lines)
