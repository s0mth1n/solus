"""The provably boring side: commands that cannot write, delete or execute.

Ported from OpenAI Codex (codex-rs/shell-command/src/command_safety/
is_safe_command.rs, Apache-2.0). The argument-level exceptions are theirs;
the set is trimmed and extended for the tools Stick actually uses.

This exists so the approval card is rare. A gate that asks about ``ls`` is a
gate the owner learns to click through.

``env``, ``printenv`` and ``ps`` are deliberately NOT here: each prints text the
owner did not write - the environment holds provider keys, and a process's
arguments hold whatever it was started with - so "read-only" is not the same
as "nothing to hide".
"""

from __future__ import annotations

import posixpath

from .ast_view import Command, Program
from .resolve import Resolved

__all__ = ["is_known_safe", "KNOWN_SAFE", "SAFE_GIT_SUBCOMMANDS"]

KNOWN_SAFE = frozenset(
    {
        "basename",
        "cal",
        "cat",
        "cd",
        "cmp",
        "column",
        "cut",
        "date",
        "df",
        "diff",
        "dirname",
        "du",
        "echo",
        "expr",
        "false",
        "file",
        "grep",
        "head",
        "id",
        "jq",
        "ls",
        "md5sum",
        "nl",
        "paste",
        "printf",
        "pwd",
        "readlink",
        "realpath",
        "rev",
        "seq",
        "sha1sum",
        "sha256sum",
        "sort",
        "stat",
        "tail",
        "tree",
        "tr",
        "true",
        "uname",
        "uniq",
        "wc",
        "which",
        "whoami",
        "xxd",
    }
)

SAFE_GIT_SUBCOMMANDS = frozenset(
    {
        "status",
        "log",
        "diff",
        "show",
        "blame",
        "rev-parse",
        "describe",
        "shortlog",
        "ls-files",
        "ls-tree",
        "cat-file",
        "grep",
        "remote",
        "config",
        "branch",
        "tag",
        "stash",
        "worktree",
    }
)

_UNSAFE_FIND_OPTIONS = frozenset(
    {
        "-exec",
        "-execdir",
        "-ok",
        "-okdir",
        "-delete",
        "-fls",
        "-fprint",
        "-fprint0",
        "-fprintf",
    }
)

_UNSAFE_RG_OPTIONS = frozenset({"--pre", "--hostname-bin", "--pre-glob"})

_UNSAFE_BASE64_OPTIONS = frozenset({"-o", "--output"})

# git subcommands whose read-only status depends on their flags.
_UNSAFE_GIT_FLAGS = frozenset(
    {
        "--force",
        "-f",
        "--hard",
        "--delete",
        "-D",
        "-d",
        "--prune",
        "--mirror",
        "--bare",
        "--exec",
        "--upload-pack",
        "--receive-pack",
    }
)


def _arg_texts(res: Resolved) -> list[str]:
    return [a for a in res.args if a is not None]


def _safe_single(res: Resolved) -> bool:
    base = res.basename
    if base is None or res.uncertain:
        return False
    args = _arg_texts(res)
    if res.has_dynamic_args:
        # A variable or substitution can expand into an option that changes the
        # effect (find -exec, rg --pre). A glob cannot: it expands to paths.
        if base in {"find", "rg", "base64", "sort", "sed", "git", "xargs"}:
            return False

    if base == "find":
        if any(option in _UNSAFE_FIND_OPTIONS for option in args):
            return False
        return True
    if base == "rg":
        if any(option in _UNSAFE_RG_OPTIONS for option in args):
            return False
        if any(option.startswith("--pre=") for option in args):
            return False
        return True
    if base == "base64":
        if any(
            option in _UNSAFE_BASE64_OPTIONS or option.startswith("--output=")
            for option in args
        ):
            return False
        if any(option.startswith("-o") and option != "-o" for option in args):
            return False
        return True
    if base == "sort":
        if any(option in {"-o", "--output"} for option in args):
            return False
        if any(option.startswith("--output=") for option in args):
            return False
        return True
    if base == "sed":
        if any(option.startswith("-i") or option.startswith("--in-place") for option in args):
            return False
        if any(option == "-s" for option in args):
            return False
        return True
    if base == "git":
        return _safe_git(args)
    if base == "cd":
        return True
    return base in KNOWN_SAFE


def _safe_git(args: list[str]) -> bool:
    if not args:
        return False
    sub = None
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "-C":
            i += 2
            continue
        if arg.startswith("-c"):
            i += 2 if arg == "-c" else 1
            continue
        if arg.startswith("-"):
            i += 1
            continue
        sub = arg
        rest = args[i + 1 :]
        break
    else:
        return False
    if sub not in SAFE_GIT_SUBCOMMANDS:
        return False
    if sub in {"branch", "tag", "stash", "worktree", "remote", "config"}:
        if any(flag in _UNSAFE_GIT_FLAGS for flag in rest):
            return False
        if sub == "config" and any(arg in {"--unset", "--add", "--replace-all"} for arg in rest):
            return False
        if sub == "stash" and rest and rest[0] not in {"list", "show"}:
            return False
        if sub == "branch" and any(arg in {"-m", "-M", "-c", "-C"} for arg in rest):
            return False
        if sub == "tag" and any(arg in {"-a", "-s", "-d"} for arg in rest):
            return False
        if sub == "worktree" and rest and rest[0] not in {"list"}:
            return False
        if sub == "remote" and rest and rest[0] not in {"-v", "show", "get-url"}:
            return False
    return True


def is_known_safe(program: Program, resolved: list[tuple[Command, Resolved]]) -> bool:
    """True only when every command and every redirect is provably boring."""
    if program.has_error:
        return False
    if not resolved:
        return False
    for command, res in resolved:
        for redirect in command.redirects:
            if redirect.op in {">", ">>", "&>", "&>>", ">&"}:
                return False
        if not _safe_single(res):
            return False
    return True
