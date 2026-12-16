#!/usr/bin/env python3
"""Regression gate: run before every push.

Runs the whole test suite (every pinned bug, every PARITY check's test)
and compares the failing set with docs/regress_baseline.json, the set that
failed on the last accepted head (known flaky tests, with the reason).
Any failure NOT in the baseline blocks the push: fix it or revert. A
baseline test that now passes is reported so it can be removed.

REG-666: a gate may report clean only after it has shown three things -
that pytest ran to completion, that it collected exactly the suite the
gate selected, and that every channel a failure can arrive on was read
and reconciled against that collection count. Absence of parsed failures
is not evidence of absence of failures: the old run_suite read only
stdout, never the return code, and called an empty failure list clean.

    python3 scripts/regress_gate.py            # run and compare
    python3 scripts/regress_gate.py --shard 1/3 ; --shard 2/3 ; --shard 3/3 ;
    python3 scripts/regress_gate.py --merge     # when one call is time-capped
    python3 scripts/regress_gate.py --accept   # after a clean gate: record
                                               # this head's failures as the
                                               # new baseline
Exit 0 = ship, 1 = regression, 2 = the gate could not observe the suite.
"""
import json
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
BASE = os.path.join(os.path.dirname(BACKEND), "docs", "regress_baseline.json")
SHARD_DIR = "/tmp"

# a full-suite run of this tree cannot finish in seconds (2951 tests, ~100s
# at -n 8). The floor is a heuristic and it is deliberately low: it exists
# to catch a run that died at import, not to police a fast machine.
TIME_FLOOR_S = 20.0


def test_files(shard: str) -> list:
    """All test files, or shard "i/n" of them (round robin over the sorted
    list, test_fixes alone in shard 1) for runners with a time cap."""
    files = sorted(f"tests/{f}" for f in os.listdir(os.path.join(
        BACKEND, "tests")) if f.startswith("test_") and f.endswith(".py"))
    if not shard:
        return files
    i, n = (int(x) for x in shard.split("/"))
    heavy = "tests/test_fixes.py"
    rest = [f for f in files if f != heavy]
    if i == 1:
        return [heavy]
    return [f for k, f in enumerate(rest) if k % (n - 1) == i - 2]


# Files whose failures are manufactured by concurrency: the cron prechecks
# fork a sandbox per call and the browser tests fight over one debugging
# port.  They run at one worker so they are red or green on their own merits
# rather than on the box's.  A gate partition, not a baseline entry.
CAPACITY_FILES = {"tests/test_cron_gate.py", "tests/test_browser_forms.py"}


def _pick_n() -> int:
    """The highest worker count this box can actually fork at.

    The smoke starts N sandboxed commands at once; the first N that passes is
    the N the suite may use.  Derived, not assumed: 8 workers on a one-core
    box with a zombie pile was manufacturing bwrap namespace failures, and a
    slow honest run beats a fast wrong one."""
    for n in (8, 6, 4, 2, 1):
        rc, _ = _bwrap_smoke(n)
        if rc == 0:
            return n
    return 1


def _xdist(n: int | None = None) -> list:
    """-n only where xdist is installed: without it pytest exits 2 on an
    unrecognised argument, and an unread exit code made that look clean."""
    try:
        import xdist  # noqa: F401
    except Exception:
        return []
    return ["-n", str(n if n else _pick_n()), "--dist", "load"]


def _proc_counts() -> tuple:
    """(zombies, live) on this box, from /proc/<pid>/stat.

    A zombie is a child whose parent never waited for it.  They hold PIDs
    forever, and this box's PID 1 is a supervisor that never reaps, so a few
    hundred runs leave hundreds of them behind and clone() starts failing
    with EAGAIN."""
    zombies = live = 0
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            stat = open("/proc/" + pid + "/stat").read()
            state = stat.rsplit(")", 1)[1].split()[0]
        except (OSError, IndexError):
            continue
        if state == "Z":
            zombies += 1
        else:
            live += 1
    return zombies, live


def _sandbox_argv() -> list:
    """The argv the suite's sandboxed shell actually runs."""
    try:
        if BACKEND not in sys.path:
            sys.path.insert(0, BACKEND)
        from solus import shellrun
        return shellrun.bwrap_argv("true", BACKEND, "/bin/sh", net=False)
    except Exception:
        return ["bwrap", "--ro-bind", "/", "/", "--unshare-net", "--",
                "true"]


def _bwrap_smoke(n: int = 1) -> tuple:
    """(worst exit code, one line of what bwrap said) for n sandboxed commands
    started at once.  It either forks or it does not, and it can fork serially
    while failing at the concurrency the suite would use: that difference is
    the answer to "can this box do the job", which a zombie count only
    approximates."""
    # the app's own invocation, not a weaker one: the smoke exists to answer
    # "can this box do what the suite asks", and a plain --unshare-net probe
    # passed on a box where every sandboxed test was failing with EAGAIN
    # because the real one also unshares pid, ipc and uts.
    argv = _sandbox_argv()
    procs = []
    try:
        for _ in range(max(1, int(n))):
            procs.append(subprocess.Popen(argv, stdout=subprocess.PIPE,
                                          stderr=subprocess.PIPE, text=True))
    except FileNotFoundError:
        return 0, "bwrap not installed: no sandboxed test can run here"
    except OSError as e:
        return 1, f"could not start bwrap: {e}"
    worst, msgs = 0, []
    for p in procs:
        try:
            out, err = p.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            p.kill()
            out, err = p.communicate()
            worst, msgs = -1, msgs + ["a smoke test did not finish in 30s"]
            continue
        if p.returncode != 0:
            worst = p.returncode
            msgs.append(" ".join((err or out).split())[:120])
    return worst, "; ".join(msgs[:3])


def _box_problems(zombies: int, live: int, smoke_rc: int, smoke_msg: str,
                  smoke_n: int = 1) -> list:
    """Reasons this box cannot be trusted to run the suite at all.

    The bwrap smoke test is the measurement: it starts as many sandboxed
    commands at once as the suite will, and they either fork or they do not.
    The zombie count is only a warning - a box with hundreds of zombies can
    fork perfectly well, and refusing on the count made the gate report "could
    not observe" about a box that could, which is the instrument mistaking a
    warning for a verdict.  A count that is printed beside the number is
    honest; a count that decides the verdict is a guess wearing a number."""
    out = []
    if smoke_rc != 0:
        out.append(f"bwrap smoke test at {smoke_n} at once exited "
                   f"{smoke_rc}: {smoke_msg}")
    return out


def _count(stdout: str, word: str) -> int:
    m = re.search(r"(\d+) " + word + r"\b", stdout)
    return int(m.group(1)) if m else 0


def _deselect() -> list:
    """Files or node ids the gate must not run, space separated in
    GATE_DESELECT. A test that hangs cannot be baselined: the baseline
    records failures, and a run that never finishes records nothing."""
    return [x for x in os.environ.get("GATE_DESELECT", "").split() if x]


def _collect(files: list) -> tuple:
    """The number of tests the selection actually holds, and how it was
    read. Required: zero collected is not clean."""
    r = subprocess.run(
        [sys.executable, "-m", "pytest", *files, "--collect-only", "-q",
         "-p", "no:cacheprovider", *_deselect()],
        cwd=BACKEND, capture_output=True, text=True)
    out = r.stdout + "\n" + r.stderr
    m = None
    for ln in out.splitlines():          # pytest's own line, not a test's
        m = re.match(r"\s*(\d+) tests? collected", ln)
        if m:
            break
    if m:
        return int(m.group(1)), r.returncode
    # an older pytest prints one node id per line and no count
    ids = [ln for ln in r.stdout.splitlines() if "::" in ln]
    return len(ids), r.returncode


def _summary_line(out: str) -> str:
    """pytest's own terminal summary line, and only that line.

    It used to be "the last line mentioning passed, failed or error", which a
    test's own output can satisfy: a chunk printed "9 failed, 175 passed in
    74.37s" and the gate read a stray "error" line above it as a summary, so
    its reconciliation check failed the run it had just measured.  A summary
    line carries a count and a duration; nothing else does."""
    for ln in reversed(out.splitlines()):
        if re.search(r"\b\d+ (passed|failed|error|errors|skipped)\b", ln) \
                and re.search(r"\bin \d", ln):
            return ln.strip()
    return ""


try:                                     # once, at import: the flag above
    import pytest_timeout  # noqa: F401  # reports the same thing every run
    _TIMEOUT_PLUGIN = True
except Exception:
    _TIMEOUT_PLUGIN = False


def run_suite(shard: str = "", files: list | None = None,
              workers: int | None = None) -> dict:
    files = files or test_files(shard)
    # capacity-sensitive files get one worker: their failures come from
    # concurrency, not from the tree
    n = workers if workers else (
        int(os.environ["GATE_N"]) if os.environ.get("GATE_N") else None)
    if files and set(files) <= CAPACITY_FILES:
        n = 1
    elif n is None:
        n = _pick_n()
    collected, collect_rc = _collect(files)
    # a test that hangs produces no summary, so a parser that reads
    # summaries sees nothing: the same silence REG-666 was about. The
    # timeout turns a hang into a named failure. 180s is well above the
    # slowest legitimate case here (the fragment chain runs 34-50s).
    to = os.environ.get("GATE_TIMEOUT", "180")
    # --timeout comes from pytest-timeout, a dev dependency.  A fresh
    # checkout without it exited 2 on an unrecognised argument, so the gate
    # could not run the suite it exists to measure.  Ask for the plugin, and
    # when it is genuinely absent run without the per-test timeout and say
    # so on the line rather than dying on the flag.
    _has_to = _TIMEOUT_PLUGIN
    cmd = [sys.executable, "-m", "pytest", *files, "-q", *_xdist(n),
           "-p", "no:cacheprovider", "-rf",
           # a test that needs the public internet is not part of what this
           # gate measures: a provider or a CDN being down must not read as
           # our bug. GATE_LIVE=1 runs them on purpose.
           *(() if os.environ.get("GATE_LIVE") else ("-m", "not live")),
           *(("--timeout", to) if _has_to else ()),
           *_deselect()]
    t0 = time.time()
    budget = float(os.environ.get("GATE_BUDGET", "900"))
    timed_out = False
    try:
        r = subprocess.run(cmd, cwd=BACKEND, capture_output=True,
                           text=True, timeout=budget)
    except subprocess.TimeoutExpired:
        # a gate that hangs produces no verdict at all, and no verdict is
        # indistinguishable from clean to anyone reading a log. Every run
        # ends passed, failed, or could not observe - never in silence.
        timed_out = True
        r = None
    elapsed = time.time() - t0
    failed, errors = [], []
    out = "" if r is None else r.stdout
    err = "" if r is None else r.stderr
    for ln in out.splitlines():
        if ln.startswith("FAILED "):
            failed.append(ln.split(" ", 2)[1].split(" - ")[0])
        elif ln.startswith("ERROR "):
            errors.append(ln.split(" ", 2)[1].split(" - ")[0])
    # a failure whose own text says the sandbox could not fork is a box
    # fault, not a red: it is counted as a failure (the counts must not lie)
    # and named separately so a reader can see which failures the box made
    box_faults = out.count("Creating new namespace failed")
    tail = [_summary_line(out)] if _summary_line(out) else []
    return {
        "shard": shard,
        "n": n,
        "cmd": " ".join(cmd),
        "timed_out": timed_out,
        "budget": budget,
        "rc": -1 if r is None else r.returncode,
        "elapsed": round(elapsed, 1),
        "collected": collected,
        "collect_rc": collect_rc,
        # counts come from the summary line only: a traceback or a test's
        # own output can contain "2951 passed" and a whole-stdout search
        # read a synthetic string as this run's result
        "passed": _count(tail[0] if tail else "", "passed"),
        "failed_n": _count(tail[0] if tail else "", "failed"),
        "skipped": _count(tail[0] if tail else "", "skipped"),
        # the summary's own error count, or the parsed rows when pytest
        # printed none: max, not sum, so a run is never double counted
        "errors_n": max(_count(tail[0] if tail else "", "errors?"),
                        len(errors)),
        "failed": sorted(set(failed)),
        "errors": sorted(set(errors)),
        "summary": tail[0] if tail else "",
        "box_faults": box_faults,
        "stderr": err[-2000:],
    }


def problems(res: dict) -> list:
    """Every reason this run is not evidence. Empty means it is."""
    out = []
    if res.get("timed_out"):
        out.append(f"the run exceeded its wall-clock budget of "
                   f"{res.get('budget')}s: it did not finish, so there is "
                   f"no verdict (GATE_BUDGET)")
    if res["rc"] not in (0, 1):
        out.append(f"pytest exited {res['rc']}: the tests did not run "
                   f"(2=usage or collection, 3=internal, 4=usage, 5=no "
                   f"tests, >5=signal)")
    if res["collect_rc"] not in (0, 1):
        out.append(f"collection exited {res['collect_rc']}")
    if res["collected"] <= 0:
        out.append("collected 0 tests: the selection was not observed")
    if not res["summary"]:
        out.append("no pytest summary line: the run did not finish")
    total = res["passed"] + res["failed_n"] + res["skipped"] + res["errors_n"]
    if res["collected"] and total != res["collected"]:
        out.append(f"summary does not reconcile: collected "
                   f"{res['collected']}, counted {total} "
                   f"(passed {res['passed']} + failed {res['failed_n']} + "
                   f"skipped {res['skipped']} + errors {res['errors_n']})")
    if res["failed_n"] != len(res["failed"]):
        out.append(f"parsed {len(res['failed'])} FAILED names for "
                   f"{res['failed_n']} failures")
    if res["errors"]:
        out.append(f"{len(res['errors'])} ERROR rows (collection or "
                   f"teardown): " + ", ".join(res["errors"][:3]))
    # stderr is NOT a verdict on its own.  A test's own local HTTP server
    # logs a socketserver traceback to stderr when its client disconnects,
    # and the old substring check ("error" anywhere) turned that into
    # "could not observe the suite" on both acceptance runs - the suite had
    # run to completion and the counts reconciled.  Only pytest's own
    # failures count here: a usage error, a missing path, or an internal
    # crash.  Anything else on stderr is printed as a warning and nothing
    # more.
    err = (res["stderr"] or "").lower()
    fatal = ("usage:" in err or "unrecognized arguments" in err
             or "internalerror" in err or "no such file" in err
             or "error: file or directory not found" in err)
    if fatal:
        out.append("pytest wrote an error to stderr: "
                   + " ".join(res["stderr"].split())[:200])
    # a floor that scales with the selection: the whole suite cannot finish
    # in seconds, and neither can 500 tests, but a 9-test file can. The
    # earlier flat 20s floor failed a legitimate small run.
    floor = res["collected"] / 60.0
    if not res["shard"] and res["collected"] and res["elapsed"] < floor:
        out.append(f"the run took {res['elapsed']}s for {res['collected']} "
                   f"tests: too fast to have run them (floor {floor:.1f}s)")
    return out


def main() -> int:
    base = {}
    if os.path.exists(BASE):
        base = json.load(open(BASE))
    # two different things, counted differently: a name EXPECTED to fail
    # (red by design until its REG lands) and a name that sometimes passes
    # (capacity, wall clock).  The expected set is what the failing count is
    # measured against; the flaky set is reported and never counted, because
    # an entry that passes is not a failure and a baseline holding passing
    # entries makes every total wrong.
    known = set(base.get("expected_fail", {}))
    flaky = set(base.get("known_flaky", {}))
    shard = ""
    explicit = []
    if "--files" in sys.argv:
        # a file list is explicit, stable across commits and reviewable; a
        # round-robin shard label shifts when one file is added, so the same
        # label means a different selection on the next head
        i = sys.argv.index("--files") + 1
        while i < len(sys.argv) and not sys.argv[i].startswith("--"):
            explicit.append(sys.argv[i])
            i += 1
    if "--shard" in sys.argv:
        shard = sys.argv[sys.argv.index("--shard") + 1]
    if "--merge" not in sys.argv:
        z, lv = _proc_counts()
        # ONE number: the smoke is run at the worker count the suite will
        # actually use, and the line says which. It used to smoke at 4 and
        # then run at whatever _pick_n() returned, so the line a reader
        # uses to judge the box was measuring a different thing from the
        # run (main 12-11).
        try:
            smoke_n = (int(os.environ["GATE_N"]) if os.environ.get("GATE_N")
                       else _pick_n())
        except (ValueError, KeyError):
            smoke_n = 4
        src, smsg = _bwrap_smoke(smoke_n)
        bad_box = _box_problems(z, lv, src, smsg, smoke_n=smoke_n)
        # the box is always printed: the count is a warning beside the
        # number, never the thing that decides it
        print(f"head: {_head()}")
        print(f"box: {z} zombies, {lv} live, workers {smoke_n}, "
              f"bwrap smoke at {smoke_n} at once exit {src}"
              + (f" (warning: {z} zombie processes, PID 1 never reaps them)"
                 if z > 200 else ""))
        if bad_box:
            print("GATE COULD NOT OBSERVE: box cannot fork, the suite was "
                  "not run:")
            for b in bad_box:
                print("  ", b)
            return 2
        # A RUN FROM A BOX ABOVE THE ZOMBIE LINE IS NOT A RESULT, whatever
        # the suite said, so it is refused before the suite is spent. At 572
        # zombies three sandboxed-shell tests failed on every one of six
        # consecutive runs with "bwrap: Creating new namespace failed:
        # Resource temporarily unavailable"; the same head is clean at 1
        # zombie. Neither a clean nor a red run from such a box is a
        # counter-example to a head.
        if z > 250:
            print(f"NOT A RESULT: the box starts at {z} zombies, above the "
                  "250 line, so a sandboxed shell can fail to get a "
                  "namespace for reasons that have nothing to do with the "
                  "tree. Restart the box and run again.")
            return 2
    if "--merge" in sys.argv:
        merged = {"collect_rc": 0, "n": "-",
                  "failed": [], "errors": [], "collected": 0, "passed": 0,
                  "failed_n": 0, "skipped": 0, "errors_n": 0,
                  "summary": "merged shards", "cmd": "merged",
                  "rc": 0, "elapsed": 0.0, "stderr": "", "shard": "merged"}
        files = sorted(f for f in os.listdir(SHARD_DIR)
                       if f.startswith("gate_shard_"))
        if not files:
            print("no shard results in", SHARD_DIR)
            return 2
        for fn in files:
            s = json.load(open(os.path.join(SHARD_DIR, fn)))
            for k in ("failed", "errors"):
                merged[k] = sorted(set(merged[k]) | set(s.get(k) or []))
            for k in ("collected", "passed", "failed_n", "skipped",
                      "errors_n"):
                merged[k] += int(s.get(k) or 0)
            merged["rc"] = max(merged["rc"], int(s.get("rc") or 0))
            merged["elapsed"] = round(merged["elapsed"]
                                      + float(s.get("elapsed") or 0), 1)
        res = merged
    else:
        res = run_suite(shard, explicit, workers=smoke_n)
        if shard or explicit:
            label = (shard.replace("/", "_") if shard
                     else "files_%d" % abs(hash(tuple(explicit))))
            json.dump(res, open(os.path.join(
                SHARD_DIR, f"gate_shard_{label}.json"), "w"))
    # the box at the END of the run as well as the start: a box that begins
    # under the 250 line and ends far over it is telling us something the
    # start count cannot, and that is exactly how a second back-to-back run
    # spoils on a box whose PID 1 never reaps (main 12-11)
    try:
        _z2, _lv2 = _proc_counts()
        print(f"box end: {_z2} zombies, {_lv2} live")
    except Exception:
        pass
    # 7. the command and the counts, in the gate's own output
    print(f"command: {res['cmd']}")
    print(f"head: {_head()}")
    print(f"n: {res.get('n', '-')}")
    if not _TIMEOUT_PLUGIN:
        print("no per-test timeout: pytest-timeout is not installed "
              "(requirements-dev.txt); a hang will run to the budget")
    if res.get("box_faults"):
        # THE DETECTOR'S BLIND SPOT, stated where the count is: this scans
        # PYTEST OUTPUT for fork text. A sandbox that cannot start can
        # surface instead inside an app result ("no file was produced"),
        # where pytest never sees it - that is how run 16 at bd318cb was
        # misread as a tree defect. The worker result now carries the
        # sandbox's own stderr, so the shell path names itself; any other
        # app-level fault of the same kind would still be invisible here.
        print(f"box faults: {res['box_faults']} failures whose own text says "
              "the sandbox could not fork (counted, not excused; this scans "
              "pytest output only - an app-level sandbox fault surfaces as "
              "an app result and the worker's own exit line names it)")
    print(f"collected {res['collected']}, passed {res['passed']}, "
          f"failed {res['failed_n']}, skipped {res['skipped']}, "
          f"errors {res['errors_n']}, exit {res['rc']}, "
          f"{res['elapsed']}s")
    if res["summary"]:
        print("pytest:", res["summary"])
    if (res.get("stderr") or "").strip() and not any(
            "stderr" in b for b in problems(res)):
        # noise from a test's own process, not a verdict: say it happened,
        # do not let it decide anything
        print("stderr (test output, not a verdict): "
              + " ".join(res["stderr"].split())[-160:])
    bad = problems(res)
    if bad:
        print("GATE COULD NOT OBSERVE THE SUITE, do not ship:")
        for b in bad:
            print("  ", b)
        # the names come out whatever the verdict is.  A could-not-observe
        # that swallows the failing names is the silence rule broken where
        # it costs most: the run cannot be reproduced from the log.
        for nm in res["failed"] + res["errors"]:
            print("  named:", nm)
        if not res["failed"] and not res["errors"]:
            print("  named: none parsed")
        return 2
    _failed_names = res["failed"] + res["errors"]
    _flaked = [f for f in _failed_names if f in flaky]
    if _flaked:
        print("flaky this run (not counted): " + ", ".join(_flaked[:6]))
    new = [f for f in _failed_names if f not in known | flaky]
    # a scoped run cannot say a baseline entry is fixed: it did not run it
    fixed = [] if (shard or explicit) else [
        k for k in known if k not in set(res["failed"]) | set(res["errors"])]
    if "--accept" in sys.argv and not new:
        base["known_flaky"] = {k: base.get("known_flaky", {}).get(
            k, "failed on accepted head")
            for k in res["failed"] + res["errors"]}
        json.dump(base, open(BASE, "w"), indent=1, sort_keys=True)
        print("baseline updated:", len(base["known_flaky"]), "known")
    if not shard:
        # a shard holds part of the suite, so "not in this shard" is not
        # "passing now": that list is only honest over the whole selection
        for f in fixed:
            print("now passing (drop from baseline):", f)
    if new:
        print(f"REGRESSION, do not ship: {len(new)} not in the baseline")
        for f in new:
            print("  ", f)
        return 1
    print("gate clean: the suite ran to completion and nothing outside "
          "the baseline failed")
    return 0


def _head() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"],
                              cwd=BACKEND, capture_output=True,
                              text=True).stdout.strip()
    except Exception:
        return "unknown"


if __name__ == "__main__":
    sys.exit(main())
