"""What the service manager recorded about the process that ended last, and
what the box's own record says when there is no service manager.

A SIGBUS kills the process outright: no exception, no traceback, no crash
note. The next boot then had only the absence of a note to reason from, and
it read that absence as "the host took me down" - a cause it had never
established, told to the owner while systemd was recording a core dump and
the app logged crashed: false (main 12-17).

systemd keeps the last main process's exit in three fields: Result,
ExecMainCode and ExecMainStatus. They describe the last main process to exit
and keep that value until the next one exits, which is exactly what a boot
wants. The service user can read them as itself (`systemctl show solus -p
Result ...`); the journal is closed to that user, so nothing here reads the
journal.

Nothing in this module raises, and an unreadable record is a real answer:
the caller says it could not find out, and does not guess.

THE BOX'S OWN RECORD COMES FIRST (issue #297, 12-20). The service manager is
not everywhere: on a Termux install `systemctl` is absent, so every restart
said "I could not find out why" while the boot line one line above it read
`prev_exit: killed`. The box already knows the coarse answer without any
service manager - its own shutdown either ran (clean) or it did not (killed
from outside) - so `own_line` is the answer of record and the service
manager's record is the more specific one where it exists.
"""
from __future__ import annotations

import signal
import subprocess

#: the unit the deploy kit installs (deploy/, DEPLOY.md)
UNIT = "solus"

#: the three fields that describe the last main process's exit
FIELDS = ("Result", "ExecMainCode", "ExecMainStatus")

#: ExecMainCode as `systemctl show` prints it - the name, not the number,
#: with the numeric forms kept for a caller that reads the raw enum
CODES = {"0": "exited", "1": "killed", "2": "dumped",
         "exited": "exited", "killed": "killed", "dumped": "dumped"}

#: Results that mean something outside the process ended it
KILLS = ("signal", "core-dump", "oom-kill", "watchdog", "timeout")


def parse(text: str) -> dict:
    """The three fields out of `systemctl show` output. Never raises."""
    got = {}
    for line in str(text or "").splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() in FIELDS:
            got[key.strip()] = value.strip()
    return got


def read(unit: str = UNIT, timeout: float = 3.0) -> dict:
    """{ok, result, code, status, why}: what systemd recorded, or why not.

    ok False is an answer too - "this box did not tell me" - and the caller
    must not turn it into a cause."""
    out = {"ok": False, "result": "", "code": "", "status": None, "why": ""}
    cmd = ["systemctl", "show", unit]
    for field in FIELDS:
        cmd += ["-p", field]
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout,
                           text=True)
    except FileNotFoundError:
        out["why"] = "systemctl is not on this box"
        return out
    except subprocess.TimeoutExpired:
        out["why"] = f"systemctl did not answer in {timeout:g}s"
        return out
    except OSError as e:
        out["why"] = f"{type(e).__name__}: {e}"[:120]
        return out
    if p.returncode != 0:
        lines = (p.stderr or "").strip().splitlines()
        out["why"] = (lines[-1] if lines
                      else f"systemctl exited {p.returncode}")[:120]
        return out
    got = parse(p.stdout)
    if not got:
        out["why"] = "systemctl printed no unit record"
        return out
    out["ok"] = True
    out["result"] = got.get("Result", "")
    out["code"] = got.get("ExecMainCode", "")
    try:
        out["status"] = int(got.get("ExecMainStatus") or "")
    except ValueError:
        out["status"] = None
    return out


def signal_words(n) -> str:
    """"signal 7 (SIGBUS)", or the number alone when it has no name here."""
    if n is None:
        return "an unnamed signal"
    try:
        return f"signal {int(n)} ({signal.Signals(int(n)).name})"
    except (TypeError, ValueError, AttributeError):
        return f"signal {n}"


def cause(rec: dict | None) -> dict:
    """Which cause the record states; kind is "unknown" when it states none.

    {kind, signal, status, result, code, why}. The kinds are the ones the
    restart line can say without inventing anything: a crash that dumped
    core, a plain signal, a memory kill, the service manager's own watchdog
    or timeout, an exit the process chose on its own, and unknown."""
    out = {"kind": "unknown", "signal": None, "status": None,
           "result": "", "code": "", "why": ""}
    if not isinstance(rec, dict) or not rec.get("ok"):
        out["why"] = str((rec or {}).get("why") or "no unit record")[:120]
        return out
    result = str(rec.get("result") or "")
    code = str(rec.get("code") or "")
    status = rec.get("status")
    out.update(result=result, code=code, status=status)
    named = CODES.get(code, code)
    if named in ("killed", "dumped"):
        out["signal"] = status
    # Result first, then the code: an OOM kill is recorded as
    # Result=oom-kill with ExecMainCode=killed, and reading the code first
    # would call a memory kill "the operating system killed me with
    # signal 9" - true, and less than the record says.
    if result == "core-dump" or named == "dumped":
        out["kind"] = "core"
    elif result == "oom-kill":
        out["kind"] = "oom"
    elif result == "watchdog":
        out["kind"] = "watchdog"
    elif result == "timeout":
        out["kind"] = "timeout"
    elif result == "signal" or named == "killed":
        out["kind"] = "signal"
    elif result in ("exit-code", "success") or named == "exited":
        out["kind"] = "exit"
    return out


def line(rec: dict | None, restarts_in_hour: int = 0) -> str:
    """One sentence: what the record says happened, in plain words.

    It never says the host took him down unless the record says so, and when
    the record says nothing it says that instead of picking a cause."""
    c = cause(rec)
    kind = c["kind"]
    if kind == "core":
        said = ("I restarted because the operating system killed me: "
                f"{signal_words(c['signal'])} crashed me and the process "
                "dumped core. That is a fault in me or in this box, not in "
                "anything you asked for.")
    elif kind == "signal":
        said = ("I restarted because the operating system killed me with "
                f"{signal_words(c['signal'])}. Nothing you asked for caused "
                "it.")
    elif kind == "oom":
        said = ("I restarted because the box ran out of memory and the "
                "kernel killed me. Nothing you asked for caused it.")
    elif kind == "watchdog":
        said = ("I restarted because the service manager decided I had "
                "stopped answering and killed me.")
    elif kind == "timeout":
        said = ("I restarted because the service manager's timeout ran out "
                "and it killed me.")
    elif kind == "exit":
        # AN EXIT STATUS IS NOT A CAUSE (live 12-19). This said "the process
        # ended on its own", which the record does not say: systemd restarting
        # the service produces an exit status too, and on the box it was
        # systemd that stopped it. A recovery path that invents a cause is
        # worse than one that says what it cannot tell.
        said = ("I restarted after the process exited with status "
                f"{c['status']} without running my shutdown, so nothing was "
                "saved on the way out. The record shows the exit and not who "
                "asked for it: a service manager's stop produces a status "
                "too, so I cannot tell you whether it ended by itself.")
    else:
        said = ("I restarted without warning and I could not find out why: "
                "the service manager's record of the last exit was not "
                f"readable ({c['why']}). I am not going to guess at a cause.")
    if restarts_in_hour >= 3:
        said += (f" That is {restarts_in_hour} restarts in the last hour, "
                 "so something is wrong with me rather than with the box.")
    return said


def own_cause(prev_exit: str) -> str:
    """What the box's own record says happened: "killed", "clean" or "first".

    The boot line writes this before anything else runs (`prev_exit`), from two
    records the process itself keeps: the clean-exit flag in the store and the
    marker file the shutdown writes. It needs no service manager, which is the
    whole point of it (issue #297)."""
    got = str(prev_exit or "").strip().lower()
    return got if got in ("killed", "clean", "first") else "first"


def own_line(prev_exit: str, down_s: float | None = None,
             restarts_in_hour: int = 0) -> str:
    """The restart line built from the box's own record alone.

    Says only what that record establishes: a clean stop, or a process killed
    from outside (no shutdown ran). It never names a service manager, and it
    never claims a cause the record does not hold - the signal, the core dump
    and the memory kill are the service manager's to report, in `line`."""
    kind = own_cause(prev_exit)
    back = ""
    try:
        n = int(down_s) if down_s else 0
    except (TypeError, ValueError):
        n = 0
    if n > 0:
        back = f" I was answering again {n} seconds later."
    if kind == "clean":
        said = "I stopped cleanly and started again." + back
    elif kind == "killed":
        said = ("I restarted without warning because I was killed from "
                "outside: no shutdown ran, so anything in flight was lost."
                + back + " Nothing you asked for caused it.")
    else:
        # no previous pulse: there is no record of an end at all, and this is
        # the first boot that could have one
        said = "This is the first start I have a record of."
    if restarts_in_hour >= 3:
        said += (f" That is {restarts_in_hour} restarts in the last hour, "
                 "so something is wrong with me rather than with the box.")
    return said


def short_line(kind: str) -> str:
    """One clause for the "what was cut off" message: whose doing it was.

    The caller appends what was cut off, so this ends mid-sentence on
    purpose."""
    return {
        # the box's own record (issue #297): no service manager needed
        "killed": "I was killed from outside, not by you;",
        "clean": "I stopped cleanly and started again, not because of you;",
        "core": "The operating system killed me with a crash, not you;",
        "signal": "The operating system killed me, not you;",
        "oom": "The box ran out of memory and killed me, not you;",
        "watchdog": "The service manager killed me for not answering, "
                    "not you;",
        "timeout": "The service manager's timeout killed me, not you;",
        "exit": "I ended on my own without a shutdown, not you;",
    }.get(kind, "I could not read why I stopped, and I will not guess;")
