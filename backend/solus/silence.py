"""Every way a run can end, and whether he hears about it.

An ask ends in a message. That is the rule this lane exists for, and the
only way to keep it is to walk the code rather than remember it: an
exception swallowed in a background path, a task that finishes with no
delivery, a schedule that stops, a worker that dies, a wait that expires.
Each of those is a place where something stops, and each has to be either
covered by something that speaks for it or named here as open.

The walker is deliberately narrow: it looks at the functions that end runs
(workers, deliveries, jobs, sweeps, schedules) and finds the end signals in
them - a task_finish, a job_delete, a giveup flag, a re-raise, a wait_for.
Every one of those is a candidate for silence, and the registry below says
what covers it. A new end signal that nobody has judged fails the test in
tests/test_silence_audit.py, so a silent path cannot ship by being
forgotten (main 12-16).
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

# the functions that end runs, jobs, schedules and waits
LIFECYCLE = frozenset({
    "_worker", "_worker_run", "_worker_subprocess", "_worker_tool_inner",
    "_speak_for_stopped_worker", "_deliver", "_deliver_inner",
    "_delivery_sweep", "_delivery_loop", "_handoff_result", "_job_run",
    "_backup_run", "_drill_run", "_silence_sweep", "_silence_loop",
    "_progress_nudge", "_milestone_close", "_milestone", "_turn_reaper_loop",
    "_safe_handle", "_schedule_loop", "_poll_loop", "_watch_action",
    "_queued_retry", "_arm_pending_drain", "_park", "_claim_guard",
    "_say_edit_end", "_forced_final", "_jobs_spec", "_plain_command_inner",
    "_stop_after_denials", "_close_children", "cancel_run",
    "stop_all", "subagent_cancel", "delegate", "_front_tool_inner",
    "_recover_rows", "_cover_from_rows",
})

END_KINDS = ("task_finish", "job_delete", "stop_flag", "raise", "wait_for",
             "bare_status")

#: a status that ENDS a task. A write that sets one of these straight onto the
#: row is an end signal whether or not it goes through task_finish - the gate
#: found one (a worker whose claim emptied, marked failed with a bare UPDATE)
#: that the five-mechanism walk could not see, and a walk that only knows the
#: funnel's own call sites cannot promise what it claims (main 12-16).
TERMINAL_STATUS = ("failed", "cancelled", "canceled", "done", "interrupted")


def _bare_status(node: ast.AST) -> str:
    """The terminal status an UPDATE tasks writes straight to the row."""
    if not isinstance(node, ast.Call):
        return ""
    attr = getattr(node.func, "attr", "")
    if attr not in ("execute", "executemany") or not node.args:
        return ""
    try:
        sql = ast.unparse(node.args[0])
    except Exception:            # noqa: BLE001 - an unparsed arg is no signal
        return ""
    if "UPDATE tasks" not in sql or "status" not in sql:
        return ""
    # WHAT IT WRITES, NOT WHAT IT MENTIONS: task_reopen names 'failed' and
    # 'cancelled' in its WHERE clause and writes 'running', so a search for
    # the word in the statement called a reopen an end (main 12-16).
    written = re.findall(r"status\s*=\s*'([A-Za-z_]+)'", sql)
    for word in written:
        if word in TERMINAL_STATUS:
            return word
    return ""


def _kind_of(node: ast.AST) -> str:
    if isinstance(node, ast.Call):
        f = node.func
        attr = getattr(f, "attr", getattr(f, "id", ""))
        if attr == "task_finish":
            return "task_finish"
        if attr == "job_delete":
            return "job_delete"
        if attr == "kv_set" and node.args:
            key = ast.unparse(node.args[0])
            if "giveup" in key or "stopped" in key:
                return "stop_flag"
        if attr == "wait_for":
            return "wait_for"
    if isinstance(node, ast.Raise):
        return "raise"
    return ""


def _status_of(node: ast.AST) -> str:
    """The status a task_finish writes, so the list says what ended."""
    if isinstance(node, ast.Call) and len(node.args) > 1:
        return ast.unparse(node.args[1])[:24]
    return ""


def find_ends(root: str | Path) -> list[dict]:
    """Every end signal in the lifecycle functions, in file order."""
    out = []
    for p in sorted(Path(root).glob("*.py")):
        try:
            tree = ast.parse(p.read_text(encoding="utf-8"))
        except SyntaxError:      # a broken file is another test's problem
            continue
        for fn in [n for n in ast.walk(tree)
                   if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
            # A BARE STATUS WRITE IS WALKED IN EVERY FUNCTION, not only the
            # lifecycle ones: the mechanism it bypasses is the funnel, so
            # limiting the search to functions already known to end tasks is
            # how the gate's bare UPDATE stayed invisible (main 12-16).
            seen = {}
            nodes = []
            for node in ast.walk(fn):
                if _bare_status(node):
                    nodes.append((node.lineno, "bare_status", node))
                    continue
                if fn.name not in LIFECYCLE:
                    continue
                kind = _kind_of(node)
                if kind:
                    nodes.append((node.lineno, kind, node))
            for lineno, kind, node in sorted(nodes, key=lambda r: r[0]):
                seen[kind] = seen.get(kind, 0) + 1
                out.append({
                    "file": p.name,
                    "func": fn.name,
                    "kind": kind,
                    "line": lineno,
                    "status": (_bare_status(node) or _status_of(node)),
                    "key": f"{p.name}:{fn.name}:{kind}:{seen[kind]}",
                })
    return out


def audit(root: str | Path) -> dict:
    """What the code does, against what has been judged."""
    found = find_ends(root)
    keys = {e["key"] for e in found}
    return {
        "found": found,
        "unregistered": [e for e in found if e["key"] not in REGISTRY],
        "stale": [k for k in REGISTRY if k not in keys],
        "covered": [k for k, v in REGISTRY.items()
                    if v["state"] == "covered"],
        "open": [(k, v["why"]) for k, v in REGISTRY.items()
                 if v["state"] == "open"],
    }

# ---- what has been judged, and what speaks for each end ----------------
# state "covered": something already says the thing he needs to hear, named
# here. state "open": nothing does yet, and the reason says what is
# missing. A key is file:function:kind:ordinal, so a line moving does not
# rot the entry but a new end signal does.
def _c(covers: str) -> dict:
    return {"state": "covered", "why": covers}


def _o(why: str) -> dict:
    return {"state": "open", "why": why}


REGISTRY = {
    # ---- the widened walk (main 12-16): bare status writes and the two
    # raises the five-mechanism pass could not judge -----------------------
    "store.py:tasks_interrupted:bare_status:1": _c(
        "_boot_recovery and _recover_rows call it, and both speak: the ask is "
        "named to him with a retry offer, or the task row is delivered with "
        "the line it holds"),
    "agent.py:_poll_loop:raise:3": _c(
        "the raise is the poll task's own death being handed up to the "
        "supervisor after solus/bgtasks retrieved it: the guard traces "
        "bg_task_failed with the coroutine and the error, and the supervisor "
        "counts the death, says the line once, retries with its ladder and "
        "gives up out loud - so a poller that dies is neither silent nor "
        "charged to whatever runs next"),
    "agent.py:_poll_loop:raise:2": _c(
        "PollStalled is raised on purpose for the supervisor: _check_poll_stall "
        "is what noticed the missing round-trip, and the supervisor says the "
        "poller stopped, restarts it, and gives up out loud after its ladder"),
    "agent.py:_deliver:raise:1": _c(
        "the raise is the delivery loop's own retry: both callers of _deliver "
        "catch it and speak - _delivery_loop_inner and _handoff_result each "
        "trace the failure and call _ack_after_failed_delivery, which puts "
        "back the start line the result's arrival dropped, so a send that "
        "raised never leaves him with neither the answer nor the line"),
    "agent.py:_worker_tool_inner:wait_for:1": _c(
        "the TimeoutError branch under it names the bound it hit and tells "
        "the worker to report what it did, so the step ends with a sentence "
        "rather than a silent stall; the run then ends through the normal "
        "seal and delivery, which is where he hears it"),
    "agent.py:_worker_tool_inner:raise:1": _c(
        "the CancelledError comes immediately after _stop_after_denials, which "
        "is the speaker: it says three refusals in a row ended the task and "
        "marks the row delivered before the raise unwinds the worker"),
    "migrations.py:_delivered:bare_status:1": _c(
        "a one-time backfill that marks rows already finished before this "
        "store existed as delivered; it ends nothing at run time, and the "
        "rows it touches were answered by the version that finished them"),
    "agent.py:_silence_sweep:task_finish:1": _c(
        "the same sweep speaks for the row in the next lines: the answer it "
        "holds, or 'finished without an answer' with the last step and a "
        "retry offer, or it resumes it from its checkpoint"),
    "agent.py:_silence_sweep:task_finish:2": _c(
        "the refusal branch speaks for the row in the same block: a "
        "checkpoint that does not check out ends the task failed with the "
        "refusal line, which is written to the record and said to him with "
        "the retry offer, and nothing is resumed from it"),
    "agent.py:subagent_cancel:task_finish:1": _c(
        "his own stop: the cancel returns the status to the caller that "
        "asked for it"),
    "agent.py:_park:task_finish:1": _c(
        "parking is his own command and the park reply names the task"),
    "agent.py:_plain_command_inner:task_finish:1": _c(
        "his stop command; the turn answers that the task stopped"),
    "agent.py:_close_children:task_finish:1": _c(
        "the terminate branch: _close_children returns a line per child and "
        "every caller appends it to the stop message it sends"),
    "goals.py:cancel_run:task_finish:1": _c(
        "no caller of cancel_run has a line to append to, so the child line "
        "is spoken there through the goal's own send funnel"),
    "agent.py:stop_all:task_finish:1": _c(
        "stop-all returns the count and both callers put it in the answer"),
    # THE STRAY-ROW SWEEP (F, 12-21). A row marked running with no live
    # worker behind it is finished cancelled here, not left for a boot that
    # may not come. It is counted in the same number and named in the same
    # "Stopped: ..." line as the live ones, so it speaks the same way.
    "agent.py:stop_all:task_finish:2": _c(
        "the stray-row sweep is counted in the same number and named in the "
        "same Stopped line the bare stop sends him"),
    "agent.py:_front_tool_inner:task_finish:1": _c(
        "the stop tool returns 'task N stopped' and the front turn says it"),
    "agent.py:_jobs_spec:job_delete:1": _c(
        "the nightly prune is not registered because nightly_hour is below "
        "zero: that is the setting he chose, so nothing is due"),
    "agent.py:delegate:task_finish:1": _c(
        "a file that could not be staged bounces: the turn answers with the "
        "bounce line instead of a task that never runs"),
    # THE SECOND WRITE ON THE SAME BOUNCE (12-19). The staging write above can
    # itself fail, and then this one writes the same finish again so the row
    # does not stay "running" for ever. It is the same end as :1 - nothing
    # extra is silenced by it - and the raise that follows is
    # agent.py:delegate:raise:1, whose covered reason is the bounce line the
    # front turn says. Judged covered rather than open: it is a retry of an end
    # that already speaks, not a new one that does not.
    "agent.py:delegate:task_finish:2": _c(
        "the retry of the staging write: same end as :1, and the raise after "
        "it reaches the front turn, which says the file could not be staged"),
    "agent.py:delegate:raise:1": _c(
        "same path: the raise reaches the front turn, which says the file "
        "could not be staged"),
    "agent.py:_say_edit_end:task_finish:1": _c(
        "it sends the ending as text in the next line and marks the row "
        "delivered"),
    "agent.py:_worker:wait_for:1": _c(
        "the TimeoutError branch builds the partial report and hands it off "
        "(src=cap)"),
    "agent.py:_worker:task_finish:1": _c(
        "same branch: the handoff carries 'hit the N-minute cap and was "
        "stopped. Ask me to retry with a narrower scope.'"),
    "agent.py:_worker:raise:1": _c(
        "a torn-down worker: _speak_for_stopped_worker speaks for it, and a "
        "row left running is spoken for by the silence sweep"),
    "agent.py:_worker_subprocess:wait_for:1": _c(
        "the child is killed, and the row check below it speaks through the "
        "same path a timeout uses"),
    "agent.py:_worker_run:task_finish:1": _c(
        "a worker that cannot identify the thing asks him for it and hands "
        "the question off (src=referent)"),
    "agent.py:_worker_run:wait_for:1": _c(
        "a stall sets force_reason='stall' and the forced final speaks"),
    "agent.py:_worker_run:raise:1": _c(
        "BudgetPaused: the daily cap notice went to him once when it "
        "tripped (_usage_notice)"),
    "agent.py:_worker_run:raise:2": _c(
        "AllProvidersDown after 40 waits reaches _worker's Exception "
        "handler, which calls _speak_for_stopped_worker"),
    "agent.py:_worker_run:raise:3": _c(
        "a cancel: the owner's own stop, or the sweep for a row left "
        "running"),
    "agent.py:_worker_run:task_finish:2": _c(
        "the same cap notice; the row is marked cancelled and the slot is "
        "released"),
    "agent.py:_worker_run:task_finish:3": _c(
        "the normal end: the delivery loop delivers the result"),
    "agent.py:_milestone:raise:1": _c(
        "the raise reaches the worker's end, which speaks through "
        "_speak_for_stopped_worker"),
    "agent.py:_milestone:raise:2": _c(
        "same path: a milestone that cannot be sent ends the run, and the "
        "run's end is spoken"),
    "agent.py:_forced_final:wait_for:1": _c(
        "the forced final falls back to the run's own stop reason, which is "
        "the sentence he reads"),
    "agent.py:_stop_after_denials:task_finish:1": _c(
        "the helper sends 'I stopped that task after three refusals in a "
        "row' and marks the row delivered"),
    "agent.py:_stop_after_denials:raise:1": _c(
        "the same line went out before the raise"),
    "agent.py:_speak_for_stopped_worker:task_finish:1": _c(
        "it hands the same line off as the message (say_as_is)"),
    "agent.py:_safe_handle:raise:1": _c(
        "shutdown or a kill: the pending message is kept and boot replay "
        "speaks for it"),
    "agent.py:_poll_loop:raise:1": _c(
        "the cancel branch: the loop is being torn down, and the supervisor "
        "above it restarts a death with backoff, says so once, and gives up "
        "after five with what to check (fixed this row: the loop used to "
        "swallow every failure and print it, so a dead poller looked idle)"),
}
