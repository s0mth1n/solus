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
_FILTERS = ("grep", "egrep", "fgrep", "head", "tail", "uniq", "wc", "cut",
            "tr", "column", "jq", "cat")


def _tail_is_filters(tail: str) -> bool:
    """`| grep`, `| head -20`, `| wc -l` and nothing else. A path-qualified
    name is not a filter: ./grep is whatever that file is."""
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

    The conjunction is Hermes' (shell_heredoc.py): every delimiter quoted, an
    exact terminator line, the owning command a consumer that writes the body
    out rather than interpreting it, and nothing after the heredoc on its line
    but pipes into bare text filters. Everything else is left exactly as it
    was typed."""
    cmd = cmd or ""
    if "<<" not in cmd:
        return cmd
    out, i, n = [], 0, len(cmd)
    while i < n:
        m = _HEREDOC.search(cmd, i)
        if not m:
            out.append(cmd[i:])
            break
        line_start = cmd.rfind("\n", 0, m.start()) + 1
        owner = cmd[line_start:m.start()]
        if not m.group(2) or not _OWNER.match(owner.strip() or ""):
            out.append(cmd[i:m.end()])
            i = m.end()
            continue
        eol = cmd.find("\n", m.end())
        if eol < 0:
            out.append(cmd[i:])
            break
        if not _tail_is_filters(cmd[m.end():eol]):
            out.append(cmd[i:eol])
            i = eol
            continue
        delim = m.group(3)
        strip_tabs = bool(m.group(1))
        k, body_end, term_end = eol + 1, None, None
        while k <= n:
            e = cmd.find("\n", k)
            line = cmd[k:] if e < 0 else cmd[k:e]
            if (line.lstrip("\t") if strip_tabs else line) == delim:
                body_end, term_end = k, (e if e >= 0 else n)
                break
            if e < 0:
                break
            k = e + 1
        if body_end is None:
            out.append(cmd[i:eol])
            i = eol
            continue
        body = cmd[eol + 1:body_end]
        out.append(cmd[i:eol + 1])
        out.append("\n" * body.count("\n"))
        i = body_end
    return "".join(out)


def project(cmd: str) -> str:
    """What the shell will actually see, as far as we can tell it."""
    return mask_heredoc_bodies(decode_ansi_c(cmd))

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
