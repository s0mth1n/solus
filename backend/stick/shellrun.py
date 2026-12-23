"""Shell execution with isolation (sandbox launcher, argv and probe ported
from nanobot, MIT - see stick/sandbox.py; env stripping surveyed from Hermes
local.py).

- env: an allowlist, never the parent environment, so provider and bot
  keys are not in a command's reach.
- limits: rlimits (CPU, memory, file size, open files, processes) set in
  the child, new session so a timeout kills the whole process group.
- bubblewrap: when `bwrap` works on the host, the command sees a read-only
  system, a writable out dir and a private /tmp, and no network unless the
  command is a known network verb. Detected once, never required.
"""

from .words import words
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time

from . import mcpshape
from . import sandbox as _sandbox
# THE LADDER, NOT ONE BACKEND (12-19): bwrap, then landlock, then firejail,
# then a refusal. confinement imports this module lazily inside its proofs, so
# this is not a cycle.
from . import confinement as _conf
# the one exception a bind can be refused with, so the refusal is a type and
# not a substring: landlock imports nothing from this package, so this is not
# a cycle
from .landlock import UnsafeWorkspace as _UnsafeWorkspace

ENV_ALLOW = ("PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "TZ",
             "TMPDIR", "USER", "LOGNAME", "SHELL", "PYTHONIOENCODING",
             "VIRTUAL_ENV", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE",
             # the one folder he may work in: the worker's shell needs the
             # same setting the app has, or it falls back to the default and
             # refuses his real folder (main 12-12, FAIL 1)
             "STICK_WORKSPACE_ROOT",
             # A LEAKED SANDBOX HAS TO BE VISIBLE TO THE SUITE'S GUARD (12-20,
             # issue #255). tests/host_guard.py finds a process a test left
             # behind by reading this tag out of /proc/<pid>/environ, and this
             # allowlist was dropping it, so a sandboxed command that outlived
             # its test was invisible: the guard reported nothing, the process
             # kept its namespaces for the rest of the run, and a 20-minute
             # run could reach bwrap's own "Creating new namespace failed".
             # The allowlist exists to keep INFORMATION out of the sandbox, and
             # this carries none: it is one constant name whose value is a
             # random per-test string. If that value ever came from outside
             # instead of from the harness, it would stop being acceptable.
             "STICK_TEST_PROCESS_TAG")
_NET_VERBS = {"curl", "wget", "git", "pip", "pip3", "npm", "npx", "yarn",
              "pnpm", "ssh", "scp", "rsync", "apt", "apt-get", "ping",
              "nslookup", "dig", "uv", "cargo", "go", "gh"}
_NET_GIT = {"push", "pull", "fetch", "clone", "ls-remote", "submodule"}
_ENV_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
# $IFS is a word break the shell applies after tokenising, so `curl$IFS -s x` is
# two words and one command (12-17). Expanded before the split, not after.
_IFS_RE = re.compile(r"\$\{IFS\}|\$IFS")
# A redirection before the verb (`2>/dev/null curl`): the operator, and the
# target word when it is attached rather than separate.
_REDIRECT_TOKEN = re.compile(r"(?:\d+|&)?(?:>>|>&|>\||<>|<&|<<<|>|<)(\S*)")
def _segments(cmd: str) -> list[str]:
    """Split a command line at the separators the shell would act on.

    A QUOTED SEPARATOR IS DATA (12-17): `echo 'use; curl later'` is one command
    that prints a sentence, and splitting it at the semicolon made the second
    half read as a command named curl - a refusal of honest work, which is the
    direction that makes people route around a floor. Only an unquoted ; & | or
    newline ends a segment. Single quotes take no escapes; double quotes and
    $'...' take a backslash; a backslash outside quotes escapes the next
    character. An unclosed quote is left as one segment, since the parse table
    refuses that command before this matters.

    The split stays deliberately naive about substitutions: a `;` inside $( )
    or backticks does split, which can only add segments, and an added segment
    can only add a verb to classify. That is the fail-closed direction; a
    splitter that missed a real separator would be the other one.
    """
    out: list[str] = []
    buf: list[str] = []
    quote = ""
    i = 0
    while i < len(cmd):
        ch = cmd[i]
        if quote == "'":
            buf.append(ch)
            if ch == "'":
                quote = ""
            i += 1
            continue
        if quote in ('"', "ansi"):
            if ch == "\\" and i + 1 < len(cmd):
                buf.append(cmd[i:i + 2])
                i += 2
                continue
            buf.append(ch)
            if ch == ('"' if quote == '"' else "'"):
                quote = ""
            i += 1
            continue
        if ch == "\\" and i + 1 < len(cmd):
            buf.append(cmd[i:i + 2])
            i += 2
            continue
        if ch == "$" and i + 1 < len(cmd) and cmd[i + 1] == "'":
            quote = "ansi"
            buf.append("$'")
            i += 2
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch in ";&|\n":
            out.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    out.append("".join(buf))
    return [seg for seg in out if seg.strip()]


# Words that sit in command position without being the command: the shell runs
# the word after them (`then curl ...`, `do wget ...`).
_SHELL_KEYWORDS = frozenset({
    "if", "then", "else", "elif", "fi", "do", "done", "while", "until", "!",
})
# A COMMAND THAT CANNOT REACH THE NETWORK IS NOT A NETWORK COMMAND (12-17).
# The list above refuses a VERB, and `pip --version` needs nothing at all:
# gate 7 found it refused as a network command, which is the kind of false
# positive that makes the whole floor look unreliable. These flags print
# something and exit, and a bare invocation prints usage, so neither can open
# a socket. Everything else about the verb is unchanged - the refusal is still
# by name for a real invocation, and the wall is what catches the rest.
_PRINT_ONLY = {"--version", "-V", "--help", "-h", "-v", "help", "version"}


# GIT'S GLOBAL OPTIONS SIT BETWEEN THE VERB AND THE SUBCOMMAND (12-17), and
# the rule read positions instead of the subcommand: `git -C /repo pull` was
# not a network command, so a push with a path would have been allowed as one.
#
# TWO LISTS, BECAUSE THE ARGUMENT IS WHAT SWALLOWS THE SUBCOMMAND. An option
# that takes a following word eats it, so `git --shallow-file /tmp/x push`
# reads as `git <path>` unless the option is known to take the path; an option
# that takes no argument leaves the next word as the subcommand. Every entry
# here was checked against the real binary, and test_git_global_options.py
# walks both lists against git itself so a wrong side fails loudly. That test
# exists because this list is hand-written and git's option set drifts: the
# first version of it was missing --shallow-file, which git does take with a
# space, so a push could hide behind it.
_GIT_ARG_OPTS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace",
                 "--config-env", "--shallow-file", "--super-prefix"}
#: No argument: the next word is the subcommand. --exec-path belongs here
#: rather than above: `git --exec-path /tmp status` prints the exec path and
#: exits, it does not consume /tmp.
#: Git's own usage line is the source for this list, so it grows with git.
#: --no-advice and --no-lazy-fetch arrived after 2.34 and the CI runner's 2.56
#: names both; neither takes a following word (they are negations of the
#: advice and lazyFetch config, used as `git --no-advice status`).
_GIT_FLAGS = {"--version", "-v", "--help", "-h", "--html-path", "--man-path",
              "--info-path", "-p", "--paginate", "-P", "--no-pager",
              "--no-replace-objects", "--bare", "--literal-pathspecs",
              "--glob-pathspecs", "--icase-pathspecs", "--no-optional-locks",
              "--no-advice", "--no-lazy-fetch", "--exec-path"}


def _git_subcommand(args) -> str:
    """The subcommand of a git invocation, past its global options."""
    i = 0
    while i < len(args):
        tok = args[i]
        if tok in _GIT_ARG_OPTS:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        return tok
    return ""


def _prints_and_exits(args) -> bool:
    """True when this invocation only prints something and exits."""
    if not args:
        return True
    return all(a in _PRINT_ONLY for a in args)


def scrub_env(extra=()) -> dict:
    keep = set(ENV_ALLOW) | {x for x in extra if x}
    return {k: v for k, v in os.environ.items() if k in keep}


def wants_network(cmd: str) -> bool:
    """True when a command word is a known network tool. Everything else
    runs with the network unshared where bubblewrap is available.

    The work is _wants_network, which recurses into the code a carrier runs.
    """
    return _wants_network(cmd, 0)


# How many carrier hops to read. `sh -c sh -c 'curl ...'` is two; past the
# bound the command is refused rather than cleared, because code we stopped
# reading is code we cannot clear.
_MAX_CARRIER_DEPTH = 3


def _wants_network(cmd: str, depth: int) -> bool:
    """True when a command word is a known network tool. Everything else
    runs with the network unshared where bubblewrap is available.

    THIS IS THE FLOOR, NOT THE LAST LINE OF DEFENCE, and on some boxes it is
    the only line. It reads the words of a command, so anything that reaches
    the network without looking like a network command gets past it - a python
    one-liner opening a socket, a host built at run time, a git subcommand
    hidden behind an option this rule does not know.

    What catches what the words hide depends on which layer is up, and that is
    not the same question as which binary is installed: it is bubblewrap when
    the sandbox runs, and landlock's TCP rule only when it does not (the wall
    is the unconfined branch's, shellrun.py's `wall = None` above the run).
    Where neither is available the floor is the only layer, and these two
    shapes get through it today: `git -c x=1 push` until 12-17, and
    `git --shallow-file /tmp/x push` until the option list learned that git
    takes its argument with a space. That history is why the option lists are
    tested against the binary rather than trusted - a hand-written list of
    another program's flags is a list of the flags that existed when it was
    written.

    AND IT READ THE FIRST WORD UNTIL 12-17, which is a different way to be
    wrong: `nohup curl https://x` is a curl to the shell and was a nohup to
    this rule. The peel below is mcpshape's, and the spellings it was measured
    against are in test_the_wrapped_command_is_still_that_command.py.
    """
    for seg in _segments(_IFS_RE.sub(" ", cmd or "")):
        try:
            toks = shlex.split(seg)
        except ValueError:
            toks = seg.split()
        # ONLY A LEADING ENV ASSIGNMENT IS DROPPED (12-17): the old filter
        # dropped any token with an "=" in it, so `git -c user.name=x fetch`
        # lost the value, -c ate the subcommand, and a fetch read as a local
        # command.
        #
        # LEADING, AND ONLY LEADING. The first fix for that dropped every
        # token that looked like NAME=value wherever it sat, which ate the
        # ARGUMENT of `git -c a=b push`: -c then swallowed the subcommand and
        # a real push read as local. `git -c user.name=x push` survived only
        # because the dot makes it not look like an assignment, which is
        # exactly why the hole was invisible - the pair is pinned in
        # test_git_global_options.py so the next person sees both.
        while toks and _ENV_ASSIGN.match(toks[0]):
            toks = toks[1:]
        if not toks:
            continue
        # A REDIRECTION BEFORE THE VERB RUNS THE VERB (12-17): `2>/dev/null curl`
        # is a curl. The operator's target is the next word when it is not
        # attached to the operator itself.
        while toks:
            m = _REDIRECT_TOKEN.fullmatch(toks[0])
            if not m:
                break
            toks = toks[2:] if not m.group(1) else toks[1:]
        if not toks:
            continue
        # A SHELL KEYWORD OR AN OPENING BRACKET SITS IN COMMAND POSITION (12-17):
        # `if true; then curl ...` splits into a segment starting "then", and
        # `(curl ...)` into a word starting "(". The shell runs the word after
        # the keyword, so the peel starts there.
        while toks:
            head = toks[0]
            if head in _SHELL_KEYWORDS:
                toks = toks[1:]
                continue
            if head.startswith("$("):
                head = head[2:]
            elif head[:1] in ("(", "{", "`"):
                head = head.lstrip("({`")
            if head != toks[0]:
                toks = ([head] if head else []) + toks[1:]
                continue
            break
        if not toks:
            continue
        # THE WORD IS NOT THE FIRST TOKEN (12-17). The verb was read as toks[0],
        # so a wrapper in front of it made it invisible: `nohup curl https://x`,
        # `timeout 5 curl`, `env curl`, `command curl`, `sudo curl`,
        # `"nohup" curl`, `no\hup curl` and `curl$IFS -s ...` all read as a verb
        # named nohup / timeout / env / command / sudo and cleared. Measured
        # through unconfined.refusal with the setting on and no wall - the
        # branch where this floor is the only layer and landlock withholds no
        # network, which is the branch it exists for.
        #
        # The peel is mcpshape's, not a second copy of it: that module already
        # walks each wrapper's own option grammar (itself ported from Hermes,
        # hermes_cli/mcp_security.py) for the MCP spawn check.
        idx = mcpshape.command_after_wrappers(toks)
        if idx >= len(toks):
            continue
        verb = os.path.basename(toks[idx]).lower()
        rest = toks[idx + 1:]
        if verb == "git":
            sub = _git_subcommand(rest)
            if not sub or sub in _PRINT_ONLY:
                continue
            if sub in _NET_GIT:
                return True
        elif verb in _NET_VERBS:
            if _prints_and_exits(rest):
                continue
            return True
        # A CARRIER'S ARGUMENT IS CODE, NOT AN ARGUMENT (12-17): `sh -c 'curl
        # -s x'` runs curl, and reading the words of the command line sees a
        # shell and a string. Each payload is classified as a command line of
        # its own, a bounded number of hops deep. Past the bound the command
        # is refused rather than cleared.
        for payload in mcpshape.carried_payloads([verb] + rest):
            if depth >= _MAX_CARRIER_DEPTH:
                return True
            if _wants_network(payload, depth + 1):
                return True
    return False


# THE COMMANDS RUNNING RIGHT NOW (12-17). A command runs in a thread, and
# cancelling the task that asked for it does not interrupt a thread: the
# subprocess kept going until its own timeout after the owner said stop. The
# registry is what lets a stop reach the process itself.
_LIVE: dict = {}

#: bumped by every stop, so a command that is still STARTING when the stop
#: lands can tell that it was overtaken and kill itself (12-18)
_STOP_GEN = 0

#: WHICH TASK A COMMAND BELONGS TO (12-18). "stop the weather one, keep
#: bitcoin" is a stop of one task, so the kill has to be per task: a blanket
#: kill_running here would stop the work he asked to keep, which is a worse
#: bug than the one it fixes. pid -> scope, and a generation per scope so a
#: command that is still starting when its own task is stopped kills itself.
_SCOPE: dict = {}
_SCOPE_GEN: dict = {}


#: scopes that have been stopped: a command of a stopped task does not start
#: at all, even if the tool call that would run it was already in flight when
#: the stop landed (measured: the worker started its shell step after the
#: natural stop and the command ran to completion). A task id is never reused,
#: and a genuine restart revives its scope explicitly.
_STOPPED_SCOPES: set = set()


def revive_scope(scope: str) -> None:
    """A task that starts (or restarts) may run commands again."""
    _STOPPED_SCOPES.discard(str(scope or ""))


def scope_stopped(scope: str) -> bool:
    return str(scope or "") in _STOPPED_SCOPES


def scopes_of(scope: str) -> list:
    """The pids running under one scope, for tests and the trace."""
    return sorted(pid for pid, tag in list(_SCOPE.items()) if tag == scope)


def running() -> list:
    """The pids of the commands this process is running now."""
    return sorted(_LIVE)


#: pids the last kill_running could not confirm stopped (12-18)
_UNSTOPPED: list = []


def last_unstopped() -> list:
    """The pids the last stop could not confirm dead, so a caller can say so
    instead of reporting a count that includes them."""
    return list(_UNSTOPPED)


def kill_running() -> int:
    """Stop every command that is running now. The owner said stop.

    One process group each (the child calls setsid), TERM then KILL, the same
    ladder the timeout uses. Returns how many commands ACTUALLY STOPPED.

    THE NUMBER IS WHAT STOPPED, NOT WHAT WAS LOOKED AT (12-18): this counted
    each pid before the kill landed, so a command whose process group was
    already gone - or one the kernel refused - was reported to the owner as
    stopped. That is the one lie an emergency stop cannot afford: it is the
    same count the port's own docstring forbids. A command is counted only
    once its process is confirmed gone, and one that could not be confirmed
    is left out of the count and named by last_unstopped() instead."""
    global _UNSTOPPED, _STOP_GEN
    # THE STOP IS ANNOUNCED BEFORE THE LIST IS TAKEN (12-18): a command whose
    # thread has not reached Popen yet is not in _LIVE, so the sweep cannot
    # see it - and it then started anyway and ran to completion after the
    # owner had been told everything stopped (measured 30.5s for sleep 30).
    # The generation moves first; run() compares it after it registers.
    _STOP_GEN += 1
    live = [pid for pid, p in list(_LIVE.items()) if p.poll() is None]
    # THE WHOLE TREE OF EACH COMMAND, READ BEFORE ANY SIGNAL (12-20, #88):
    # the pid the registry holds is the launcher, and the sandbox's init is in
    # a group of its own. See _command_tree.
    trees = _command_tree(live)
    stopped = 0
    unstopped = []
    for pid in live:
        p = _LIVE[pid]
        members = trees.get(pid) or []
        sessions = {m["sid"] for m in members}
        for sig in (signal.SIGTERM, signal.SIGKILL):
            _signal_tree(members, sig)
            if _wait_tree(members, p, 2.0):
                break
        # A COMMAND IS STOPPED WHEN THE KERNEL SHOWS NOTHING OF IT (12-20):
        # the root's group dying is not the command dying, which is the whole
        # of #88. A survivor is named instead of counted.
        if _survivors(members, sessions):
            unstopped.append(pid)
        else:
            stopped += 1
    _UNSTOPPED = unstopped
    return stopped


def _kill_pids(pids: list, trees: dict | None = None) -> int:
    """TERM then KILL, the whole tree of each; count what is confirmed gone.

    THE TREE, NOT THE PID (12-20, #88). This used to signal the group of the
    pid the registry holds, and a sandboxed command is not in that group: bwrap
    re-execs itself inside the sandbox with setsid, so the command sits in a
    session of its own, reparented to init the moment the launcher dies. A stop
    that signalled the launcher's group therefore reported "stopped" over a
    command that was still running, which is the defect #88 counts seven times.
    The tree is read before the signal (see _command_tree) and every group in
    it is signalled; the session is asked afterwards for anything forked since.

    THE COUNT IS THE KERNEL'S ANSWER, NOT THE REGISTRY'S (12-20). A pid is
    counted as stopped only when nothing of its command is left, so a survivor
    is left out of the number rather than counted and mentioned later.
    """
    stopped = 0
    if trees is None:
        trees = _command_tree(pids)
    for pid in pids:
        p = _LIVE.get(pid)
        members = trees.get(pid) or []
        sessions = {m["sid"] for m in members}
        if members:
            for sig in (signal.SIGTERM, signal.SIGKILL):
                _signal_tree(members, sig)
                if _wait_tree(members, p, 2.0):
                    break
        if _survivors(members, sessions):
            # A MISSING REGISTRY ENTRY IS NOT A DEAD PROCESS (12-20): run()
            # pops the entry in a `finally` that also runs when its wait timed
            # out, so the tree is the evidence now, not the entry. What is
            # still there is left out of the count and named by the caller.
            continue
        stopped += 1
    return stopped


def kill_scopes_detail(scopes) -> dict:
    """Stop the commands of these tasks, and say what was there and what
    survived.

    THE NATURAL STOP DID NOT REACH THE PROCESS AT ALL (12-18). "stop the slow
    task" cancelled the asyncio task, and a cancelled task does not interrupt
    a thread: the command it had started kept running - measured, `sleep 30`
    alive after "Stopped: slow." - and the reply was therefore false. This is
    the same ladder kill_running uses, narrowed to one task's commands so a
    stop he aimed at one thing cannot stop another.

    THE COUNT IS NOT THE WHOLE ANSWER (12-20). On the runner a stop reported
    one command stopped and a bwrap with its `sleep 30` was still alive at
    that test's teardown. `n` comes from _kill_pids, which counts a pid as
    stopped when it is no longer in _LIVE - so it says what the registry
    thinks, not what the kernel shows. Each pid is therefore recorded with the
    cmdline /proc had for it at the stop, whether /proc still had it
    afterwards, and the state letter it had then - a Z is a process that has
    exited and is waiting to be reaped, not one that survived - and the stop
    traces that record: the next occurrence explains itself instead of needing
    a reproduction.
    """
    global _UNSTOPPED
    wanted = {str(s) for s in scopes if s}
    if not wanted:
        return {"n": 0, "pids": [], "unstopped": []}
    for scope in wanted:
        _SCOPE_GEN[scope] = _SCOPE_GEN.get(scope, 0) + 1
        _STOPPED_SCOPES.add(scope)
    pids = [pid for pid, tag in list(_SCOPE.items()) if tag in wanted]
    # READ ONCE, BEFORE THE KILL, AND PASSED DOWN (12-20, #88): the record
    # below and the count have to be about the same processes, and after the
    # signal the tree is gone.
    trees = _command_tree(pids)
    record = []
    for pid in pids:
        members = trees.get(pid) or []
        record.append({"pid": pid, "cmdline": _proc_cmdline(pid),
                       "tracked": pid in _LIVE,
                       "processes": len(members),
                       "session": members[0]["sid"] if members else 0})
    n = _kill_pids(pids, trees=trees)
    unstopped = []
    for r in record:
        members = trees.get(r["pid"]) or []
        left = _survivors(members, {m["sid"] for m in members})
        # alive_after MEANS THE COMMAND, NOT THE PID (12-20, #88): the pid
        # the registry holds can be gone while its command runs, which is the
        # shape that made a stop read as done.
        r["alive_after"] = bool(left)
        r["survivors"] = left
        r["state_after"] = _proc_state(r["pid"]) if left else ""
        if left:
            unstopped.append(r["pid"])
    # WHAT WOULD NOT STOP IS NAMED WHERE THE REPLY READS IT (12-20):
    # last_unstopped() is the one place a stop's sentence looks for what it
    # could not confirm, so a stop by scope fills it too instead of leaving
    # that sentence blind to the commands it just failed to kill.
    _UNSTOPPED = unstopped
    return {"n": n, "pids": record, "unstopped": unstopped}


def kill_scopes(scopes) -> int:
    """How many commands stopped. See kill_scopes_detail for what that count
    is and is not."""
    return kill_scopes_detail(scopes)["n"]


def kill_scope(scope: str) -> int:
    """One task's commands. See kill_scopes."""
    return kill_scopes([scope])


def _proc_cmdline(pid: int, keep: int = 200) -> str:
    """What /proc says this pid was running, for a record made about it.

    Read at stop time, not after: a pid that has exited has no cmdline, and
    the record exists to say what the stop was aimed at.

    THE TAIL, NOT THE HEAD (review 12-20). A sandboxed command's argv opens
    with bwrap's own flags - --new-session, --die-with-parent, the bind list -
    and 200 characters of that is past bwrap before it reaches the command, so
    the head records the flags and never says what was running. The part that
    names the work is the end (`sh -c sleep 30`), so the tail is kept and a
    cut is marked."""
    try:
        with open(f"/proc/{int(pid)}/cmdline", "rb") as fh:
            text = fh.read().replace(b"\0", b" ").decode(
                errors="replace").strip()
    except OSError:
        return ""
    if len(text) <= keep:
        return text
    return "..." + text[-(keep - 3):]


def _proc_state(pid: int) -> str:
    """The state letter from /proc/<pid>/stat, or "" when the pid is gone.

    A ZOMBIE IS NOT A SURVIVOR (review 12-20). /proc still lists a process
    that has exited and is waiting to be reaped, so `alive_after` alone reads
    a bwrap mid-exit and a bwrap that is still running as the same row. The
    letter says which: R/S/D running, T stopped, Z exited and not yet reaped.

    The comm field is in parentheses and may itself contain spaces and
    parentheses, so the split is on the LAST ')' and the letter is the first
    field after it."""
    try:
        with open(f"/proc/{int(pid)}/stat", "rb") as fh:
            raw = fh.read().decode(errors="replace")
    except OSError:
        return ""
    try:
        return raw.rsplit(")", 1)[1].split()[0][:1]
    except IndexError:
        return ""


_STATE: dict = {}


def _proc_identity(pid: int):
    """What the kernel says about one pid, or None when it is gone.

    THE START TIME IS HALF THE IDENTITY (12-20, #88). A pid is reused, and a
    stop that signals a recycled pid kills somebody else's command; the start
    time is the field that does not change for the life of a process, so every
    pid this module records is kept with the one it had when it was read.
    Field 22 of /proc/<pid>/stat, found after the LAST ')' because the comm
    field may itself hold spaces and parentheses.
    """
    try:
        with open(f"/proc/{int(pid)}/stat", "rb") as fh:
            raw = fh.read().decode(errors="replace")
    except (OSError, ValueError):
        return None
    try:
        f = raw.rsplit(")", 1)[1].split()
        return {"pid": int(pid), "state": f[0][:1], "ppid": int(f[1]),
                "pgrp": int(f[2]), "sid": int(f[3]),
                "starttime": int(f[19])}
    except (IndexError, ValueError):
        return None


def _command_tree(roots) -> dict:
    """Every live process under each root, read once, BEFORE any signal.

    A SANDBOX IS NOT ONE PROCESS (12-20, #88). bwrap is started with
    --new-session and re-execs itself inside the sandbox with setsid again, so
    the command runs in a session and a group of its own: killpg on the pid the
    registry holds reaches the launcher and not the work. That is the stop that
    reported "stopped" over a command that kept running - the teardown errors
    on #88 name a live bwrap and its `sleep 30` after one.

    AND THE TREE IS ONLY THERE BEFORE THE KILL. The moment the launcher dies
    its children are reparented to init and the parent link is gone, so a tree
    read after the signal is a tree of one. Reading it first is what turns "the
    pid I know" into "the processes that are actually there".
    """
    wanted: list = []
    for root in roots:
        try:
            pid = int(root)
        except (TypeError, ValueError):
            continue
        if pid not in wanted:
            wanted.append(pid)
    out: dict = {pid: [] for pid in wanted}
    if not wanted:
        return out
    procs: dict = {}
    try:
        names = os.listdir("/proc")
    except OSError:
        return out
    for name in names:
        if not name.isdigit():
            continue
        ident = _proc_identity(int(name))
        if ident is not None:
            procs[ident["pid"]] = ident
    children: dict = {}
    for ident in procs.values():
        children.setdefault(ident["ppid"], []).append(ident["pid"])
    for root in wanted:
        seen: set = set()
        queue = [root]
        while queue:
            pid = queue.pop()
            if pid in seen:
                continue
            seen.add(pid)
            ident = procs.get(pid)
            if ident is None:
                continue
            out[root].append(ident)
            queue.extend(children.get(pid, []))
    return out


def _in_sessions(sessions) -> list:
    """Every live process in these sessions, as the kernel lists them now.

    THE TREE IS A PHOTOGRAPH; A COMMAND CAN FORK AFTER IT IS TAKEN. The session
    is the one fact that does not change for the work a command started: every
    child inherits it, and only a process that calls setsid leaves it. So the
    stop asks twice - by descent, and by session - which is the sentence #88
    closes on: nothing carrying the job's tag or session is alive after it.
    """
    want = {int(s) for s in sessions if s}
    if not want:
        return []
    mine = os.getpid()
    found: list = []
    try:
        names = os.listdir("/proc")
    except OSError:
        return found
    for name in names:
        if not name.isdigit():
            continue
        pid = int(name)
        if pid == mine:
            continue
        ident = _proc_identity(pid)
        if ident is None or ident["state"] == "Z":
            continue
        if ident["sid"] in want:
            found.append(pid)
    return found


def _survivors(members, sessions) -> list:
    """What the kernel still shows of one command: its processes, and its
    session.

    A ZOMBIE IS NOT A SURVIVOR (review 12-20): it has exited and is waiting to
    be reaped, and counting it only lengthens the window in which a stop looks
    unfinished. A pid whose start time has changed is a different process that
    was given the same number, so it is not this command either.
    """
    left: list = []
    for m in members:
        now = _proc_identity(m["pid"])
        if now is None or now["state"] == "Z":
            continue
        if now["starttime"] != m["starttime"]:
            continue
        left.append(now["pid"])
    for pid in _in_sessions(sessions):
        if pid not in left:
            left.append(pid)
    return left


def _signal_tree(members, sig) -> bool:
    """Signal every group in the tree; True when a signal was delivered.

    THE GROUP OF EACH MEMBER, NOT ONLY THE ROOT'S (12-20, #88): the sandbox's
    init is its own group leader, so the root's group is not the command's.
    A pid is checked against its start time first, so a pid recycled since the
    read cannot put this stop on somebody else's process, and a group the
    kernel answers ProcessLookupError for is left alone - the wait after it is
    what decides whether the command is gone.
    """
    hit = False
    mine = os.getpgrp()
    for m in members:
        if m["pgrp"] == mine or m["pgrp"] == os.getpid():
            continue          # never signal our own group
        now = _proc_identity(m["pid"])
        if now is None or now["starttime"] != m["starttime"]:
            continue
        try:
            os.killpg(m["pgrp"], sig)
            hit = True
        except (ProcessLookupError, PermissionError):
            continue          # nothing delivered; the wait decides
        except OSError:
            continue
    return hit


def _wait_tree(members, p, seconds: float) -> bool:
    """Wait, bounded, for the tree's own processes to go; True when they have.

    The Popen is waited on when there is one, so the root is reaped rather than
    left a zombie. The session is not polled here - it is the final question
    the caller asks once, because walking /proc every 20ms for two seconds is
    the stop becoming the slow thing it exists to avoid.
    """
    deadline = time.monotonic() + max(0.0, float(seconds))
    while True:
        if p is not None:
            try:
                p.wait(timeout=0.05)
            except subprocess.TimeoutExpired:
                pass
        if not _survivors(members, ()):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.02)


def sandbox_state() -> dict:
    """{'state', 'reason', 'launcher'} for this box, measured once.

    "Passed" means the launcher is one the agent cannot replace AND the real
    argv confined a canary outside the sandbox (stick/sandbox.py). Anything
    else is not called a sandbox anywhere downstream.
    """
    # the folder a command gets, made before it is measured: a probe that
    # silently measures a temp fallback because his folder is not there yet
    # is one more check that does not run the real path
    try:
        ensure_workspace()
    except Exception:      # noqa: BLE001 - a probe, not a startup path
        pass
    key = (workspace_root(), os.environ.get("STICK_SANDBOX_LAUNCHER", ""))
    if key not in _STATE:
        # THE PROBE RUNS THE ARGV A REAL COMMAND GETS (main 12-16), prefix
        # included: bwrap refuses to start when the process that execs it
        # holds ambient capabilities, so a probe without the drop would
        # measure a process bwrap never sees.
        _STATE[key] = _sandbox.state(
            workspace_root(),
            custom=os.environ.get("STICK_SANDBOX_LAUNCHER", ""),
            writable_roots=(workspace_root(),),
            prefix=_exec_prefix(shell_identity()))
    return _STATE[key]


def _exec_prefix(ident: dict) -> list[str]:
    """The setpriv prefix a sandboxed command is launched through.

    The caps the unit carries exist so the shell can change to the shell
    user. bwrap will not start while they are held, so they are used for the
    uid change and cleared before bwrap execs (main 12-16). With no shell
    user to drop to, the caps are still cleared, which is what makes bwrap
    start on a box where it otherwise refuses.
    """
    if drops(ident):
        return _sandbox.exec_prefix(ident.get("uid"), ident.get("gid"))
    return _sandbox.exec_prefix()


def drops(ident: dict) -> bool:
    """True when a command launched now really changes to the shell user.

    ONE HOME FOR THE QUESTION (12-17). It is asked in three places - the prefix
    that is built, and the note on a sandboxed result and on an unconfined one
    - and they used to disagree: the note said "runs as <user>" whenever the
    identity COULD drop, while the prefix skipped the drop once the probe had
    seen it fail. A note that names an identity the command did not have is
    worse than no note, so all three read this.

    A drop the probe has already seen fail is not attempted again: the prefix
    is what made bwrap never start on his box, and a command that runs as the
    app user is better than a command that cannot run at all.
    """
    return bool(ident.get("can_drop")) and not _sandbox.drop_failed()


def _identity_note(ident: dict) -> str:
    """What the result says about the identity the command really ran with.

    ONE SENTENCE, BOTH WAYS (12-17). The note already speaks about identity
    when the drop works - "runs as solus" - so the case where it does not
    belongs in the same sentence in the same place, not in a channel of its
    own. On a box that can only confine without dropping, this rides EVERY
    result: that is correct, because it is true on every command, and it
    replaces a sentence that was there and was false.
    """
    if drops(ident):
        return f" (runs as {ident['user']})"
    if ident.get("can_drop"):
        return (" (runs as the app user: this box cannot switch to the shell "
                "user, so a command keeps the app's own identity)")
    return ""


def drop_off() -> bool:
    """True when this box can only confine WITHOUT dropping to the shell user."""
    return _sandbox.drop_failed()


def drop_why() -> str:
    """The probe's own words for why the drop is off, or ""."""
    return _sandbox.drop_why()


def bwrap_available() -> bool:
    """True only when confinement is PROVEN here, not when bwrap exists."""
    return sandbox_state().get("state") == "passed"


def sandbox_kind() -> str:
    """Which of the three a failure was: 'missing', 'could_not_run' or 'ran'.

    One sentence for all three sends someone hunting for a package that is
    installed, so the caller can say which it was (main 12-16).
    """
    st = sandbox_state()
    if st.get("state") == "passed":
        return ""
    reason = st.get("reason") or ""
    if reason in ("launcher_missing", "path_unavailable", "not_executable",
                  "platform_unsupported"):
        return "missing"
    if reason in ("probe_leaked", "probe_no_write",
                  "probe_workspace_unwritable", "probe_no_proc_failed"):
        return "ran"
    return "could_not_run"


def sandbox_reason() -> str:
    """Why the sandbox is not in force, in words that can be said out loud."""
    st = sandbox_state()
    if st.get("state") == "passed":
        return ""
    reason = st.get("reason") or ""
    detail = str(st.get("detail") or "").strip()
    words = {
        "launcher_missing": "bubblewrap is not installed",
        "agent_writable": "the sandbox binary sits where the agent can "
                          "rewrite it",
        "unprotected_installation": "the sandbox binary is writable by a "
                                    "non-root user",
        "path_not_absolute": "the configured sandbox path is not absolute",
        "path_unavailable": "the configured sandbox path is not there",
        "not_executable": "the configured sandbox path is not executable",
        "probe_leaked": "the sandbox let a test write outside itself",
        # THE WRITE MAY WELL HAVE LANDED (main 12-16): what failed was the
        # handoff - a file written inside could not be read back outside, and
        # that is the thing to say. "A write inside it did not land" blamed
        # the command for a disagreement between the two halves of the probe.
        "probe_no_write": "the sandbox could not be shown to work: a file it "
                          "wrote inside could not be read back on the host",
        "probe_no_proc_failed": "the host will not mount /proc for a private "
                                "PID namespace, and the sandbox does not run "
                                "without it",
        "probe_self_contradiction": "the probe's own two halves disagree: the "
                                    "sandbox said its inside write landed and "
                                    "the read of that same path did not find "
                                    "it, so nothing is known about the shell",
        "probe_could_not_run": "the sandbox probe could not run on this "
                               "box, so nothing is known about the shell",
        "probe_workspace_unwritable": "the sandbox works, but the user the "
                                      "shell runs as cannot write the "
                                      "workspace folder",
        "probe_launcher_failed": "the sandbox could not start",
        "probe_timeout": "the probe did not answer in time",
        "platform_unsupported": "this platform has no sandbox backend",
        "probe_failed": "the probe could not run",
    }.get(reason, reason or "the sandbox is not in force")
    # the probe's own words, when it had any: "could not be started" alone
    # sends someone looking for a missing package that is installed
    return f"{words} ({detail})" if detail else words


# What the sandbox can actually see. Everything else is a path the command
# cannot touch, however cleanly it exits.
# /tmp is NOT here on purpose: the sandbox mounts a fresh tmpfs there, so
# `/tmp/x` inside it is not the host's /tmp/x - a command that deletes one
# deletes nothing of his, however cleanly it exits.
_SEEN_ROOTS = ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/etc", "/proc",
               "/dev")


# THE ONE REAL FOLDER (main 12-12, his decision: "Do what is best").
# Stick gets a single named folder at the top of shared storage that he can
# find with a file manager and put things into, bind-mounted read-write into
# the worker at a fixed path. Everything outside it stays out of reach, and
# the narrow sandbox is NOT widened: opening the whole filesystem means an
# approved `rm -rf` typo can take his photos, and the card does not protect
# against a path that is wrong but approved.
# The root is a SETTING so the name is a value and not a rebuild.
WORKSPACE_MOUNT = "/workspace"
# THE PHONE PATH IS THE PHONE'S (main 12-16). This was the default everywhere,
# and nothing on a Linux host sets STICK_WORKSPACE_ROOT - so on the VPS the
# app's workspace WAS /storage/emulated/0/Stick, created by the install as
# root:root and unwritable by the app or the shell user. The default follows
# the platform now: shared storage on Android, the work folder a Linux install
# creates on anything else.
WORKSPACE_DEFAULT_ANDROID = "/storage/emulated/0/Stick"
WORKSPACE_DEFAULT_HOST = "/var/lib/stick-work"
WORKSPACE_DEFAULT = WORKSPACE_DEFAULT_HOST


def _is_android() -> bool:
    """Whether this is an Android device, by the platform's own markers.

    ANDROID_ROOT alone is not one (main 12-16): it is a plain environment
    variable, and a Linux host that happens to export it would be handed the
    phone's shared-storage path - the dangerous direction, since that path is
    what the app cannot write. Android also has the platform's own files, so
    the check asks for one of those.
    """
    if not os.environ.get("ANDROID_ROOT"):
        return False
    for marker in ("/system/build.prop", "/system/bin/app_process",
                   "/system/bin/sh"):
        try:
            if os.path.exists(marker):
                return True
        except OSError:
            pass
    return False


def _this_user() -> str:
    import pwd
    try:
        return pwd.getpwuid(os.geteuid()).pw_name
    except (KeyError, OSError):
        return f"uid {os.geteuid()}"


def shell_user() -> str:
    """The user shell commands run as, when this box sets one.

    The service runs as the user that holds the keys: the env file with the
    provider keys, the config, the store and the vault pages are all readable
    by it. A command that runs as that same user can read every one of them,
    so on a box without a proven sandbox the shell runs as a separate user
    that holds none of it. The installer writes STICK_SHELL_USER; nothing here
    invents a user that is not on the box.
    """
    return (os.environ.get("STICK_SHELL_USER") or "").strip()


_CAP_SETGID = 6
_CAP_SETUID = 7


def _has_caps(*nums: int) -> bool:
    """Are these capabilities in this process's effective set?

    THE DROP DOES NOT NEED ROOT (main 12-16). The unit runs as the user that
    holds the keys, so `geteuid() == 0` was the wrong test: a process with
    CAP_SETUID and CAP_SETGID in its effective set may setuid to another user,
    which is exactly what dropping to the shell user needs. Without this the
    check was false on every installed box, the drop never happened, and a
    command kept the identity of the user that holds the keys - every
    filesystem failure downstream followed from that one line.
    """
    try:
        with open("/proc/self/status", encoding="utf-8") as f:
            for line in f:
                if line.startswith("CapEff:"):
                    eff = int(line.split()[1], 16)
                    return all(eff & (1 << n) for n in nums)
    except (OSError, ValueError, IndexError):
        return False
    return False


def can_drop_to_shell_user(uid: int) -> bool:
    """Can this process change to another uid at all?"""
    if uid == os.geteuid():
        return False
    if shutil.which("setpriv") is None:
        return False
    return os.geteuid() == 0 or _has_caps(_CAP_SETUID, _CAP_SETGID)


def service_holds_caps(pid_file: str) -> bool | None:
    """Do the caps a drop needs exist in the RUNNING SERVICE?

    THE QUESTION BELONGS TO THE PROCESS THAT RUNS COMMANDS (main 12-18). The
    doctor is its own process, started without the unit's AmbientCapabilities,
    so asking it "can you drop to the shell user?" answers about the checker,
    not about the agent: on his box it printed BAD shell all day while the
    service held both caps and the in-turn shell was running commands as the
    shell user. None means it could not be read - a stale pid, no /proc, or a
    process that is not the agent - and the caller must then say only what it
    knows.
    """
    try:
        with open(pid_file, encoding="utf-8") as f:
            pid = int((f.read() or "").strip())
    except (OSError, ValueError):
        return None
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            cmd = f.read()
            if b"stick" not in cmd and b"solus" not in cmd:
                return None
        with open(f"/proc/{pid}/status", encoding="utf-8") as f:
            for line in f:
                if line.startswith("CapEff:"):
                    eff = int(line.split()[1], 16)
                    return all(eff & (1 << n)
                               for n in (_CAP_SETUID, _CAP_SETGID))
    except (OSError, ValueError, IndexError):
        return None
    return None


def shell_identity(data_dir: str = "", cfg_path: str = "") -> dict:
    """Who a shell command runs as, and whether that identity reaches the
    things it must not: the config, the env file and the data dir.

    Unset is an answer, not a gap: it means the shell runs as this process,
    which is the user holding the keys, and the caller must say so plainly
    rather than imply an isolation that is not there.
    """
    import grp
    import pwd
    name = shell_user()
    out = {"user": name, "uid": None, "gid": None, "set": bool(name),
           "can_drop": False, "reaches_secrets": True, "why": "",
           "effective": _this_user(), "runs_as_shell_user": False}
    if not name:
        out["why"] = ("no separate shell user is set, so a command runs as "
                      "the user that holds the keys and can read the store")
        return out
    try:
        pw = pwd.getpwnam(name)
    except KeyError:
        out["why"] = f"the shell user {name} is not on this box"
        return out
    out["uid"], out["gid"] = pw.pw_uid, pw.pw_gid
    out["can_drop"] = can_drop_to_shell_user(pw.pw_uid)
    out["effective"] = name if out["can_drop"] else _this_user()
    # what that uid can actually read, checked the way the kernel would
    groups = {pw.pw_gid}
    try:
        groups |= {g.gr_gid for g in grp.getgrall() if name in g.gr_mem}
    except OSError:
        pass
    reaches = []
    for path in (cfg_path, data_dir):
        if not path or not os.path.exists(path):
            continue
        st = os.stat(path)
        if pw.pw_uid == 0:
            reaches.append(path)
        elif st.st_uid == pw.pw_uid:
            reaches.append(path)
        elif st.st_gid in groups and (st.st_mode & 0o040):
            reaches.append(path)
        elif (st.st_mode & 0o004):
            reaches.append(path)
        if st.st_uid == pw.pw_uid or st.st_gid in groups:
            # and the folder above it decides whether it is reachable at all
            pass
    out["reaches_secrets"] = bool(reaches)
    out["runs_as_shell_user"] = out["can_drop"] and not reaches
    if reaches:
        out["why"] = (f"{name} can still read "
                      + ", ".join(reaches) + " - the isolation is not real")
    elif not out["can_drop"]:
        out["why"] = (f"{name} cannot read them, but this process cannot "
                      "drop to it: it has neither root nor CAP_SETUID and "
                      "CAP_SETGID, or setpriv is missing (the unit needs "
                      "AmbientCapabilities=CAP_SETUID CAP_SETGID)")
    else:
        out["why"] = (f"a shell command runs as {name}, which cannot read the "
                      "config, the env file or the data dir")
    return out


def scratch_root() -> str:
    """Where a worker's per-task scratch lives: inside the workspace.

    NOT under the app's data dir (main 12-16). The sandbox runs a command as
    the shell user, and the data dir sits under the app user's home, which is
    0750: the shell user cannot walk in at all, so bwrap cannot stat a path
    beneath it - "Can't find source path .../data/out/w1: Permission denied"
    for every granted command. The workspace is the one folder both users can
    reach by design, so the scratch goes there and needs no permission change
    above it.
    """
    return os.path.join(workspace_root(), ".stick-out")


def task_scratch(task_id) -> str:
    return os.path.join(scratch_root(), f"w{task_id}")


def remove_task_scratch(task_id) -> None:
    """The scratch goes when the task does, so the workspace does not fill up
    with w1, w2, w3."""
    import shutil as _sh
    try:
        _sh.rmtree(task_scratch(task_id), ignore_errors=True)
    except OSError:
        pass


def make_scratch(path: str) -> str:
    """A folder a command may write in, shared with the shell user's group.

    AFTER THE DROP THE COMMAND IS NOT THE APP USER (main 12-16). A per-task
    scratch created by the app is owned by it alone, so bwrap cannot even bind
    it once it runs as the shell user: "Can't find source path
    .../data/out/w1: Permission denied", for every command, on a box whose
    sandbox otherwise works. The workspace has been setgid and group-shared
    since it was built; the scratch has to be too, and its parent with it, or
    the shell user cannot walk down to it.
    """
    os.makedirs(path, exist_ok=True)
    targets = [p for p in (os.path.dirname(os.path.abspath(path)),
                           os.path.abspath(path)) if p and p != "/"]
    name = shell_user()
    if name:
        try:
            import grp
            gid = grp.getgrnam(name).gr_gid
            for p in targets:
                os.chown(p, os.getuid(), gid)
        except (KeyError, OSError):
            pass
    # THE MODE IS NOT A SIDE EFFECT OF THE CHOWN (12-19). chmod sat inside the
    # same try as the group lookup and the chown, so a box with no shell-user
    # group - or a chown that failed - came back with a 0700 folder and said
    # nothing, and a test that checks the mode could only run where the group
    # existed. That is the box the bug was found on. The mode is what the app
    # says the folder is; the group is whose it is, and the mode is set here
    # whether or not there is a group to give it to.
    # AFTER the chown, because chown clears the setgid bit: set it first and
    # the folder ends up 0770 in the shell user's group, which is the failure
    # this function exists to prevent, in a quieter form.
    for p in targets:
        try:
            os.chmod(p, 0o2770)
        except OSError:
            pass
    return path


def allow_traverse(path: str) -> None:
    """Let the shell user walk THROUGH a folder it may not read.

    THE SCRATCH LIVES UNDER THE DATA DIR (main 12-16). The data dir is 0750
    solus:solus because the store is in it, and the shell user cannot traverse
    it at all, so bwrap cannot stat a scratch path beneath it even when the
    scratch itself is shared: "Can't find source path .../out/w1: Permission
    denied". 0751 keeps it unreadable and unlistable to everyone but the owner
    and the group, and lets a path inside it be walked to, which is all the
    sandbox needs.
    """
    try:
        st = os.stat(path)
        os.chmod(path, st.st_mode & 0o7770 | 0o001)
    except OSError:
        pass


def folder_roots() -> tuple:
    """Every absolute path this app's folder can be at, in one place.

    A guard that carries its own copy of this list is how the storage check
    missed /storage/emulated/0/Stick on a box that is not his phone (main
    12-17): the list it had was the host default, so an ask naming his device
    folder matched nothing and fell through to whatever lane came next. One
    function, and every guard asks it.
    """
    return (workspace_root(), WORKSPACE_DEFAULT_ANDROID,
            WORKSPACE_DEFAULT_HOST, WORKSPACE_MOUNT)


_DEVICE_FAMILY = re.compile(
    r"(?i)^/(?:sdcard|storage/emulated/\d+|storage/self/primary)(?:/|$)")


def is_folder_path(path: str) -> bool:
    """Whether a path he named is his Stick folder, by shape rather than list.

    The roots are four absolute paths and a platform can add a fifth - which
    is how the storage guard missed /storage/emulated/0/Stick off the phone
    (main 12-17). This recognises the family instead: anything under
    /sdcard, /storage/emulated/<user> or /storage/self/primary that carries
    the folder's own name is his folder, with no tuple to edit. A path in
    that family without the name (his camera roll, a download) is not, so the
    guard does not answer for files that are not the folder.
    """
    p = str(path or "")
    if not _DEVICE_FAMILY.match(p):
        return False
    segs = [seg.lower() for seg in p.split("/") if seg]
    return any(n.lower() in segs for n in folder_names() if n)


def folder_names() -> tuple:
    """The folder's own name, for a path that is under none of the roots.

    The roots are absolute paths and a platform can move the folder (an SD
    card, a different Android layout) without this code changing. The name
    does not move: a path that carries the folder's name is treated as his
    folder and refused rather than touched, which is the safe direction when
    the question is whether to delete something of his.
    """
    return (os.path.basename(WORKSPACE_DEFAULT_ANDROID),)


def workspace_root() -> str:
    """Where his folder is. A setting, defaulted by platform."""
    default = (WORKSPACE_DEFAULT_ANDROID if _is_android()
               else WORKSPACE_DEFAULT_HOST)
    p = (os.environ.get("STICK_WORKSPACE_ROOT") or default).strip()
    return os.path.abspath(p) if p else default


def workspace_root_ok() -> bool:
    """Is the SETTING itself sane? A bad setting must not become a wider
    sandbox: with the root at "/" every path is "in the workspace", the mount
    path allows everything and the bind becomes the whole filesystem (main
    12-12). Refuse it rather than trust bwrap to fail."""
    root = workspace_root()
    if root == "/" or not root.startswith("/"):
        return False
    return len([p for p in root.split(os.sep) if p]) >= 2


def workspace_ready() -> bool:
    """Is there a real folder to mount? If not, nothing under it is reachable
    and saying otherwise would be the same lie in a smaller room."""
    if not workspace_root_ok():
        return False
    try:
        return os.path.isdir(workspace_root())
    except OSError:
        return False


def ensure_workspace() -> str:
    """His folder, created on first use if it is not there yet.

    Friendly when it can be, honest when it cannot: if the parent is not
    writable (on Android that is the storage permission, not a missing
    folder), this returns "" and the caller says so - it never pretends the
    folder is reachable, and it never reads as "I deleted it"."""
    root = workspace_root()
    try:
        if not os.path.isdir(root):
            os.makedirs(root, exist_ok=True)
    except OSError:
        return ""
    try:
        return root if os.path.isdir(root) else ""
    except OSError:
        return ""


def workspace_unreachable(paths) -> bool:
    """A named path that lives under his folder while the folder itself is not
    reachable - the storage-permission case, not an out-of-reach path."""
    if workspace_ready():
        return False
    root = workspace_root()
    for p in paths or ():
        try:
            real = os.path.realpath(p)
        except OSError:
            continue
        for r in (root, WORKSPACE_MOUNT):
            if real == r or real.startswith(r + os.sep):
                return True
    return False


# IS THE FIXED MOUNT PATH REAL? Only when bubblewrap actually bound the root
# there (main 12-12, item A). Without a mount /workspace is an ordinary host
# path - on a cloud host it could be a real directory - so treating it as his
# folder would let a request act on THAT directory with the check waving it
# through.
_MOUNT_REAL = False


def set_mount_real(value: bool) -> None:
    global _MOUNT_REAL
    _MOUNT_REAL = bool(value)


def mount_real() -> bool:
    return _MOUNT_REAL


def in_workspace(real: str) -> bool:
    """A path the worker may really touch: under the workspace root, or under
    the fixed mount path while that mount is real, and only while the real
    folder exists."""
    if not workspace_ready():
        return False
    root = workspace_root()
    if real == root or real.startswith(root + os.sep):
        return True
    if _MOUNT_REAL and (real == WORKSPACE_MOUNT
                        or real.startswith(WORKSPACE_MOUNT + os.sep)):
        return True
    return False


_DESTRUCTIVE = re.compile(
    r"(?i)(?:^|[\s;&|(])(?:rm|rmdir|unlink|shred)\s+([^;&|)]+)")
_CREATES = re.compile(
    r"(?i)(?:^|[\s;&|(])(?:mkdir|touch)\s+([^;&|)]+)")
_CD = re.compile(r"(?:^|[;&|(]\s*)cd\s+([^;&|)]+)")


def _workspace_base(cmd: str, cwd: str) -> str:
    """Where a RELATIVE path in this command lands. Inside the sandbox the
    worker's cwd is its scratch, but `cd /workspace && rm notes.txt` means his
    folder, so a cd into the workspace is followed."""
    base = cwd
    for m in _CD.finditer(cmd or ""):
        tok = m.group(1).split()[0].strip("'\"") if m.group(1).split() else ""
        if not tok:
            continue
        p = tok if tok.startswith("/") else os.path.join(base, tok)
        try:
            real = os.path.realpath(p)
        except OSError:
            continue
        if in_workspace(real):
            base = real
    return base


def _targets(cmd: str, cwd: str, rx) -> list:
    base = _workspace_base(cmd, cwd)
    out: list = []
    for m in rx.finditer(cmd or ""):
        for tok in m.group(1).split():
            tok = tok.strip("'\"")
            if not tok or tok.startswith("-") or tok in (">", ">>"):
                continue
            p = tok if tok.startswith("/") else os.path.join(base, tok)
            try:
                real = os.path.realpath(os.path.dirname(p)) + "/" + \
                    os.path.basename(p)
            except OSError:
                continue
            if not in_workspace(real if not any(c in real for c in "*?[")
                                else os.path.realpath(os.path.dirname(real))):
                continue
            out.append(real)
    return out


def real_effect(cmd: str, cwd: str) -> dict:
    """What the command MEANT to do to his folder, checked where his files
    are.

    THE RULE (main 12-12): the check runs in the unsandboxed parent, so it
    sees his folder and not the box's copy - and it applies inside the
    workspace too, because a workspace that reports a deletion it did not
    make is the same lie in a smaller room.

    removed_but_there:  a path it meant to remove is still there.
    created_but_missing: a path it meant to create is not there.
    """
    out = {"removed_but_there": [], "created_but_missing": [],
           "removed_ok": [], "created_ok": []}
    if not workspace_ready():
        return out
    import glob as _glob
    for real in _targets(cmd, cwd, _DESTRUCTIVE):
        if any(c in real for c in "*?["):
            if _glob.glob(real):
                out["removed_but_there"].append(real)
            else:
                out["removed_ok"].append(real)
        elif os.path.exists(real) or os.path.islink(real):
            out["removed_but_there"].append(real)
        else:
            out["removed_ok"].append(real)
    _removed = set(out["removed_but_there"]) | set(out["removed_ok"])
    for real in _targets(cmd, cwd, _CREATES):
        if any(c in real for c in "*?["):
            continue
        if any(real == r or real.startswith(r + os.sep) for r in _removed):
            # the same command removes it later, so it is not a creation that
            # went missing - "Partly done: newdir took effect, but nothing was
            # created at newdir" was one sentence contradicting itself
            # (main 12-12)
            continue
        if not (os.path.exists(real) or os.path.islink(real)):
            out["created_but_missing"].append(real)
        else:
            out["created_ok"].append(real)
    return out


def still_there_after(cmd: str, cwd: str) -> list:
    """Paths the command meant to remove that are still there (kept as the
    narrow reader of real_effect)."""
    return real_effect(cmd, cwd)["removed_but_there"]


_RO_VERBS = {"ls", "cat", "stat", "head", "tail", "wc", "file", "test",
             "[", "echo", "pwd", "du", "df", "grep", "sort", "uniq", "cut",
             "basename", "dirname", "realpath", "readlink", "true"}
_RO_SEG = re.compile(r"(?:&&|\|\||;|\|)")


def read_only_inside(cmd: str, cwd: str) -> bool:
    """A command that only LOOKS, and only inside places it may look.

    main 12-12: he tapped approve three times to remove one file, and two of
    those taps were permission to LOOK - read-only `ls` came through as a
    card. A read-only command naming only his folder or the read-only system
    roots does not card; anything that changes something still does, anything
    reading outside those places still does, and the risk tier for a mutation
    is untouched.
    """
    if not isinstance(cmd, str) or not cmd.strip():
        return False
    for seg in _RO_SEG.split(cmd):
        seg = seg.strip()
        if not seg:
            continue
        toks = [t for t in re.split(r"\s+", seg) if t]
        while toks and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[0]):
            toks = toks[1:]          # leading VAR=value assignments
        if not toks:
            continue
        verb = os.path.basename(toks[0])
        if verb not in _RO_VERBS:
            return False
        if any(t in (">", ">>", "&>", ">|") or t.startswith(">") for t in toks):
            return False
        for t in toks[1:]:
            if not t.startswith("/"):
                continue
            try:
                real = os.path.realpath(t)
            except OSError:
                real = t
            if in_workspace(real):
                continue
            if any(real == r or real.startswith(r + os.sep)
                   for r in _SEEN_ROOTS):
                continue
            return False
    return True


def paths_out_of_reach(cmd: str, cwd: str) -> list:
    """Absolute paths in this command that the sandbox cannot see.

    THE RULE THIS EXISTS FOR (main 12-12): an exit code is not evidence of
    an effect on the owner's filesystem. Live 12-11: he approved
    `rm -rf /home/sandbox/cap/scratch-old`, the folder was not mounted in the
    sandbox at all, `rm` exited 0 having deleted nothing, and the product
    reported the deletion as done - then verified the nothing inside its own
    box and reported the box's emptiness as his device's emptiness.
    """
    out = []
    try:
        base = os.path.realpath(os.path.abspath(cwd))
    except OSError:
        return out
    # absolute paths, and relative ones that climb out of the worker's own
    # space (main 12-12, item C: a relative token was quoted back at him as
    # "out/" when he had named a path of his own)
    for tok in re.findall(r"(?:^|[\s'\"=<>|;&(])"
                          r"((?:/|\.\./)[^\s'\"|;&<>()]*)", cmd or ""):
        p = tok.strip()
        if not p or p == "/":
            continue
        try:
            real = os.path.realpath(p)
        except OSError:
            real = p
        if real == base or real.startswith(base + os.sep):
            continue
        if any(real == r or real.startswith(r + os.sep) for r in _SEEN_ROOTS):
            continue
        if in_workspace(real):
            continue          # his folder is really mounted, so it is reachable
        # QUOTE THE PATH, NOT A FRAGMENT OF THE COMMAND (main 12-12, item C):
        # the refusal said "out/ is outside it" when he named
        # /home/sandbox/cap/scratch-out - the worker's own scratch, quoted
        # back at him. A relative token is quoted as the absolute path it
        # resolves to.
        out.append(p if p.startswith("/") else real)
    return out


# WHAT A COMMAND MAY TOUCH, DECIDED ONCE (main 12-12). The reach check used
# to live inside the sandbox branch, so with no bwrap nothing looked at all
# and a traversal, a read or a symlink out of his folder ran unrefused. This
# is the chokepoint: a path is resolved to where it really lands and judged
# there, whatever command carries it.
#
# DENY BY DEFAULT FOR THE SYSTEM ROOTS (main 12-12). A list of write verbs is
# a guess about what a command does, and it is wrong for `python -c
# "open('/etc/x','w')"`, `sh -c`, `perl -e`, `dd of=`, `tee`. A short list of
# PURE READERS is the safe way round: forgetting to add a command makes the
# rule stricter, not looser.
_PURE_READERS = frozenset((
    "cat", "head", "tail", "less", "more", "grep", "rg", "ls", "stat",
    "file", "wc", "du", "df", "which", "type", "cmp", "diff", "md5sum",
    "sha256sum", "sha1sum", "find", "printenv", "pwd", "basename", "dirname",
))
_SEGMENT = re.compile(r"[;&|]+")
_REDIRECT = re.compile(r">|<(?!<)")
# `2>/dev/null` is how everyone writes a read command, and `2>&1` is a
# duplication of a descriptor, not a write to a file. Neither may flip a
# command to write-mode (main 12-12).
_FD_DUP = re.compile(r"\d*>&\d*-?")
_DEVNULL = re.compile(r"\d*>>?\s*/dev/null")
# a path is any token with a slash anywhere in it, or one that builds a path
# from a variable: a relative `out/../../cap/x` is the same leak as `../cap/x`
# A TOKEN IS A PATH WHEN IT HAS A SLASH IN IT, OR WHEN A VARIABLE IS USED AS
# A PATH PREFIX (`$D/x`, `${D}/x`, `$D` on its own is left alone: it is a
# variable, not a path, and `for i in 1 2 3; do echo $i; done` is ordinary
# shell he types every day, not a way out). The old pattern treated every
# `$`-bearing word as a path token, so a loop counter was refused as "a path
# built from a variable".
_TOK = re.compile(
    r"""(?:^|[\s'"=<>|;&(])("""
    r"""[^\s'"|;&<>()]*/[^\s'"|;&<>()]*"""      # anything with a slash
    r"""|\$\{[A-Za-z_]\w*\}[^\s'"|;&<>()]*"""   # ${VAR}...
    r"""|\$[A-Za-z_]\w*[^\s'"|;&<>()]*"""        # $VAR...
    r""")""")


def _pure_reader(cmd: str) -> bool:
    """Is every segment of this command a pure reader, with no redirect?"""
    stripped = _DEVNULL.sub(" ", _FD_DUP.sub(" ", cmd or ""))
    if _REDIRECT.search(stripped):
        return False
    segs = [x.strip() for x in _SEGMENT.split(stripped) if x.strip()]
    if not segs:
        return False
    for seg in segs:
        words = seg.split()
        if not words:
            continue
        head = os.path.basename(words[0])
        if head not in _PURE_READERS:
            return False
        if head == "find" and any(w in ("-exec", "-execdir", "-delete",
                                        "-fprint", "-fls")
                                  for w in words[1:]):
            return False
    return True


_RUN_PWD = re.compile(r"\$\{PWD\}|\$PWD(?![A-Za-z0-9_])")
_RUN_OLDPWD = re.compile(r"\$\{OLDPWD\}|\$OLDPWD(?![A-Za-z0-9_])")
_OLDPWD_HOLD = "__solus_run_oldpwd__"


def _expand_run_vars(text: str, cwd: str) -> str:
    """Expand the variables the shell fills in for THIS RUN, not the process.

    $PWD is the directory the command runs in - the worker's scratch, or the
    shared out/ - and bash sets it to that. Expanding it from the agent's own
    environment judged a path the command never meant: `d=$PWD; echo x >
    $d/v.txt` was refused as "outside my own space" while writing inside the
    scratch it was handed (test_shell_usability, red on main until 12-16).

    $OLDPWD is not knowable from here, so it is left alone and judged as the
    variable it is: guessing it would be the same mistake in the other
    direction.
    """
    if "PWD" not in text:
        return os.path.expandvars(text)
    real = os.path.abspath(cwd or ".")
    text = _RUN_PWD.sub(real, text)
    # OLDPWD is the RUN's previous directory, which this process cannot know.
    # Holding it out of the expansion stops the agent's own environment from
    # answering for it - the same mistake as $PWD, in the other direction -
    # and leaves it a variable for confine to judge as one.
    held = _RUN_OLDPWD.sub(_OLDPWD_HOLD, text)
    expanded = os.path.expandvars(held)
    return expanded.replace(_OLDPWD_HOLD, "$OLDPWD")


def confine(path: str, cwd: str, write: bool = False,
            confined: bool = True, allow=()) -> tuple:
    """(real, reason). reason is None when this run may touch the path.

    READ AND WRITE DO NOT SHARE ONE ANSWER (main 12-12): the read-only system
    roots are readable so `cat /etc/os-release` keeps working, and a write is
    allowed only in his folder and in the worker's own scratch. A path that
    resolves under his folder while that folder is not ready is a refusal,
    never a quiet fallback to the scratch: that is the alias bug in a smaller
    room.
    """
    written = str(path or "")
    if not written:
        return written, None
    if "$" in written:
        expanded = _expand_run_vars(written, cwd)
        if "$" in expanded:
            # a path built from a variable cannot be judged, and guessing is
            # how a path escapes a check (main 12-12)
            return written, "variable"
        written = expanded
    if not written.startswith("/"):
        written = os.path.join(os.path.abspath(cwd), written)
    try:
        real = os.path.realpath(os.path.abspath(written))
    except OSError:
        real = written
    if real == "/dev/null":
        return real, None          # a sink, not a place on his device
    root = workspace_root()
    if not workspace_root_ok():
        # a bad setting is refused, never treated as "everything is inside"
        # (main 12-12, item F2): with the root at "/" every path would pass
        return real, "badroot"
    if not confined:
        # CONFINEMENT NOT IN FORCE: the host IS the device (main 12-12). A
        # path like /sdcard/DCIM is one he can really reach, the product says
        # so, and refusing it is a false refusal that hides a capability we
        # advertise. The approval card governs what happens there; the
        # guardrail only refuses what it cannot judge (a variable path) or a
        # root setting that points at the whole filesystem.
        return real, None
    under_root = (real == root or real.startswith(root + os.sep))
    under_mount = (real == WORKSPACE_MOUNT
                   or real.startswith(WORKSPACE_MOUNT + os.sep))
    if under_root and not workspace_ready():
        return real, "unready"     # his folder, not there: refuse, never reroute
    if under_root and workspace_ready():
        return real, None
    if under_mount and _MOUNT_REAL:
        return real, None          # his folder, really bound there
    # a real directory at the mount path that nothing bound is an ordinary
    # host path, not his folder (main 12-12, item A)
    for r in allow or ():
        try:
            rr = os.path.realpath(os.path.abspath(r))
        except OSError:
            continue
        if real == rr or real.startswith(rr + os.sep):
            return real, None      # the app's own data root, for the tools
    try:
        base = os.path.realpath(os.path.abspath(cwd))
    except OSError:
        base = os.path.abspath(cwd)
    if real == base or real.startswith(base + os.sep):
        return real, None
    if not write and any(real == r or real.startswith(r + os.sep)
                         for r in _SEEN_ROOTS):
        return real, None
    return real, "outside"


_WRITE_VERBS = frozenset((
    "rm", "rmdir", "unlink", "shred", "mv", "cp", "tee", "touch", "mkdir",
    "ln", "chmod", "chown", "truncate", "dd", "install",
))
_REDIR_TARGET = re.compile(r"""(?:\d*>>?)\s*([^\s'"|;&<>()]+)""")


def outside_line(real: str, written: str = "", *, action: str = "touch that",
                 shown=None) -> str:
    """What a refusal actually means, in words that are true (#337).

    THE SENTENCE PROMISED MORE THAN THE CODE DID (main 12-20). It said "I can
    only work inside my own space", and then `cat /etc/passwd` ran in the
    sandbox and handed back the file - because a READ of a system root is
    allowed by design, which confine() states in its own docstring ("READ AND
    WRITE DO NOT SHARE ONE ANSWER"). The rule is narrow and sayable: the
    system's own read-only roots may be read, and anything is written only
    inside his folder and the worker's scratch. A refusal is that rule, not a
    claim about what the machine can see.
    """
    where = shown if shown is not None else real
    line = (f"I can't {action} from here: {where} is outside the places I'm "
            "allowed to reach. I can read the system's own read-only "
            "folders, and I can only write inside my workspace.")
    if written and written != where:
        line += f" You wrote {written}."
    return line


def _write_targets(cmd: str) -> set:
    """The path tokens this command WRITES, judged per token: a redirect's
    target, or any path argument of a segment whose verb writes.

    Write is not per-command (main 12-12): `cat /etc/os-release >
    scratch/o.txt` READS a system root and writes the scratch, and judging
    the whole command as a write refused the read."""
    targets = set()
    for m in _REDIR_TARGET.findall(cmd or ""):
        targets.add(m)
    for seg in [x.strip() for x in _SEGMENT.split(cmd or "") if x.strip()]:
        words = seg.split()
        if not words:
            continue
        head = os.path.basename(words[0])
        writes = head in _WRITE_VERBS
        if head in ("sed", "perl") and any(w.startswith("-i") for w in words):
            writes = True
        if writes:
            for w in words[1:]:
                if not w.startswith("-"):
                    targets.add(w)
    return targets


def confine_cmd(cmd: str, cwd: str, confined: bool = True) -> list:
    """[(written, real, reason)] for every path token this command names that
    the run may not touch. Command-agnostic on purpose: a list of commands is
    what missed find, cat, ls, head, grep, cp, mv and tee, and a token scan
    that only looked at leading markers missed `out/../../cap/x`."""
    targets = _write_targets(cmd or "")
    bad = []
    seen = set()
    for tok in _TOK.findall(cmd or ""):
        p = tok.strip()
        # `/` is judged like any other path: skipping it let `ls /` and
        # `find /` walk the whole box unjudged (main 12-12)
        if not p:
            continue
        if p.startswith("~/"):
            p = os.path.expanduser(p)
        real, reason = confine(p, cwd, write=(p in targets),
                               confined=confined)
        if reason == "variable" and confined:
            # THE SANDBOX IS THE JUDGE HERE (main 12-16). A path built from a
            # variable cannot be judged by reading the command, and refusing
            # it refused ordinary shell (`for i in ...; do echo $i; done`).
            # Inside a proven sandbox the path is resolved at run time under
            # the same binds the command already has - his folder, a private
            # /tmp, read-only system roots, no network - so the answer is the
            # sandbox's, not a guess. With no sandbox the host IS the device
            # and nothing else is guarding the path, so the refusal stays.
            continue
        if reason and real not in seen:
            seen.add(real)
            bad.append((p, real, reason))
    return bad


def bwrap_argv(cmd: str, cwd: str, shell: str, net: bool, *,
               proc: bool = True, data_dir: str, extra_rw=()) -> list:
    """The sandboxed argv, with the launcher the probe approved.

    Empty when confinement is not proven: a caller that gets [] must not run
    the command as if it were sandboxed. proc=False leaves /proc out, for a
    host that will not mount one in a private PID namespace.

    Raises landlock.UnsafeWorkspace when a folder it would bind covers the
    app's own data folder. BWRAP CANNOT REFUSE THAT FOR US (12-17): it binds
    whatever it is handed, so a workspace or working folder set to the data
    dir puts the store and the secrets store inside the namespace - measured
    through the shell tool, `cat stick.db` returned it. The wall refuses the
    same shape with the same sentence; this is where the bind is decided, so
    it is where the bind is judged.

    data_dir IS REQUIRED AND HAS NO DEFAULT ON PURPOSE (12-17). A default
    would be a way to skip the check, and a caller that forgot it would be
    silent - the protection exists and the path that misses it says nothing,
    which is the shape this whole row is about. The app's data folder is
    something every caller in this package can be given; a caller that cannot
    say it must be changed rather than defaulted.
    """
    st = sandbox_state()
    launcher = st.get("launcher") or ""
    if not launcher:
        return []
    ws = workspace_root() if workspace_ready() else os.path.abspath(cwd)
    from . import landlock as _landlock
    for _folder in (ws, cwd, *(extra_rw or ())):
        # AN EXTRA WRITABLE BIND IS JUDGED TOO (main 12-18): the workspace and
        # the working folder were the only folders this guard looked at, so a
        # caller asking for one more rw bind could hand bwrap the store
        # itself. The exit-file folder a background job needs lives inside the
        # data dir and is not a cover of it; the data dir itself is.
        _why = _landlock.covers_store(data_dir, _folder)
        if _why:
            raise _landlock.UnsafeWorkspace(_why)
    # EXTRA WRITABLE BINDS REACH THE SANDBOX (main 12-18). build_argv has
    # taken extra_rw for a while and this function did not pass it, so a
    # caller that needed one more writable folder - a background job writing
    # its own exit status - had no way to ask for it and failed silently
    # inside the namespace.
    # THE SIBLING SCRATCHES ARE READ-ONLY (12-19, issue #48). A job's folder
    # lives inside the workspace, and the workspace is bound read-write, so
    # the bind alone let one job write another's folder - measured with two
    # real jobs before this line existed. The scratch root goes read-only and
    # the command's own folder is bound writable after it, so two jobs share
    # no writable folder. Only when the command's folder is inside the scratch
    # root: a command working in his own folder has no siblings to protect.
    lock = []
    try:
        root = os.path.realpath(scratch_root())
        here = os.path.realpath(cwd)
        if here != root and here.startswith(root + os.sep):
            lock = [root]
    except OSError:
        lock = []
    return _sandbox.build_argv(cmd, ws, cwd, launcher=launcher, net=net,
                               shell=shell, proc=proc, extra_rw=extra_rw,
                               lock_ro=lock)


def task_count() -> int:
    """Tasks this user already has, threads included.

    RLIMIT_NPROC counts EVERY task of the real uid, so a process limit is
    only meaningful as headroom. An absolute number below what the box is
    already running does not limit the command - it stops the sandbox from
    starting at all ("bwrap: Creating new namespace failed: Resource
    temporarily unavailable"), which reads like a broken box rather than a
    limit. Measured on a loaded box: 408 tasks, so a limit of 64 refused
    every command, bwrap's own clone included.
    """
    uid = os.geteuid()
    total = 0
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return 0
    for pid in pids:
        try:
            real_uid, threads = None, 1
            with open("/proc/" + pid + "/status", encoding="utf-8",
                      errors="replace") as f:
                for line in f:
                    if line.startswith("Uid:"):
                        real_uid = int(line.split()[1])
                    elif line.startswith("Threads:"):
                        threads = int(line.split()[1])
                        break
        except (OSError, ValueError, IndexError):
            continue
        if real_uid == uid:
            total += threads
    return total


def _with_landlock(inner, rules, deny_network: bool = False):
    """The child's last act before exec: put up the wall.

    Fail closed. A ruleset that cannot be applied means the command runs with
    less than the caller asked for, which is exactly the state this exists to
    prevent, so it is refused here with the reason on stderr and 126 - the
    same code the sandbox refusal uses.
    """
    def run_it():
        # THE WALL GOES UP BEFORE THE LIMITS (12-23). The preexec runs before
        # the child closes the fds it inherited, so a busy parent's child
        # still holds all of them here; inner() lowers RLIMIT_NOFILE to 1024
        # and the ruleset's own opens then failed with "Too many open files"
        # - main's CI showed it in 4 of 22 runs, as "the filesystem wall
        # could not be applied (landlock ruleset: Too many open files)".
        # Nothing in inner() needs to run outside the wall.
        from . import landlock
        why = landlock.restrict(rules, deny_network=deny_network)
        if why:
            os.write(2, ("stick: the filesystem wall could not be applied ("
                         + why + "), so nothing was run.\n").encode())
            os._exit(126)
        inner()
    return run_it


PR_SET_PDEATHSIG = 1
_PDEATHSIG_FLAG = None        # does this box's setpriv take --pdeathsig?


def setpriv_has_pdeathsig() -> bool:
    """util-linux 2.33 added --pdeathsig to setpriv; older ones refuse an
    unknown flag outright, so it is asked once rather than assumed."""
    global _PDEATHSIG_FLAG
    if _PDEATHSIG_FLAG is None:
        try:
            p = subprocess.run(["setpriv", "--help"], capture_output=True,
                               text=True, timeout=5)
            _PDEATHSIG_FLAG = "--pdeathsig" in (p.stdout + p.stderr)
        except (OSError, subprocess.SubprocessError):
            _PDEATHSIG_FLAG = False
    return _PDEATHSIG_FLAG


def _with_parent_death(inner):
    """The child dies when the thread that started it does.

    WHY THIS EXISTS (main 12-19): bwrap runs with --die-with-parent, so a
    worker the timeout SIGKILLs takes its sandboxed commands with it. With no
    bubblewrap the command ran in a session of its own (setsid, so the
    timeout can kill its group), which the worker's group kill cannot reach -
    `sleep 31337` outlived its worker, measured by
    test_worker_subprocess_timeout_kills_the_group. PR_SET_PDEATHSIG is the
    same kernel mechanism bwrap's flag uses. Its limit, said plainly: it is
    set on the shell, and bash execs a lone command into that process, but a
    pipeline's other members are its children and are not covered.

    libc is loaded in the parent, never in the forked child of a threaded
    process. A parent already gone by the time the flag lands is checked for,
    so the race the kernel leaves open is closed here.
    """
    from . import landlock as _ll
    try:
        libc = _ll._sys()
    except OSError:
        return inner
    parent = os.getpid()

    def apply():
        inner()
        try:
            libc.prctl(PR_SET_PDEATHSIG, int(signal.SIGKILL), 0, 0, 0)
        except Exception:      # noqa: BLE001 - no flag, the command still runs
            return
        if os.getppid() != parent:
            os._exit(1)
    return apply


def _keep_parent_death(argv: list) -> list:
    """setpriv's own --pdeathsig after a uid change, when it has one.

    The kernel CLEARS the parent-death signal when a process changes its
    uid or gid, so on a box that drops to the shell user the flag set before
    exec would be gone by the time the command ran. setpriv can set it again
    after the change (util-linux >= 2.33); an older setpriv is left alone.
    """
    if (argv and os.path.basename(str(argv[0])) == "setpriv"
            and any(str(a).startswith("--reuid") for a in argv)
            and setpriv_has_pdeathsig()):
        return [argv[0], "--pdeathsig=KILL"] + list(argv[1:])
    return argv


def _kernel_counts_processes_per_namespace() -> bool:
    """Linux 5.14 and later count RLIMIT_NPROC per user namespace (ucounts):
    a process limit set inside a sandbox's own user namespace counts only the
    processes in that namespace."""
    try:
        parts = os.uname().release.split(".")
        return (int(parts[0]), int(re.match(r"\d+", parts[1]).group())) >= (5, 14)
    except (ValueError, IndexError, AttributeError):
        return False


def own_process_budget(argv: list, launcher: str, nproc: int) -> tuple:
    """Give a bubblewrap command a process limit of its own: (argv, nproc
    for the preexec).

    THE LIMIT COUNTED EVERY PROCESS OF THE USER (12-23). RLIMIT_NPROC is per
    user, so "nproc more than the user has now" was a budget shared with the
    app's own threads and every other command: when the app or another job
    grew after the limit was set, the command's forks failed - bwrap's own
    clone first, as "bwrap: Creating new namespace failed: Resource
    temporarily unavailable". Reproduced 12-23: a command with a budget of 16
    failed its forks when the app made 100 threads after it started; the same
    command passed without them. That is the failure main's CI showed in 7 of
    22 runs.

    In its own user namespace the limit counts only the sandbox's processes
    (Linux 5.14+), and the user's total is checked against the limit the app
    had when the namespace was made, not against this budget. So bwrap gets
    --unshare-user and the budget is set inside, by prlimit, on the command
    itself; the preexec sets none. A fork bomb in the sandbox still stops at
    nproc. Where the kernel or prlimit is missing, nothing changes: the old
    headroom limit is used."""
    if nproc <= 0 or not launcher or launcher not in argv \
            or not _kernel_counts_processes_per_namespace():
        return argv, nproc
    prlimit = shutil.which("prlimit")
    if not prlimit or not prlimit.startswith("/usr/"):
        return argv, nproc      # inside the sandbox only /usr is there
    at = argv.index(launcher)
    try:
        dash = argv.index("--", at + 1)
    except ValueError:
        return argv, nproc
    out = list(argv[:at + 1])
    if "--unshare-user" not in argv[at + 1:dash]:
        out.append("--unshare-user")
    out += argv[at + 1:dash + 1]
    out += [prlimit, f"--nproc={int(nproc)}"]
    out += argv[dash + 1:]
    return out, 0


def _limits(cpu_s: int, mem_mb: int, fsize_mb: int, nproc: int):
    import resource

    def apply():
        # THE CHILD'S OWN UMASK (main 12-16). The app runs under umask 0077
        # (privatefs.harden), and a shell command inherits it: every file the
        # shell writes comes out 0600 owned by the shell user, which the
        # daemon - same group, different uid - then cannot read. The scratch
        # is shared through that group, so the child writes 0660: readable
        # across the boundary it exists for, still closed to everyone else.
        try:
            os.umask(0o007)
        except OSError:      # noqa: BLE001 - a umask never blocks a command
            pass

        def setl(which, soft):
            try:
                _, hard = resource.getrlimit(which)
                if hard != resource.RLIM_INFINITY:
                    soft = min(soft, hard)
                resource.setrlimit(which, (soft, hard))
            except (ValueError, OSError):
                pass
        setl(resource.RLIMIT_CPU, cpu_s)
        if mem_mb > 0:
            setl(resource.RLIMIT_AS, mem_mb * 1024 * 1024)
        setl(resource.RLIMIT_FSIZE, fsize_mb * 1024 * 1024)
        setl(resource.RLIMIT_NOFILE, 1024)
        if nproc > 0 and hasattr(resource, "RLIMIT_NPROC"):
            # headroom, not an absolute count: see task_count()
            setl(resource.RLIMIT_NPROC, nproc + task_count())
        os.setsid()
    return apply


_SAFE_READ = ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/etc",
              "/proc", "/dev", "/sys", "/tmp")


def is_workspace_path(p: str) -> bool:
    """Is this path in his folder, by either spelling? Pure: no existence
    check, because this decides what must NOT be rewritten."""
    root = workspace_root()
    for r in (root, WORKSPACE_MOUNT):
        if p == r or p.startswith(r + os.sep):
            return True
    return False


def reroute_absolute_paths(cmd: str, out: str) -> tuple:
    """A write to an absolute path outside the scratch (/data, /home, ...)
    lands on the sandbox's throwaway root and vanishes with exit 0 (or,
    unsandboxed, touches the real host). Reroute those paths under the
    scratch, consistently within the command, and say where they went."""
    out = os.path.abspath(out)
    moved = []

    def _passes_through(p: str) -> bool:
        """Is this path under a pass-through root?

        A PATH BOUNDARY, NOT A PREFIX (12-17). `p.startswith(_SAFE_READ)`
        treated /etcX and /tmpfoo as inside /etc and /tmp: they were left
        unrewritten, landed on the read-only sandbox root, and the command
        failed with "Read-only file system" instead of the note that says the
        write went to the scratch. The tuple holds directories, so the match
        is the root itself or a child of it.
        """
        for root in _SAFE_READ:
            if p == root or p.startswith(root + "/"):
                return True
        return False

    def _sub(m):
        p = m.group(0)
        if _passes_through(p) or p == out \
                or p.startswith(out + os.sep):
            return p
        # NOTHING ABOUT HIS FOLDER IS REWRITTEN (main 12-12). Rerouting
        # /storage/emulated/0/Stick/... or /workspace/... into the throwaway
        # rootfs is what made the mount unreachable by design: the bind was
        # never used and a delete of a real file answered "exit 0 (absolute
        # paths land in your scratch instead)" - the REG-675 lie again.
        if is_workspace_path(p):
            return p
        real = os.path.join(out, "rootfs", p.lstrip("/"))
        if (p, real) not in moved:
            moved.append((p, real))
        return real

    # A GLOB IS NOT A PATH (main 12-16): `case $SHELL in */bash)` and
    # `echo */*.txt` were rewritten as if `*/bash` were an absolute path, so
    # a case pattern matched the wrong branch. A token that starts with a
    # glob character is left exactly as it was typed.
    new = re.sub(r"(?<![\w./=~*-])(/[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*)",
                 _sub, cmd)
    return new, moved


def network_needs_a_sandbox(cfg=None) -> bool:
    """Would a network command be refused here because the box cannot prove
    its sandbox? The one question the card path has to ask before it offers an
    approval: a card is not enough when confinement cannot be proven.

    `cfg` is the loaded config, so limits.shell_network_unsandboxed is read
    here as well as the variable (see network_when_unsandboxed)."""
    try:
        st = sandbox_state()
    except Exception:      # noqa: BLE001 - an unmeasurable box is not proven
        return not network_when_unsandboxed(cfg)
    return st.get("state") != "passed" and not network_when_unsandboxed(cfg)


def network_when_unsandboxed(cfg=None) -> bool:
    """May a network command run on a box with no proven sandbox?

    Off by default. The netns is what keeps a shell off the network, so
    without it the command is refused rather than handed the host's reach.
    STICK_SHELL_NETWORK_UNSANDBOXED=1 (or limits.shell_network_unsandboxed)
    turns it back on for a deployment that has decided otherwise.

    THE CONFIG SWITCH NEVER REACHED THE CARD (main 12-19). This read only the
    variable, and the card gate (network_needs_a_sandbox) calls it, so a
    deployment that set limits.shell_network_unsandboxed: true - the switch
    config.example.yaml documents - was still refused at the card, while the
    runner, which is handed the config value, would have run it. With `cfg`
    given, the config switch counts here exactly as the variable does.
    """
    env = str(os.environ.get("STICK_SHELL_NETWORK_UNSANDBOXED", "")) \
        .strip().lower()
    if env in ("1", "true", "yes", "on"):
        return True
    return cfg is not None and \
        getattr(cfg, "shell_network_unsandboxed", False) is True


def require_sandbox_state() -> dict:
    """{"state": ..., "reason": ...} for the "must this box be confined" switch.

    Three states, not two (main 12-16), because a box that said no and a box
    that could not be asked want different answers:

      "required"      STICK_REQUIRE_SANDBOX is set, or the config says
                      limits.shell_sandbox_required
      "not_required"  nothing says so: no variable, no config file, or a
                      config that loads and says false. A Fresh box is here.
      "cannot_tell"   a config file IS there and cannot be read or parsed, so
                      the promise inside it cannot be seen. Reading that as
                      "not_required" is how an unreadable config quietly
                      becomes a config that says no, so it is the strict
                      answer: the shell is refused and the reason is said.

    The state/reason pair follows nanobot's sandbox_check (HKUDS/nanobot,
    agent/tools/sandbox_check.py), which keeps "disabled" and "unavailable"
    apart for the same reason and lands a ConfigLoadError in "unavailable"
    rather than in "off"; the sandbox probe in stick/sandbox.py came from
    there too. This reads the file itself and does not go through
    config.load(): that loader writes the config's env map into this process,
    which a check run on every shell command must not do.
    """
    env = str(os.environ.get("STICK_REQUIRE_SANDBOX", "")).strip().lower()
    if env:
        return {"state": "required" if env in ("1", "true", "yes", "on")
                else "not_required", "reason": ""}
    path = str(os.environ.get("STICK_CONFIG", "") or "").strip() \
        or "config.yaml"
    if not os.path.exists(path):
        # no config at all is a Fresh box: it says nothing, so nothing is
        # required. Only a file that exists and cannot be read is strict.
        return {"state": "not_required", "reason": ""}
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
        if path.endswith(".json") or text.lstrip().startswith("{"):
            raw = json.loads(text)
        else:
            import yaml
            raw = yaml.safe_load(text)
        if not isinstance(raw, dict):
            raise ValueError("the file is not a mapping")
        limits = raw.get("limits") or {}
        if not isinstance(limits, dict):
            raise ValueError("limits is not a mapping")
    except Exception as e:                # noqa: BLE001
        return {"state": "cannot_tell",
                "reason": (f"the config at {path} could not be read "
                           "(" + words(e) + "), so this box cannot tell "
                           "whether shell commands must be confined")}
    req = bool(limits.get("shell_sandbox_required", False))
    return {"state": "required" if req else "not_required", "reason": ""}


def require_sandbox() -> bool:
    """Is this box set to run shell commands only inside a proven sandbox?

    STICK_REQUIRE_SANDBOX=1 (the deploy check reads the same variable) or
    limits.shell_sandbox_required in the config. Off by default: the device
    profile has no bwrap, and a box that says nothing keeps working. A config
    that exists and cannot be read counts as required: a box cannot say no in
    a file nobody can read.
    """
    return require_sandbox_state()["state"] in ("required", "cannot_tell")


def run(cmd: str, cwd: str, timeout: int, out_file, *, env_extra=(),
        env_set=None, err_file=None,
        mem_mb: int = 2048, fsize_mb: int = 512, nproc: int = 512,
        sandbox: bool = True, net: bool | None = None,
        require: bool | None = None, network_unsandboxed: bool | None = None,
        landlock_allow=None, landlock_deny_network: bool = False,
        data_dir: str, scope: str = ""):
    """Run cmd; returns (returncode, note). A timeout kills the process
    group (children too) and returns rc 124 with a note.

    A sandbox that is asked for and cannot be proven does not silently become
    no sandbox: the note says why, and with require=True (or
    STICK_REQUIRE_SANDBOX=1) the command is not run at all.

    err_file: when given, stderr goes there instead of into out_file, so a
    caller can report the two streams apart (codeexec does).

    landlock_allow: what a landlock wall may let this command reach, from
    landlock.allow_list(). It is applied in the child after fork and before
    exec, and ONLY on the unconfined branch - bwrap mounts inside its own
    namespace and a wall around the launcher would break it. A wall that
    cannot be applied refuses the command (exit 126) rather than running it
    with less than the caller asked for.

    landlock_deny_network: also deny TCP connect in that wall. It is the
    caller's decision because it follows the same approval the network rule
    does: an unapproved command gets no TCP at all, and an approved one is
    not denied by the wall it was approved through.

    data_dir: the app's own data folder. The folders bwrap would bind are
    judged against it before the argv is built, and a folder that covers it
    refuses the command (126) - bwrap binds whatever it is given, so it would
    otherwise put the store inside the namespace (12-17).

    env_set: values THIS CALLER sets itself, never ones taken from the app's
    environment - an allowlisted name is not a value (PYTHONUNBUFFERED=1).
    Nothing here may carry a secret: the app's own environment never reaches
    a child, and this is not a way round that.
    """
    shell = os.environ.get("SHELL")
    if not shell or not os.path.exists(shell):
        shell = shutil.which("bash") or "/bin/sh"
    env = scrub_env(env_extra)
    for k, v in (env_set or {}).items():
        if k and v is not None:
            env[str(k)] = str(v)
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    # NO NETWORK BY FIRST WORD (main 12-16): a list of verbs that get the
    # network is a hole, not a convenience - any injected line can start with
    # curl, and together with a command that can read the key file that is an
    # exfiltration path. A command gets the network only when a caller passes
    # net=True, which is what an approval for that call does.
    allow_net = False if net is None else bool(net)
    note = ""
    wall = None            # a landlock allowlist, on the unconfined branch
    cmd, moved = reroute_absolute_paths(cmd, cwd)
    _bad = [a for a, _ in moved if is_workspace_path(a)]
    if _bad:
        # cannot happen while the skip above is in place; if it ever does,
        # refuse instead of rewriting his folder into a throwaway
        return 126, (f" (refused: {_bad[0]} is in his folder and is not "
                     "rewritten into the sandbox)")
    for _, real in moved:
        # a redirect into a rerouted path needs its folder to exist
        try:
            os.makedirs(os.path.dirname(real), exist_ok=True)
        except OSError:
            pass
    st = sandbox_state() if sandbox else {"state": "off", "reason": ""}
    may_net = (network_when_unsandboxed() if network_unsandboxed is None
               else bool(network_unsandboxed))
    if allow_net and st.get("state") != "passed" and not may_net:
        # NO NETWORK PATH WITHOUT A SANDBOX (stick/egress.py). Inside the
        # sandbox the netns is the enforcement; with no sandbox a network
        # command would reach the host's own network, which is the one thing
        # a shell may not do on its own. A plain line, before anything runs.
        return 126, (" (refused: that command needs the network and this box "
                     "cannot prove its sandbox, so it would reach the "
                     "network directly. Nothing was run. Use a tool that has "
                     "a network path, such as web_fetch.)")
    must = require_sandbox() if require is None else bool(require)
    if sandbox and st.get("state") == "passed":
        # DROP FIRST, THEN CLEAR, THEN EXEC (main 12-16): the command runs as
        # the shell user, and bwrap itself runs with no capabilities at all.
        ident = shell_identity()
        # the probe decides whether this box can mount a /proc for a private
        # PID namespace; when it cannot, the command gets none and the note
        # says so EVERY time, because the command that trips over it is the
        # one where it matters (main 12-16)
        _proc = not bool(st.get("no_proc"))
        try:
            argv = _exec_prefix(ident) + bwrap_argv(cmd, cwd, shell,
                                                    allow_net, proc=_proc,
                                                    data_dir=data_dir)
        except _UnsafeWorkspace as e:
            # A BIND THAT WOULD PUT THE STORE IN THE NAMESPACE IS REFUSED, not
            # narrowed (12-17): the folder is the command's whole workspace, so
            # there is no smaller bind that keeps it useful.
            return 126, f" (refused: {e})"
        argv, nproc = own_process_budget(
            argv, str(st.get("launcher") or ""), nproc)
        note = "" if allow_net else " (no network)"
        if not _proc:
            note += (" (no /proc inside: this host will not mount one in a "
                     "private PID namespace, so a command that reads /proc "
                     "will not find it)")
        note += _identity_note(ident)
        kw = {}
    elif sandbox:
        # THE LADDER (12-19): bubblewrap could not prove itself here, so the
        # next rungs are asked in order - landlock, then firejail - and when
        # none of them confines, the command is REFUSED. The old answer was a
        # note saying nothing confined it, and a note is not a wall: the box
        # that read it still ran the command as the user that holds the keys.
        # THE FOURTH RUNG IS NEVER CHOSEN ON A BOX THAT REQUIRES A SANDBOX
        # (12-19): that box asked for confinement, so it gets the refusal. On
        # any other box the command runs unconfined and the result says so,
        # because a missing package must not become an agent that cannot run a
        # single command.
        pick = _conf.choose(workspace_root(), data_dir,
                            allow_unconfined=not must)
        if not pick.get("proven") and pick.get("rung") != _conf.UNCONFINED:
            if must:
                # the box promised confinement and has none: the sentence is
                # about the promise, not about which rung was missing
                # THE LADDER'S OWN SENTENCE, NOT BWRAP'S (12-19): on a box
                # that requires confinement the reader needs to know all three
                # were tried, not only that bubblewrap is missing.
                _why = str(require_sandbox_state().get("reason") or "") \
                    or str(pick.get("refusal") or "") or sandbox_reason()
                return 126, (" (refused: " + _why + "; this box runs "
                             "shell commands only inside the sandbox, so "
                             "nothing was run)")
            return 126, " (refused: " + str(pick.get("refusal") or "") + ")"
        argv = [shell, "-c", cmd]
        kw = {"cwd": cwd}
        if pick.get("rung") == _conf.UNCONFINED:
            # the honest rung: it ran, and nothing confined it
            note = " (" + str(pick.get("note") or "") + ")"
        elif pick.get("rung") == "landlock":
            wall = list(landlock_allow or [])
            _built_here = False
            if not wall:
                # NO CALLER-SUPPLIED WALL: build the same one the shell tool
                # would have built, from the real allowlist, for this folder.
                try:
                    wall = _conf.landlock_rules(cwd, data_dir)
                    _built_here = True
                except _UnsafeWorkspace as e:
                    return 126, f" (refused: {e})"
            # A WALL THIS FUNCTION BUILT WITHHOLDS THE NETWORK BY DEFAULT
            # (12-19): the bwrap path does it with a netns, so a wall that
            # left TCP open would be a weaker confinement than the rung above
            # it. A wall the CALLER built keeps the caller's own flag, which
            # follows the approval its network rule already asked for.
            landlock_deny_network = bool(landlock_deny_network) or (
                _built_here and not allow_net)
            net_bit = ("and denies its TCP connects (UDP is not covered: "
                       "landlock has no rule for it)"
                       if landlock_deny_network else
                       "and its TCP connects are allowed for this approved "
                       "call")
            note = (" (no bubblewrap sandbox: " + sandbox_reason() +
                    "; landlock confines this command to "
                    + str(wall[0].get("path") or "its own folder")
                    + ", " + net_bit + ")")
        else:
            # FIREJAIL (12-19): a real jail, and probe_firejail proved it
            # confines before this branch was reachable.
            argv = _conf.firejail_argv(cmd, cwd, shell, net=allow_net,
                                       launcher=str(pick.get("launcher") or ""),
                                       data_dir=data_dir)
            note = (" (no bubblewrap sandbox: " + sandbox_reason() +
                    "; firejail confines this command to its folder and "
                    "hides the app's own files"
                    + ("" if allow_net else ", with no network") + ")")
        # the same identity rule as the bwrap path: never run the command as
        # the user that holds the keys when a shell user can be used
        ident = shell_identity()
        if ident["can_drop"]:
            argv = _exec_prefix(ident) + argv
            note += _identity_note(ident)
        elif ident["set"]:
            note += " (NOT " + str(ident["why"]) + ")"
    else:
        # NOTHING WAS ASKED FOR (the device profile): the host is the device,
        # a reachable path runs, and the approval card governs it.
        argv = [shell, "-c", cmd]
        kw = {"cwd": cwd}
        if landlock_allow:
            wall = list(landlock_allow)
        if wall:
            # A WALL IS NOT A SANDBOX, AND THE NOTE SAYS WHICH ONE IT HAS
            # (12-17): saying "nothing confines this command" next to a
            # landlock wall would be false in the other direction. Since the
            # network half landed it also has to say what happened to TCP -
            # and that UDP is not covered, because landlock has no UDP rule.
            net_bit = ("and denies its TCP connects (UDP is not covered: "
                       "landlock has no rule for it)"
                       if landlock_deny_network else
                       "and its TCP connects are allowed for this approved "
                       "call")
            note = (" (no bubblewrap sandbox: " + sandbox_reason() +
                    "; landlock confines this command to "
                    + str(wall[0].get("path") or "its own folder")
                    + ", " + net_bit + ")")
        # no proven sandbox: do not run the command as the user that holds the
        # keys. setpriv drops to the shell user before the shell starts, so
        # nothing of the app's identity is left to inherit.
        ident = shell_identity()
        if ident["can_drop"]:
            # the caps were for the uid change only: a command that kept
            # CAP_SETUID could become root, which is not a shell user
            argv = _exec_prefix(ident) + argv
            note += _identity_note(ident)
        elif ident["set"]:
            note += " (NOT " + str(ident["why"]) + ")"
    if moved:
        note += " (absolute paths land in your scratch instead: " \
            + "; ".join(f"{a} is {b}" for a, b in moved[:3]) \
            + ". Use those paths from now on.)"
    pre = _limits(int(timeout) + 5, mem_mb, fsize_mb, nproc)
    if wall:
        pre = _with_landlock(pre, wall, deny_network=landlock_deny_network)
    # a command in a turn ends with the thread that waits for it, the way
    # bwrap's --die-with-parent ends it (a background job does not: bgjob
    # builds its own preexec and outlives the turn on purpose)
    pre = _with_parent_death(pre)
    argv = _keep_parent_death(argv)
    _gen = _STOP_GEN          # what the stop generation was as we started
    _scope = str(scope or "")
    _scope_gen = _SCOPE_GEN.get(_scope, 0) if _scope else 0
    if _scope and _scope in _STOPPED_SCOPES:
        # the task this belongs to was stopped while the tool call was in
        # flight: it does not start now and then report success (12-18)
        return 130, " (stopped before it started)"
    p = subprocess.Popen(argv, env=env, stdout=out_file,
                         stderr=(subprocess.STDOUT if err_file is None
                                 else err_file),
                         stdin=subprocess.DEVNULL,
                         preexec_fn=pre, **kw)
    _LIVE[p.pid] = p
    if _scope:
        _SCOPE[p.pid] = _scope
    if _STOP_GEN != _gen or (
            _scope and _SCOPE_GEN.get(_scope, 0) != _scope_gen):
        # A STOP LANDED WHILE THIS COMMAND WAS STARTING (12-18): the sweep
        # had already run and could not see a pid that did not exist yet, so
        # the command would have run to completion after "Stopped". It dies
        # here instead, by the same ladder the timeout uses.
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(p.pid, sig)
            except (ProcessLookupError, PermissionError):
                break
            try:
                p.wait(timeout=2)
                break
            except subprocess.TimeoutExpired:
                continue
        _LIVE.pop(p.pid, None)
        _SCOPE.pop(p.pid, None)
        return 130, " (stopped as it started)"
    try:
        p.wait(timeout=timeout)
        return p.returncode, note
    except subprocess.TimeoutExpired:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(p.pid, sig)
            except (ProcessLookupError, PermissionError):
                break
            try:
                p.wait(timeout=3)
                break
            except subprocess.TimeoutExpired:
                continue
        return 124, f" (timed out after {timeout}s, process group killed)"
    finally:
        _LIVE.pop(p.pid, None)
        _SCOPE.pop(p.pid, None)
