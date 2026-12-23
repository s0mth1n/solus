"""What a shell command may not do on a box with no wall in front of it.

WHY THIS EXISTS. On a box where bubblewrap cannot prove itself and the daemon
cannot drop to a shell user, a command runs as the daemon: same uid, same
files, his keys included. The only signal today is a parenthetical on the
result, which reads as a success. That is the box this covers, and a note is
not a wall.

This is the floor under that case, and it is WIRED AND ON BY DEFAULT (row
131, 12-17). It was written inert - `unconfined_refuse` defaulted False and
nothing called it - and the row could not be scored closed while a box with
no wall behaved as it always had. It is called by the shell tool and by
start_command before anything is launched, and `will_be_confined()` decides
whether the wall is really there, so a call site cannot pass a setting off as
a proof.

It is a floor, not a blanket refusal: a command that names nothing off
limits, wants no network and can be read still runs on such a box, with the
note that says so.

THE PROTECTED SET IS THE DENY RULE'S OWN FUNCTION, CALLED (condition 3). It
does not re-derive a list. deny.refuse_command() is the same check every other
tool goes through, so "a place no tool may touch" has one definition in this
tree and this predicate cannot drift from it. Measured on the deployed shape
(EnvironmentFile=/etc/solus/solus.env, config /etc/solus/config.yaml, data
/var/lib/solus, per deploy/solus.service and install.sh), that function refuses
the env file, the git token file, the config, the data dir with its databases
and private files, and ~/.ssh. An earlier version of this module rebuilt the
set from deny.secret_files() and deny.extra_roots() and missed ~/.ssh
entirely: the rebuilt set looked derived and was thin. Calling the rule is the
only version of "one definition" that survives someone adding a place to it.

WHAT IT DOES NOT COVER, said plainly: the deny rule names a handful of places.
A key parked somewhere else - /etc/solana/key.json, /etc/shadow - is not
refused by it, and this predicate inherits that. That is the rule's scope, not
a gap this module may patch: the place to add one is paths.deny in the config,
which extra_roots() already reads, or deny.py itself, which is a change to
every tool and needs its own decision.

DEFAULT DENY ON ANYTHING IT CANNOT PARSE (condition 1). A command whose
structure cannot be read is refused rather than allowed with a note. The
shapes are the ones risk.cannot_see() names: quoting that does not close, a
substitution whose end cannot be found, nesting past three levels. They are
reachable in ordinary work (a heredoc with an unclosed substitution, a model
getting its quoting wrong) and three of them were real bypasses once.

IT IS A CONJUNCTION, NOT A PROPERTY. The box measured on 12-17 holds because
three separate things hold at once: bubblewrap is present at /usr/bin/bwrap,
the drop to the shell user works in-process at command launch, and
STICK_REQUIRE_SANDBOX, set to 1, makes a failed probe refuse instead of
run. None of
the three is a property of the deployment; any one of them going missing is
exactly the case this predicate covers. A reader who takes "the sandbox works"
as a fact will not look again, which is how the stale note about that box
survived eight days.

MEASURE THE PREFIXED ARGV. A bare bubblewrap run as the shell user with the
ambient CAP_SETUID/CAP_SETGID still held exits 1 with "Unexpected capabilities
but not setuid". That reads as a broken sandbox and is not one: the launch goes
through a setpriv prefix that drops the ids and clears the caps before exec, so
anything checking confinement has to run the prefixed argv, not a bare bwrap,
or it will misread a working box.
"""
from __future__ import annotations

import re

# an environment dump, in the spellings that carry the daemon's variables
_ENV_DUMP = re.compile(
    r"(?<![\w.-])(env|printenv|set)\b(?![\w.-])"
    r"|\$\{?[A-Z_][A-Z0-9_]*\}?")
# AND THE OTHER WAY TO THE SAME VARIABLES (12-17): a process's environment is
# a file, and on a box that runs the command as the daemon that file is the
# daemon's - provider keys and the bot token included. `cat /proc/1234/environ`
# is neither an env dump by the pattern above nor a path the deny rule names,
# so it was measured running and returning the keys.
_PROC_ENVIRON = re.compile(r"/proc/\S*environ\b")


def _line(why: str) -> str:
    """The one sentence a refusal says: what, and that nothing ran."""
    w = str(why or "").strip().rstrip(".")
    return ("I didn't run that. Nothing on this box confines a shell command, "
            f"so it would run as me with my keys: {w}. Nothing was run.")


def will_be_confined(cfg) -> bool:
    """Whether a command launched right now would run inside a proven sandbox.

    THE SETTING IS NOT THE ANSWER (12-17): shell_sandbox says what was asked
    for, and the probe says what is in force. A box with the setting on and a
    probe that fails is exactly the box this module covers, so the probe is
    what is read here - and anything that cannot be read counts as no wall.
    """
    try:
        from . import shellrun
        if not bool(getattr(cfg, "shell_sandbox", True)):
            return False
        return shellrun.sandbox_state().get("state") == "passed"
    except Exception:                      # noqa: BLE001
        return False


def refusal(cmd: str, cfg, confined: bool = False,
            network_allowed: bool = False, parse: bool = True,
            filesystem: bool = True) -> str:
    """Why this command may not run unconfined, or "" when it may.

    `confined` is what the box PROVED, not what the config asked for: pass
    `will_be_confined(cfg)` rather than `cfg.shell_sandbox`. It defaults to
    False, which is the fail-closed reading for a caller that did not work it
    out. Every check here fails closed - an exception inside a rule means the
    command cannot be cleared, not that it may run.
    """
    if confined or not getattr(cfg, "unconfined_refuse", False):
        return ""
    text = str(cmd or "")
    if not text.strip():
        return ""
    from . import deny, risk, shellrun

    # TWO OF THE ARMS ARE A FALLBACK WHEN A WALL IS UP (12-17).
    # `filesystem=False` is a caller saying a landlock wall is on this
    # command's process: the wall stops a path whatever it is spelled like, so
    # the parse table and the deny rule are the defence for a box WITHOUT one.
    # The network and the /proc environ arms stay, because the wall covers
    # neither. `parse=False` is a caller passing code rather than a command
    # line: the parse table is shell quoting, and `print("$(unclosed")` is a
    # python string - a floor that refuses honest code is one people route
    # around.

    # 1. DEFAULT DENY ON ANYTHING IT CANNOT PARSE
    if parse and filesystem:
        try:
            why = risk.cannot_see(text)
        except Exception as e:             # noqa: BLE001 - unreadable is refused
            why = str(e) or "the command could not be read"
        if why:
            return _line(f"this command cannot be read: {why}")

    # 2. THE DENY RULE ITSELF, called rather than rebuilt
    if filesystem:
        try:
            denied = deny.refuse_command(text, cfg)
        except Exception:                  # noqa: BLE001 - cannot tell, so refuse
            denied = ("the rule that says which places are off limits could "
                      "not run")
        if denied:
            return _line(denied)

    # 3. THE NETWORK, and an environment dump
    try:
        wants_net = shellrun.wants_network(text)
    except Exception:                      # noqa: BLE001 - cannot tell, so refuse
        return _line("whether this reaches the network could not be read")
    # `network_allowed` is a caller saying a rule ahead of this one already
    # decided the network for this command (an approval for that one call).
    # The environment-dump arm below still runs: an approval for the network
    # is not an approval to send the daemon's own variables with it.
    if wants_net and not network_allowed:
        return _line("this one could reach the network as me and carry "
                     "anything it can read")
    if _PROC_ENVIRON.search(text):
        return _line("this one reads a process's environment, which is where "
                     "my keys are kept")
    if _ENV_DUMP.search(text) and ("|" in text or ">" in text):
        return _line("this one passes my own environment somewhere")
    return ""
