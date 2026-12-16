"""Conservative heredoc masking for shell-command scanners ('&' guard, blocked-command checks,
cron lifecycle_guard) that false-positive on heredoc *bodies*. Stripping every body is unsafe the
other way (a fake ``<<`` in quotes can swallow an operator; unquoted bodies expand; ``bash <<'EOF'``
executes), so a body is masked ONLY when every delimiter is quoted, every heredoc has an exact
terminator line, the simple command that owns the heredoc (after env assignments, bare ``env`` and
value-only wrappers like ``timeout 600``) is an allowlisted non-shell interpreter, nothing but pipes
follows the heredoc on its line, and every command those pipes feed is a known text filter named
bare (``| grep``, never ``| bash`` or ``| ./grep``). Any ``;``/``&&``/``||``/``&`` after the heredoc
keeps it visible, since a later command may run what the first one wrote (``cat > f; bash "$f"``).
Otherwise the body is left untouched: a false positive is acceptable, hiding shell syntax from a
guard is not.
Masked bodies keep their newline count (re.MULTILINE)."""

from __future__ import annotations

import re

# Non-shell interpreters whose quoted heredoc bodies are data for THAT interpreter; optional
# VAR=... assignments, ``env`` and a path prefix allowed. Narrow on purpose: unmatched = visible.
# ``python``/``osascript`` bodies are code, not data (``os.system``/``do shell script`` reach a
# shell at runtime), so they are masked for UX-grade scanners only: a security guard scanning for
# forbidden substrings must pass ``mask_code_consumers=False`` or the payload hides in the blanked
# body (#127698).
# Wrappers that run their argument tail and take only numeric/flag operands, so no option can
# smuggle in a command string (unlike ``env -S`` / ``su -c`` / ``sudo -s``): ``timeout 600 python3``
# still hands the heredoc to python3. A subset of lifecycle_guard's ``_TRANSPARENT_COMMAND_PREFIXES``.
_VALUE_ONLY_WRAPPERS = (
    r"(?:(?:/usr/local/bin/|/usr/bin/|/bin/)?(?:"
    r"timeout(?:\s+(?:-[sk]\s*[\w.]+|--(?:signal|kill-after)=[\w.]+|--?[a-z][-a-z]*))*"
    r"\s+\d+(?:\.\d+)?[smhd]?"
    r"|nice(?:\s+-n\s*-?\d+|\s+-\d+)?|nohup|stdbuf(?:\s+-[ioe]\s*[0-9LKMG]+)*"
    r"|ionice(?:\s+-[cn]\s*\d+)*)\s+)*")
# A READER IS A BARE NAME OR A SYSTEM BINARY, NEVER A PATH THE AGENT CAN
# WRITE (main 12-17). This used to allow any path prefix, so `./cat` and
# `/tmp/grep` were data consumers: the agent could write a file called cat
# into its own scratch and have a heredoc body masked as data by it. The pipe
# side already refused a path-qualified name for exactly this reason, and the
# half that erred unsafe was this one. /bin, /usr/bin and /usr/local/bin are
# root-owned, so a name there is the real binary; anything else is whatever
# that file is, and the body stays visible.
_SYSTEM_BIN = r"(?:/usr/local/bin/|/usr/bin/|/bin/)?"
_CONSUMER_PREFIX = (r"^\s*(?:[A-Z_][A-Z0-9_]*=\S+\s+)*"
                    + r"(?:" + _SYSTEM_BIN + r"env\s+)?" + _VALUE_ONLY_WRAPPERS
                    + _SYSTEM_BIN)
# ONE TABLE, AND EVERY PATTERN BELOW IS BUILT FROM IT (main 12-17).
#
# This was a single name where it should have been the set of readers: only
# `cat` counted as a data consumer, so `grep x <<'EOF'` was read as code and a
# harmless grep with a heredoc body was refused. Every other reader had to be
# remembered by whoever edited this file, which is the guard shape that fails
# quietly: a name missing from an enumeration refuses a safe command and
# nobody notices until it does.
#
# So a name is classified ONCE here and the patterns follow. The states are:
#   data   - reads its stdin as text and has no option that runs a command.
#            Safe as a heredoc OWNER and downstream of a pipe.
#   filter - safe downstream of a pipe, NOT as an owner: one of its options
#            runs a command (sort --compress-program, rg --pre, sed 'e',
#            awk system()), so a body it owns must stay visible.
#   code   - the body is code for it (python, osascript); masked only for
#            UX-grade scanners, never for a security scan.
#   shell  - executes the body; never a consumer.
CONSUMER_STATES = {
    "cat": "data", "grep": "data", "egrep": "data", "fgrep": "data",
    "head": "data", "tail": "data", "uniq": "data", "wc": "data",
    "cut": "data", "tr": "data", "column": "data", "jq": "data",
    "nl": "data", "tac": "data", "rev": "data", "fold": "data",
    "od": "data", "xxd": "data", "strings": "data", "base64": "data",
    "sort": "filter", "rg": "filter", "less": "filter", "more": "filter",
    "sed": "filter", "awk": "filter",
    "python": "code", "python3": "code", "osascript": "code",
    "bash": "shell", "sh": "shell", "zsh": "shell", "dash": "shell",
    "ksh": "shell", "fish": "shell",
}

# A NAME HERE CANNOT BE "data": one of its own options runs a command, so
# listing it as a reader is a silent hole in a guard. This fails at import
# rather than at review.
_NEVER_DATA = frozenset({
    "sort", "rg", "less", "more", "sed", "awk", "perl", "find", "xargs",
    "tee", "env", "python", "python3", "osascript", "bash", "sh", "zsh",
    "dash", "ksh", "fish", "eval", "exec", "source",
})

_STATES = ("data", "filter", "code", "shell")
DATA_READERS = tuple(n for n, st in CONSUMER_STATES.items() if st == "data")
PIPE_FILTERS = tuple(n for n, st in CONSUMER_STATES.items()
                     if st in ("data", "filter"))


def _alt(names) -> str:
    """An alternation of bare command names, longest first so a name that is
    a prefix of another can never win the match."""
    return "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))


_INERT_HEREDOC_CONSUMER_RE = re.compile(
    _CONSUMER_PREFIX + r"(?:python(?:3(?:\.\d+)*)?|osascript|"
    + _alt(DATA_READERS) + r")(?=\s|$)", re.IGNORECASE)
_STRICT_INERT_HEREDOC_CONSUMER_RE = re.compile(
    _CONSUMER_PREFIX + r"(?:" + _alt(DATA_READERS) + r")(?=\s|$)",
    re.IGNORECASE)


def audit_consumers() -> None:
    """The table and the patterns must agree, or the module refuses to load.

    It catches the edit this guard is for: a name put into a pattern by hand
    (the old shape), a state that is not one of the four, and a reader whose
    own flags run a command. It cannot catch a reader nobody listed at all -
    nothing can - so the tests carry a reference list of readers instead."""
    for name, state in CONSUMER_STATES.items():
        if state not in _STATES:
            raise RuntimeError(
                f"shellheredoc: {name!r} has state {state!r}, not one of "
                f"{_STATES}")
        if state == "data" and name in _NEVER_DATA:
            raise RuntimeError(
                f"shellheredoc: {name!r} is listed as a data consumer, but "
                "one of its options runs a command")
        if state == "data" and not _DATA_HEREDOC_CONSUMER_RE.match(name + " x"):
            raise RuntimeError(
                f"shellheredoc: {name!r} is a data reader and the pattern "
                "does not match it")
        if state in ("data", "filter") and not _PIPE_FILTER_RE.match(name + " x"):
            raise RuntimeError(
                f"shellheredoc: {name!r} is a pipe filter and the pattern "
                "does not match it")
        if state == "shell" and _DATA_HEREDOC_CONSUMER_RE.match(name + " x"):
            raise RuntimeError(
                f"shellheredoc: {name!r} executes its body and the data "
                "pattern matches it")
# Commands a heredoc owner's stdout may be piped into without the body reaching a shell: they
# print or count text and have no option that runs a command. Anything else downstream (``| bash``,
# ``| xargs sh``, ``| tee run.sh``) keeps the body visible; so do ``sort --compress-program=sh``,
# ``rg --pre CMD`` and the ``!cmd`` escapes of ``less``/``more``, which is why those are not listed.
# Bare names only: a path-qualified ``./grep`` is whatever that file is.
_PIPE_FILTER_RE = re.compile(r"^\s*(?:" + _alt(PIPE_FILTERS) + r")(?=\s|$)")
# The subset whose body is pure data (written out, never interpreted): every
# reader in DATA_READERS.
_DATA_HEREDOC_CONSUMER_RE = _STRICT_INERT_HEREDOC_CONSUMER_RE

# THE MODULE REFUSES TO LOAD WITH A TABLE THAT DISAGREES WITH ITS PATTERNS.
audit_consumers()


def _span_end(command: str, cursor: int, closer: str) -> int:
    """Index just past the backslash-aware span opened at ``cursor``."""
    end = cursor + 1
    while end < len(command):
        if command[end] == closer:
            return end + 1
        end += 2 if command[end] == "\\" and end + 1 < len(command) else 1
    return end


def _mask_simple_quotes(command: str) -> str:
    """Blank inert quoted spans; keep ``$(``/backtick-bearing ones visible."""
    result = []
    cursor = 0
    while cursor < len(command):
        char = command[cursor]
        if char in "'\"":  # single quotes have no escapes; double quotes are backslash-aware
            end = (command.find("'", cursor + 1) + 1 if char == "'"
                   else _span_end(command, cursor, '"'))
            segment = command[cursor:end]
            if not segment.endswith(char):
                result.append(command[cursor:])
                break
            keep = char == '"' and ("$(" in segment or "`" in segment)
            result.append(segment if keep else char * 2)
            cursor = end
        elif char == "`":
            end = _span_end(command, cursor, "`")
            result.append(command[cursor:end])
            cursor = end
        else:
            result.append(char)
            cursor += 1
    return "".join(result)


def _parse_heredoc_operator(command: str, index: int):
    """Parse one ``<<`` opener -> ``(end_index, delimiter, strip_tabs, quoted)`` or None."""
    if not command.startswith("<<", index) or command.startswith("<<<", index):
        return None
    strip_tabs = command.startswith("-", index + 2)
    cursor = index + 3 if strip_tabs else index + 2
    while cursor < len(command) and command[cursor] in " \t":
        cursor += 1
    if cursor >= len(command) or command[cursor] in "\r\n":
        return None
    delimiter: list[str] = []
    quoted = False
    while cursor < len(command) and not (command[cursor].isspace() or command[cursor] in ";&|<>()"):
        char = command[cursor]
        if char == "$":  # ``$'E'`` / ``$"E"``: bash ends at ``E``, not ``$E`` — never guess, mask nothing
            return None
        if char == "\\":  # backslash-escaped char: quoted, literal
            if cursor + 1 >= len(command) or command[cursor + 1] in "\r\n":
                return None
            quoted = True
            delimiter.append(command[cursor + 1])
            cursor += 2
        elif char in "'\"":
            quoted = True
            cursor += 1
            while cursor < len(command) and command[cursor] != char:
                current = command[cursor]
                if current in "\r\n":
                    return None
                if char == '"' and current == "\\":
                    if cursor + 1 >= len(command):
                        return None
                    if command[cursor + 1] in '$`"\\\n':  # else backslash is literal in dquotes
                        cursor += 1
                        current = command[cursor]
                delimiter.append(current)
                cursor += 1
            if cursor >= len(command):  # unterminated quote
                return None
            cursor += 1
        else:
            delimiter.append(char)
            cursor += 1
    if not delimiter and not quoted:
        return None
    return cursor, "".join(delimiter), strip_tabs, quoted


def _is_fd_redirect_ampersand(command: str, index: int) -> bool:
    """Return whether ``&`` at ``index`` belongs to ``>&``/``<&``/``&>`` redirection."""
    before = command[index - 1] if index else ""
    after = command[index + 1] if index + 1 < len(command) else ""
    return before in "<>" or after == ">"


def _scan_heredoc_command_unit(command: str, start: int):
    """Scan one logical command.

    Return ``(end, specs, unknown_operator, operators, owner_start)``: each spec is
    ``(delimiter, strip_tabs, quoted, opener_index)``; ``operators`` lists every unquoted
    ``(index, operator)`` (``;``, ``|``, ``|&``, ``||``, ``&``, ``&&``) so a caller can find the
    simple command that owns each heredoc and the pipeline its output feeds. ``owner_start`` is
    where the simple command owning the FIRST heredoc begins.
    """
    cursor = start
    quote = None
    comment = False
    specs = []
    unknown_operator = False
    operators: list[tuple[int, str]] = []
    owner_start = start
    while cursor < len(command):
        char = command[cursor]
        if char == "\n" and (comment or quote is None):
            break
        # Backslash escapes (incl. line continuations) outside single quotes skip the next char.
        escaped = char == "\\" and quote != "'" and not comment and cursor + 1 < len(command)
        if comment or quote is not None or escaped:
            if char == quote:
                quote = None
            cursor += 2 if escaped else 1
        elif char in "'\"`":
            quote = char
            cursor += 1
        elif char == "#" and (cursor == start or command[cursor - 1].isspace()
                              or command[cursor - 1] in ";&|()"):
            comment = True
            cursor += 1
        elif command.startswith("<<<", cursor):
            cursor += 3
        elif command.startswith("<<", cursor):
            parsed = _parse_heredoc_operator(command, cursor)
            if parsed is None:
                unknown_operator = True
                cursor += 2
            else:
                opener_index = cursor
                cursor, delimiter, strip_tabs, quoted = parsed
                specs.append((delimiter, strip_tabs, quoted, opener_index))
        elif char in ";|&" and not (char == "&" and _is_fd_redirect_ampersand(command, cursor)):
            pair = command[cursor:cursor + 2]
            operator = pair if pair in ("||", "|&", "&&") else char
            operators.append((cursor, operator))
            cursor += len(operator)
            if not specs:
                owner_start = cursor
        else:
            cursor += 1
    return cursor, specs, unknown_operator, operators, owner_start


def _heredoc_feeds_only_inert_owner(
        command: str, start: int, end: int, first_opener: int,
        operators: list[tuple[int, str]], consumer_re: re.Pattern) -> bool:
    """Whether the simple command owning the line's first heredoc is an allowlisted consumer and
    everything after it on the line is ``|``-piped text filters. One pass over the operators."""
    before = [i + len(op) for i, op in operators if i < first_opener]
    after = [(i, op) for i, op in operators if i > first_opener]
    if any(op not in ("|", "|&") for _i, op in after):
        return False
    bounds = [i for i, _op in after] + [end]
    if not consumer_re.search(_mask_simple_quotes(command[before[-1] if before else start:bounds[0]])):
        return False
    return all(_PIPE_FILTER_RE.search(_mask_simple_quotes(command[i + len(op):bounds[k + 1]]))
               for k, (i, op) in enumerate(after))


def _find_heredoc_close(
        command: str, body_start: int, delimiter: str, strip_tabs: bool, *, joins_continuations: bool = False,
) -> int | None:
    """Return the position after an exact shell heredoc terminator line. With *joins_continuations*
    (an unquoted delimiter), a line ending in an odd run of backslashes is joined to the next one
    before the comparison, as bash does: `x\\` then `EOF` is the body line `xEOF`."""
    cursor, line = body_start, ""
    while True:
        newline = command.find("\n", cursor)
        after = len(command) if newline == -1 else newline + 1
        line += command[cursor:after].removesuffix("\n").removesuffix("\r")
        cursor = after
        if joins_continuations and newline != -1 and (len(line) - len(line.rstrip("\\"))) % 2:
            line = line[:-1]
            continue
        candidate = line.lstrip("\t") if strip_tabs else line
        if candidate == delimiter:
            return after
        if newline == -1:
            return None
        line = ""


def iter_heredoc_bodies(command: str):
    """Yield ``(command_unit, body)`` per command line that opens heredocs, quoted or not.

    ``command_unit`` is the opener line from its owning simple command onward (so its redirects
    are visible); ``body`` joins that line's heredoc bodies without terminator lines. Stops at the
    first unparsable or unterminated heredoc: callers use this to scan MORE text, never less.
    """
    if "<<" not in command:
        return
    command_start = 0
    while command_start < len(command):
        command_end, specs, unknown_operator, _post, owner_start = _scan_heredoc_command_unit(
            command, command_start)
        if unknown_operator:
            return
        if not specs:
            command_start = command_end + 1
            continue
        body_cursor = command_end + 1
        bodies: list[str] = []
        for delimiter, strip_tabs, _quoted, _opener in specs:
            close_end = _find_heredoc_close(command, body_cursor, delimiter, strip_tabs)
            if close_end is None:
                return
            terminator_start = command.rfind("\n", body_cursor, close_end - 1) + 1
            bodies.append(command[body_cursor:max(body_cursor, terminator_start)])
            body_cursor = close_end
        yield command[owner_start:command_end], "".join(bodies)
        command_start = body_cursor


def heredoc_body_spans(command: str) -> list[tuple[int, int]] | None:
    """``(start, end)`` of every heredoc body, quoted delimiter or not, without its terminator line.
    ``None`` when an opener cannot be parsed or a body is unterminated: the caller cannot tell the
    command's words from body text then."""
    spans: list[tuple[int, int]] = []
    command_start = 0 if "<<" in command else len(command)
    while command_start < len(command):
        command_end, specs, unknown_operator, _operators, _owner = _scan_heredoc_command_unit(command, command_start)
        if unknown_operator:
            return None
        body_cursor = command_end + 1
        for delimiter, strip_tabs, quoted, _opener in specs:
            close_end = _find_heredoc_close(command, body_cursor, delimiter, strip_tabs, joins_continuations=not quoted)
            if close_end is None:
                return None
            spans.append((body_cursor, max(body_cursor, command.rfind("\n", body_cursor, close_end - 1) + 1)))
            body_cursor = close_end
        command_start = body_cursor if specs else command_end + 1
    return spans


def _inert_heredoc_body_ranges(
        command: str, consumer_re: re.Pattern = _INERT_HEREDOC_CONSUMER_RE) -> list[tuple[int, int]]:
    """``(start, end)`` of every provably inert body incl. its terminator line (see module
    docstring); empty when any ``<<`` is unknown or unterminated, so nothing is masked."""
    # Runs on every terminal call: skip the state machine when no '<<' exists; stop past the last.
    if "<<" not in command:
        return []
    last_opener_index = command.rfind("<<")
    ranges: list[tuple[int, int]] = []
    command_start = 0
    while command_start <= last_opener_index:
        command_end, specs, unknown_operator, operators, _owner_start = _scan_heredoc_command_unit(
            command, command_start)
        if unknown_operator:
            return []
        if not specs:
            if command_end >= len(command):
                break
            command_start = command_end + 1
            continue
        if command_end >= len(command):
            return []  # opener with no body line: unterminated — leave visible
        body_cursor = command_end + 1
        body_ranges: list[tuple[int, int, int]] = []
        for delimiter, strip_tabs, _quoted, opener_index in specs:
            close_end = _find_heredoc_close(command, body_cursor, delimiter, strip_tabs)
            if close_end is None:
                return []  # unterminated
            body_ranges.append((body_cursor, close_end, opener_index))
            body_cursor = close_end
        masked_opener = _mask_simple_quotes(command[command_start:command_end])
        if all(quoted for _delimiter, _strip_tabs, quoted, _opener in specs) and not any(
            marker in masked_opener for marker in ("$(", "`", "<(", ">(", "(", ")", "{", "}")
        ):
            if _heredoc_feeds_only_inert_owner(command, command_start, command_end, specs[0][3], operators, consumer_re):
                ranges.extend((body_start, body_end) for body_start, body_end, _opener in body_ranges)
        command_start = body_cursor
    return ranges


def _replace_ranges(command: str, ranges: list[tuple[int, int]], keep_newlines: bool) -> str:
    # Single-pass rebuild (ranges are sorted and non-overlapping).
    parts: list[str] = []
    previous = 0
    for start, end in ranges:
        parts += [command[previous:start], "\n" * command.count("\n", start, end) if keep_newlines else ""]
        previous = end
    return "".join(parts) + command[previous:]


def strip_inert_heredoc_bodies(command: str, *, mask_code_consumers: bool = True) -> str:
    """Mask heredoc bodies that are provably inert data (see module docstring).

    ``mask_code_consumers=False`` also leaves bodies owned by code-bearing interpreters
    (``python``, ``osascript``) visible: their payload executes at runtime, so a scanner that
    looks for forbidden substrings must not have them blanked (#127698).
    """
    consumer_re = _INERT_HEREDOC_CONSUMER_RE if mask_code_consumers else _STRICT_INERT_HEREDOC_CONSUMER_RE
    return _replace_ranges(command, _inert_heredoc_body_ranges(command, consumer_re), keep_newlines=True)


def mask_heredoc_bodies_for_shell_scan(command: str, *, code_consumers: bool) -> str:
    """Drop provably inert heredoc bodies and their terminator lines for the approval scanners
    (same rule as ``strip_inert_heredoc_bodies``). ``code_consumers=False`` drops only bodies a
    data consumer (``cat``) writes out, which may replace the raw command; ``True`` also drops
    python/osascript bodies, which are code, so that copy may only be scanned IN ADDITION to the
    raw one. Removed, not blanked: long whitespace runs make ``\\s*`` command-position prefixes
    backtrack quadratically.
    """
    consumer_re = _INERT_HEREDOC_CONSUMER_RE if code_consumers else _DATA_HEREDOC_CONSUMER_RE
    # The terminator line stays: an opener left without it pairs with a later heredoc's terminator
    # and hides the commands in between from the command-start scan.
    bodies = [(start, max(start, command.rfind("\n", start, end - 1) + 1))
              for start, end in _inert_heredoc_body_ranges(command, consumer_re)]
    # KEEP THE NEWLINES (ours, main 12-16). The peer removes the body outright
    # because their scanner is a regex and a long whitespace run makes `\s*`
    # backtrack quadratically. Ours is a lexer, so the cost is not there, and
    # anything downstream that counts lines would shift silently if a mask
    # collapsed them. The body's text goes; its shape stays.
    return _replace_ranges(command, bodies, keep_newlines=True)
