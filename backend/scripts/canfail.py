"""Can each test we call a pin actually fail?

    cd backend && python3 scripts/canfail.py            (or --only <name>)

docs/CHECKS-THAT-CANNOT-FAIL.md says how a test earns the word "pin". Nothing
enforced it, so this runs the registry: for each entry it breaks the mechanism
the test exists for, runs that one test, and requires it to go red. A test
that stays green under its own mutation is a test that reads as a pin and is
not, which is the defect the document is about.

An entry is one of two kinds:

    {"name", "file", "find", "replace", "test"}    automated: the mutation is
        applied to `file`, `find` must occur exactly once, then `test` must
        fail, then the file is restored and `test` must pass again.

    {"name", "test", "manual"}                     the mutation cannot be
        automated (a live network, a human, a whole-machine state), so the
        test has to carry the command that breaks it in its own docstring and
        a person can run it. This command checks the docstring has it.

Fails when a mutation no longer applies (the code moved, so the registry is
lying about what it covers), when a named test does not exist, when a test
stays green under its own mutation, or when a manual entry's test does not
carry its command. The tree is restored even when the run is interrupted.

NO BITE REPORTS A RESULT WITHOUT READING ITS OWN WRITE BACK (12-19). Six
mutation runs that night reported a verdict on code that had never been
mutated, and the verdict they reported was "this test cannot fail". A green
from a bite that did not land is worse than no sweep, because it is banked:
the harness now reads the file back after writing and stops the whole run,
naming the file, if the text it intended is not there.
"""
import argparse
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
REGISTRY = os.path.join(ROOT, "backend", "scripts", "canfail_registry.json")


def load(path: str = "") -> list:
    with open(path or REGISTRY, encoding="utf-8") as f:
        got = json.load(f)
    return got if isinstance(got, list) else got.get("entries", [])


def sort_registry(path: str = "") -> int:
    """Rewrite the registry sorted by name. Deterministic, and visible in a diff.

    WHY THIS EXISTS (12-17): every lane that adds an entry appends it at the end
    of the same JSON array, so two lanes touching this file in one night
    conflict every time - six times in one evening. The conflict is mechanical
    and the union-by-name resolution is safe, but a sort removes the collision
    instead of resolving it.

    The sort cannot lose an entry by construction, and this refuses rather than
    writing if the count or the set of names would change, because a registry
    that quietly drops a pin is the defect the registry exists to catch.
    """
    where = path or REGISTRY
    before = load(where)
    names_before = sorted(str(e.get("name") or "") for e in before)
    if not before:
        print("canfail: refusing to sort an empty registry: %s" % where,
              file=sys.stderr)
        return 2
    after = sorted(before, key=lambda e: str(e.get("name") or "").lower())
    names_after = sorted(str(e.get("name") or "") for e in after)
    if len(after) != len(before) or names_after != names_before:
        print("canfail: refusing to sort - the set of names would change",
              file=sys.stderr)
        return 2
    with open(where, "w", encoding="utf-8") as f:
        f.write(json.dumps(after, indent=1, ensure_ascii=False) + "\n")
    print("%d entries, sorted by name: %s" % (len(after), where))
    return 0


def _pytest(test: str, root: str = "") -> int:
    """Run one test file or node. Returns the exit code."""
    where = root or ROOT
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    proc = subprocess.run(
        [sys.executable, "-B", "-m", "pytest", test, "-q", "-x", "--no-header",
         "-p", "no:cacheprovider"],
        cwd=os.path.join(where, "backend") if not os.path.isabs(test) else where,
        capture_output=True, text=True, env=env)
    return proc.returncode


def _docstring_of(test: str, root: str = "") -> str:
    """The test function's own docstring, or ''."""
    where = root or ROOT
    path, _, name = test.partition("::")
    full = path if os.path.isabs(path) else os.path.join(where, path)
    try:
        src = open(full, encoding="utf-8").read()
    except OSError:
        return ""
    i = src.find("def %s(" % name)
    if i < 0:
        return ""
    j = src.find('"""', i)
    if j < 0 or j - i > 400:            # no docstring on this def
        return ""
    k = src.find('"""', j + 3)
    return src[j:k] if k > 0 else ""


_MUTATED = {}          # path -> its source, while a mutation is live


class NotLanded(Exception):
    """The mutation is not on disk, so nothing measured after it means anything."""


def _drop_bytecode(path: str) -> None:
    """Delete the __pycache__ beside a file a run is about to import.

    BEFORE THE RUN AS WELL AS AFTER IT (12-19). The after-run delete below has
    its own reason; this one is the opposite end of the same defect. Python
    trusts a .pyc whose recorded source size and mtime (in whole seconds) match
    the file, so a mutation written in the same second as the clean run's
    bytecode and of the same length is never compiled: the test imports the
    unmutated module, passes, and the entry is reported as a test that cannot
    fail. The source on disk was mutated the whole time, which is why a
    read-back cannot catch it. Deleting the cache before the run is what makes
    the bytes on disk the bytes the test reads.
    """
    shutil.rmtree(os.path.join(os.path.dirname(path), "__pycache__"),
                  ignore_errors=True)


def _require_landed(path: str, intended: str, removed: str = "") -> None:
    """Read the mutation back and refuse to measure anything if it is not there.

    A write that reports success and leaves the old text is the one failure a
    harness cannot see from the outside: the test run that follows is green for
    the honest reason that the code was never broken, and the verdict it earns
    is "this test cannot fail". Reading the file back turns that into a refusal
    that names the file.
    """
    try:
        with open(path, encoding="utf-8") as f:
            got = f.read()
    except OSError as e:
        raise NotLanded("cannot read %s back after writing the mutation: %s"
                        % (path, e))
    if got == intended:
        return
    if removed and removed in got:
        raise NotLanded(
            "%s still holds the text this entry meant to replace, so the "
            "mutation never landed (%d bytes intended, %d on disk)"
            % (path, len(intended), len(got)))
    raise NotLanded(
        "%s does not hold the text this entry wrote (%d bytes intended, %d on "
        "disk)" % (path, len(intended), len(got)))


def _restore_all() -> list:
    """Put every live mutation back. Returns the paths it restored.

    Called from the finally, from the signal handler, and from the exit check,
    so the tree comes back whether the run ends, is interrupted, or is killed
    with SIGTERM. A finally alone is not enough: `timeout` sends SIGTERM, and a
    run killed between the write and the restore left a product file carrying
    an entry's own mutation - the next run then measured a tree that was not
    the code and called a live pin stale (12-17).
    """
    done = []
    for path in list(_MUTATED):
        src = _MUTATED.pop(path)
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(src)
            shutil.rmtree(os.path.join(os.path.dirname(path), "__pycache__"),
                          ignore_errors=True)
            done.append(path)
        except OSError as e:
            print("canfail: COULD NOT RESTORE %s: %s" % (path, e),
                  file=sys.stderr)
    return done


def _journal_dir() -> str:
    """Where a live mutation is written down before it is applied.

    A signal handler cannot cover SIGKILL, and a killed bash call takes the
    whole process group with it - that is exactly how a mutation outlived its
    run (12-17). So the original bytes go to a journal on disk before the file
    is touched: a run that never comes back leaves the journal behind, and the
    next run puts the file back from it. It lives outside the tree so it can
    never be committed and never shows up as a dirty file.
    """
    tag = hashlib.sha1(ROOT.encode("utf-8")).hexdigest()[:12]
    return os.path.join(tempfile.gettempdir(), "canfail-journal-" + tag)


def _head(root: str = "") -> str:
    """The commit this tree is at, or "" when it cannot be asked."""
    try:
        proc = subprocess.run(["git", "-C", root or ROOT, "rev-parse", "HEAD"],
                              capture_output=True, text=True)
    except OSError:
        return ""
    return proc.stdout.strip() if proc.returncode == 0 else ""


def _sha(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def _journal_path_for(path: str) -> str:
    """The journal entry for one file: one name, so writing, clearing and
    looking one up cannot drift apart."""
    name = hashlib.sha1(os.path.abspath(path).encode("utf-8")).hexdigest()
    return os.path.join(_journal_dir(), name + ".json")


def _journal_write(path: str, src: str, mutated: str = "") -> None:
    """Write the original bytes down BEFORE the file is touched.

    THE JOURNAL NAMES THE COMMIT AND BOTH VERSIONS (12-19). It used to hold
    only the path and the original bytes, and it survives a SIGKILL by design -
    so a run killed at one commit left a journal that the next run would apply
    over a tree that had moved on. That happened: a file was put back to a
    version two commits old and a whole 4076-test run described neither
    commit. A leftover must never be able to rewrite a newer tree, so the
    entry carries the head it was taken at and a hash of both versions: the
    recovery restores only when the commit is the same and the bytes on disk
    are the mutation this journal wrote.
    """
    full = _journal_path_for(path)
    try:
        os.makedirs(os.path.dirname(full), exist_ok=True)
        tmp = full[:-5] + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"path": os.path.abspath(path), "src": src,
                       "commit": _head(), "src_sha": _sha(src),
                       "mut_sha": _sha(mutated) if mutated else ""}, f)
        os.replace(tmp, full)
    except OSError as e:
        print("canfail: could not write the mutation journal: %s" % e,
              file=sys.stderr)


def _journal_clear(path: str) -> None:
    try:
        os.unlink(_journal_path_for(path))
    except OSError:
        pass


def recover_journal() -> list:
    """Put back anything a killed run left mutated. Returns what it restored.

    Loud on purpose: a file coming back from a journal means a run died with
    the product carrying a mutation, and the person reading the output has to
    know that before they trust anything measured after it.
    """
    d = _journal_dir()
    done = []
    try:
        names = sorted(n for n in os.listdir(d) if n.endswith(".json"))
    except OSError:
        return done
    here = _head()
    for n in names:
        full = os.path.join(d, n)
        try:
            with open(full, encoding="utf-8") as f:
                got = json.load(f)
            path, src = got["path"], got["src"]
            there = str(got.get("commit") or "")
            mut_sha = str(got.get("mut_sha") or "")
            try:
                with open(path, encoding="utf-8") as f:
                    now = f.read()
            except OSError:
                now = ""
            # A LEFTOVER MAY NOT REWRITE A NEWER TREE (12-19). Three ways this
            # refuses rather than writing, and every one of them leaves the
            # file exactly as it is:
            #   - the commit cannot be read, here or in the entry, so nobody
            #     can say the bytes belong to this tree;
            #   - the entry was taken at a different commit, so what is on disk
            #     is a later version of the file and this journal is history;
            #   - the file holds neither the mutation this journal wrote nor
            #     the bytes it saved, so somebody else has edited it since.
            if not there or not here:
                _refuse_journal(full, path, there, here,
                                "cannot identify the commit")
                continue
            if there != here:
                # A TREE THAT MOVED ON IS NOT A TREE THIS MAY NOT PUT BACK
                # (12-19). This refused every leftover whose commit had
                # changed, and that is the shape that left a mutation in
                # agent.py for hours: the run was killed, work landed while it
                # sat in the working copy, and every later run then refused to
                # measure anything - correct, and nothing ever put the file
                # back. The refusal exists to stop a leftover rewriting a
                # NEWER tree, and the bytes on disk answer that question
                # exactly: if they are still the mutation this journal wrote,
                # nobody has touched the file, so the tree's own version is
                # what belongs there. Anything else is left alone, as before.
                if (mut_sha and _sha(now) == mut_sha
                        and _restore_from_git(path)):
                    os.unlink(full)
                    done.append(path)
                    print("canfail: A PREVIOUS RUN WAS KILLED with %s mutated "
                          "and the tree has moved on since (%s -> %s). The "
                          "file was put back from git at %s - the tree's own "
                          "version, not the journal's copy, which belongs to "
                          "the older commit. Nothing that run measured is "
                          "trustworthy."
                          % (os.path.relpath(path, ROOT), there[:12],
                             here[:12], here[:12]), file=sys.stderr)
                    continue
                _refuse_journal(full, path, there, here,
                                "the journal is from a different commit")
                continue
            if mut_sha and _sha(now) != mut_sha:
                if _sha(now) == str(got.get("src_sha") or _sha(src)):
                    os.unlink(full)          # already put back
                    continue
                _refuse_journal(full, path, there, here,
                                "the file is not the mutation this journal "
                                "wrote")
                continue
            with open(path, "w", encoding="utf-8") as f:
                f.write(src)
            _drop_bytecode(path)
            os.unlink(full)
            done.append(path)
            print("canfail: A PREVIOUS RUN WAS KILLED with %s mutated - put "
                  "back from the journal. Nothing it measured is trustworthy."
                  % os.path.relpath(path, ROOT), file=sys.stderr)
        except (OSError, ValueError, KeyError) as e:
            print("canfail: could not restore %s from the journal: %s"
                  % (full, e), file=sys.stderr)
    return done


def _refuse_journal(full: str, path: str, there: str, here: str,
                    why: str) -> None:
    """Say why a journal entry was not applied, and keep it as evidence.

    The entry is renamed rather than deleted: it is the only record that a run
    died with this file mutated, and the person who has to decide what the tree
    should be needs to see it. Renaming also stops every later run refusing on
    the same entry for ever, which a permanent refusal would do.
    """
    try:
        os.replace(full, full[:-5] + ".refused")
    except OSError:
        pass
    print("canfail: REFUSED to restore %s from the journal: %s (journal at %s, "
          "tree at %s). The file was left exactly as it is."
          % (os.path.relpath(path, ROOT), why, there[:12] or "unknown",
             here[:12] or "unknown"), file=sys.stderr)


def _on_signal(signum, _frame):
    done = _restore_all()
    print("canfail: signal %d - restored %s"
          % (signum, ", ".join(done) or "nothing"), file=sys.stderr)
    raise SystemExit(3)


def _git_dirty(rel: str, root: str = "") -> list:
    """The paths among `rel` that git already reports as modified.

    A run that starts on a dirty file cannot tell its own mutation from what
    was there before, so it refuses instead of reporting a verdict about a tree
    nobody can identify. Outside a git checkout there is nothing to ask, and
    the check is skipped rather than failing the run.
    """
    where = root or ROOT
    try:
        proc = subprocess.run(["git", "-C", where, "status", "--porcelain",
                               "--"] + list(rel),
                              capture_output=True, text=True)
    except OSError:
        return []
    if proc.returncode != 0:
        return []
    return [ln[3:] for ln in proc.stdout.splitlines() if ln.strip()]


def _restore_from_git(path: str) -> bool:
    """Put a tracked file back to the version the tree itself holds.

    ONLY SAFE WHEN THE BYTES ON DISK ARE EXACTLY THE MUTATION THIS HARNESS
    WROTE, which is the only way it is called: nobody has edited the file
    since, so there is no work here to discard and the tree's own version is
    the answer rather than the journal's copy of an older commit.
    """
    rel = os.path.relpath(path, ROOT)
    try:
        proc = subprocess.run(["git", "-C", ROOT, "checkout", "--", rel],
                              capture_output=True, text=True)
    except OSError:
        return False
    if proc.returncode != 0:
        return False
    return not _git_dirty([rel])


def run_entry(entry: dict, root: str = "") -> dict:
    """Apply one entry's mutation, run its test, restore. Returns what happened."""
    where = root or ROOT
    name = entry.get("name") or "?"
    test = str(entry.get("test") or "")
    if not test:
        return {"name": name, "verdict": "bad_entry", "why": "no test named"}
    tpath = test.split("::")[0]
    if not os.path.exists(tpath if os.path.isabs(tpath)
                          else os.path.join(where, "backend", tpath)):
        return {"name": name, "verdict": "stale", "why": "test file is gone"}
    if entry.get("manual"):
        got = _docstring_of(test, where)
        if not got:
            return {"name": name, "verdict": "cannot_fail",
                    "why": "manual entry and the test has no docstring"}
        want = str(entry["manual"]).strip()
        if want not in got:
            return {"name": name, "verdict": "cannot_fail",
                    "why": "manual entry: the test's docstring does not carry "
                           "the command that breaks it"}
        return {"name": name, "verdict": "manual_ok", "why": want}
    path = os.path.join(where, str(entry.get("file") or ""))
    find = str(entry.get("find") or "")
    replace = str(entry.get("replace") or "")
    if not (path and find):
        return {"name": name, "verdict": "bad_entry",
                "why": "needs file, find, replace"}
    try:
        with open(path, encoding="utf-8") as f:
            src = f.read()
    except OSError as e:
        return {"name": name, "verdict": "stale", "why": str(e)}
    if src.count(find) != 1:
        return {"name": name, "verdict": "stale",
                "why": "the mutation matches %d places, not 1 - the code moved "
                       "and this entry no longer covers it" % src.count(find)}
    if find == replace:
        return {"name": name, "verdict": "bad_entry",
                "why": "the mutation changes nothing, so no test could fail"}
    intended = src.replace(find, replace)
    try:
        _MUTATED[path] = src
        _journal_write(path, src, intended)
        try:
            with open(path, "w", encoding="utf-8") as f:
                # a seam for the test that proves the read-back refuses: it
                # writes the source unchanged, which is exactly what a write
                # that did not land leaves behind.
                f.write(src if os.environ.get("CANFAIL_SELFTEST_NOLAND")
                        else intended)
            _require_landed(path, intended, find)
        except (NotLanded, OSError) as e:
            return {"name": name, "verdict": "did_not_land", "why": str(e)}
        _drop_bytecode(path)
        if os.environ.get("CANFAIL_SELFTEST_KILL"):
            # a seam for the tests that prove the restore survives a signal
            # and a kill: the mutation is on disk and the process dies here.
            # 9 means SIGKILL, which no handler can catch - only the journal.
            _how = os.environ.get("CANFAIL_SELFTEST_KILL")
            os.kill(os.getpid(),
                    signal.SIGKILL if _how == "9" else signal.SIGTERM)
        mutated = _pytest(test, where)
    finally:
        _MUTATED.pop(path, None)
        with open(path, "w", encoding="utf-8") as f:
            f.write(src)
        _journal_clear(path)
        # A same-size mutation inside one second leaves a .pyc that Python
        # still trusts (it compares mtime and size), so the clean run would
        # read the mutated bytecode and the entry would look unfalsifiable.
        # That is the same defect this script hunts, one layer down.
        _drop_bytecode(path)
    if mutated == 0:
        return {"name": name, "verdict": "cannot_fail",
                "why": "the test passed with the mechanism broken"}
    clean = _pytest(test, where)
    if clean != 0:
        return {"name": name, "verdict": "red_without_the_mutation",
                "why": "the test does not pass on a clean tree, so its red "
                       "proves nothing"}
    return {"name": name, "verdict": "caught",
            "why": "red with the mutation, green without it"}


def _reexec_under_override() -> None:
    """Run this script under CANFAIL_PYTHON when it is set.

    THE MESSAGE NAMED A VARIABLE THIS SCRIPT NEVER READ (12-21). When this
    interpreter had no pytest, the refusal below told the reader to "point
    CANFAIL_PYTHON at an interpreter that has pytest" - and only the shell
    wrapper read it. Running the script directly, which is what the docstring
    at the top says to do and what CI does, sent the reader to a variable
    that changed nothing here: measured, `CANFAIL_PYTHON=./venv/bin/python
    python3 scripts/canfail.py` still refused with the variable set.

    A refusal that names an override the reader can set and this code ignores
    is the same defect as a check that reports a result it never established.
    So the script reads it, with the wrapper's rule: when it is set it is the
    only interpreter tried, and one that cannot import pytest stops the run
    rather than falling back to another.
    """
    want = (os.environ.get("CANFAIL_PYTHON") or "").strip()
    if not want:
        return
    # ONE RE-EXEC, WHATEVER THE OVERRIDE POINTS AT (12-22). Comparing the
    # resolved name with the running interpreter covers the two cases the
    # paragraph below measured. It does not cover a third: an override that
    # is a wrapper which execs the real interpreter, because then the second
    # process's `sys.executable` is the interpreter and the wrapper is still
    # a different file - so it re-execs the wrapper again, for ever. That is
    # the same loop by another route, and the same guard closes it: the
    # environment carries the fact that this script has already re-execed
    # itself once, and a second process does not do it again.
    if os.environ.get("CANFAIL_REEXECED"):
        return
    # THE PATH, NOT THE FILE IT RESOLVES TO (12-21). A venv's `python` is a
    # symlink to the system one, so comparing realpaths made the override
    # look like the interpreter already running and the re-exec never
    # happened - measured: `CANFAIL_PYTHON=./venv/bin/python python3
    # scripts/canfail.py` still refused.
    #
    # THE RESOLVED PATH, BECAUSE A BARE NAME NEVER MATCHES ON ITS OWN (12-21,
    # #499). Comparing `abspath(want)` to `sys.executable` held only for a
    # path: with `CANFAIL_PYTHON=python` the first process resolved `python`
    # and exec'd it, the second one's `want` was still the bare word, and
    # `abspath("python")` is cwd-relative - so it never equalled the
    # interpreter it was already running and it exec'd itself again, for
    # ever. Measured: exit 124 with no output at all, the loop eating the
    # whole timeout. Resolving through `which` first makes the comparison
    # true on the second pass, and the venv/symlink distinction above still
    # holds because both sides are resolved the same way.
    exe = shutil.which(want) or (want if os.path.exists(want) else "")
    if exe and os.path.abspath(exe) == os.path.abspath(sys.executable):
        return
    if not exe:
        print("canfail: refusing to run - CANFAIL_PYTHON is set to %r and "
              "that is not an interpreter on this box" % want, file=sys.stderr)
        raise SystemExit(2)
    if subprocess.run([exe, "-c", "import pytest"],
                      capture_output=True).returncode != 0:
        print("canfail: refusing to run - CANFAIL_PYTHON (%s) cannot import "
              "pytest. Falling back to another interpreter would make the "
              "override a suggestion, so this stops here." % exe,
              file=sys.stderr)
        raise SystemExit(2)
    env = dict(os.environ, CANFAIL_REEXECED="1")
    os.execve(exe, [exe, os.path.abspath(__file__)] + sys.argv[1:], env)


def _require_pytest() -> None:
    """Refuse to report a verdict when this interpreter has no pytest.

    Every entry has to prove its test passes BEFORE the mechanism is broken.
    Without pytest no test passes on a clean tree, so every entry comes back
    red_without_the_mutation and the summary reads "N could not be failed" -
    a verdict about the interpreter wearing the registry's clothes (12-17).
    """
    if os.environ.get("CANFAIL_ALLOW_NO_PYTEST"):
        return
    proc = subprocess.run([sys.executable, "-c", "import pytest"],
                          capture_output=True)
    if proc.returncode == 0:
        return
    print("canfail: refusing to report a verdict - this interpreter cannot "
          "import pytest: " + sys.executable, file=sys.stderr)
    print("  that is not a stale registry. Run scripts/canfail-check.sh, or "
          "point CANFAIL_PYTHON at an interpreter that has pytest.",
          file=sys.stderr)
    raise SystemExit(2)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--only", default="", help="one entry, by part of its name")
    ap.add_argument("--sort-registry", action="store_true",
                    help="rewrite the registry sorted by name, then exit")
    ap.add_argument("--registry", default="")
    args = ap.parse_args(argv)
    if args.sort_registry:
        return sort_registry(args.registry)
    _require_pytest()
    for _sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        try:
            signal.signal(_sig, _on_signal)
        except (ValueError, OSError):
            pass
    recovered = recover_journal()
    if recovered:
        print("canfail: restored %d file(s) a killed run left mutated"
              % len(recovered), file=sys.stderr)
    entries = load(args.registry)
    if args.only:
        entries = [e for e in entries if args.only in (e.get("name") or "")]
    if not entries:
        print("no entries to check")
        return 1
    # A DIRTY FILE CANNOT BE MEASURED (12-17): its mutation cannot be told
    # from what was already there, so this refuses rather than reporting.
    targets = sorted({str(e.get("file") or "") for e in entries
                      if e.get("file") and not e.get("manual")})
    dirty = _git_dirty(targets)
    if dirty:
        print("canfail: refusing to run - already modified: "
              + ", ".join(dirty), file=sys.stderr)
        print("  a mutation in a dirty file cannot be told from what was "
              "already there. Restore it (git checkout -- <path>) or commit "
              "it first.", file=sys.stderr)
        return 2
    bad = 0
    for e in entries:
        got = run_entry(e)
        if got["verdict"] == "did_not_land":
            # A BITE THAT DID NOT LAND STOPS THE RUN (12-19). Every entry after
            # this one would be measured by the same broken write, and the
            # numbers a sweep banks are the ones it reports as "cannot fail".
            # So this prints nothing that reads as a verdict and exits.
            print("canfail: THE MUTATION DID NOT LAND: %s" % got["name"],
                  file=sys.stderr)
            print("  %s" % got["why"], file=sys.stderr)
            print("  nothing after this point was measured, and this entry "
                  "has no verdict: a bite that did not land says nothing "
                  "about its test.", file=sys.stderr)
            return 4
        ok = got["verdict"] in ("caught", "manual_ok")
        bad += 0 if ok else 1
        print("%-4s %-44s %-22s %s"
              % ("ok" if ok else "FAIL", got["name"][:44], got["verdict"],
                 got["why"][:90]))
    print("\n%d entries, %d could not be failed" % (len(entries), bad))
    # THE TREE, WHATEVER HAPPENED (12-17): say which files were put back and
    # refuse a green summary over a tree that is not the code.
    left = _git_dirty(targets)
    if left:
        print("canfail: THE TREE IS NOT CLEAN after this run: "
              + ", ".join(left), file=sys.stderr)
        print("  restore them before measuring anything else.", file=sys.stderr)
        return 3
    if targets:
        print("tree clean: %d file(s) checked, every mutation restored"
              % len(targets))
    return 1 if bad else 0


if __name__ == "__main__":
    _reexec_under_override()
    raise SystemExit(main())
