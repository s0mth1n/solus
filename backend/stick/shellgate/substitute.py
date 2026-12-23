"""Resolve a literal command substitution into the text it would print.

`bash -c "$(echo 'rm -rf ~')"` runs a script that is built at run time - but
not really: echo with literal arguments prints a fixed string, and the shell
hands exactly that string to bash. The old gate resolved these and the port did
not, which left the tier table's block on the three shapes below resting on the
pin alone. This closes it.

Only what can be proved:

* a single command, `echo` or `printf`, whose arguments are all literal;
* `printf` with `%s`, `%b` and `%%` only - a `%d` or a width is not modelled,
  so it is not claimed;
* `echo` with `-n`, `-e`, `-E`, and the backslash escapes `-e` honours.

Anything else - `cat`, a pipe, a variable, an argument that is itself a
substitution we cannot resolve - returns None, and the caller asks instead of
guessing. The output is only ever *read*, never run.
"""

from __future__ import annotations

import re

from .ast_view import Word, parse, iter_commands

__all__ = ["static_script_text", "static_output_of_script", "MAX_SUBSTITUTION_DEPTH"]

MAX_SUBSTITUTION_DEPTH = 3

_ESCAPES = {
    "a": "\a",
    "b": "\b",
    "e": "\x1b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "v": "\v",
    "\\": "\\",
    '"': '"',
    "'": "'",
}

_HEX = re.compile(r"[0-9a-fA-F]{1,2}")
_OCT = re.compile(r"[0-7]{1,3}")


def _decode(text: str) -> str:
    """The bytes `echo -e` or a printf format would turn an escape into."""
    out: list[str] = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch != "\\" or i + 1 >= len(text):
            out.append(ch)
            i += 1
            continue
        nxt = text[i + 1]
        if nxt == "x":
            m = _HEX.match(text, i + 2)
            if m:
                out.append(chr(int(m.group(0), 16)))
                i = m.end()
                continue
        if nxt in "01234567":
            m = _OCT.match(text, i + 1)
            if m:
                out.append(chr(int(m.group(0), 8)))
                i = m.end()
                continue
        if nxt == "c":
            break                     # echo -e stops printing here
        if nxt in _ESCAPES:
            out.append(_ESCAPES[nxt])
            i += 2
            continue
        out.append(ch)                # an unknown escape keeps its backslash
        i += 1
    return "".join(out)


def _echo_output(args: list[str]) -> str:
    newline = True
    interpret = False
    i = 0
    while i < len(args) and args[i] in {"-n", "-e", "-E"}:
        if args[i] == "-n":
            newline = False
        elif args[i] == "-e":
            interpret = True
        elif args[i] == "-E":
            interpret = False
        i += 1
    body = " ".join(args[i:])
    if interpret:
        body = _decode(body)
        if "\x00" in body:
            body = body.split("\x00", 1)[0]
    return body + ("\n" if newline else "")


def _printf_output(args: list[str]) -> str | None:
    if not args:
        return None
    fmt = _decode(args[0])
    rest = args[1:]
    if "%" not in fmt:
        # bash repeats the format for every argument; that is not one string
        return fmt if not rest else None
    out: list[str] = []
    ai = 0
    i = 0
    while i < len(fmt):
        ch = fmt[i]
        if ch != "%":
            out.append(ch)
            i += 1
            continue
        spec = fmt[i + 1] if i + 1 < len(fmt) else ""
        if spec == "%":
            out.append("%")
            i += 2
            continue
        if spec in {"s", "b"}:
            value = rest[ai] if ai < len(rest) else ""
            ai += 1
            out.append(_decode(value) if spec == "b" else value)
            i += 2
            continue
        return None                   # %d, widths, anything not modelled
    return "".join(out)


def _static_output(command, depth: int) -> str | None:
    name = command.name.literal if command.name is not None else None
    if name is None:
        return None
    base = name.rsplit("/", 1)[-1]
    args: list[str] = []
    for word in command.args:
        if word.literal is not None:
            args.append(word.literal)
            continue
        # An argument that is itself a literal substitution prints its value.
        if depth < MAX_SUBSTITUTION_DEPTH:
            inner = static_script_text(word, depth + 1)
            if inner is None:
                return None
            args.append(inner)
            continue
        return None
    if base == "echo":
        return _echo_output(args)
    if base == "printf":
        return _printf_output(args)
    return None


def static_output_of_script(source: str, depth: int = 0) -> str | None:
    """What this one-command script prints, or None when it is not provable."""
    if depth > MAX_SUBSTITUTION_DEPTH:
        return None
    try:
        program = parse(source)
    except UnicodeEncodeError:
        return None
    if program.has_error:
        return None
    commands = list(iter_commands(program))
    if len(commands) != 1:
        return None
    return _static_output(commands[0], depth)


def static_script_text(word: Word | None, depth: int = 0) -> str | None:
    """The text a word that is one literal command substitution prints."""
    if word is None or depth > MAX_SUBSTITUTION_DEPTH:
        return None
    from .ast_view import substitution_source

    inner = substitution_source(word)
    if inner is None:
        return None
    return static_output_of_script(inner, depth)
