"""Every process Solus runs, and a death that is said out loud (row 71).

A background command that died while the box was up used to say nothing: the
registry recorded it, the boot reconcile tidied the row, and the only way to
find out was to ask for its id. This is the watch that turns an ending into a
line he reads, and the listing behind /ps.

THE SHAPE IS PORTED, NOT INVENTED. NousResearch/hermes-agent keeps one
process registry with a per-process completion reason (exited|killed|lost), a
notice armed when a process ends, and an uptime written short
(terminal_backends/process_registry.py: ProcessSession.completion_reason,
mark_exited, arm_completion_notice, format_uptime_short). What is ours: the
registry itself is solus/bgjob.py's JSON file, the notice is a chat line
rather than a gateway event, and there is no PTY, no stdin, no handoff and no
checkpoint restore - a background command here has no terminal to write to.
"""
from __future__ import annotations

import time

from . import bgjob

#: how many rows /ps shows: the newest, because an old job is history
LIST_LIMIT = 20


def uptime_short(seconds) -> str:
    """3s, 2m 5s, 1h 2m - ported from hermes-agent's format_uptime_short."""
    try:
        s = max(0, int(seconds))
    except (TypeError, ValueError):
        return "0s"
    if s < 60:
        return f"{s}s"
    mins, secs = divmod(s, 60)
    if mins < 60:
        return f"{mins}m {secs}s"
    hours, mins = divmod(mins, 60)
    return f"{hours}h {mins}m"


def _ran_for(row: dict) -> str:
    """How long it ran, from its own start to its own end (never from now,
    which would make a job that ended an hour ago read as still counting)."""
    started = row.get("started")
    ended = row.get("ended")
    if not started:
        return ""
    try:
        stop = float(ended) if ended else time.time()
        return uptime_short(stop - float(started))
    except (TypeError, ValueError):
        return ""


def _cmd(row: dict, width: int = 60) -> str:
    cmd = " ".join(str(row.get("command") or "").split())
    return cmd[: width - 3] + "..." if len(cmd) > width else cmd


def observe(data_dir: str, baseline: bool = False) -> list:
    """The jobs that have stopped running since the last look, once each.

    `baseline=True` records what is already over without returning it: the
    first pass after a start must not announce every job the box ever ran.
    A job he stopped is recorded and NOT returned - he knows, he did it.
    """
    out = []
    for row in bgjob.overview(data_dir, limit=200):
        # A JOB BEING STOPPED HAS NOT ENDED (12-20, review). This used to fall
        # through to mark_ended, which has no reason for "killing" and would
        # write "lost" - a job he stopped reported as a lost one, and the same
        # death announced back at him.
        if row.get("status") in ("running", "starting", "stopping"):
            continue
        if row.get("ended"):
            continue
        jid = str(row.get("id") or "")
        if not jid:
            continue
        reason = str(row.get("reason") or "exited")
        marked = bgjob.mark_ended(data_dir, jid, reason,
                                  row.get("exit_code"))
        if not marked or baseline or reason == "killed":
            continue
        marked = bgjob.status(jid, data_dir=data_dir)
        marked["found"] = True
        out.append(marked)
    return out


def notice(row: dict) -> str:
    """One plain line for a job that ended: which one, how, and how long it
    ran. The last lines ride along, because the answer to "it died" is
    usually in them."""
    jid = row.get("id")
    state = row.get("status")
    ran = _ran_for(row)
    cmd = _cmd(row)
    if state == "not_started":
        # A JOB THAT NEVER RAN IS NOT ANNOUNCED AS ONE THAT RAN (main 12-19).
        # This line said "#id is not running any more" and "Ran for 2s" over
        # the bwrap line that says the sandbox refused the working folder -
        # an ending for a command that never started. The uptime is dropped
        # too: two seconds of nothing is not how long it ran.
        why = str(row.get("refusal") or "")
        what = ("the sandbox refused its working folder" if "chdir" in why
                else "the sandbox refused to set it up" if why
                else "the sandbox never reached the command")
        head = f"#{jid} did not start: {what}, so the command did not run."
        if why:
            head += f" The sandbox said: {why}"
    elif state == "stop_failed":
        # A STOP THAT DID NOT LAND IS NOT A DEATH (12-20, #271). It is said in
        # his words, with what is still running, rather than announced as an
        # ending he never asked about.
        left = row.get("stop_failed_left") or []
        head = (f"#{jid} could not be stopped"
                + (": still running " + ", ".join(str(p) for p in left) if left else "")
                + (". " + str(row.get("stop_failed_why") or "") if row.get("stop_failed_why") else "")
                + ".")
    elif state == "stopping":
        # NOT AN ENDING, SO NOT ANNOUNCED AS ONE (12-20, review). observe()
        # no longer returns these, and this branch is here so a caller that
        # hands notice() one anyway cannot read a job being killed as dead.
        head = (f"#{jid} was stopped and its sandbox is still shutting down, "
                "so it has not ended yet.")
    elif state in ("gone", "lost") or row.get("reason") == "lost":
        # NO CAUSE IS NAMED THAT WAS NOT CHECKED (12-17). Two things make a
        # job leave no status: the command ended its own shell before the
        # trailer that writes one (`...; exit 7` does exactly that), or the
        # box restarted. Both are said as possibilities, and neither is
        # claimed as the reason.
        head = (f"#{jid} is not running any more and left no exit status "
                "(the command may have ended its shell before the status was "
                "written, or the box may have restarted).")
    else:
        code = row.get("exit_code")
        why = bgjob.why_died(code)
        if why:
            head = f"#{jid} died: exit {code}, {why}."
        elif code == 0:
            head = f"#{jid} finished."
        elif code is None:
            # NO CODE IS NOT A FINISH (main 12-19). This branch read
            # `code in (0, None)` and said "finished." for both, so a job with
            # no status at all was announced as one that completed.
            head = (f"#{jid} is not running, and it left no exit status, so "
                    "I cannot say whether the command ran or how it ended.")
        else:
            head = f"#{jid} ended with exit {code}."
    bits = [head]
    code = row.get("exit_code")
    if (code is not None and state not in ("not_started", "stopping")
            and "exit" not in head):
        # THE STATUS IS PART OF THE ANSWER (#313): "finished" alone made the
        # owner ask what code it was, and the record held it all along.
        bits.append(f"Exit {code}.")
    if cmd:
        # "It ran" is not said about a command that never ran (main 12-19).
        bits.append(("The command was: " if state == "not_started"
                     else "It ran: ") + cmd)
    if ran and state != "not_started":
        bits.append(f"Ran for {ran}.")
    if row.get("capped"):
        # THE CAP IS SAID ON THIS PATH TOO (#313): render() has always said
        # it, this note did not, so a capped job's answer looked complete.
        bits.append(f"Its output hit the {bgjob.OUTPUT_CAP_MB} MB cap, so the "
                    "log stops there.")
    tail = [ln for ln in (row.get("tail") or []) if ln.strip()]
    if state == "not_started":
        # the refusal is already in the line above, word for word
        tail = [ln for ln in tail
                if ln.strip() != str(row.get("refusal") or "").strip()]
    if tail:
        shown = tail[-6:]
        bits.append("Last lines:\n" + "\n".join(shown))
        if len(tail) > len(shown) or int(row.get("bytes") or 0) > 65536:
            bits.append(bgjob.more_output_note(row, len(shown)))
    elif state != "not_started":
        # NO OUTPUT IS A FACT TO REPORT, NOT A SECTION TO LEAVE OUT (#313)
        bits.append(bgjob.no_output_note(row))
    return "\n".join(bits)


def summary(data_dir: str) -> str:
    """What is running and how the rest ended: the answer to /ps, from the
    registry rather than from memory of an id."""
    rows = bgjob.overview(data_dir, limit=LIST_LIMIT)
    if not rows:
        return "Nothing has been started in the background."
    live = [r for r in rows if r.get("status") in ("running", "starting")]
    going = [r for r in rows if r.get("status") == "stopping"]
    if live:
        head = f"{len(live)} running."
    elif going:
        # THE BOX IS NOT EMPTY WHILE SOMETHING IS SHUTTING DOWN (12-20,
        # review): this is the second /ps path and it had the same hole.
        head = "Nothing is running; %d still shutting down." % len(going)
    else:
        head = "Nothing is running."
    out = [head]
    for r in rows:
        state = r.get("status")
        cmd = _cmd(r, width=50)
        if state in ("running", "starting"):
            when = f"running for {_ran_for(r) or 'a moment'}"
        elif state == "stopped":
            when = "stopped by him"
        elif state == "stopping":
            # IT WAS STOPPED AND IS NOT GONE YET (12-20, review). The else
            # below said "gone without an exit status" while the command was
            # still running.
            when = "stopped, and its sandbox is still shutting down"
        elif state == "stop_failed":
            when = "could not be stopped; it may still be running"
        elif state == "finished":
            code = r.get("exit_code")
            why = bgjob.why_died(code)
            when = f"exit {code}" + (f" ({why})" if why else "")
        elif state == "not_started":
            when = "did not start"
        else:
            when = "gone without an exit status"
        out.append(f"#{r.get('id')} {when}: {cmd}" if cmd
                   else f"#{r.get('id')} {when}")
    return "\n".join(out)
