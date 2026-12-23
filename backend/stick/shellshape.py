"""The shape of a shell command: which spans are code, which are data, and
what the shell will actually see.

Shape ported from Hermes' approval/detection projections (NousResearch/
hermes-agent at f5d5b38, MIT): ansi_c.py rewrites $'...' into the literal the
shell would produce, shell_heredoc.py masks a heredoc body only under a
conjunction of conditions, and patterns.py scores the projection rather than
the raw text. No code is copied; the conjunction and the sentence behind it
are theirs and are the whole argument - a false positive is acceptable,
hiding shell syntax from a guard is not.

Two projections, and both make the text closer to what the shell sees:

- decode_ansi_c: $'\\x72\\x6d' is `rm`. Every scanner that does not decode it
  reads `$` plus a quoted string and never sees the word.
- mask_heredoc_bodies: a heredoc body is data handed to a command, so
  `cat <<'EOF' ... rm -rf / ... EOF` must not be scored as a command. It is
  masked ONLY when every delimiter is quoted, every heredoc has its exact
  terminator line, the command that owns it is a consumer whose body is
  written out rather than interpreted, and nothing but pipes into bare text
  filters follows it on the line. Anything else stays visible: `bash <<'EOF'`
  runs its body, so that body is code.
"""
from __future__ import annotations

import re

_ANSI_NAMED = {"a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f",
               "n": "\n", "r": "\r", "t": "\t", "v": "\v", "\\": "\\",
               "'": "'", '"': '"', "?": "?"}
_ANSI_ESC = re.compile(r"\\(x[0-9A-Fa-f]{1,2}|[0-7]{1,3}|u[0-9A-Fa-f]{1,4}"
                       r"|U[0-9A-Fa-f]{1,8}|c.|.)", re.DOTALL)


def _ansi_char(m: re.Match) -> str:
    g = m.group(1)
    if g[0] in "xuU" and len(g) > 1:
        code = int(g[1:], 16)
        if code > 0x10FFFF or 0xD800 <= code <= 0xDFFF:
            return m.group(0)
        return chr(code)
    if g[0] in "01234567":
        return chr(int(g, 8) & 0xFF)
    if g[0] == "c" and len(g) > 1:
        return chr(ord(g[1]) & 0x1F)
    return _ANSI_NAMED.get(g, m.group(0))


def decode_ansi_c(cmd: str) -> str:
    """Rewrite each shell-recognised $'...' span as the single-quoted literal
    the shell would produce. Inside double quotes $' is a literal, so it is
    left alone; an unterminated span is left as it is."""
    cmd = cmd or ""
    if "$'" not in cmd:
        return cmd
    out, i, n, quote = [], 0, len(cmd), ""
    while i < n:
        ch = cmd[i]
        if quote == '"':
            if ch == "\\" and i + 1 < n:
                out.append(cmd[i:i + 2])
                i += 2
                continue
            if ch == '"':
                quote = ""
            out.append(ch)
            i += 1
            continue
        if quote == "'":
            if ch == "'":
                quote = ""
            out.append(ch)
            i += 1
            continue
        if ch == '"':
            quote = '"'
            out.append(ch)
            i += 1
            continue
        if ch == "'":
            quote = "'"
            out.append(ch)
            i += 1
            continue
        if cmd.startswith("$'", i):
            j, body = i + 2, []
            while j < n:
                if cmd[j] == "\\" and j + 1 < n:
                    body.append(cmd[j:j + 2])
                    j += 2
                    continue
                if cmd[j] == "'":
                    break
                body.append(cmd[j])
                j += 1
            if j >= n:
                out.append(cmd[i:])
                break
            literal = _ANSI_ESC.sub(_ansi_char, "".join(body)).split("\0")[0]
            out.append("'" + literal.replace("'", "'\"'\"'") + "'")
            i = j + 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


_HEREDOC = re.compile(r"<<(-?)[ \t]*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")
# the command that owns the heredoc, after VAR= assignments, env and the
# wrappers that take only numeric or flag operands
_OWNER = re.compile(
    r"^\s*(?:[A-Z_][A-Z0-9_]*=\S+\s+)*(?:env\s+)?"
    r"(?:timeout\s+(?:-[sk]\s*[\w.]+|--(?:signal|kill-after)=[\w.]+|"
    r"-?-[a-z][-a-z]*)*\s*\d+(?:\.\d+)?[smhd]?\s+|nice\s+-n\s*-?\d+\s+"
    r"|nohup\s+|stdbuf\s+(?:-[ioe]\s*[0-9LKMG]+\s+)*"
    r"|ionice\s+(?:-[cn]\s*\d+\s+)*)*"
    r"(?:[A-Za-z0-9_./-]+/)?cat$")
# bare text filters a heredoc owner's stdout may be piped into: they print or
# count text and none of them can run a command
def _tail_is_filters(tail: str) -> bool:
    """`| grep`, `| head -20`, `| wc -l` and nothing else. A path-qualified
    name is not a filter: ./grep is whatever that file is.

    THE LIST IS shellheredoc's (main 12-17): this module kept its own copy of
    the filter names, so a reader added to one enumeration and not the other
    was a silent difference between what the masker masks and what this
    accepts. One table, two users.
    """
    from .shellheredoc import PIPE_FILTERS as _FILTERS
    rest = tail.strip()
    while rest:
        if not rest.startswith("|"):
            return False
        rest = rest[1:].strip()
        word = rest.split(None, 1)[0] if rest.split() else ""
        if word not in _FILTERS:
            return False
        rest = rest[len(word):]
        # skip this filter's own arguments up to the next pipe
        nxt = rest.find("|")
        rest = rest[nxt:] if nxt >= 0 else ""
    return True


def mask_heredoc_bodies(cmd: str) -> str:
    """Blank the bodies that are provably data, keeping their newlines.

    THE MASKER IS shellheredoc's (main 12-16): one implementation of shell
    shape, not two. This used to be a hand-written conjunction here; it is now
    a call, and the conjunction, the quoting and the newline rule live in one
    module. ``code_consumers=False`` because a body handed to python or
    osascript is code that runs, so only a data consumer's body is masked.
    """
    from .shellheredoc import mask_heredoc_bodies_for_shell_scan
    return mask_heredoc_bodies_for_shell_scan(cmd or "", code_consumers=False)


def project(cmd: str) -> str:
    """What the shell will actually see, as far as we can tell it."""
    return mask_heredoc_bodies(decode_ansi_c(cmd))


# ---------- a substitution whose output is a command ----------

# `bash -c "$(...)"` and `eval "$(...)"` RUN what the substitution prints, so
# the printed text is code. Until this existed the tiers read the substitution
# as an opaque word: `bash -c "$(echo 'rm -rf ~')"` scored MEDIUM and ran with
# no card, and `bash -c "$(printf '\x72\x6d -rf ~')"` did the same with the
# verb spelled in escapes.
#
# SHAPE FROM HERMES (NousResearch/hermes-agent at e84079c3,
# approval/detection/patterns.py::_literal_command_substitution_output): resolve
# a tiny `echo`/`printf` substitution without running a shell, so the guard
# reads the words the shell will run. Their version accepts only
# `[A-Za-z0-9_./:@%+=,-]+`, which excludes backslashes, so a printf format
# carrying \x escapes is left unresolved there. The decoder below is the one
# already ported from their approval/detection/ansi_c.py, so escapes are
# decoded here and that case closes.
_LITERAL_SUB = re.compile(r"\$\(\s*(echo|printf)\s+([^()]*?)\s*\)", re.DOTALL)
_PLAIN_WORD = re.compile(r"^[A-Za-z0-9_./:@%+=,-]*$")
_ECHO_FLAGS = re.compile(r"^-[neE]+$")


def _word(text: str) -> str | None:
    """One shell word's text, if it is a literal: quoted, or bare with no
    expansion, glob or backslash. None when the shell would have to do work
    we cannot see."""
    text = (text or "").strip()
    if not text:
        return None
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"":
        body = text[1:-1]
        if text[0] == "'":
            return body
        return body if not re.search(r"[\\`]|\$[({A-Za-z0-9_]", body) else None
    if "$" in text or "`" in text or "*" in text or "?" in text \
            or "[" in text or "\\" in text:
        return None
    return text


def _printf_output(args: str) -> str | None:
    """What `printf ARGS` prints, when every argument is a literal.

    Only the shapes that cannot fail are read: a format with no conversion
    specifier beyond %% (so escapes are the whole of it), or `%s` with one
    literal argument. Anything else - %d, a width, an argument that is not a
    literal - is left unresolved rather than guessed.
    """
    parts = re.findall(r"'[^']*'|\"[^\"]*\"|\S+", args or "")
    words = [_word(p) for p in parts]
    if not words or any(w is None for w in words):
        return None
    fmt, rest = words[0], words[1:]
    if not rest:
        if re.search(r"%(?!%)", fmt):
            return None
        return _ANSI_ESC.sub(_ansi_char, fmt).split("\0", 1)[0]
    if fmt == "%s" and len(rest) == 1:
        return rest[0]
    return None


def _echo_output(args: str) -> str | None:
    parts = re.findall(r"'[^']*'|\"[^\"]*\"|\S+", args or "")
    words = [_word(p) for p in parts]
    if not words or any(w is None for w in words):
        return None
    escapes = False
    while words and _ECHO_FLAGS.match(words[0] or ""):
        flag = words.pop(0)
        if "e" in flag:
            escapes = True
        elif "E" in flag:
            escapes = False
    if not words:
        return None
    out = " ".join(words)
    return _ANSI_ESC.sub(_ansi_char, out) if escapes else out


def resolve_literal_substitutions(text: str) -> str:
    """Rewrite each `$(echo ...)` / `$(printf ...)` that can only print one
    literal string with that string, in place.

    THE CALLER DECIDES WHETHER THE RESULT RUNS. This is applied where the
    substitution's output is handed to an interpreter (`bash -c`, `eval`), not
    everywhere: `echo "$(printf '\x72\x6d')"` prints a word and must not be
    refused as a delete. An unresolvable substitution is left exactly as it
    was, so nothing is invented.
    """
    text = text or ""

    def one(m: re.Match) -> str:
        out = (_echo_output(m.group(2)) if m.group(1) == "echo"
               else _printf_output(m.group(2)))
        return m.group(0) if out is None else out
    return _LITERAL_SUB.sub(one, text)

def _is_shell_comment_start(command: str, index: int) -> bool:
    """Whether the ``#`` at *index* starts a comment: it must begin a word. An escaped separator
    (``echo \\ #``) is part of the previous word, so its ``#`` is literal and what follows runs.

    Added with the shellheredoc port: shellheredoc asks this of a line it is
    about to mask, and it belongs next to the lexer that already decides it.
    """
    if command[index] != "#" or index == 0:
        return command[index] == "#"
    prev = command[index - 1]
    if not (prev.isspace() or prev in ";&|()<>"):
        return False
    j = index - 2
    while j >= 0 and command[j] == "\\":
        j -= 1
    return (index - 2 - j) % 2 == 0
