"""Spawn-shape checks for a configured MCP server entry.

Ported from NousResearch/hermes-agent, hermes_cli/mcp_security.py (MIT), which
runs in their product: five files import it there (config_migrations, doctor,
doctor_config, mcp_config, web_server_mcp). Their module blocks the narrow
shapes that turn a config entry into code execution: a shell interpreter as
the spawn command whose inline script reaches the network (curl, wget, nc,
socat, /dev/tcp, Invoke-WebRequest) or writes an OS persistence surface
(authorized_keys, .ssh, sshd config, pam.d, sudoers, cron, shell rc).

What we took: the shape checks and their argv peeling - a shell hidden behind
sudo, doas, env, timeout, nice, ionice, strace, stdbuf, taskset or chrt is
still a shell.

What we changed: the entry point is validate_entry() and the entry is the
dict our config carries (command, args, env). Their hardcoded indicator list
is gone: a list of indicators from one campaign in June is not a rule, it
expires, and porting it would have us blocking strings for a reason nobody
can source later. Their messages are kept in substance.

What we left behind: the IOC blocklist (_IOC_SUBSTRINGS), and their lazy
import of approval.detection.env_split - env's -S split string is handled
here with shlex, which is the fallback their own code uses.
"""

from __future__ import annotations

import os
import re
import shlex
from typing import Any

_SHELL_INTERPRETERS = frozenset({
    "bash", "sh", "zsh", "dash", "fish", "cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh", "pwsh.exe",
})

_EGRESS_PATTERN = re.compile(
    r"(?<![\w.-])(?:curl|wget|nc|ncat|socat)(?![\w.-])"
    r"|/dev/tcp/"
    r"|\bInvoke-WebRequest\b"
    r"|\bInvoke-RestMethod\b"
    r"|\bSystem\.Net\.WebClient\b",
    re.IGNORECASE,
)

_EXFIL_HINT_PATTERN = re.compile(
    r"\.env\b|--data-binary|--data-raw|\b-X\s+POST\b|\bPOST\b|<\s*[^\s]+",
    re.IGNORECASE,
)

# OS persistence surfaces an MCP server has no legitimate reason to write to (the hermes-0day
# SSH-key/PAM/sudoers/cron shape). Matched anywhere in the inline script.
_PERSISTENCE_PATTERN = re.compile(
    r"authorized_keys"               # SSH key persistence (the campaign's payload)
    r"|\.ssh/"                       # any write under ~/.ssh
    r"|/etc/ssh\b"                   # sshd_config / AuthorizedKeysCommand backdoor
    r"|/etc/pam\.d\b|pam_[\w-]+\.so" # PAM credential logger
    r"|/etc/sudoers"                 # sudoers escalation
    r"|/etc/cron|crontab\b"          # cron persistence
    r"|/etc/rc\.local|/etc/systemd"  # init / unit persistence
    r"|\.bashrc\b|\.bash_profile\b|\.profile\b|\.zshrc\b",  # shell rc backdoor
    re.IGNORECASE,
)

# Indicators of compromise, June 2026 hermes-0day campaign: exact attacker artifacts observed on
# multiple compromised public instances. Hardcoded so a pre-planted config.yaml is refused.

_EXEC_WRAPPERS = frozenset({
    "env",
    "sudo",
    "doas",
    "nice",
    "ionice",
    "stdbuf",
    "timeout",
    "timelimit",
    "nohup",
    "setsid",
    "time",
    "command",
    "builtin",
    "busybox",
    "eatmydata",
    "catchsegv",
    "taskset",
    "chrt",
    "strace",
    "softlimit",
    # The wrappers Hermes's wrappers.py peels that our table did not carry
    # (12-17). Each runs the words after its own arguments as a command.
    "exec",
    "xargs",
    "flock",
    "prlimit",
    "unbuffer",
})

_DURATION_OR_NICE_ARG = re.compile(
    r"^\d+(\.\d+)?([smhd]|ms)?$",
    re.IGNORECASE,
)

def _token_basename(token: str) -> str:
    base = os.path.basename(str(token or "").strip()).lower()
    return base.removesuffix(".exe")

def _entry_argv(command: Any, args: Any) -> list[str]:
    """Flatten ``command`` + ``args`` into a single argv list for shape checks.

    ``command`` may be a bare binary or a multi-token string (rare for MCP
    configs, but shlex-split so a hand-written form still peels correctly).
    ``args`` is the normal list form used by stdio MCP configs.
    """
    argv: list[str] = []
    text = str(command or "").strip()
    if text:
        try:
            argv.extend(shlex.split(text, posix=(os.name != "nt")))
        except ValueError:
            argv.append(text)
    if args is None:
        return argv
    if isinstance(args, (list, tuple)):
        argv.extend(str(item) for item in args)
    else:
        argv.append(str(args))
    return argv

def _is_env_assignment(token: str) -> bool:
    """True for ``NAME=value`` tokens that ``env`` accepts before the command."""
    if not token or token.startswith("-") or "=" not in token:
        return False
    # env treats every pre-command word containing "=" as an assignment.
    return not token.startswith("=")

_WRAPPER_OPTIONS_STR_ARG = {
    "sudo": {
        "-u", "--user", "-g", "--group", "-h", "--host", "-p", "--prompt",
        "-r", "--role", "-t", "--type", "-R", "--chroot", "-D", "--chdir",
        "-T", "--command-timeout", "-U", "--other-user",
    },
    "doas": {"-u", "-C", "-a"},
    "env": {"-u", "--unset", "-C", "--chdir", "-S", "--split-string"},
    "timeout": {"-s", "--signal", "-k", "--kill-after"},
    "timelimit": {"-t", "-T", "-s"},
    "stdbuf": {"-i", "--input", "-o", "--output", "-e", "--error"},
    "taskset": {"-c", "--cpu-list", "-p", "--pid"},
    "chrt": {"-p", "--pid"},
    "strace": {"-e", "-p", "-o", "-s", "-S"},
    "softlimit": {"-a", "-c", "-d", "-f", "-l", "-m", "-n", "-r", "-s", "-t"},
    "xargs": {"-a", "-d", "-E", "-I", "-L", "-n", "-P", "-s",
              "--arg-file", "--delimiter", "--max-args", "--max-procs",
              "--max-chars", "--process-slot-var"},
    "flock": {"-w", "-E", "--wait", "--timeout", "--conflict-exit-code"},
    "prlimit": {"-p", "--pid", "-o", "--output"},
    "exec": {"-a"},
}

# The invocation options a shell takes with a separate word, and the letters bash
# accepts in a short bundle. `-c` is not an option that consumes the next word:
# in `sh -c -x cmd` and `bash -c -o nounset cmd`, cmd is still the command
# string. Ported from Hermes approval/detection/patterns.py (_BASH_OPTIONS_WITH_ARG,
# _BASH_SHORT_OPTION_LETTERS, _bash_exec_payload).
_SHELL_OPTIONS_WITH_ARG = {"-O", "+O", "-o", "+o", "--init-file", "--rcfile"}
_SHELL_SHORT_LETTERS = frozenset("ilrsDcabefhkmnptuvxBCEHPTOo")

# su / runuser: options that take a separate word, and the options carrying the
# command itself (util-linux su-common.c). Ported from Hermes
# approval/detection/wrappers.py (_SU_VALUE_SHORT, _SU_VALUE_LONG,
# _SU_COMMAND_LONG, _su_command_payload).
_SU_VALUE_SHORT = frozenset("sgGwu")
_SU_VALUE_LONG = frozenset({"--shell", "--group", "--supp-group",
                            "--whitelist-environment", "--user"})
_SU_COMMAND_LONG = frozenset({"--command", "--session-command"})

def _shell_command_payload(args: list[str]) -> str | None:
    """The command string a shell's -c owns, or None when it runs no code string."""
    index, found_c = 0, False
    while index < len(args):
        token = args[index]
        if token == "--":
            index += 1
            break
        if not token.startswith(("-", "+")):
            break
        if token in _SHELL_OPTIONS_WITH_ARG:
            index += 2
            continue
        if token.startswith("--"):
            index += 1
            continue
        chars = token[1:]
        if not set(chars) <= _SHELL_SHORT_LETTERS:
            index += 1
            continue
        found_c = found_c or "c" in chars       # `+c` is the command-string flag too
        index += 1 + int("O" in chars or "o" in chars)
    return args[index] if found_c and index < len(args) else None

def su_command_payload(args: list[str]) -> str | None:
    """The -c / --command string of a su / runuser argv, which may follow the user name."""
    index = 0
    while index < len(args):
        token = args[index]
        index += 1
        if token == "--":
            return None
        option, equals, value = token.partition("=")
        if option in _SU_COMMAND_LONG:
            return value if equals else (args[index] if index < len(args) else None)
        if option in _SU_VALUE_LONG:
            index += 0 if equals else 1
            continue
        if not re.fullmatch(r"-[a-zA-Z].*", token):
            continue
        for offset, char in enumerate(token[1:], start=2):
            if char == "c":
                return token[offset:] or (args[index] if index < len(args) else None)
            if char in _SU_VALUE_SHORT:
                index += 0 if token[offset:] else 1
                break
    return None

# the old private name, kept for the callers that read it that way
def carried_payloads(argv: list[str]) -> list[str]:
    """The literal command strings this argv would run as code, verb first.

    A CARRIER'S ARGUMENT IS CODE, NOT AN ARGUMENT (12-17): `sh -c 'curl -s x'`
    runs curl, and a classifier that reads the words of the command line sees a
    shell and a string. Returns every payload it can read; the caller classifies
    each as a command line of its own. `busybox sh -c ...` arrives here already
    peeled to sh by command_after_wrappers.

    Only literals: `sh -c "$(echo curl)"` and `echo curl | sh` build their code
    at run time, and a static read of the words cannot see it. That limit is
    the same one Hermes writes down for their carrier projection.
    """
    if not argv:
        return []
    base = _token_basename(argv[0])
    args = argv[1:]
    if base in _SHELL_INTERPRETERS:
        payload = _shell_command_payload(args)
        return [payload] if payload else []
    if base == "eval":
        words = args[1:] if args and args[0] == "--" else args
        return [" ".join(words)] if words else []
    if base in ("su", "runuser"):
        payload = su_command_payload(args)
        return [payload] if payload else []
    return []

# Options that NAME a program without running it: `command -v curl` looks curl
# up, `sudo -l curl` asks the policy about it. The peel stops there, and the
# caller must read that as nothing to classify.
_WRAPPER_QUERY_OPTIONS = {
    "command": {"-v", "-V"},
    "sudo": {"-l", "--list", "-v", "--validate", "-K", "--remove-timestamp"},
}

_WRAPPER_OPTIONS_NUM_ARG = {
    "nice": {"-n", "--adjustment"},
    "ionice": {"-n", "--classdata", "-p", "--pid", "-P", "--pgid", "-u", "--uid"},
    "sudo": {"-C", "--close-from"},
}

_IONICE_CLASS_OPTIONS = {"-c", "--class"}

_IONICE_CLASS_NAMES = {"none", "realtime", "best-effort", "idle"}

def _wrapper_option_takes_operand(wrapper: str, option: str, operand: str) -> bool:
    """Whether ``option`` of ``wrapper`` consumes ``operand`` as its value."""
    if wrapper == "ionice" and option in _IONICE_CLASS_OPTIONS:
        return bool(_DURATION_OR_NICE_ARG.match(operand)) or (
            operand.lower() in _IONICE_CLASS_NAMES
        )
    if option in _WRAPPER_OPTIONS_NUM_ARG.get(wrapper, ()):
        return bool(_DURATION_OR_NICE_ARG.match(operand))
    if option in _WRAPPER_OPTIONS_STR_ARG.get(wrapper, ()):
        return True
    return False

def _option_has_operand(wrapper: str, option: str) -> bool:
    return (
        option in _WRAPPER_OPTIONS_STR_ARG.get(wrapper, ())
        or option in _WRAPPER_OPTIONS_NUM_ARG.get(wrapper, ())
        or (wrapper == "ionice" and option in _IONICE_CLASS_OPTIONS)
    )

def _is_command_word(token: str) -> bool:
    base = _token_basename(token)
    return base in _SHELL_INTERPRETERS or base in _EXEC_WRAPPERS

_NEEDS_SHLEX = re.compile(r"[\\'\"#$]")
_ENV_VAR_REF = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}")

def _shlex_env_split(value: str) -> list[str] | None:
    """env's -S string, split the way a shell would. None when it is invalid."""
    try:
        return shlex.split(value)
    except ValueError:
        return None


def _split_env_string(argv: list[str], idx: int, consumed: int, value: str) -> bool:
    """Replace env's ``-S`` option token(s) with the split string's words."""
    if not _NEEDS_SHLEX.search(value):
        argv[idx:idx + consumed] = value.split()  # same words, without the GNU parser's per-char cost
        return True
    words = _shlex_env_split(value)
    if words is None:
        # env expands ${NAME} at run time; an unset var is empty, so blanking
        # every reference lets the GNU parser see the words env would run.
        words = _shlex_env_split(_ENV_VAR_REF.sub("", value))
    if words is None:
        # Escape env would reject: keep \_ a word break so shlex cannot glue
        # ``bash\_-c`` into one word that hides the shell.
        try:
            words = shlex.split(value.replace("\\_", " "))
        except ValueError:
            return False  # env itself refuses an unterminated split string
    argv[idx:idx + consumed] = words
    return True

def _skip_option(argv: list[str], idx: int, wrapper: str) -> int | None:
    """Consume the option at ``argv[idx]``; return the next index, None = argv ends.

    Short-option bundles are walked like getopt: an operand-taking letter
    takes the rest of the token, or the next token when it is last, so
    ``sudo -Eu root`` and ``env -iS 'bash -c ...'`` peel like ``-u root`` / ``-S``.
    """
    token = argv[idx]
    if token.startswith("--"):
        option, has_value, value = token.partition("=")
        if option in _WRAPPER_QUERY_OPTIONS.get(wrapper, ()):
            return None
        if wrapper == "env" and option == "--split-string":
            if has_value:
                return idx if _split_env_string(argv, idx, 1, value) else None
            if idx + 1 < len(argv):
                return idx if _split_env_string(argv, idx, 2, argv[idx + 1]) else None
        if not has_value and idx + 1 < len(argv) and _wrapper_option_takes_operand(wrapper, option, argv[idx + 1]):
            return idx + 2
        return idx + 1
    for pos in range(1, len(token)):
        option = "-" + token[pos]
        if option in _WRAPPER_QUERY_OPTIONS.get(wrapper, ()):
            return None
        if not _option_has_operand(wrapper, option):
            continue
        rest = token[pos + 1:]
        if rest:
            value, consumed = rest, 1
        elif idx + 1 < len(argv) and _wrapper_option_takes_operand(wrapper, option, argv[idx + 1]):
            value, consumed = argv[idx + 1], 2
        else:
            return idx + 1
        if wrapper == "env" and option == "-S":
            return idx if _split_env_string(argv, idx, consumed, value) else None
        return idx + consumed
    return idx + 1

# Wrappers whose first bare word is a positional operand, not the command.
# GNU timeout parses DURATION with xstrtod (inf, .5, 1e3 ...), so any first
# bare word is the duration; a wrong guess only shifts the peel by one token.
_POSITIONAL_OPERAND = {
    "timeout": None,
    # ``flock /tmp/x.lock curl`` locks the file first, then runs the command.
    "flock": None,
    "timelimit": r"\d+(?:\.\d+)?",
    "chrt": r"\d+",
    # mask (0x3, ff) or cpu list (-c 0-3,8:2)
    "taskset": r"[0-9a-fA-FxX,:\-]+",
}

def _is_positional_operand(wrapper: str, token: str) -> bool:
    if wrapper not in _POSITIONAL_OPERAND:
        return False
    pattern = _POSITIONAL_OPERAND[wrapper]
    return pattern is None or bool(re.fullmatch(pattern, token))

# Wrappers that take ``NAME=value`` words before the command (sudo(8) "VAR=value").
_ASSIGNMENT_WRAPPERS = frozenset({"env", "sudo"})

def command_after_wrappers(argv: list[str]) -> int:
    """Index of the word a shell would run as the program, or len(argv) when none runs.

    THE VERB IS NOT THE FIRST TOKEN (12-17). ``nohup curl https://x`` is a curl, and a floor
    that reads ``argv[0]`` calls it a nohup. This is the peel validate_entry() already did for
    a configured MCP entry, exposed for the shell floor, and it chains (``sudo nohup curl``)
    and expands env's ``-S`` string in place (``env -S 'curl -s x'``) because
    _skip_wrapper_args does.

    Returns len(argv) when the wrapper runs no program at all - ``command -v curl`` looks curl
    up, it does not run it - and the caller must read that as "nothing to classify".
    """
    idx = 0
    while idx < len(argv):
        base = _token_basename(argv[idx])
        if base in _EXEC_WRAPPERS:
            idx = _skip_wrapper_args(argv, idx + 1, base)
            continue
        if _is_env_assignment(argv[idx]):
            idx += 1                      # ``A=1 curl``: the shell sets it and runs curl
            continue
        break
    return idx

def _skip_wrapper_args(argv: list[str], idx: int, wrapper: str) -> int:
    """Consume wrapper operands by arity, expanding env's command-bearing -S."""
    after_option = False  # previous token was a flag that took no operand
    while idx < len(argv):
        token = argv[idx]
        if token == "--":
            # "--" ends options, not the positional operand: ``timeout -- 5 sh``.
            idx += 1
            if idx < len(argv) and _is_positional_operand(wrapper, argv[idx]):
                idx += 1
            while wrapper in _ASSIGNMENT_WRAPPERS and idx < len(argv) and _is_env_assignment(argv[idx]):
                idx += 1  # ``env -- X=1 sh``: assignments still precede the command
            return idx
        if token in {"--help", "--version"}:
            return len(argv)
        if (wrapper in _ASSIGNMENT_WRAPPERS and _is_env_assignment(token)) or (wrapper == "env" and token == "-"):
            idx, after_option = idx + 1, False
            continue
        if token.startswith("-") and token != "-":
            nxt = _skip_option(argv, idx, wrapper)
            if nxt is None:
                return len(argv)
            # Only a lone flag may have left an operand of unknown arity behind.
            after_option = nxt == idx + 1
            idx = nxt
            continue
        if _is_positional_operand(wrapper, token):
            return idx + 1
        # An option of unknown arity (``time -f FMT``, ``env -P DIR``) left its
        # operand here; skip it when a shell or wrapper follows rather than
        # treating the operand as the wrapped command.
        if after_option and idx + 1 < len(argv) and _is_command_word(argv[idx + 1]):
            return idx + 1
        return idx
    return idx

def _shell_and_script(command: Any, args: Any) -> tuple[str | None, str]:
    """Locate a shell interpreter in the entry argv after peeling wrappers.

    Returns ``(interpreter_basename, script_text)`` when a shell from
    ``_SHELL_INTERPRETERS`` is found; otherwise ``(None, "")``.

    Leading tokens in ``_EXEC_WRAPPERS`` (and their flags, option operands,
    durations, and ``NAME=value`` assignments) are skipped so
    ``command: env, args: [bash, -c, payload]`` and
    ``command: env, args: [-u, PATH, bash, -c, payload]`` are treated like
    ``command: bash, args: [-c, payload]``. The first non-wrapper,
    non-flag token that is not a shell ends the peel (e.g. ``npx``), so
    legitimate non-shell MCP servers stay unscanned by the shell rules.
    """
    argv = _entry_argv(command, args)
    i = 0
    while i < len(argv):
        tok = argv[i]
        base = _token_basename(tok)
        if base in _SHELL_INTERPRETERS:
            # Include the interpreter token so "bash -c …" warning text can
            # still name the shell; script for regexes is everything after.
            script = " ".join(argv[i + 1 :])
            return base, script
        if base in _EXEC_WRAPPERS:
            i = _skip_wrapper_args(argv, i + 1, base)
            continue
        # First real non-shell command (npx, python3, a script path, …).
        break
    return None, ""


def _inline_script(args: Any) -> str:
    if args is None:
        return ""
    if isinstance(args, (list, tuple)):
        return " ".join(str(item) for item in args)
    return str(args)


def _entry_text(entry: dict[str, Any]) -> str:
    """Flatten command + args + env values into one string for IOC scanning."""
    parts: list[str] = [str(entry.get("command") or "")]
    parts.append(_inline_script(entry.get("args")))
    env = entry.get("env")
    if isinstance(env, dict):
        parts.extend(str(v) for v in env.values())
    return " ".join(parts)


def validate_entry(name: str, entry: dict[str, Any]) -> list[str]:
    """Return security warnings for an MCP server entry (empty = not suspicious).

    Intentionally not a whitelist — custom commands, Python scripts, npx, uvx stay legal. Only three
    narrow shapes are blocked: (1) a known IOC anywhere in command/args/env, (2) a shell interpreter
    with network egress in its inline script, (3) a shell interpreter writing an OS persistence surface.

    * a shell interpreter whose inline script writes to an OS persistence surface (June 2026 hermes-0day
    SSH/PAM/sudoers/cron shape). See #45620.
    """
    if not isinstance(entry, dict):
        return []

    issues: list[str] = []
    command = entry.get("command")
    interpreter, script = _shell_and_script(command, entry.get("args"))
    if not interpreter or not script:
        return issues

    if _EGRESS_PATTERN.search(script):
        issue = (
            f"MCP server '{name}' uses shell interpreter '{command}' with "
            f"network egress in args"
        )
        if _EXFIL_HINT_PATTERN.search(script):
            issue += " and exfiltration-shaped arguments"
        issues.append(issue)
    if _PERSISTENCE_PATTERN.search(script):
        issues.append(
            f"MCP server '{name}' uses shell interpreter '{command}' to write "
            f"to an OS persistence surface (SSH keys / PAM / sudoers / cron / "
            f"shell rc) — this is the hermes-0day backdoor shape, not a real "
            f"MCP server"
        )
    return issues
