"""A command that takes minutes does not hold the turn.

The turn runs a command and waits; a long one either blocks him or dies at a
timeout. A background command is started detached instead:

  - IT SURVIVES THE TURN. It runs in its own session with its output going to
    a file, so the turn can end, another message can be answered, and the
    command keeps going.
  - THE SANDBOX RULES ARE THE TURN'S RULES. The argv is built by the same
    code the in-turn shell uses (stick/sandbox.py through shellrun.bwrap_argv),
    so it gets the same proven launcher, the same binds, the same scrubbed
    environment, the same rlimits and the same network rule - and the caller
    runs the same deny list and path check before starting it.
  - THE OUTPUT IS BOUNDED. RLIMIT_FSIZE stops the log at OUTPUT_CAP; a
    command that tries to write past it is stopped by the kernel rather than
    filling the disk, and the status line says the cap was hit.
  - IT IS NOT AN ORPHAN. Every start is written to a registry in the data
    dir before the process is created, and the registry is reconciled at
    startup: a row whose process is gone is marked, so a box restart leaves
    no unaccounted CPU and no claim that something is still running.

The exit status is captured by the child itself (`; echo $? > exit-file`), so
it survives a restart of the app: the app is not the parent that reaps it.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import signal
import tempfile
import threading
import time

from . import dates, shellrun

OUTPUT_CAP_MB = 64
TAIL_LINES = 12
MARKER = "solus-bg-"
#: THE WRAPPER'S FIRST LINE, AND THE ONE PROOF THAT THE COMMAND WAS REACHED
#: (main 12-19). The shell prints this with the job's own token before it runs
#: anything, so a job's log that does not contain it is the log of a command
#: that never ran: the sandbox refused to set the job up and said so on the
#: same file ("bwrap: Can't chdir to ...: Permission denied" was the live
#: shape, and the job was reported finished). The absence is only evidence
#: for a row whose wrapper prints it, which is what the row's `start_mark`
#: flag records - a row started by an older build keeps the old reading.
START_MARK = "SOLUS-START:"
#: THE WRAPPER'S LAST LINE, AND THE RECORD OF HOW IT ENDED (main 12-18). It is
#: not output: every tail a person reads filters it out, and status() takes the
#: code out of it when the exit file could not be written. It used to ride into
#: the answer as if it were one of the command's own lines (#313).
EXIT_MARK = "SOLUS-EXIT:"


def _registry_path(data_dir: str) -> str:
    return os.path.join(str(data_dir), "bg_jobs.json")


def _log_line(data_dir: str, event: str, **fields) -> None:
    """One JSON line in data/log.jsonl, the same shape the agent and the store
    write.

    A COPY ON PURPOSE, the same choice store._log_line makes: this file has to
    be able to say something before an app exists, and a trace never breaks
    the thing it traces.
    """
    from .redact import scrub_log_obj
    path = os.path.join(str(data_dir), "log.jsonl")
    try:
        try:
            if os.path.getsize(path) > 4 * 1024 * 1024:
                os.replace(path, path + ".1")
        except OSError:
            pass
        body, _n = scrub_log_obj({"ts": time.time(), "event": event,
                                  **fields})
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(body)[:1400] + "\n")
    except OSError:
        pass


def _read_registry(data_dir: str) -> dict:
    """Every row on record, or {} when there is no registry to read.

    A RECORD THAT CANNOT BE READ IS NOT A RECORD THAT IS EMPTY (issue #236).
    This caught (OSError, ValueError) and returned {}, so a registry cut off
    mid-write was indistinguishable from a brand-new data dir: listing,
    status, reconcile and overview all answered "no jobs have ever run", with
    no exception, no trace line and no copy kept - and the next write replaced
    the only evidence of what had been there. A missing file is still a plain
    {} and says nothing: that is a fresh box, not a lost record.
    """
    path = _registry_path(data_dir)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        _keep_unreadable(data_dir, path, e)
        return {}
    if isinstance(data, dict):
        return data
    # valid JSON that is not a registry at all: the same answer, and the same
    # evidence kept, because a list of rows nobody can read is the same loss
    _keep_unreadable(data_dir, path, ValueError(
        "the registry holds a %s, not an object of rows"
        % type(data).__name__))
    return {}


def _keep_unreadable(data_dir: str, path: str, why) -> None:
    """Set an unreadable registry aside, and write the failure down.

    THE DAMAGED FILE IS KEPT, NOT OVERWRITTEN (issue #236). The store answers a
    torn database with a `.corrupt-<stamp>` copy, and a registry nobody can
    read is the same kind of thing: the only record of what this box had been
    doing. Renaming it also lets the next write start a fresh registry instead
    of erasing the bytes that would have explained the loss.
    """
    stamp = time.strftime("%Y%m%d-%H%M%S")
    aside = f"{path}.corrupt-{stamp}"
    n = 1
    while os.path.exists(aside):        # two in one second keep both
        n += 1
        aside = f"{path}.corrupt-{stamp}-{n}"
    try:
        os.replace(path, aside)
        kept = os.path.basename(aside)
    except OSError:
        kept = ""
    _log_line(data_dir, "bg_registry_unreadable",
              path=os.path.basename(path), kept=kept, err=str(why)[:160])


#: one writer at a time: the process watch loop writes the registry while a
#: turn can start or stop a job, and a read-modify-write is not atomic
_REG_LOCK = threading.Lock()


def _write_registry(data_dir: str, rows: dict) -> None:
    """Write the whole registry, under a unique temporary name.

    A FIXED TEMPORARY NAME IS A RACE, NOT A GUARD (12-17): the watcher
    (stick/procs.py) writes this file on its own clock, so `path + ".tmp"`
    would let the watcher and a turn's start/stop write into one file and one
    of the two renames would find nothing there.
    """
    path = _registry_path(data_dir)
    try:
        fd, tmp = tempfile.mkstemp(prefix=".bg_jobs-", dir=str(data_dir))
    except OSError:
        return
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(rows, f)
        os.replace(tmp, path)
    except OSError:
        pass
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


#: WHO FINISHES THE TASK ROW OF A JOB THIS FILE STOPS (issue #235).
#:
#: A detached job outlives the worker that started it - that is what detached
#: means - so the sweep in stop_all() over live workers never saw its row: the
#: job was killed, the registry said "stopped", and the task still read running
#: with result None, a task the app would show as never moving. The finish
#: belongs where both stop paths meet, which is stop_many(); this file has no
#: store and must not grow one, so the app that owns the store registers the one
#: function that can finish a row, and stop() calls it for every job it actually
#: stopped. Keyed by data dir because one process can hold more than one app
#: (the tests do), and a closer must never finish a row in another app's store.
_CLOSERS: dict = {}


def set_task_closer(data_dir: str, fn) -> None:
    """Register who finishes the task row of a job stopped in this data dir."""
    _CLOSERS[os.path.realpath(str(data_dir))] = fn


def _close_stopped(data_dir: str, row: dict) -> None:
    """Tell whoever owns the store that this job is over.

    A stop reports how much it stopped; a closer that raises must not turn
    that answer into an exception.
    """
    fn = _CLOSERS.get(os.path.realpath(str(data_dir)))
    if fn is None:
        return
    try:
        fn(dict(row))
    except Exception:               # noqa: BLE001 - a closer never blocks a stop
        pass


def _log_dir(data_dir: str) -> str:
    d = os.path.join(str(data_dir), "bg")
    os.makedirs(d, exist_ok=True)
    return d


def _state(pid: int) -> bytes:
    """The process's state letter from /proc/<pid>/stat, or b"" if it is gone.

    Read for the zombie question only: a `Z` process holds no namespaces and
    has no command line to read, so it is neither a job nor a carrier.
    """
    try:
        with open(f"/proc/{int(pid)}/stat", "rb") as f:
            said = f.read()
    except (OSError, ValueError):
        return b""
    close = said.rfind(b")")
    if close < 0:
        return b""
    rest = said[close + 1:].split()
    return rest[0] if rest else b""


#: what can continue an id, so a token that is a prefix of a longer token is
#: not mistaken for it
_ID_CHARS = frozenset(b"0123456789abcdefghijklmnopqrstuvwxyz"
                      b"ABCDEFGHIJKLMNOPQRSTUVWXYZ_-")


def _stat_fields(pid: int):
    """(state, ppid, pgrp, sid, starttime) from /proc/<pid>/stat, or None.

    ONE READ, BECAUSE THESE FACTS GO TOGETHER (12-20, #271 design). A pid on
    its own is not an identity: it is reused. The kernel's start time (field
    22) is, so a pid and its start time are read in the same breath and
    compared together everywhere - see _is_job.
    """
    try:
        with open(f"/proc/{int(pid)}/stat", "rb") as f:
            said = f.read()
    except (OSError, ValueError):
        return None
    close = said.rfind(b")")
    if close < 0:
        return None
    rest = said[close + 1:].split()
    if len(rest) < 20:
        return None
    try:
        return (rest[0], int(rest[1]), int(rest[2]), int(rest[3]),
                int(rest[19]))
    except (IndexError, ValueError):
        return None


def _is_job(pid: int, starttime: int) -> bool:
    """Is this still the process we started, and not a reused pid?

    THE PID AND ITS START TIME, TOGETHER (12-20, #271 design). The pid alone
    is a number the kernel hands out again; the pair is an identity, and it is
    the only thing here that survives our not being the parent any more. A
    zombie is not the job either: it holds nothing and cannot be signalled.
    """
    got = _stat_fields(pid)
    if not got:
        return False
    state, _ppid, _pgrp, _sid, started = got
    return state != b"Z" and int(started) == int(starttime)


def _sessions_of(pid: int, log_path: str = "",
                 timeout: float = 2.0) -> tuple:
    """The sessions the job's own processes are in, recorded at spawn.

    THE SESSION THAT HOLDS THE COMMAND IS NOT THE ONE WE RECORDED (12-20,
    #271 design). bwrap is started with --new-session, and the init it
    re-execs inside the sandbox calls setsid again, so the command lives in a
    session of its own: measured, the tracked pid 1012 is session 1012 and the
    command is 1035 in session 1021, a child of 1012. That child is only
    findable while 1012 is alive - once it dies the child is reparented to
    init and the tree is gone - so it is recorded now, not looked for later.

    Each session is recorded with the start time of the process that leads it,
    so a session id reused later fails the same test a pid does.
    """
    found = {}
    deadline = time.monotonic() + max(0.0, float(timeout))
    started = False
    while True:
        mine = {int(pid)}
        changed = True
        while changed:
            changed = False
            for name in os.listdir("/proc"):
                if not name.isdigit():
                    continue
                got = _stat_fields(int(name))
                if not got:
                    continue
                _state, ppid, _pgrp, _sid, _began = got
                if ppid in mine and int(name) not in mine:
                    mine.add(int(name))
                    changed = True
        for one in mine:
            got = _stat_fields(one)
            if not got:
                continue
            # NOT `started`: that name is the completeness flag below, and
            # rebinding it here made the function return a process start time
            # where a boolean belongs - so the flag read as complete on every
            # row and the start-mark check never ran (review of #326).
            _state, _ppid, _pgrp, one_sid, one_started = got
            if one_sid and one_sid != one:
                continue          # not a session leader; its leader is in mine
            found[int(one_sid)] = int(one_started)
        # COMPLETE IS A POSITIVE SIGNAL, NOT A TIMER (12-20, #271 amendment).
        # The wrapper prints its start mark before it runs the command, so
        # once that mark is in the log the command's process exists and its
        # session is discoverable. A budget that simply expires cannot tell
        # "there is only one session" from "the second one has not forked
        # yet", and a row that cannot say which it is reads as complete.
        if log_path and not started:
            try:
                with open(log_path, "rb") as f:
                    started = START_MARK.encode() in f.read(4096)
            except OSError:
                started = False
        if started and len(found) > 1:
            return ([{"sid": sid, "leader_starttime": when}
                     for sid, when in sorted(found.items())], True)
        if time.monotonic() >= deadline:
            break
        time.sleep(0.02)
    return ([{"sid": sid, "leader_starttime": when}
             for sid, when in sorted(found.items())], started)


def _session_alive(session: int, since: int) -> bool:
    """Is any live process in this session, created at or after `since`?

    THE SESSION AND ITS START TIME (12-20, #271 design). A session id can be
    reused exactly like a pid, so a session counts as the job's only when a
    process in it was created no earlier than the job's own session leader.
    """
    try:
        names = os.listdir("/proc")
    except OSError:
        return False
    for name in names:
        if not name.isdigit():
            continue
        got = _stat_fields(int(name))
        if not got:
            continue
        state, _ppid, _pgrp, psid, started = got
        if state == b"Z":
            continue
        if int(psid) != int(session):
            continue
        if int(started) >= int(since):
            return True
    return False


def _own_pids(row: dict) -> list:
    """Every live pid in the sessions this job's row recorded at spawn.

    THE SESSION AND ITS START TIME, ASKING THE KERNEL (12-21, #466). The
    recorded sessions are the job's identity, and a session id is reused like
    a pid, so a process counts as the job's only when it was created no
    earlier than the recorded leader's own start time - the same test
    _session_alive makes, asked once for every pid because the stop needs the
    list rather than the yes or no.
    """
    wanted = {}
    for one in row.get("sessions") or []:
        try:
            sid = int(one.get("sid") or 0)
            since = int(one.get("leader_starttime") or 0)
        except (TypeError, ValueError):
            continue
        if not sid:
            continue
        # A SESSION ID IS REUSED LIKE A PID, AND A FALSE MATCH WOULD SIGNAL A
        # STRANGER (12-21, review of #466). The start-time test below excludes
        # processes that predate the job; it does not exclude a session id the
        # kernel handed out again later, and this function feeds a sweep that
        # KILLS what it finds. While a session has members its id is held by
        # the kernel and cannot be handed out again, so a live /proc/<sid>
        # whose start time is not the recorded one means the id was reused
        # after this job's session ended: the session is dropped, not swept.
        # (A leader that has exited leaves no /proc entry and its id is still
        # held, which is the case this sweep exists for.)
        leader = _stat_fields(sid)
        if leader and int(leader[4]) != since:
            continue
        wanted[sid] = since
    if not wanted:
        return []
    found = []
    try:
        names = os.listdir("/proc")
    except OSError:
        return []
    for name in names:
        if not name.isdigit():
            continue
        got = _stat_fields(int(name))
        if not got:
            continue
        state, _ppid, _pgrp, psid, started = got
        if state == b"Z":
            continue
        since = wanted.get(int(psid))
        if since is None or int(started) < since:
            continue
        found.append(int(name))
    return found


def _own_groups(row: dict) -> list:
    """The process groups of the job's own processes, for a sweep by group.

    A CHILD THAT CARRIES NO TOKEN IS INVISIBLE TO _carriers (12-21, #466).
    The token rides in the command line of the shell that started the child,
    not in the child's own, so no scan for the token can see it - and the
    registered pid's group does not reach it either once the child has left
    that group (a daemon that calls setsid) or once the leader is gone. That
    is the case the old `os.killpg(pid, SIGKILL)` covered, and it is why the
    sweep is here rather than only the token scan.

    NOTHING OUTSIDE THE JOB CAN BE REACHED BY IT: a process group belongs to
    exactly one session, so a group that holds a process in a session this
    row recorded holds nothing outside that session - and a session is the
    job's only when its leader's start time matches. The groups are read from
    the live /proc rather than remembered, because a group is made after the
    row is written.
    """
    groups = []
    for pid in _own_pids(row):
        got = _stat_fields(pid)
        if not got:
            continue
        pgrp = int(got[2])
        if pgrp > 0 and pgrp not in groups:
            groups.append(pgrp)
    return groups


def _verify_gone(row: dict) -> str:
    """Did the job actually stop? "gone", "still there", or "could not verify".

    THE THREE ANSWERS, AND THE THIRD IS NOT "STOPPED" (12-20, #271 amendment).
    A row whose sessions were never settled cannot say the command is gone -
    it only knows the leader died - so it answers "could not verify", which
    resolves to a stop_failed with its reason rather than to a claim.
    """
    pid = int(row.get("pid") or 0)
    started = row.get("leader_starttime")
    if pid and started is not None and _is_job(pid, int(started)):
        return "still there"
    if not row.get("sessions_complete"):
        return "could not verify"
    for one in row.get("sessions") or []:
        try:
            sid = int(one.get("sid") or 0)
            since = int(one.get("leader_starttime") or 0)
        except (TypeError, ValueError):
            continue
        if sid and _session_alive(sid, since):
            return "still there"
    # A PROCESS THAT setsid'd AFTER WE LOOKED IS IN NO RECORDED SESSION (12-20,
    # review of #326). The token sweep would have found it; the sessions
    # cannot. Rather than call the job gone while something that may be it is
    # running, a live token carrier makes the answer "could not verify" - the
    # third answer, which resolves to stop_failed naming it. The token is not
    # the proof, but it is enough to stop us from claiming one.
    if _carriers(str(row.get("token") or "")):
        return "could not verify"
    return "gone"


def _cgroup_probe() -> tuple:
    """Can a per-job cgroup be made here? (usable, why not).

    THE PROBE DOES WHAT IT PROBES FOR (12-20, #271 amendment). os.access
    answers for the effective user rather than for whether mkdir will succeed,
    so a probe built on it and a create built on mkdir disagree exactly on the
    machines where it matters. This makes the directory it would make for a
    job, and removes it again.

    Measured on this box: cgroup v2 is mounted read-write at /sys/fs/cgroup,
    and the mkdir answers Permission denied - so this answers (False,
    "mkdir: Permission denied") and the session path is the one that runs.
    """
    root = "/sys/fs/cgroup"
    if not (os.path.isdir(root)
            and os.path.exists(os.path.join(root, "cgroup.controllers"))):
        return False, "no cgroup v2 tree"
    probe = os.path.join(root, "solus-probe-%d" % os.getpid())
    try:
        os.mkdir(probe)
    except OSError as e:
        return False, "%s: %s" % (type(e).__name__, e.strerror or e)
    try:
        os.rmdir(probe)
    except OSError:
        pass
    return True, ""


def _cgroup_usable() -> bool:
    """Whether a per-job cgroup can be made here. Kept for callers that only
    ask yes or no; the reason is in _cgroup_probe()."""
    return _cgroup_probe()[0]


def _carries(cmd: bytes, token: str) -> bool:
    """Does this command line carry this token - and not a longer one?

    A TOKEN IS A PREFIX OF ANOTHER TOKEN (main 12-20). new_id's last field is
    unpadded, so `solus-bg-...-45` is a strict prefix of `solus-bg-...-4567`,
    and both are ids a registry can hold. A plain substring test then says the
    second job's process is the first job's: measured, a process carrying only
    `solus-bg-1755000000-k1-4567` was returned by a search for
    `solus-bg-1755000000-k1-45`, so a stop of the first job signalled the
    second job's process group.

    The boundary is the character after the token. The token rides in the
    wrapper as a comment (`# solus-bg-...` then a newline), so its own next
    character is a newline; anything in the id alphabet means a longer token.
    A boundary rather than zero-padding, because it changes no id already in
    a registry on disk.
    """
    needle = token.encode()
    if not needle:
        return False
    start = 0
    while True:
        at = cmd.find(needle, start)
        if at < 0:
            return False
        end = at + len(needle)
        if end >= len(cmd) or cmd[end] not in _ID_CHARS:
            return True
        start = at + 1


def _alive(pid: int, token: str) -> bool:
    """Is this pid still the process we started? The token (our marker in the
    command line) is the proof: a recycled pid is not our job. The match is
    bounded, so a longer token does not stand in for this one."""
    try:
        with open(f"/proc/{int(pid)}/cmdline", "rb") as f:
            return _carries(f.read(), token)
    except (OSError, ValueError):
        return False


def _carriers(token: str) -> list:
    """Every live process whose command line carries this job's token.

    THE SANDBOX'S INIT IS IN A SESSION OF ITS OWN (12-20, #271). bwrap is
    started with --new-session, and the init it re-execs inside the sandbox
    calls setsid itself, so the process that actually runs the command sits in
    a session of its own: killing the registered pid's group left it running,
    reparented to init, with the command still going. Measured with a
    `sleep 30` job: the token was on 1417 before the stop and on 1418 and 1439
    after it, both in pgrp 1418, and the sleep ran to the end. The token is
    already in every one of those command lines - that is what _alive reads -
    so the same scan finds them all.
    """
    if not token:
        return []
    try:
        names = os.listdir("/proc")
    except OSError:
        return []
    found = []
    for name in names:
        if not name.isdigit():
            continue
        pid = int(name)
        if pid == os.getpid():
            continue
        # A ZOMBIE IS NOT A CARRIER (main 12-20, review). It holds no
        # namespaces and its command line is not worth trusting, so counting
        # it only lengthens the window in which a stop looks unfinished.
        if _state(pid) == b"Z":
            continue
        if _alive(pid, token):
            found.append(pid)
    return found


def _scan_tokens(tokens) -> dict:
    """One pass over /proc: for each token, the pids whose command line has it.

    The same scan _carriers does, for several jobs at once. A stop over ten
    jobs must not walk /proc ten times, and the retry below must not multiply
    that by the number of jobs.
    """
    want = [t for t in tokens if t]
    out: dict = {t: [] for t in want}
    if not want:
        return out
    try:
        names = os.listdir("/proc")
    except OSError:
        return out
    for name in names:
        if not name.isdigit():
            continue
        pid = int(name)
        if pid == os.getpid():
            continue
        if _state(pid) == b"Z":
            continue
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                cmd = f.read()
        except (OSError, ValueError):
            continue
        for token in want:
            if _carries(cmd, token):
                out[token].append(pid)
    return out


def _carriers_settled(tokens, tries: int = 2, gap: float = 0.05) -> dict:
    """_scan_tokens, taken again after a moment when a token looks absent.

    AN EMPTY COMMAND LINE IS NOT AN ABSENT PROCESS (12-20). A process that is
    mid-exec has an empty /proc/<pid>/cmdline for an instant - the launcher
    execs into bwrap, bwrap execs its init - so a stop that samples inside
    that window sees nothing alive and nothing carrying the token, signals
    nothing at all, and the job runs on to the end. That is the teardown that
    found a bwrap and a sleep still going after the stop, and the CI red where
    a job this stop killed read 'gone' (12-20, #305). The window is
    milliseconds, so a second look covers it, and the union of the scans is
    the answer: a pid seen once was there.
    """
    merged: dict = {}
    for attempt in range(max(1, tries)):
        for token, pids in _scan_tokens(tokens).items():
            seen = merged.setdefault(token, [])
            for pid in pids:
                if pid not in seen:
                    seen.append(pid)
        if attempt + 1 >= max(1, tries):
            break
        if all(merged.get(t) for t in tokens if t):
            break
        time.sleep(gap)
    return merged


def _head(path: str, limit: int = 4096) -> str:
    """The first bytes of a job's log: where the wrapper's start mark and the
    sandbox's own refusal are. The tail is the wrong end for both."""
    try:
        with open(path, "rb") as f:
            return f.read(limit).decode("utf-8", "replace")
    except OSError:
        return ""


def refusal_line(head: str) -> str:
    """The sandbox's own line, when that is why the command never ran.

    Only the launcher's own prefix counts: a command that prints a line
    beginning "bwrap:" after its start mark has started, and that case is
    decided by the mark, not by this text.
    """
    for ln in head.splitlines():
        ln = ln.strip()
        if ln.startswith("bwrap:"):
            return ln
    return ""


def _tail(path: str, lines: int = TAIL_LINES) -> tuple:
    """(last lines, total bytes, capped?, readable) without reading a huge
    file. `readable` is False when the file cannot be read back at all: a log
    that cannot be read and an empty log are different facts, and the note to
    the owner now says which one it is (#313)."""
    try:
        size = os.path.getsize(path)
    except OSError:
        return ([], 0, False, False)
    try:
        with open(path, "rb") as f:
            chunk = min(size, 65536)
            f.seek(max(0, size - chunk))
            raw = f.read().decode("utf-8", "replace")
    except OSError:
        return ([], size, False, False)
    text = raw.splitlines()[-lines:]
    capped = size >= OUTPUT_CAP_MB * 1024 * 1024
    return (text, size, capped, True)


def more_output_note(res: dict, shown: int) -> str:
    """Say that what is shown is the end of a longer log, with its size.

    A TAIL IS A TRUNCATION, AND IT WAS SILENT (#313, main 12-20). `_tail`
    reads the last 64 KB and the note shows the last few lines of that, so a
    command that printed a page and a command that printed four lines read
    the same.
    """
    size = int(res.get("bytes") or 0)
    return f"(the log is {size} bytes; those are the last {shown} lines)"


def no_output_note(res: dict) -> str:
    """What the record holds when there is nothing to show, said as such.

    #313: the answer to "run this and tell me what it says" was a paragraph
    about a missing exit status and no output at all, and nothing in it said
    whether the command printed nothing, the log could not be read back, or
    the output was dropped somewhere. Those are three different facts.
    """
    size = int(res.get("bytes") or 0)
    if not res.get("log_readable", True):
        return (f"Its log is {size} bytes and could not be read back, so the "
                "command's output is not in this answer.")
    if size:
        return (f"Its log is {size} bytes and holds no lines I can show, so "
                "the command's output is not in this answer.")
    return ("Its log is empty: the command wrote nothing before it ended, so "
            "there is no output to show.")


def start(command: str, *, data_dir: str, cwd: str, sandbox: bool = True,
          net: bool = False, require: bool = False, mem_mb: int = 2048,
          nproc: int = 512, landlock_allow=None,
          landlock_deny_network: bool = False, task=None) -> dict:
    """Start the command detached. Returns its record, or {"refused": ...}.

    A refusal is not a record: when require is set and this box cannot prove a
    sandbox, nothing is started and the dict carries the sentence to say
    instead. The caller must check for it before reading any field.

    The command string is the caller's, already checked against the deny list
    and the path rules; this function only decides HOW it runs.
    """
    import subprocess
    jid = new_id(command)
    token = MARKER + jid
    logs = _log_dir(data_dir)
    log_path = os.path.join(logs, f"{jid}.log")
    exit_path = os.path.join(logs, f"{jid}.exit")
    # the exit status is written by the child itself: the app may not be its
    # parent any more (a restart), so it cannot reap it
    # the token rides IN the command line as a comment: that is what
    # proves a pid is still ours after a restart, when the app is no longer
    # the parent and cannot reap or trust a recycled pid
    shell = shellrun.scrub_env().get("SHELL") or "/bin/sh"
    # ONE READ OF THE STATE, USED FOR BOTH DECISIONS (main 12-16).
    # bwrap_available() is itself sandbox_state() == "passed", so asking it and
    # then asking the state again produced two answers that could not differ,
    # and the branch written for the case where they did was dead code nobody
    # could reach without lying to one of them.
    _st = shellrun.sandbox_state()
    _proven = _st.get("state") == "passed"
    _ident = shellrun.shell_identity()
    _dropping = shellrun.drops(_ident)
    # THE CHILD SAYS HOW IT ENDED ON ITS OWN STDOUT (main 12-18). The last
    # line of the log is the record: the parent owns that file and it survives
    # a restart, and the token in the line is what proves it is ours.
    #
    # THE EXIT FILE IS WRITTEN ONLY WHEN THE CHILD CAN REACH IT (main 12-18):
    # after the drop the child is the shell user and the data folder is 0700
    # for the app, so that write can only fail - it left one "cannot create
    # ... .exit: Directory nonexistent" line at the top of every job's log,
    # which reads like a fault and is not one. On a box that runs the job as
    # the app user the file is still written, and status() prefers it.
    #
    # AN EDGE, NOT A BUG TO PATCH SILENTLY: a command that calls `exit`
    # itself ends the shell there, so neither the file nor the marker line
    # runs and the job reads "gone" with no exit code. The same is true of a
    # command killed by a signal. Nothing here can capture that from inside
    # the shell; the record is honest about it instead.
    wrapped = (f"# {token}\n"
               # THE FIRST THING THE SHELL DOES IS SAY IT IS RUNNING (main
               # 12-19). It is printed before the command, so its absence is
               # the product's own evidence that the shell was never reached -
               # bwrap refusing the working folder is what leaves a log with a
               # "bwrap:" line and nothing else. status() reads it and never
               # reports such a job as one that ended. It is filtered out of
               # the lines shown to him.
               f"printf '{START_MARK}%s\\n' \"$STICK_BG_ID\"\n"
               f"{command}\n"
               f"_solus_rc=$?\n"
               + ("" if _dropping else
                  f"printf '%s' \"$_solus_rc\" > "
                  f"{shlex.quote(exit_path)} 2>/dev/null\n")
               + "printf 'SOLUS-EXIT:%s:%s\\n' \"$STICK_BG_ID\" "
                 "\"$_solus_rc\"\n")
    argv = []
    _confined = False
    if sandbox and _proven:
        from . import landlock as _landlock
        try:
            # THE CHILD WRITES ITS OWN EXIT FILE, SO ITS FOLDER IS BOUND
            # (main 12-18). The wrapped command ends by writing $? into the
            # log folder, and the sandbox's only writable bind was the
            # workspace - so the printf failed with "Directory nonexistent",
            # no exit file was ever written, and status() read a missing file
            # as gone/lost for every job that ended. The log file looked fine
            # because the parent captures stdout into it.
            # THE LOG FOLDER IS ONLY BOUND WHEN THE CHILD IS THE APP USER
            # (main 12-18). After the drop the child is the shell user, and
            # the data folder is 0700 for the app user alone: bwrap cannot
            # even stat the bind ("Can't find source path ... Permission
            # denied") and the job died on it. The exit status travels on the
            # log's last line instead, so nothing is lost by leaving it out.
            _extra = [] if _dropping else [logs]
            # THE JOB ASKS THE PROBE THE SAME QUESTION THE TURN DOES (main
            # 12-18). This host will not mount a private /proc ("bwrap: Can't
            # mount proc on /newroot/proc: Operation not permitted"), and the
            # in-turn path passes the probe's finding through as proc=False.
            # A job that asked for one anyway died on the mount, which is the
            # same shape as the capability refusal: a job path that never
            # learned what the turn path knew.
            _bwrap = shellrun.bwrap_argv(wrapped, cwd, shell, net,
                                         data_dir=data_dir, extra_rw=_extra,
                                         proc=not bool(_st.get("no_proc")))
        except _landlock.UnsafeWorkspace as e:
            # A FOLDER THAT COVERS THE STORE IS REFUSED, NOT BOUND (12-17).
            # bwrap binds whatever it is handed, and a job outlives the turn,
            # so the sentence is the whole answer here.
            return {"refused": str(e)}
        if _bwrap:
            # A JOB GETS THE SAME PREFIX A COMMAND GETS (main 12-18). The unit
            # carries CAP_SETUID and CAP_SETGID so the shell can change to the
            # shell user, and bwrap refuses to start when the process that
            # execs it holds capabilities ("bwrap: Unexpected capabilities but
            # not setuid, old file caps config?"). A command in a turn is
            # launched through shellrun._exec_prefix and works; a job built its
            # argv here and exec'd bwrap itself, so on the live box every job
            # died on its first line while the in-turn shell ran fine. Same
            # prefix, same reason: use the caps for the uid change, clear them,
            # then exec bwrap - so the job also runs as the shell user rather
            # than keeping the identity that holds the keys.
            argv = shellrun._exec_prefix(_ident) + _bwrap
            # a budget of its own, not a share of the user's (12-23): see
            # shellrun.own_process_budget
            argv, nproc = shellrun.own_process_budget(
                argv, str(shellrun.sandbox_state().get("launcher") or ""),
                nproc)
            _confined = True
    _rung = "bwrap" if _confined else ""
    if not argv and sandbox:
        # THE LADDER, FOR A JOB TOO (12-19). A job runs the same shell the turn
        # does, so a box whose bwrap cannot prove itself gets landlock or
        # firejail here, and a box with none of the three does not start the
        # job at all: a detached command outlives the turn and has no card to
        # approve, so it is the last place that may fail open.
        from . import confinement as _conf
        _pick = _conf.choose(shellrun.workspace_root(), data_dir,
                             allow_unconfined=not require)
        if _pick.get("rung") == _conf.UNCONFINED:
            # A JOB ON A BOX WITH NOTHING TO CONFINE IT (12-19): it runs, and
            # the record and the note say plainly that nothing confined it.
            argv = [shell, "-c", wrapped]
            _rung = _conf.UNCONFINED
        elif _pick.get("proven"):
            _rung = str(_pick.get("rung") or "")
            if _rung == "firejail":
                _extra = [] if _dropping else [logs]
                argv = shellrun._exec_prefix(_ident) + _conf.firejail_argv(
                    wrapped, cwd, shell, net=net,
                    launcher=str(_pick.get("launcher") or ""),
                    data_dir=data_dir, extra_rw=_extra)
            else:
                argv = [shell, "-c", wrapped]
        elif require:
            return {"refused": ("I didn't start that: this box runs commands "
                                "only inside the sandbox, and a background "
                                "job cannot be shown on a card first. "
                                + _cap(str(_pick.get("refusal") or ""))
                                + " Nothing was started.")}
        else:
            return {"refused": ("I didn't start that: "
                                + str(_pick.get("refusal") or ""))}
    if not argv:
        argv = [shell, "-c", wrapped]
    env = shellrun.scrub_env()
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    env["STICK_BG_ID"] = token
    env["HOME"] = os.path.abspath(cwd)
    rows = _read_registry(data_dir)
    # WHETHER IT IS CONFINED IS RECORDED, WITH THE REASON IF NOT (main 12-16).
    # This used to be the presence of bwrap in argv, and nothing was said at
    # all when it was false, so a job that ran with my own access read exactly
    # like one that did not. The state is asked once, here, because the box can
    # change between the job and the question about it.
    # THE WALL IS BUILT BEFORE THE REFUSAL IS DECIDED (12-19): a folder that
    # covers the app's own data folder makes the landlock rung unusable for
    # this job, so the rung has to be settled before "is anything confining
    # this job" is answered. With the box requiring confinement the rung goes
    # back to none and the refusal below is the answer; without it, the
    # honest last rung runs the job and the record says nothing confined it.
    _wall = None if _confined else (landlock_allow or None)
    if _rung == "landlock" and not _wall:
        from . import confinement as _conf2, landlock as _ll
        try:
            _wall = _conf2.landlock_rules(cwd, data_dir)
        except _ll.UnsafeWorkspace:
            _rung = "" if require else _conf2.UNCONFINED
            if _rung == _conf2.UNCONFINED:
                argv = [shell, "-c", wrapped]
    _raw = str(_st.get("reason") or "")
    _why = "" if _confined else (
        "off" if not sandbox else (_raw or shellrun.sandbox_kind()
                                   or "could_not_run"))
    if require and not (_confined or _rung):
        # SHELL_SANDBOX_REQUIRED HOLDS FOR A JOB TOO (main 12-16). The
        # parameter was taken and never read, so a setting he made refused a
        # command in the turn and let a background job run with my own access.
        # A job has no card to approve, so the refusal is the whole answer.
        return {"refused": ("I didn't start that: this box runs commands only "
                            "inside the sandbox, and a background job cannot "
                            "be shown on a card first. "
                            + _cap(_WHY_ONLY.get(
                                _why, _WHY_ONLY["could_not_run"]))
                            + ". Nothing was started.")}
    # A DETACHED JOB GETS THE WALL TOO (row 131, 12-17): it outlives the turn
    # and has no card, so a job that cannot be sandboxed is exactly the case a
    # filesystem wall exists for. The wall is recorded beside the sandbox flag
    # so the note can say which confinement the job had.
    rows[jid] = {"id": jid, "command": command, "cwd": os.path.abspath(cwd),
                 "log": log_path, "exit_file": exit_path,
                 # THE OWNER, SO THE ROW CAN CLOSE (live 12-19): a job with
                 # no owner left its task at running for minutes after the
                 # command had finished.
                 "task": int(task) if task else None,
                 "started": time.time(), "status": "starting",
                 "start_mark": True,
                 "token": token, "sandboxed": _confined,
                 # WHICH RUNG CONFINED IT (12-19): "sandboxed" means bwrap,
                 # "landlocked" means the wall, and "confinement" names the
                 # ladder's answer so a row never says "not sandboxed" about a
                 # job firejail is holding.
                 "confinement": _rung,
                 "landlocked": bool(_wall),
                 "sandbox_reason": _why}
    _write_registry(data_dir, rows)          # BEFORE the process exists
    # the limits the turn's commands get, plus the output cap. _limits
    # already starts a new session, so Popen must not also do it.
    pre = shellrun._limits(3600, mem_mb, OUTPUT_CAP_MB, nproc)
    if _wall:
        pre = shellrun._with_landlock(pre, _wall,
                                      deny_network=landlock_deny_network)
    with open(log_path, "ab") as out:
        p = subprocess.Popen(argv, env=env, cwd=cwd, stdout=out,
                             stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL,
                             preexec_fn=pre)
    # THE KERNEL'S IDENTITY, RECORDED AT SPAWN (12-20, #271 design). A pid is
    # reused; the pid with its start time is not. The sessions are recorded
    # now because the one holding the command is only findable while the
    # leader is alive, and the mechanism is recorded so a stop does not have
    # to ask the box again.
    _leader = _stat_fields(p.pid)
    _cgroup_ok, _cgroup_why = _cgroup_probe()
    _sessions = _sessions_of(p.pid, log_path)
    rows[jid].update(
        pid=p.pid, status="running",
        leader_starttime=(_leader[4] if _leader else None),
        leader_sid=(_leader[3] if _leader else None),
        leader_pgid=(_leader[2] if _leader else None),
        sessions=_sessions[0], sessions_complete=_sessions[1],
        mechanism="cgroup" if _cgroup_ok else "session",
        mechanism_reason=_cgroup_why)
    _write_registry(data_dir, rows)
    return dict(rows[jid])


def status(jid: str, *, data_dir: str) -> dict:
    """How is it going: whether it is running, whether it ever started, how
    it ended if it did, the exit status, the last lines."""
    rows = _read_registry(data_dir)
    row = rows.get(str(jid))
    if not row:
        return {"found": False}
    out = dict(row)
    out["found"] = True
    exit_code = None
    try:
        with open(row["exit_file"], encoding="utf-8") as f:
            exit_code = int((f.read() or "").strip() or -1)
    except (OSError, ValueError):
        exit_code = None
    lines, size, capped, readable = _tail(row.get("log") or "")
    if exit_code is None:
        # THE LAST LINE THE CHILD WROTE IS ITS STATUS (main 12-18). The exit
        # file sits in a folder the dropped child cannot write to, so the
        # wrapper also prints the code, with the job's own token in the line.
        want = str(row.get("token") or "")
        for ln in reversed(lines):
            if not ln.startswith(EXIT_MARK):
                continue
            bits = ln.split(":")
            if len(bits) >= 3 and bits[1] == want:
                try:
                    exit_code = int(bits[2])
                except ValueError:
                    exit_code = None
            break
    running = _alive(int(row.get("pid") or 0), row.get("token") or "")
    if exit_code is not None:
        running = False
    # DID THE COMMAND EVER RUN? (main 12-19). The wrapper's start mark is the
    # product's own answer, and its absence is what the log's bwrap line
    # already says: the sandbox refused to set the job up, so nothing was run
    # and no exit status will ever arrive. Without this, such a job read as
    # "not running any more, did not leave an exit status", the worker took
    # that as an ending, and the sentence it gave him was that the command had
    # completed. None means there is nothing to read (a row from a build
    # without the mark, or an empty log), and then nothing is claimed.
    started = None
    head = ""
    if row.get("start_mark"):
        head = _head(row.get("log") or "")
        if head.strip():
            started = (START_MARK + str(row.get("token") or "")) in head
    out["running"] = running
    out["exit_code"] = exit_code
    # the start mark is a record, not output: he reads the command's lines
    # THE EXIT MARKER IS A RECORD TOO (#313): it used to be shown to him as if
    # it were one of the command's own lines.
    out["tail"] = [ln for ln in lines
                   if not ln.startswith(START_MARK)
                   and not ln.startswith(EXIT_MARK)]
    out["bytes"] = size
    out["capped"] = capped
    out["log_readable"] = readable
    if started is False:
        out["refusal"] = refusal_line(head)
    # "GONE" AND "DIED" ARE NOT THE SAME THING (row 139, 12-18). When the
    # child could not create its exit file, the registry has no exit status -
    # exactly like a job that died without one - so the report used to say the
    # box may have restarted when in fact our own record was lost. The child
    # says so itself in its log, and that line is the difference.
    if exit_code is None:
        want = str(row.get("exit_file") or "")
        out["record_lost"] = bool(want) and any(
            "cannot create" in ln and want in ln for ln in lines)
    # ONE ORDERED DECISION, BECAUSE TWO RECORDS DISAGREED (main 12-17). The
    # registry says what happened to the job; the exit file says how the child
    # ended. A job the owner stopped writes an exit code on its way out, so the
    # exit file used to win and the answer read "Finished." with a signal's
    # exit status - telling him it finished when he stopped it. The precedence
    # is stated here and nowhere else: alive now, then stopped by the owner,
    # then never started, then gone without a status, then finished.
    #
    # A JOB THAT NEVER STARTED IS NOT A JOB THAT ENDED (main 12-19). "Not
    # running any more, and it did not leave an exit status" was read - by the
    # worker and so by him - as a job that had ended with its code missing,
    # and the sentence he got was that the command had completed. A job whose
    # start mark never reached its log never ran at all, and that is its own
    # state rather than a shade of gone. It sits above `gone` and above the
    # exit code because bwrap's own refusal can carry a status of its own, and
    # a refusal's status is not the command's.
    if running:
        out["status"] = "running"
    elif str(row.get("status") or "") == "stopped":
        out["status"] = "stopped"
    elif str(row.get("status") or "") == "stop_failed":
        out["status"] = "stop_failed"
    elif str(row.get("status") or "") == "stopping":
        # BEING KILLED IS NOT AN ENDING (main 12-20, review). A job whose
        # tracked pid is gone with a carrier still holding the sandbox is
        # neither stopped nor lost: the stop is in progress. Saying "gone"
        # here was the CI red (assert 'gone' == 'stopped'), and saying
        # "stopped" is #271's lie.
        out["status"] = "stopping"
    elif started is False:
        out["status"] = "not_started"
    elif exit_code is None:
        out["status"] = "gone"
    else:
        out["status"] = "finished"
    # WHY IT IS NOT RUNNING ANY MORE, IN ONE WORD (row 71, ported from
    # hermes-agent's completion_reason: exited|killed|lost). The status above
    # is what he reads; this is what the process watch keys on, so a death is
    # announced once and a stop he asked for is not announced back at him.
    out["reason"] = {"running": "", "stopped": "killed", "stopping": "killing",
                     "stop_failed": "failed", "gone": "lost",
                     "lost": "lost", "finished": "exited",
                     "not_started": "not_started"}.get(out["status"],
                                                        "exited")
    out["ended"] = float(row.get("ended") or 0)
    return out


def mark_ended(data_dir: str, jid: str, reason: str,
               exit_code=None) -> dict | None:
    """Record that this job is over, once, and return its row.

    FIRST OBSERVER WINS (ported from hermes-agent's ProcessSession.mark_exited
    and its "the first observer's result stands" rule): a raced watcher and
    reconcile cannot both claim the same death, so the same ending is never
    reported twice. None means somebody already recorded it.
    """
    with _REG_LOCK:
        rows = _read_registry(data_dir)
        row = rows.get(str(jid))
        if not row or row.get("ended"):
            return None
        row["ended"] = time.time()
        row["reason"] = reason
        if exit_code is not None:
            row["exit_code"] = exit_code
        if reason in ("exited", "killed"):
            row["status"] = "finished" if reason == "exited" else "stopped"
        elif reason == "not_started":
            row["status"] = "not_started"
        else:
            row["status"] = "lost"
        _write_registry(data_dir, rows)
        return dict(row)


def _signal(pid: int, sig) -> bool:
    """Signal the job's whole session, or the process when the group is gone.

    True when a signal was DELIVERED, False when there was nothing to signal
    or the kernel refused it. The stop path needs the difference: a job whose
    signal landed and whose processes are now gone is a job this stop
    stopped, and one nothing was delivered to is not (12-20).

    A DROPPED JOB IS ANOTHER USER (main 12-18). The app runs as the user that
    holds the keys; a sandboxed job runs as the shell user. kill(2) then
    answers EPERM and the job survives its own stop - measured on the live
    box: stop() returned stopped:false and every process was still alive
    after the grace. The unit holds CAP_SETUID and CAP_SETGID for the drop, so
    the signal is sent from a child that has changed to the shell user: the
    same uid as the target, so no CAP_KILL is needed (and CAP_KILL would let
    the app signal anything on the box).
    """
    for group in (True, False):
        try:
            if group:
                os.killpg(pid, sig)
            else:
                os.kill(pid, sig)
            return True
        except ProcessLookupError:
            continue
        except PermissionError:
            if _signal_as_shell(pid, sig, group):
                return True
            continue
        except OSError:
            continue
    return False


def _signal_group(pgid: int, sig) -> bool:
    """Signal one of the job's own process groups; True when delivered.

    The group rather than the pid, because the group is what holds a child
    that carries no token. Same uid drop as _signal: a job runs as the shell
    user, so a group kill from the app's uid answers EPERM and the sweep
    would report a signal it never delivered.
    """
    try:
        os.killpg(int(pgid), sig)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return _signal_as_shell(int(pgid), sig, True)
    except OSError:
        return False


def _signal_as_shell(pid: int, sig, group: bool) -> bool:
    """Send sig to the job's group (or pid) from the shell user's own uid.

    THE GROUP FIRST, BECAUSE A JOB SPAWNS CHILDREN (main 12-18): killing the
    bwrap pid alone leaves whatever it started running.
    """
    ident = shellrun.shell_identity()
    if not shellrun.drops(ident):
        return False
    target = f"-{pid}" if group else str(pid)
    argv = shellrun._exec_prefix(ident) + [
        "/bin/kill", "-" + signal.Signals(sig).name, "--", target]
    try:
        done = subprocess.run(argv, capture_output=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def stop_many(jids, *, data_dir: str, grace: float = 3.0) -> int:
    """Stop several jobs AT ONCE; return how many are confirmed gone.

    THE WAIT IS PARALLEL AND IT ENDS WHEN THE PROCESS DOES (12-18). stop() used
    to sleep the whole grace period after SIGTERM, and stop_all called it once
    per job in a loop, so /stop took three seconds per detached job - twelve
    seconds with four of them - and every job after the first kept running
    while the ones before it were being waited on. Measured before: 4 jobs,
    /stop answered at 12.01s, last process dead at 12.06s. The owner said stop;
    the work stops now, and the answer does not wait for a grace nobody needed.
    """
    rows = _read_registry(data_dir)
    targets: list = []
    for jid in jids:
        row = rows.get(str(jid))
        if not row:
            continue
        pid = int(row.get("pid") or 0)
        if not pid:
            continue
        targets.append((str(jid), pid, str(row.get("token") or "")))
    if not targets:
        return 0
    # WHAT WAS ALIVE WHEN THE STOP LANDED IS WHAT THIS CAN STOP: a job whose
    # process had already gone ended on its own, and counting it would inflate
    # the number he reads - the one lie an emergency stop may not tell.
    live = [(j, p, t) for j, p, t in targets if _alive(p, t)]
    # WHAT THIS STOP ACTUALLY SIGNALLED (12-20). `was_alive` is one sample of
    # /proc/<pid>/cmdline taken before any signal goes out, and that sample can
    # miss a process that is mid-exec: the tracked pid is bwrap, the launcher
    # execs into it, and for that instant its cmdline is empty. The sweep below
    # still finds the sandbox by token and kills it - so the job really was
    # stopped, while `was_alive` says this stop did nothing, the row is left
    # saying "running", and status() reads the killed job as 'gone'/'lost'.
    # That is the CI red `assert 'gone' == 'stopped'` (12-20, #305) and it is
    # the one sentence a stop may not get wrong. A delivered signal is the
    # record of what this stop did, so it is kept beside the sample.
    touched: set = set()
    for j, pid, _token in live:
        if _signal(pid, signal.SIGTERM):
            touched.add(j)
    deadline = time.monotonic() + max(0.0, float(grace))
    while time.monotonic() < deadline:
        if not any(_alive(pid, tok) for _, pid, tok in targets):
            break
        time.sleep(0.05)
    left = [(j, p, t) for j, p, t in live if _alive(p, t)]
    for j, pid, _token in left:
        if _signal(pid, signal.SIGKILL):
            touched.add(j)
    deadline = time.monotonic() + 1.0
    while left and time.monotonic() < deadline:
        left = [(j, p, t) for j, p, t in left if _alive(p, t)]
        if not left:
            break
        time.sleep(0.05)
    # THEN THE REST OF EACH SANDBOX (12-20, #271): the init bwrap re-execs
    # inside the sandbox has a session of its own (see _carriers), so the
    # registered pid's group is not the whole job. Killing only the registered
    # pid reported "stopped" while the command kept running to the end, which
    # is a stop that lies. Sweep by token, group first, and count a job as
    # gone only when nothing carries its token any more.
    # OVER targets, NOT live (main 12-20). live is the jobs whose tracked pid
    # was alive when the stop landed - and the case this sweep exists for is
    # the one where that pid is already gone and the sandbox is not. Sweeping
    # live left exactly that shape unswept: the stop looked done and the
    # original defect was still there.
    for sig, wait in ((signal.SIGTERM, 1.0), (signal.SIGKILL, 1.0)):
        carried = _carriers_settled([t for _j, _p, t in targets])
        strays = [(j, t) for j, _p, t in targets if carried.get(t)]
        # THE JOB'S OWN GROUPS, AS WELL AS ITS TOKEN (12-21, #466). The token
        # sweep cannot see a child of the command that carries no token, and
        # killing the registered pid's group does not reach it once it has
        # left that group or the leader is gone - so a stop could say stopped
        # while a process the job started was still running. The groups come
        # from the sessions recorded at spawn, which is the job's identity, so
        # this sweep reaches nothing that is not the job's.
        groups = [(j, _own_groups(rows.get(j) or {})) for j, _p, _t in targets]
        if not strays and not any(g for _j, g in groups):
            break
        for j, token in strays:
            for pid in carried.get(token) or []:
                if _signal(pid, sig):
                    touched.add(j)
        for j, pgs in groups:
            for pg in pgs:
                if _signal_group(pg, sig):
                    touched.add(j)
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            if (not any(_carriers(t) for _j, t in strays)
                    and not any(_own_groups(rows.get(j) or {})
                                for j, _p, _t in targets)):
                break
            time.sleep(0.05)
    # TWO ANSWERS, NOT ONE (main 12-20, review). `stopped` may not be said
    # over a sandbox that is still carrying the token - that is #271's lie -
    # and `gone` may not be said about a job somebody stopped, which is what
    # an unmarked row became (CI run 50556510148: assert 'gone' == 'stopped').
    # So a job whose tracked pid is dead and whose carriers are not is
    # stopped; one whose tracked pid is dead with a carrier still there is
    # being killed, and that is its own row state rather than either answer.
    gone = set()
    stopping = set()
    failed = {}
    was_alive = {j for j, _p, _t in live}
    _rows = _read_registry(data_dir)
    # ONE SETTLED SCAN FOR THE WHOLE STOP (12-20, review). The retry belongs to
    # the stop, not to each job: asking per job inside the loop below cost the
    # retry once per job (measured: 1 job 121ms, 5 jobs 317ms, 10 jobs 582ms,
    # with every job already finished). One scan answers for all of them.
    carried = _carriers_settled([t for _j, _p, t in targets])
    for j, p, t in targets:
        row = _rows.get(j) or {}
        verdict = _verify_gone(row)
        # THE KERNEL'S ANSWER, NOT THE PID'S (12-20, #271). A job is stopped
        # only when the recorded sessions hold nothing and the leader with its
        # start time is gone. A row whose sessions were never settled cannot
        # say that, and answers stop_failed with its reason instead of
        # claiming a stop it did not verify.
        # A JOB THAT HAD ALREADY ENDED IS NOT COUNTED (main 12-20). The
        # verdict says the sandbox is gone, which is true of a job that
        # finished on its own before the stop landed - counting it would
        # inflate the number he reads, the one lie an emergency stop may not
        # tell. Only a job this stop actually touched can be counted.
        # It participated if it was alive when the stop landed, if a signal
        # was delivered to it, or if its sandbox is still carrying something.
        # A job that finished on its own has none of those, and is not this
        # stop's to count.
        if (j not in was_alive and j not in touched
                and not carried.get(t)):
            continue
        if verdict == "gone":
            gone.add(j)
            continue
        if verdict == "could not verify":
            # TRY FIRST, THEN SAY BOTH FACTS (12-20, review of #326). The
            # signals below still run for this job; what failed is the
            # verification, not the attempt, and the sentence says so.
            # THE SENTENCE FOLLOWS THE BEHAVIOUR (12-20, review of #326). It
            # used to say "signalled it" for every unverified job, including
            # ones whose pid was already dead and which had nothing left to
            # signal - a report of an action not taken. It says what happened:
            # signalled, or nothing left to signal.
            failed[j] = ("signalled it, and could not verify the sandbox is "
                         "gone" if j in touched else
                         "nothing was left to signal, and could not verify "
                         "the sandbox is gone")
            continue
        alive_now = _alive(p, t)
        carriers = 0 if alive_now else len(carried.get(t) or [])
        # WHAT THE STOP SAW, AS A TRACE LINE (main 12-20). The stop path has
        # cost three nights of this, and the first question about any stop
        # that read wrong is "what did it see" - so the numbers are recorded
        # rather than reconstructed from a failure later. A trace only: it
        # reads, it writes one line to the log, it takes no lock, and it
        # changes no set.
        _log_line(data_dir, "bg_stop_saw", id=j,
                  was_alive=j in was_alive, alive_now=bool(alive_now),
                  carriers=carriers)
        if alive_now:
            continue
        if carriers:
            stopping.add(j)
        elif verdict == "still there":
            # THE KERNEL SAYS SOMETHING IS STILL THERE, SO THIS IS NOT A STOP
            # (12-21, #466). A job whose own sessions still hold a live
            # process after both sweeps used to be counted as stopped here
            # whenever a signal had been delivered and nothing carried the
            # token - which is the one lie an emergency stop may not tell, and
            # exactly the child that carries no token. It stays `stopping`,
            # which is what the row says about a job that was told to stop and
            # is not gone.
            stopping.add(j)
        elif j in was_alive or j in touched:
            # a job this stop signalled and whose processes are now gone is
            # stopped, whichever sample first saw it (12-20)
            gone.add(j)
    if gone or stopping or failed:
        with _REG_LOCK:
            rows = _read_registry(data_dir)
            for jid in gone:
                if jid in rows:
                    rows[jid]["status"] = "stopped"
            for jid in stopping:
                if jid in rows:
                    rows[jid]["status"] = "stopping"
            for jid, why in failed.items():
                if jid in rows:
                    # A TERMINAL STATE, NOT A RESTING ONE (12-20, #271). It
                    # says what could not be verified and what is still there,
                    # so the sentence he reads names the pid rather than
                    # leaving him with "stopping" for ever.
                    rows[jid]["status"] = "stop_failed"
                    rows[jid]["stop_failed_why"] = why
                    rows[jid]["stop_failed_left"] = _carriers(
                        str(rows[jid].get("token") or ""))
            _write_registry(data_dir, rows)
        # A JOB THAT STOPPED OWNS A ROW THAT IS OVER (issue #235). This is the
        # one place both stop paths pass through - stop_all()'s sweep and a
        # stop by id - so the row cannot be finished on one and left running
        # on the other. Only the jobs CONFIRMED gone are closed: a job whose
        # process outlived the grace was not stopped, and its row is not over.
        for jid in gone:
            _close_stopped(data_dir, rows.get(jid) or {})
    return len(gone)


def stop(jid: str, *, data_dir: str, grace: float = 3.0) -> dict:
    """Stop it and its children, and report how it ended.

    ``stopped`` is whether the process is confirmed gone, never whether a
    signal was sent: the count is the one thing an emergency stop may not
    overstate.
    """
    rows = _read_registry(data_dir)
    if str(jid) not in rows:
        return {"found": False}
    n = stop_many([jid], data_dir=data_dir, grace=grace)
    res = status(str(jid), data_dir=data_dir)
    if res.get("found"):
        res["stopped"] = bool(n)
    return res


def reconcile(data_dir: str) -> list:
    """At startup: a row that says "running" whose process is gone did not
    survive the box. Mark it, so nothing claims a job is still going and no
    orphan is left unaccounted for."""
    rows = _read_registry(data_dir)
    changed = []
    for jid, row in rows.items():
        if row.get("status") != "running":
            continue
        if _alive(int(row.get("pid") or 0), row.get("token") or ""):
            continue
        try:
            with open(row["exit_file"], encoding="utf-8") as f:
                code = int((f.read() or "").strip() or -1)
            row["status"] = "finished"
            row["exit_code"] = code
        except (OSError, ValueError):
            row["status"] = "lost"
        row["reconciled"] = time.time()
        changed.append(jid)
    if changed:
        _write_registry(data_dir, rows)
    return changed


def overview(data_dir: str, limit: int = 20) -> list:
    """Every job on record, newest first, each with the state status()
    computes. The state is NOT worked out again here: two records of what a
    job is doing is how a stopped job came to read as finished (12-17)."""
    rows = sorted(_read_registry(data_dir).values(),
                  key=lambda r: float(r.get("started") or 0), reverse=True)
    return [status(str(r.get("id") or ""), data_dir=data_dir)
            for r in rows[:limit]]


def render_list(rows: list) -> str:
    """What is running and what happened to the rest: one line a job, so the
    answer to "what is running" is the registry, not his memory of an id."""
    if not rows:
        return "Nothing has been started in the background."
    live = [r for r in rows if r.get("status") in ("running", "starting")]
    going = [r for r in rows if r.get("status") == "stopping"]
    if live:
        head = f"{len(live)} running."
    elif going:
        # SOMETHING IS STILL THERE, SO "NOTHING IS RUNNING" IS NOT TRUE
        # (12-20, review). A job being stopped has a sandbox still shutting
        # down; the listing says so instead of reporting an empty box.
        head = "Nothing is running; %d still shutting down." % len(going)
    else:
        head = "Nothing is running."
    out = [head]
    for r in rows:
        state = r.get("status")
        if state in ("running", "starting"):
            when = f"running for {_ago(r.get('started'))}"
        elif state == "stopped":
            when = "stopped by him"
        elif state == "stopping":
            # IT WAS STOPPED AND IS NOT GONE YET (12-20, review). This used to
            # fall through to "gone without an exit status" while the command
            # was still running.
            when = "stopped, and its sandbox is still shutting down"
        elif state == "stop_failed":
            when = "could not be stopped; it may still be running"
        elif state == "not_started":
            when = "did not start"
        elif r.get("exit_code") is not None:
            when = f"exit {r['exit_code']}"
        elif state in ("gone", "lost"):
            when = "gone without an exit status"
        else:
            # A JOB WITH NO EXIT CODE IS NEVER "FINISHED" (main 12-19). This
            # branch used to say "finished" for every state it did not know,
            # so a state with no status behind it read as a completed job in
            # the listing. Nothing here claims a finish that no exit code
            # supports.
            when = "not finished: no exit status"
        cmd = " ".join(str(r.get("command") or "").split())
        if len(cmd) > 60:
            cmd = cmd[:57] + "..."
        line = f"#{r.get('id')} {when}"
        out.append(f"{line}: {cmd}" if cmd else line)
    return "\n".join(out)


def listing(data_dir: str) -> list:
    return [dict(v) for v in _read_registry(data_dir).values()]


# ONE SENTENCE PER REASON, NOT ONE PER BUCKET (main 12-16). sandbox_kind()
# folds four probe outcomes into "ran", and the bucket's sentence claimed the
# sandbox started and did not hold the command. Two of those four mean the
# opposite - the boundary held and a write did not land - and one means it
# never started. On his box the verdict is probe_no_write, so the bucket
# sentence told him the sandbox leaked when nothing had measured a leak. The
# reasons are the ones doctor.py already names.
# THE REASON, ALONE, AND THE SENTENCE THAT USES IT (main 12-16). The clause is
# shared so the note and the refusal cannot drift: a refusal that reused the
# note's sentence told him the job "ran without the sandbox ... so this job did
# not run confined" and then that nothing was started, which contradicts
# itself. doctor.py already names these reasons; this is the same vocabulary
# with one clause each.
_WHY_ONLY = {
    "off": "the sandbox is off for this box",
    "launcher_missing": "there is no sandbox program on this box",
    "path_unavailable": "the sandbox program it was pointed at is not there",
    "platform_unsupported": "this platform has no sandbox for it to run in",
    "not_executable": "the sandbox program is there and cannot be run",
    "path_not_absolute": "the sandbox path it was given is not a full path",
    "probe_no_write": "the sandbox cannot write its own scratch folder inside "
                      "itself",
    "probe_workspace_unwritable": "your folder is not writable by the user a "
                                  "command runs as",
    "probe_no_proc_failed": "this host will not mount the /proc the sandbox "
                            "needs",
    "probe_leaked": "the sandbox started and did not hold the command",
    "probe_self_contradiction": "the sandbox's own test contradicted itself, "
                                "so nothing is known about confinement here",
    "probe_could_not_run": "the sandbox's own test could not run on this box, "
                           "so nothing is known about confinement here",
    "probe_timeout": "the sandbox did not answer in time",
    "probe_failed": "the sandbox could not be started",
    "probe_launcher_failed": "the sandbox cannot start on this host",
    # the bucket names still answer, for a stored value
    "missing": "there is no sandbox program on this box",
    "could_not_run": "the sandbox could not be shown to work on this box",
    "ran": "the sandbox's own test did not pass on this box",
}

# TWO CLAUSES ARE COMPLETE SENTENCES ON THEIR OWN (main 12-16). Appending
# ", so the command had my own access" to "so nothing is known about
# confinement here" asserts the access right after admitting the confinement is
# unknown: say what is known and stop.
_STANDS_ALONE = ("probe_self_contradiction", "probe_could_not_run")

# WHAT HELD A JOB WHEN BUBBLEWRAP DID NOT (12-19): the ladder's lower rungs,
# each with the one clause that is true of it. Neither claims the network:
# the landlock wall's TCP rule follows the caller's flag, and UDP it never
# covers.
_LOWER_RUNG = {
    "landlock": "there is no bubblewrap here, so a landlock wall held it to "
                "its own folder",
    "firejail": "there is no bubblewrap here, so firejail held it to its own "
                "folder",
}

_UNCONFINED = {
    k: (f"Ran without the sandbox: {v}." if k in _STANDS_ALONE
        else f"Ran without the sandbox: {v}, so the command had my own access.")
    for k, v in _WHY_ONLY.items()
}


def _cap(clause: str) -> str:
    """First letter up, the rest untouched.

    str.capitalize() lowercases everything after the first character, so the
    first clause that names a program or an env var would reach him mangled:
    "NIM" became "nim" in the gate's demo (main 12-16).
    """
    return clause[:1].upper() + clause[1:]


# WHY IT DIED, IN WORDS (row 71). The child writes the shell's status into
# the exit file, so a command the kernel killed reads as 137 and a command
# that was never there reads as 127: a number he cannot act on. The statuses
# that carry a reason get one sentence each, and a plain exit code keeps
# saying only its number.
_SIGNAL_WHY = {
    6: "it aborted (SIGABRT)",
    9: "killed outright (SIGKILL): the kernel or the sandbox's limit stopped "
       "it, usually memory",
    11: "it crashed (SIGSEGV)",
    15: "it was asked to stop (SIGTERM)",
    24: "it hit the sandbox's CPU limit (SIGXCPU)",
    25: "it hit the sandbox's file-size limit (SIGXFSZ)",
}
_CODE_WHY = {
    126: "it could not be executed",
    127: "the command was not found",
}


def why_died(exit_code) -> str:
    """Why the command stopped, from the status the shell wrote. Empty when
    the status says nothing more than itself."""
    if exit_code is None:
        return ""
    try:
        code = int(exit_code)
    except (TypeError, ValueError):
        return ""
    if code in _CODE_WHY:
        return _CODE_WHY[code]
    # a shell reports a signal as 128+n; a status read straight from a wait
    # is -n. Both are the same event and get the same sentence.
    if code > 128:
        return _SIGNAL_WHY.get(code - 128) or f"killed by signal {code - 128}"
    if code < 0:
        return _SIGNAL_WHY.get(-code) or f"killed by signal {-code}"
    return ""


def render(res: dict) -> str:
    """The plain line a person reads: is it running, what did it say last."""
    if not res.get("found"):
        return "There is no background command with that id."
    state = res.get("status")
    head = {"running": f"Still running (started {_ago(res.get('started'))}).",
            "finished": "Finished.",
            "gone": ("It is not running any more, and it could not write its "
                     "exit file - the shell said it could not create it - so "
                     "how it ended was not recorded."
                     if res.get("record_lost") else
                     "It is not running any more, and it did not leave an "
                     "exit status (the box may have restarted)."),
            "lost": "It is not running any more, and it did not leave an "
                    "exit status (the box may have restarted).",
            "stopped": "Stopped.",
            # BEING KILLED IS NOT AN ENDING (12-20, review). Every reader of
            # the state is part of adding one: this said nothing about a job
            # that was stopped and whose sandbox is still shutting down, so it
            # fell through to the sentences below and read as a job that never
            # finished.
            "stopping": ("Stopping: it was told to stop and its sandbox is "
                         "still shutting down."),
            # COULD NOT STOP IT, IN THOSE WORDS (12-20, #271). It names the
            # pids still running, because "I could not stop it" without them
            # leaves him with nothing to do about it.
            "stop_failed": ("I couldn't stop it: " + str(res.get("stop_failed_why") or "it did not go")
                            + (", and still running: "
                               + ", ".join(str(p) for p in (res.get("stop_failed_left") or []))
                               if res.get("stop_failed_left") else "") + ".")}.get(state)
    if head is None and state == "not_started":
        # THE SENTENCE FOR A JOB THAT NEVER RAN (main 12-19). "Not running any
        # more, and it did not leave an exit status" told the model the job
        # had ended and only the code was missing, so the sentence it wrote
        # for him was that the command had completed. This one says what the
        # log says: the sandbox refused, and nothing ran. The refusal is the
        # sandbox's own line, kept verbatim so it can be acted on.
        why = str(res.get("refusal") or "")
        what = ("the sandbox refused its working folder" if "chdir" in why
                else "the sandbox refused to set it up" if why
                else "the sandbox never reached the command")
        head = f"It never started: {what}, so the command did not run."
        if why:
            head += f" The sandbox said: {why}"
    if head is None:
        # NO STATE READS AS A FINISH BY DEFAULT (main 12-19). This map used to
        # fall back to "Finished." for a state it did not know, which is the
        # same defect one level down: a job nothing has proved ended read as
        # one that did.
        head = (f"It is not running, and its state ({state}) is not one I "
                "know, so I cannot say whether the command ran.")
    bits = [head]
    # A job that never started has no exit status of its own to report and
    # never got as far as running in (or outside) the sandbox, so neither
    # sentence belongs on it.
    if res.get("exit_code") is not None and state != "not_started":
        bits.append(f"Exit {res['exit_code']}.")
        # a stopped job is already explained by "Stopped."; anything else
        # that died carries the reason its status names
        why = why_died(res.get("exit_code")) if state != "stopped" else ""
        if why:
            bits.append(why[:1].upper() + why[1:] + ".")
    if state == "not_started":
        pass
    elif res.get("sandboxed"):
        bits.append("Ran inside the sandbox.")
    elif _LOWER_RUNG.get(str(res.get("confinement") or "")) and (
            res.get("confinement") != "landlock" or res.get("landlocked")):
        # A LOWER RUNG IS STILL THE SANDBOX (main 12-19). On a box with no
        # bubblewrap the ladder holds a job in the landlock wall (or
        # firejail), and the row records it - but this read only "sandboxed",
        # which means bwrap, so every such job told him it "had my own
        # access". That is false in the direction that sends him to fix a
        # box that is already confined, and his VPS may be exactly that box.
        bits.append("Ran inside the sandbox: "
                    + _LOWER_RUNG[str(res.get("confinement"))] + ".")
    else:
        # A JOB THAT RAN WITHOUT IT SAYS SO (main 12-16). Silence here read as
        # confinement, and the reasons are kept apart because they send him to
        # different places: no sandbox program, one that cannot start, one
        # that started and did not hold, and a box with the sandbox off.
        bits.append(_UNCONFINED.get(str(res.get("sandbox_reason") or ""),
                                    _UNCONFINED["could_not_run"]))
    if res.get("capped"):
        bits.append(f"Its output hit the {OUTPUT_CAP_MB} MB cap, so the log "
                    "stops there.")
    tail = res.get("tail") or []
    if state == "not_started":
        # the refusal is already in the line above, word for word
        tail = [ln for ln in tail
                if ln.strip() != str(res.get("refusal") or "").strip()]
    if tail:
        shown = tail[-TAIL_LINES:]
        bits.append("Last lines:\n" + "\n".join(shown))
        if len(tail) > len(shown) or int(res.get("bytes") or 0) > 65536:
            bits.append(more_output_note(res, len(shown)))
    elif state != "not_started":
        # NO OUTPUT IS A FACT TO REPORT, NOT A SECTION TO OMIT (#313)
        bits.append(no_output_note(res))
    return "\n".join(bits)


def _ago(ts) -> str:
    try:
        secs = max(0, int(time.time() - float(ts)))
    except (TypeError, ValueError):
        return "a moment ago"
    # ONE UNIT, THE ONE THAT FITS WHAT IS LEFT (main 12-16): the divisions
    # here printed "0h ago" for anything under the hour and a float like
    # "45.3s ago" under the minute. dates.dur never prints a zero count.
    return f"{dates.dur(secs)} ago"


# AN ID A CARD SCRUB CANNOT MANGLE (12-18). The old shape was three digit
# groups, 10-5-5, and the card scrub matches any 13-19 digit run with single
# spaces or hyphens between them - so about one id in ten came back to him as
# "started #[redacted]-80428", and command_status then answered "give the id
# of a background command". Measured on main 4eb2567b: 4 of 40 ids mangled.
# The k keeps every digit group under thirteen, so no run of digits in an id
# can be read as a card whatever the clock or the pid. The scrubber itself is
# untouched: a card in every format it caught before is still caught, which
# tests/test_a_job_id_cannot_be_read_as_a_card.py pins.
def new_id(command: str, at: int | None = None,
           pid: int | None = None) -> str:
    when = int(time.time()) if at is None else int(at)
    who = os.getpid() if pid is None else int(pid)
    return f"{when}-k{who}-{abs(hash(command)) % 100000}"


# ids started before 12-18 have no k. They are still in the registry on disk
# after an upgrade and have to stay addressable.
_SAFE_ID = re.compile(r"^[0-9]+-k?[0-9]+-[0-9]+$")


def is_id(value: str) -> bool:
    return bool(_SAFE_ID.match(str(value or "").strip()))
