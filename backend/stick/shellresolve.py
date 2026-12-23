"""Resolve a shell command to the binary each simple command actually runs.

PORT of OpenHands' software-agent-sdk (MIT, Copyright (c) 2026 OpenHands
contributors), read at main on 2026-12-17:
``openhands-sdk/openhands/sdk/security/defense_in_depth/shell_semantics.py``
(``resolve_command``, ``static_shell_script``, ``_extract_script_operand``,
``_collect_literal_flags``, ``_collect_literal_parts``,
``_unescape_unquoted``, ``_unescape_double_quoted``) and
``openhands-sdk/openhands/sdk/security/_shell_ast.py``
(``parse_shell_program``, ``iter_pipelines``). Their own bypass catalogue,
``tests/sdk/security/defense_in_depth/test_shell_parser_bypasses.py``, is the
specification this file is measured against.

THE MECHANISM IS THEIRS. A command is not the text that was typed: it is the
argv the shell builds after quote removal. So a verb is resolved through
quotes, concatenation, escapes and a path prefix to ONE basename before any
rule reads it, and a shell runner's script operand is selected with POSIX argv
option rules - combined short groups (``-xc``), argument-taking options
(``-o pipefail``), ``--`` ending the option list, the first operand ending it
too - then re-read as a command. Without that, ``env FOO=1 sh -c "rm -rf /"``
is a string a deny rule can miss, and ``bash -cx 'r"m" -rf /'`` is a card.

WHAT IS OURS IS THE PARSER. Theirs is ``tree-sitter-bash``, a compiled grammar
(``tree_sitter_bash``). This tree ships no compiled dependency and the approval
path runs on a free-tier VPS and a phone-class host, where a native extension
is a build that can fail at boot and a wheel per platform to carry. So the walk
below is our own, on ``shelllex.scan_shell`` - itself a port of Hermes' parser
budget, so quote state, escapes, substitutions, comments and the scan budget
all come from one lexer. The resolution semantics, the option table and the
refusals are theirs.

Two honest limits, stated rather than papered over:

- A dynamic word is ``None``, never a guess. ``bash -c "$X"`` has a script we
  cannot read, so it is reported uncertain and the caller keeps the tier it
  had.
- ``rm -- -rf /`` still reads HIGH through ``risk.HIGH_PATTERNS``: after ``--``
  the ``-rf`` is a file name, so the raw pattern is wrong there. Resolution
  does not lower a tier (only raise it), so that false positive survives this
  pass and is named in the row-48 report.

The quoting is read the way the shell reads it, in both directions: ``r\m``
outside quotes is ``rm``, and ``"r\m"`` inside them is the word ``r\m``,
because a backslash there only escapes ``$``, `````, ``"`` and ``\`` (POSIX
2.2.3). Getting that wrong in the safe direction is still getting it wrong:
before ``words_text`` existed, normalising a command by joining its words
turned ``"r\m" -rf /`` into the escaped ``rm -rf /`` and refused a command the
shell never runs.
"""
from __future__ import annotations

import posixpath
import re
import shlex
from dataclasses import dataclass, field

from . import mcpshape, shelllex, shellshape

# A shell runner: a command whose script operand is a nested shell program.
SHELL_RUNNERS = frozenset({"sh", "bash", "dash", "zsh", "ksh", "ash"})
# Commands that run the text they are handed, so it is a command too.
SCRIPT_RUNNERS = SHELL_RUNNERS | frozenset({"eval", "builtin"})

# POSIX argv rules for a runner's own options (their table).
SCRIPT_FLAG = "c"
END_OF_OPTIONS = "--"
BARE_DASH = "-"
OPTION_PREFIXES = frozenset({"-", "+"})
SHORT_OPTS_WITH_ARG = frozenset({"o", "O"})
LONG_OPTS_WITH_ARG = frozenset({"--rcfile", "--init-file"})
LONG_OPTS_WITHOUT_ARG = frozenset({
    "--debugger", "--login", "--noediting", "--noprofile", "--norc",
    "--posix", "--restricted", "--verbose",
})
SHORT_RUNNER_OPTIONS = frozenset("abefhkmnptuvxBCDHPcilrsoO")

# How deep nested scripts are followed. Hitting the bound with an operand still
# unscanned is uncertain, never a silent pass.
MAX_DEPTH = 8
# A ceiling on rendered lines, so a command cannot make this pass expensive.
MAX_LINES = 200

_BREAK = " \t"
_OPERATORS = ";&|()<>"
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
_BACKTICK = re.compile(r"`([^`]*)`")


@dataclass(frozen=True)
class Word:
    """One shell word: its source text and the literal the shell would build.

    ``text`` is None when the word is dynamic (an expansion, a substitution, a
    glob, an unresolvable escape) - never a guess at what it will become.
    """
    raw: str
    text: str | None


@dataclass(frozen=True)
class Simple:
    """One simple command: its words and the operator that ended it."""
    words: tuple[Word, ...]
    sep: str = ""


@dataclass(frozen=True)
class Resolved:
    """A simple command's argv facts, as far as they can be read."""
    basename: str | None
    arguments: tuple[str | None, ...]
    uncertain: bool = False
    words: tuple[Word, ...] = field(default=(), repr=False)


# ---------- words: quote removal, the way the shell does it ----------

def program(cmd: str) -> list[Simple] | None:
    """Split ``cmd`` into simple commands, or None when it cannot be read.

    None is returned for a scan that spends its budget and for a substitution
    that never closes: both mean the structure is unknown, and a caller must
    ask rather than score. A whitespace split is not a structural read.
    """
    text = shellshape.decode_ansi_c(cmd or "")
    try:
        steps = list(shelllex.scan_shell(text, subst="uq", brace=True,
                                         comments=True, stop_unterminated=True))
    except shelllex.ScanBudgetExceeded:
        return None

    simples: list[Simple] = []
    cur: list[Word] = []
    start: int | None = None
    parts: list[str] | None = None

    def begin(i: int) -> None:
        nonlocal start, parts
        if start is None:
            start, parts = i, []

    def append(piece: str) -> None:
        nonlocal parts
        if parts is not None:
            parts.append(piece)

    def drop() -> None:
        nonlocal start, parts
        start, parts = None, None

    def flush(end: int, sep: str = "") -> None:
        nonlocal cur
        if start is not None:
            raw = text[start:end]
            cur.append(Word(raw=raw,
                            text="".join(parts) if parts is not None else None))
            drop()
        if sep and cur:
            simples.append(Simple(words=tuple(cur), sep=sep))
            cur = []

    for kind, i, j, quote in steps:
        if kind == "comment":
            flush(i, "\n")
            continue
        if kind == "subst":
            if j is None:
                return None            # never closed: structure unknown
            begin(i)
            parts = None               # dynamic: the shell builds this at run time
            continue
        if kind == "quote":
            begin(i)
            continue
        if kind == "esc":
            begin(i)
            follower = text[i + 1] if i + 1 < len(text) else ""
            if quote is None:
                if follower == "\n":
                    continue           # a line continuation is not a character
                append(follower)
            elif quote == '"':
                if follower in "$`\"\\":
                    append(follower)
                elif follower == "\n":
                    continue
                else:
                    append("\\" + follower)   # literal inside double quotes
            else:
                append(text[i:j])
            continue
        # a plain character
        ch = text[i]
        if quote is None and ch in _BREAK:
            flush(i)
            continue
        if quote is None and ch in _OPERATORS:
            # `2>/dev/null`: the descriptor is not a word
            if ch in "<>" and start is not None and text[start:i].isdigit():
                drop()
            flush(i, ch)
            continue
        if quote != "'" and ch == "$":
            begin(i)
            nxt = text[i + 1] if i + 1 < len(text) else ""
            if nxt in ('"', "'"):
                # $"..." IS A DOUBLE-QUOTED WORD (12-17). Bash locale-
                # translates its content and the characters are the word, so
                # `r$"m"` is `rm`. Keeping the `$` made the name `r$m`, which
                # no rule reads as rm - measured through canonical() and
                # classify_shell before this line existed, while the peer's
                # own catalogue xfails only the harder ANSI-C spelling that
                # decode_ansi_c already handles here.
                continue
            if nxt and (nxt.isalnum() or nxt in "_@*!#?$"):
                parts = None           # $VAR, $1, $@, $?, $$: dynamic
            else:
                append("$")
            continue
        begin(i)
        append(ch)
    flush(len(text))
    if cur:
        simples.append(Simple(words=tuple(cur)))
    return simples


def _static_word(raw: str) -> str | None:
    """The literal a word builds when the shell can only build one thing.

    A substitution in command position that prints a literal - ``$(echo rm)``,
    ``$(printf '\\x72\\x6d')``, `` `echo rm` `` - is the command the shell runs,
    so it is resolved here with the same bounded resolver the interpreter path
    already uses (``shellshape.resolve_literal_substitutions``). Anything else
    stays None.
    """
    raw = raw or ""
    if not raw:
        return None
    fixed = shellshape.resolve_literal_substitutions(_BACKTICK.sub(r"$(\1)", raw))
    if fixed == raw:
        return None
    parts = program(fixed)
    if not parts or len(parts) != 1 or len(parts[0].words) != 1:
        return None
    return parts[0].words[0].text


def _literal(word: Word) -> str | None:
    if word.text is not None:
        return word.text
    return _static_word(word.raw)


def _basename(name: str) -> str:
    """POSIX basename, with a Windows ``.exe`` spelling folded the way
    ``risk._verb_name`` folds it: a spelling the rules do not recognise is not
    a spelling that is safe."""
    base = posixpath.basename(name)
    return base[:-4] if base.lower().endswith(".exe") else base


def resolve(simple: Simple) -> Resolved:
    """Resolve one simple command's name and literal arguments."""
    words = simple.words
    if not words:
        return Resolved(basename=None, arguments=(), uncertain=True)
    # VAR=value prefixes belong to the environment, not to the command
    i = 0
    while i < len(words) and _IDENT.match(words[i].raw or "") \
            and words[i].text is not None and "=" in words[i].text:
        i += 1
    if i >= len(words):
        return Resolved(basename=None, arguments=(), uncertain=True)
    name = _literal(words[i])
    args = tuple(_literal(w) for w in words[i + 1:])
    return Resolved(
        basename=_basename(name) if name is not None else None,
        arguments=args,
        uncertain=name is None,
        words=tuple(words[i:]),
    )


# ---------- a runner's script operand, by POSIX argv rules ----------

def _is_option_word(literal: str) -> bool:
    return len(literal) > 1 and literal[0] in OPTION_PREFIXES


def _is_short_group(literal: str) -> bool:
    return (len(literal) > 1 and literal[0] in OPTION_PREFIXES
            and literal[1] not in OPTION_PREFIXES)


def _sets_script_flag(literal: str) -> bool:
    return _is_short_group(literal) and SCRIPT_FLAG in literal[1:]


def _updated_noexec(current: bool, literal: str) -> bool:
    if not _is_short_group(literal) or "n" not in literal[1:]:
        return current
    return literal.startswith("-")


def _sets_dump_strings(basename: str, literal: str) -> bool:
    return basename == "bash" and _is_short_group(literal) and "D" in literal[1:]


def _option_value_count(literal: str, basename: str) -> int | None:
    if literal.startswith(END_OF_OPTIONS) and basename != "bash":
        return None
    if literal in LONG_OPTS_WITH_ARG:
        return 1
    if literal in LONG_OPTS_WITHOUT_ARG:
        return 0
    if literal.startswith(END_OF_OPTIONS):
        return None
    flags = literal[1:]
    if basename != "bash" and "D" in flags:
        return None
    if any(flag not in SHORT_RUNNER_OPTIONS for flag in flags):
        return None
    if any(flag in SHORT_OPTS_WITH_ARG for flag in flags[:-1]):
        return None
    return int(flags[-1] in SHORT_OPTS_WITH_ARG)


def _invalid_option_word(literal: str) -> bool:
    return literal.startswith(("++", "-+", "+-"))


def script_operand(arguments, basename: str = "") -> tuple[bool, str | None, bool]:
    """Locate a runner's script operand: (has_flag, operand, uncertain).

    Short options combine, so ``-xc`` and ``-cx`` both carry the script flag; an
    argument-taking option consumes the next word when it is last in its group;
    ``--`` ends the option list and the first operand ends it too. After that a
    flag word belongs to the script, not to the runner, and descending into it
    would be a false positive.
    """
    args = list(arguments or ())
    basename = basename or ""
    has_flag = noexec = dump = ended = False
    i = 0
    while i < len(args):
        lit = args[i]
        if lit is None:
            # A dynamic word where an option could sit. If the script flag is
            # already set, the operand is dynamic and unreadable: uncertain.
            if has_flag:
                return (False, None, False) if (noexec or dump) \
                    else (True, None, True)
            if ended:
                return False, None, False
            return False, None, True
        if not ended:
            if lit in (END_OF_OPTIONS, BARE_DASH):
                ended = True
                i += 1
                continue
            if _is_option_word(lit):
                if _invalid_option_word(lit):
                    return False, None, False
                count = _option_value_count(lit, basename)
                if count is None:
                    return has_flag, None, True
                if _sets_script_flag(lit):
                    has_flag = True
                noexec = _updated_noexec(noexec, lit)
                dump = dump or _sets_dump_strings(basename, lit)
                if count:
                    if i + 1 >= len(args):
                        return False, None, False
                    if args[i + 1] is None:
                        return has_flag, None, True
                i += count + 1
                continue
        # first operand
        if has_flag:
            return (False, None, False) if (noexec or dump) \
                else (True, lit, False)
        return False, None, False
    return (False, None, False) if (noexec or dump) \
        else (has_flag, None, False)


# ---------- the resolved view a deny rule can read ----------

def _unwrap(tokens: list[str | None]) -> list[str | None]:
    """Strip launchers (sudo, env, timeout, nice, ...) to the real command.

    One launcher table, not two: ``risk._after_launchers`` already encodes each
    launcher's valued options, and a second copy here would be the same
    enumeration drifting in two files. Imported lazily because risk imports
    this module.
    """
    from . import risk
    return risk._after_launchers(tokens)


def _render(argv: list[str | None]) -> str:
    return " ".join(shlex.quote(t) if t is not None else "?"
                    for t in argv)


def _lines(cmd: str, depth: int, out: list[str]) -> str:
    """Append one rendered line per simple command actually run. -> why."""
    if depth > MAX_DEPTH:
        return (f"the command nests deeper than {MAX_DEPTH} levels, so what "
                "runs at the bottom of it cannot be read")
    simples = program(cmd)
    if simples is None:
        return "the command cannot be lexed within its budget"
    why = ""
    for index, simple in enumerate(simples):
        # A REDIRECT TARGET IS A FILE, NOT A COMMAND (12-19): the lexer hands
        # `echo hi > reboot` a second simple command whose word is `reboot`,
        # and rendering it as a command made an ordinary write to a file of
        # that name read as a reboot.
        if index and simples[index - 1].sep in ("<", ">", ">>", ">|", "&>",
                                                "&>>", ">&", "<>"):
            continue
        resolved = resolve(simple)
        if resolved.basename is None:
            why = why or ("a command name in this command is built at run "
                          "time, so what runs cannot be read")
            continue
        argv: list[str | None] = [resolved.basename]
        for a in resolved.arguments:
            argv.append(a)
        if any(t is None for t in argv[:1]):
            continue
        head = _unwrap(list(argv))
        if not head or head[0] is None:
            continue
        verb = _basename(head[0])
        args = head[1:]
        if len(out) < MAX_LINES:
            out.append(_render([verb] + list(args)))
        if verb in SHELL_RUNNERS:
            has, operand, uncertain = script_operand(args, verb)
            if has and operand is not None:
                inner = shellshape.resolve_literal_substitutions(operand)
                why = _lines(inner, depth + 1, out) or why
            elif uncertain:
                why = why or ("the script a shell runner is handed cannot be "
                              "read")
        elif verb in ("eval", "builtin"):
            text = " ".join(a for a in args if a is not None)
            if args and all(a is not None for a in args) and text.strip():
                why = _lines(shellshape.resolve_literal_substitutions(text),
                             depth + 1, out) or why
            elif args:
                why = why or "eval runs text that cannot be read"
        elif verb == "xargs":
            # the first non-option word is the command xargs runs; what
            # follows it is that command's argv
            start = 0
            while start < len(args) and (args[start] is None
                                         or str(args[start]).startswith("-")):
                start += 1
            rest = [a for a in args[start:] if a is not None]
            if rest:
                why = _lines(" ".join(rest), depth + 1, out) or why
        elif verb in ("su", "runuser"):
            # A CARRIER'S -c IS CODE, NOT AN ARGUMENT (12-19): `su -c reboot`
            # and `runuser -c 'systemctl poweroff'` run the words they are
            # handed, and reading only the carrier's name carded a machine
            # shutdown where the bare verb is refused.
            payload = su_payload([a for a in args if a is not None])
            if payload:
                why = _lines(shellshape.resolve_literal_substitutions(payload),
                             depth + 1, out) or why
    return why


def su_payload(args) -> str | None:
    """The command string su / runuser runs with -c, wherever it sits.

    One table, not two: ``mcpshape.su_command_payload`` already reads the
    util-linux option set (the user name may come before the flag, `-c` may be
    grouped, the value may be the next word or the rest of the flag), and the
    spawn-shape check and the tier check must agree about what runs.
    """
    return mcpshape.su_command_payload([str(a) for a in args or () if a is not None])


def canonical(cmd: str) -> tuple[str, str]:
    """The command as the shell will run it, one line per simple command.

    Returns ``(text, why)``. ``text`` is "" when nothing resolved. Every word
    is the literal the shell builds, quoted for re-reading, and each shell
    runner's script is followed: ``env FOO=1 sh -c "rm -rf /"`` renders as
    ``sh -c 'rm -rf /'`` and ``rm -rf /``. A dynamic word renders as ``?`` so
    nothing is invented. ``why`` names what could not be read, for a caller
    that wants to say so.
    """
    out: list[str] = []
    why = _lines(shellshape.decode_ansi_c(cmd or ""), 0, out)
    return "\n".join(out), why


def flags(arguments) -> set[str]:
    """Short-flag characters and the two long flags the delete family uses.

    Option words go through the same quote removal as the command name, so
    ``rm "-rf" /`` and ``rm -r"f" /`` carry the flags the shell would pass.
    ``--`` ends flag parsing: after it, ``-rf`` is a file name.
    """
    found: set[str] = set()
    for literal in arguments or ():
        if literal is None:
            continue
        if literal == END_OF_OPTIONS:
            break
        if len(literal) > 1 and literal.startswith("-") \
                and not literal.startswith("--"):
            found |= set(literal[1:])
        elif literal == "--recursive":
            found.add("r")
        elif literal == "--force":
            found.add("f")
    return found


def words_text(cmd: str) -> str | None:
    """The command's words after quote removal, re-quoted for a second read.

    A caller that normalises a command by joining its words loses the quoting
    that made a word one word: ``"r\\m" -rf /`` joins to ``r\\m -rf /``, which
    a second split reads as the escaped ``rm`` - a refusal of something the
    shell never runs (main 12-17). So each word comes back as the literal the
    shell builds, quoted again, and a reader that splits this text sees the
    same argv the shell would. None when the command cannot be read.
    """
    simples = program(cmd)
    if simples is None:
        return None
    out: list[str] = []
    for simple in simples:
        for word in simple.words:
            out.append(shlex.quote(word.text) if word.text is not None
                       else word.raw)
        if simple.sep:
            out.append(simple.sep)
    return " ".join(out)
