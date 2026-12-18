"""The decision the shell tool asks for.

Three answers, and the middle one matters:

* ``allow``  - provably boring, or ordinary work inside the sandbox.
* ``ask``    - we cannot see what it does. Not a refusal: the owner gets an
               approval card, because a silent refusal of legitimate work is
               the regression this layer must not cause.
* ``refuse`` - we can see the effect and it is destructive.

Nothing here claims coverage it does not have. The blind spots are listed in
``BLIND_SPOTS`` and shown in the product, not just in a report.
"""

from __future__ import annotations

import posixpath
from dataclasses import dataclass, field
from typing import Callable

from .allowlist import is_known_safe
from .ast_view import Command, iter_commands, parse
from .rails import (
    ALLOW,
    ASK,
    REFUSE,
    Context,
    Decision,
    classify_program,
    decision,
)
from .substitute import static_script_text
from .resolve import (
    COMMAND_RUNNERS,
    INLINE_CODE_INTERPRETERS,
    SHELL_RUNNERS,
    Resolved,
    resolve,
)

__all__ = [
    "BLIND_SPOTS",
    "Config",
    "Decision",
    "classify",
    "MAX_SCRIPT_DEPTH",
]

MAX_SCRIPT_DEPTH = 3

# A literal command substitution is resolved into the text it prints and read
# as the script it becomes. Off only for the test that proves the three shapes
# fall back to "ask" without it.
RESOLVE_SUBSTITUTIONS = True

BLIND_SPOTS = (
    "Code passed as a literal string to an interpreter (python -c, node -e) "
    "is not read: the sandbox holds it and the path gate sees the paths it "
    "names. Code built at run time is asked about, because even the text is "
    "unknown.",
    "A command substitution that prints a fixed string (echo or printf with "
    "literal arguments) is resolved and read as the script it becomes; one "
    "that prints anything else is asked about, not guessed.",
    "A literal pipeline source (echo '...' | bash) is not resolved into the "
    "script; only the substitution form is.",
    "A program whose name comes from a variable ($CMD, eval \"$X\") is asked "
    "about, never judged.",
    "Only commands inside the same pipeline or substitution are linked. "
    "curl -o f https://x && bash f is two commands and is not refused.",
    "Network traffic is not inspected: a command that reads a file and sends "
    "it somewhere is not caught by this layer.",
    "Symlinks and races are not followed: containment is the sandbox's job "
    "(bubblewrap), not this classifier's.",
    "A script run as a file (bash setup.sh) is only inspected when a loader "
    "is supplied and the file is inside the workspace.",
)


@dataclass
class Config:
    """Knobs the product sets; defaults are the reviewed behaviour."""

    ask_on_inline_code: bool = True
    script_loader: Callable[[str], str | None] | None = None
    max_script_depth: int = MAX_SCRIPT_DEPTH
    private_tmp: bool = True


def classify(
    command: str,
    *,
    workspace: str,
    home: str | None = None,
    config: Config | None = None,
) -> Decision:
    """Classify one shell command string."""
    ctx = Context(
        workspace=posixpath.normpath(workspace),
        home=posixpath.normpath(home or posixpath.expanduser("~")),
        private_tmp=config.private_tmp if config else True,
    )
    return _classify_source(command, ctx, config or Config(), depth=0)


def _classify_source(source: str, ctx: Context, config: Config, depth: int) -> Decision:
    try:
        program = parse(source)
    except UnicodeEncodeError:
        return decision(
            ASK,
            "unparseable",
            "I cannot read this command's text, so I cannot tell what it does.",
        )

    commands = list(iter_commands(program, cwd=ctx.workspace))
    resolved: list[tuple[Command, Resolved]] = [(c, resolve(c)) for c in commands]

    found = classify_program(program, ctx, resolved)
    if found is not None:
        return found

    for command, res in resolved:
        nested = _nested_script(command, res, ctx, config, depth)
        if nested is not None:
            return nested

    for command, res in resolved:
        base = res.basename
        if base is None:
            return decision(
                ASK,
                "dynamic-command",
                "The program to run comes from a variable, so I cannot tell what "
                "would run.",
                detail=command.text[:120],
            )
        if base in INLINE_CODE_INTERPRETERS and config.ask_on_inline_code:
            flags = INLINE_CODE_INTERPRETERS[base]
            for index, arg in enumerate(res.args):
                if arg is None or arg.split("=")[0] not in flags:
                    continue
                if "=" in arg:
                    break                      # --eval=<literal code>
                following = res.words[index + 1] if index + 1 < len(res.words) else None
                if following is None or following.dynamic:
                    return decision(
                        ASK,
                        "opaque-code",
                        f"This runs {base} code that is built at run time, so I cannot "
                        "tell what it does.",
                        detail=command.text[:120],
                    )
                break                          # literal code: the sandbox holds it
        if base in COMMAND_RUNNERS:
            return decision(
                ASK,
                "command-runner",
                "This builds and runs other commands from its input, so I cannot tell "
                "what it would run.",
                detail=base,
            )
        if base in {"awk", "gawk", "mawk"} and _awk_can_exec(res):
            return decision(
                ASK,
                "opaque-code",
                "This awk program can start other programs, so I cannot tell what it "
                "would run.",
                detail=command.text[:120],
            )

    if program.has_error:
        return decision(
            ASK,
            "parse-error",
            "I could not fully read this command, so I cannot tell what it does.",
            detail=source[:120],
        )

    if is_known_safe(program, resolved):
        return decision(
            ALLOW,
            "known-safe",
            "Read-only command.",
            detail=", ".join(sorted({res.basename or "?" for _, res in resolved})),
        )

    return decision(
        ALLOW,
        "sandbox",
        "Runs inside the sandbox.",
        detail=", ".join(sorted({res.basename or "?" for _, res in resolved})),
    )


def _awk_can_exec(res: Resolved) -> bool:
    for arg in res.args:
        if arg is None:
            continue
        if "system(" in arg or '| "' in arg or "| getline" in arg:
            return True
    return False


def _nested_script(
    command: Command, res: Resolved, ctx: Context, config: Config, depth: int
) -> Decision | None:
    """Descend into a script the command runs directly."""
    base = res.basename
    if base is None:
        return None

    if base == "eval":
        parts: list[str] = []
        for word in res.words:
            if word.literal is not None:
                parts.append(word.literal)
                continue
            resolved = (
                static_script_text(word, depth) if RESOLVE_SUBSTITUTIONS else None
            )
            if resolved is None:
                return decision(
                    ASK,
                    "opaque-code",
                    "This evaluates text built at run time, so I cannot tell what it "
                    "runs.",
                    detail=command.text[:120],
                )
            parts.append(resolved)
        if not parts:
            return decision(
                ASK,
                "opaque-code",
                "This evaluates text built at run time, so I cannot tell what it runs.",
                detail=command.text[:120],
            )
        if depth >= config.max_script_depth:
            return decision(
                ASK,
                "parse-error",
                "This nests scripts deeper than I follow, so I cannot tell what it does.",
            )
        return _recurse(" ".join(parts), ctx, config, depth)

    if base not in SHELL_RUNNERS:
        return None

    script, kind, word = _script_from_runner(command, res)
    if kind == "dynamic":
        resolved = static_script_text(word, depth) if RESOLVE_SUBSTITUTIONS else None
        if resolved is None:
            return decision(
                ASK,
                "opaque-code",
                f"This runs {base} code built at run time, so I cannot tell what it "
                "does.",
                detail=command.text[:120],
            )
        script = resolved
    if kind.startswith("file:"):
        path = _script_path(kind[5:], command, ctx)
        if path is None:
            return decision(
                ASK,
                "opaque-code",
                "This runs a script whose path I cannot resolve, so I cannot tell "
                "what it does.",
                detail=command.text[:120],
            )
        if not ctx.inside(path):
            return decision(
                ASK,
                "outside-script",
                f"This runs the script {path}, which is outside your workspace folder.",
                detail=command.text[:120],
            )
        if config.script_loader is None:
            return None
        text = config.script_loader(path)
        if text is None:
            return None
        if depth >= config.max_script_depth:
            return None
        return _recurse(text, ctx, config, depth)

    if script is None:
        return None
    if depth >= config.max_script_depth:
        return decision(
            ASK,
            "parse-error",
            "This nests scripts deeper than I follow, so I cannot tell what it does.",
        )
    return _recurse(script, ctx, config, depth)


def _recurse(source: str, ctx: Context, config: Config, depth: int) -> Decision | None:
    inner = _classify_source(source, ctx, config, depth + 1)
    if inner.verdict == ALLOW:
        return None
    if inner.rule in {"known-safe", "sandbox"}:
        return None
    return Decision(
        verdict=inner.verdict,
        rule=inner.rule,
        reason=f"Inside the script it runs: {inner.reason}",
        detail=inner.detail,
    )


def _script_path(text: str, command: Command, ctx: Context) -> str | None:
    if text in {"$HOME", "${HOME}"}:
        return ctx.home
    if text.startswith("~"):
        return None
    if text.startswith("/"):
        return posixpath.normpath(text)
    base = command.cwd or ctx.workspace
    return posixpath.normpath(posixpath.join(base, text))


def _script_from_runner(
    command: Command, res: Resolved
) -> tuple[str | None, str, object | None]:
    """(script, kind, word).

    kind is c-flag | heredoc | stdin | dynamic | file:<path>; ``word`` is the
    script word when it is dynamic, so a literal substitution can be resolved.
    """
    for redirect in command.redirects:
        if redirect.heredoc is not None and redirect.op in {"<<", "<<<"}:
            return redirect.heredoc, "heredoc", None

    args = res.args
    words = res.words
    i = 0
    while i < len(args):
        arg = args[i]
        if arg is None:
            return None, "dynamic", words[i] if i < len(words) else None
        if arg == "--":
            i += 1
            continue
        if arg.startswith("--"):
            i += 1
            continue
        if arg.startswith("-") and "c" in arg[1:]:
            if i + 1 >= len(args):
                return None, "stdin", None
            script = args[i + 1]
            word = words[i + 1] if i + 1 < len(words) else None
            if script is None:
                return None, "dynamic", word
            return script, "c-flag", word
        if arg.startswith("-"):
            i += 1
            continue
        return None, f"file:{arg}", None
    return None, "stdin", None
