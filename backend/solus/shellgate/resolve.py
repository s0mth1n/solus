"""Find the program a command really runs.

Port of the wrapper-resolution idea and option-arity tables from OpenHands'
software-agent-sdk (openhands-sdk/openhands/sdk/security/defense_in_depth/
shell_semantics.py, MIT). The tables are theirs; the code is rewritten.

A regex sees ``env -i T=/tmp sudo -u root rm -rf /`` as one line. The shell
sees ``rm`` with ``-rf`` and ``/``. This module sees what the shell sees, or
says it cannot tell.
"""

from __future__ import annotations

import posixpath
from dataclasses import dataclass

from .ast_view import Command, Word

__all__ = [
    "MAX_WRAPPER_DEPTH",
    "Resolved",
    "SHELL_RUNNERS",
    "INLINE_CODE_INTERPRETERS",
    "resolve",
]

MAX_WRAPPER_DEPTH = 8

# Option -> number of following value words. Ported verbatim from OpenHands.
WRAPPER_OPTIONS: dict[str, dict[str, int]] = {
    "env": {
        "-i": 0,
        "--ignore-environment": 0,
        "-u": 1,
        "--unset": 1,
        "-C": 1,
        "--chdir": 1,
    },
    "sudo": {
        "-E": 0,
        "-H": 0,
        "-i": 0,
        "-n": 0,
        "-S": 0,
        "-u": 1,
        "--user": 1,
        "-g": 1,
        "--group": 1,
        "-D": 1,
        "--chdir": 1,
    },
    "builtin": {},
    "command": {"-p": 0, "-v": 0, "-V": 0},
    "time": {"-p": 0},
    "timeout": {
        "--foreground": 0,
        "--preserve-status": 0,
        "--verbose": 0,
        "-k": 1,
        "--kill-after": 1,
        "-s": 1,
        "--signal": 1,
    },
    "exec": {"-a": 1, "-c": 0, "-l": 0},
    "nice": {"-n": 1, "--adjustment": 1},
    "nohup": {},
    "chroot": {"--userspec": 1, "--groups": 1, "--skip-chdir": 0},
    "busybox": {},
    "toybox": {},
    "setsid": {"-f": 0, "--fork": 0, "-c": 0, "--ctty": 0, "-w": 0, "--wait": 0},
    "stdbuf": {
        "-i": 1,
        "--input": 1,
        "-o": 1,
        "--output": 1,
        "-e": 1,
        "--error": 1,
    },
    "strace": {"-f": 0, "-o": 1, "-e": 1, "-p": 1, "-s": 1},
}

_ASSIGNMENT_WRAPPERS = frozenset({"env", "sudo"})

# Wrappers whose first non-option word is an operand, not the command.
PREFIX_OPERANDS: dict[str, int] = {"timeout": 1, "chroot": 1}

SHELL_RUNNERS = frozenset(
    {"sh", "bash", "zsh", "dash", "ksh", "ash", "mksh", "yash", "fish", "csh", "tcsh"}
)

# Programs that take source code as a string argument. We cannot see inside.
INLINE_CODE_INTERPRETERS: dict[str, frozenset[str]] = {
    "python": frozenset({"-c"}),
    "python2": frozenset({"-c"}),
    "python3": frozenset({"-c"}),
    "node": frozenset({"-e", "--eval", "-p", "--print"}),
    "perl": frozenset({"-e", "-E"}),
    "ruby": frozenset({"-e"}),
    "php": frozenset({"-r"}),
    "lua": frozenset({"-e"}),
    "deno": frozenset({"eval"}),
}

# Programs that run other programs built from their own arguments.
COMMAND_RUNNERS = frozenset({"xargs", "parallel", "watch", "envsubst"})


@dataclass(frozen=True)
class Resolved:
    """A command after wrapper unwrapping."""

    basename: str | None
    args: tuple[str | None, ...]
    words: tuple[Word, ...]
    uncertain: bool
    chain: tuple[str, ...]
    original: Command

    @property
    def literal_args(self) -> list[str]:
        return [a for a in self.args if a is not None]

    @property
    def has_opaque_args(self) -> bool:
        return any(a is None for a in self.args)

    @property
    def has_dynamic_args(self) -> bool:
        return any(word.dynamic for word in self.words)


def _basename(name: Word | None) -> str | None:
    literal = name.literal if name is not None else None
    if literal is None:
        return None
    return posixpath.basename(literal) or None


def _skip_wrapper(base: str, words: tuple[Word, ...]) -> int | None:
    """Index of the wrapped command in ``words``, or None when unsure."""
    options = WRAPPER_OPTIONS[base]
    i = 0
    seen_prefix = 0
    while i < len(words):
        word = words[i]
        literal = word.literal
        if literal is None:
            # A dynamic word before the command could be anything, including
            # the command itself. Fail closed.
            return None
        if literal == "--":
            i += 1
            break
        if literal.startswith("-") and literal != "-":
            if base in _ASSIGNMENT_WRAPPERS and "=" in literal and not literal.startswith("--"):
                i += 1
                continue
            if literal in options:
                i += 1 + options[literal]
                continue
            # Unknown option: assume it takes no value, keep scanning.
            i += 1
            continue
        if "=" in literal and base in _ASSIGNMENT_WRAPPERS and not literal.startswith("="):
            i += 1
            continue
        if seen_prefix < PREFIX_OPERANDS.get(base, 0):
            seen_prefix += 1
            i += 1
            continue
        break
    return i if i < len(words) else None


def resolve(command: Command, depth: int = 0) -> Resolved:
    """Unwrap wrapper programs until a real program is reached."""
    base = _basename(command.name)
    if base is None:
        return Resolved(
            basename=None,
            args=tuple(w.literal for w in command.args),
            words=command.args,
            uncertain=True,
            chain=(),
            original=command,
        )
    if depth >= MAX_WRAPPER_DEPTH:
        return Resolved(
            basename=base,
            args=tuple(w.literal for w in command.args),
            words=command.args,
            uncertain=True,
            chain=(base,),
            original=command,
        )
    if base in WRAPPER_OPTIONS:
        index = _skip_wrapper(base, command.args)
        if index is None or index >= len(command.args):
            return Resolved(
                basename=base,
                args=tuple(w.literal for w in command.args),
                words=command.args,
                uncertain=True,
                chain=(base,),
                original=command,
            )
        inner = command.args[index:]
        inner_command = Command(
            name=inner[0],
            args=tuple(inner[1:]),
            redirects=command.redirects,
            node=command.node,
            cwd=command.cwd,
        )
        resolved = resolve(inner_command, depth + 1)
        return Resolved(
            basename=resolved.basename,
            args=resolved.args,
            words=resolved.words,
            uncertain=resolved.uncertain,
            chain=(base,) + resolved.chain,
            original=command,
        )
    return Resolved(
        basename=base,
        args=tuple(w.literal for w in command.args),
        words=command.args,
        uncertain=False,
        chain=(base,),
        original=command,
    )
