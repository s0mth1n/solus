"""Span-keeping shell lexer: quote state, escapes and substitutions.

PORT of Hermes' approval/detection/parser_budget.py at f5d5b38 (MIT): the
_scan_shell generator and its three helpers, kept as they are.

What was taken: the generator itself and its span semantics - each step is
(kind, i, j, quote) where kind is "char", "esc", "quote", "subst" (a $(...),
backtick or ${...} span) or "comment", and quote is the state the step was read
in (None, ' or "). Substitutions are recognised unquoted when "u" is in subst
and inside double quotes when "q" is; stop_unterminated yields a subst with
j=None and ends the scan, which is how a caller learns the command is
unreadable rather than guessing; naive_backtick closes a backtick at the next
backtick even if escaped, which is the quoted-prose masker's older behaviour.

What I changed: the budget is kept but the memoisation is not. Their version
charges a unit per lexed char against a per-call budget and raises when it is
spent; so does this one, with the ceiling injectable so a caller (or a test) can
bound one scan rather than every scan. The memoised substitution-end lookups are
dropped: they are a speed optimisation, not a bound, and the bound is the part
that decides whether the approval path can be made to hang.

_is_shell_comment_start is imported from shellshape, which is where the ANSI-C
port of the same file brought it.
"""
from __future__ import annotations

import re

from .shellshape import _is_shell_comment_start


class ScanBudgetExceeded(Exception):
    """One scan spent its unit budget. A caller must treat this as "cannot
    read this command", never as "nothing found"."""


DEFAULT_UNITS, UNITS_PER_CHAR = 4_000_000, 16


def budget_for(text: str) -> int:
    """Their ceiling: a fixed allowance plus a per-character one, so a long
    command is allowed to cost more but not without limit."""
    return DEFAULT_UNITS + UNITS_PER_CHAR * len(text or "")


def scan_shell(text: str, start: int = 0, end: int | None = None, *,
               subst: str = "", brace: bool = False,
               stop_unterminated: bool = False, naive_backtick: bool = False,
               comments: bool = False, units: int | None = None):
    """Yield ``(kind, i, j, quote)`` lexical steps over ``text[start:end]``.

    Without expanding anything: a substitution is a span, not a command, and
    the caller decides what to do with it. See the module docstring.
    """
    n = len(text) if end is None else end
    quote: str | None = None
    i = start
    remaining = budget_for(text) if units is None else int(units)
    while i < n:
        remaining -= 1
        if remaining < 0:
            raise ScanBudgetExceeded(
                f"one scan spent its {budget_for(text) if units is None else units}"
                " unit budget")
        ch = text[i]
        kind, j = "char", i + 1
        if comments and quote is None and _is_shell_comment_start(text, i):
            kind, j = "comment", text.find("\n", i, n)
            if j < 0:
                j = n
        elif quote != "'" and ch == "\\" and i + 1 < n:
            kind, j = "esc", i + 2
        elif ch == quote or (quote is None and ch in "'\""):
            kind = "quote"
        elif quote != "'" and ("q" if quote else "u") in subst and (
            ch == "`" or text.startswith("$(", i)
            or (brace and not quote and text.startswith("${", i))
        ):
            if ch == "`":
                close = (text.find("`", i + 1) + 1 or None
                         if naive_backtick else _scan_backtick_end(text, i))
            elif text[i + 1] == "(":
                close = _scan_dollar_paren_end(text, i)
            else:
                close = text.find("}", i + 2) + 1 or None
            if close is not None:
                kind, j = "subst", close
            elif stop_unterminated:
                yield ("subst", i, None, quote)
                return
        yield (kind, i, j, quote)
        if kind == "quote":
            quote = None if quote else ch
        i = j


def _scan_dollar_paren_end(command: str, start: int) -> int | None:
    """Return the offset after a balanced ``$(...)`` command substitution."""
    return _dollar_paren_end(command, start)


def _dollar_paren_end(command: str, start: int) -> int | None:
    depth = 1
    for kind, i, _, quote in scan_shell(command, start + 2):
        if kind == "char" and not quote:
            depth += command.startswith("$(", i) - (command[i] == ")")
            if depth == 0:
                return i + 1
    return None


def _scan_backtick_end(command: str, start: int) -> int | None:
    return _backtick_end(command, start)


def _backtick_end(command: str, start: int) -> int | None:
    # Backticks have no quote awareness: only a backslash escapes the next char.
    match = re.compile(r"(?:\\.|[^`\\])*`", re.DOTALL).match(command, start + 1)
    return match.end() if match else None
