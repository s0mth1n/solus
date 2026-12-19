"""The shell commands hidden inside another language's code.

ROW 48, THE MASKING ORDER (12-19). The shell lexer reads `python3 -c '...'`
as a program and one opaque word, so whatever that word hands to a shell was
never a command to the tiers: `python -c 'import os; os.system("rm -rf ~")'`
scored MEDIUM - which runs with no card in smart mode - while the same rm typed
at the prompt is refused. The tiers caught the cases they did only by grepping
the code as if it were shell text, which is a pattern list wearing a parser's
clothes: it found `rm -rf` inside os.popen("...") by accident, missed it inside
os.system("...") because no destructive-call regex named it, and read
`print("rm -rf ~")` as a delete.

So this is a projection, run before scoring, in the order Hermes' approval/
detection runs its own (mask what the tokeniser cannot see, then score what is
left): the code is lexed in its own language first, so string literals and
comments are known regions; only a call that hands text to a shell, found
OUTSIDE those regions, is read; and what it hands over comes back as a shell
command line for the same scorer that reads a typed one. Every rule the tiers
know then applies inside the interpreter without one more pattern. A call
whose argument is not a literal is reported as dynamic, and the caller asks
rather than guesses - the same answer cannot_see gives.

The mechanism (mask, then score the projection) is the one ported in
shellshape from Hermes (NousResearch/hermes-agent, MIT); the code-language
lexer and the shell-out table are ours.
"""
from __future__ import annotations

import re
import shlex

from .shellshape import _ANSI_ESC, _ansi_char

# interpreter basename -> code language
_LANG_NAMES = [
    (re.compile(r"^(?:python[0-9.]*|pypy[0-9.]*)$"), "python"),
    (re.compile(r"^perl[0-9.]*$"), "perl"),
    (re.compile(r"^(?:ruby|jruby|truffleruby)[0-9.]*$"), "ruby"),
    (re.compile(r"^(?:node|nodejs|deno|bun)$"), "js"),
    (re.compile(r"^php[0-9.]*$"), "php"),
    (re.compile(r"^(?:awk|gawk|mawk|nawk)$"), "awk"),
]


def lang_of(name: str) -> str:
    for rx, lang in _LANG_NAMES:
        if rx.match(name or ""):
            return lang
    return ""


# the option that hands an interpreter its program as the next word
_INLINE_FLAGS = {
    "python": ("-c",),
    "perl": ("-e", "-E"),
    "ruby": ("-e",),
    "js": ("-e", "--eval", "-p", "--print"),
    "php": ("-r",),
}


def inline_code(lang: str, args: list) -> str | None:
    """The program text an interpreter is given on its command line, or None.

    Python stops reading options at -c and runs the next word; perl and ruby
    take -e anywhere in a short group (`-ne`, `-lne`); `deno eval CODE` and
    `bun eval CODE` take it as a subcommand operand; awk runs its first
    operand unless -f names a file.
    """
    args = [str(a) for a in (args or [])]
    if lang == "awk":
        i = 0
        while i < len(args):
            a = args[i]
            if a == "--":
                return args[i + 1] if i + 1 < len(args) else None
            if a in ("-f", "--file") or a.startswith("-f"):
                return None           # the program is a file we cannot see
            if a in ("-F", "-v", "--assign", "--field-separator"):
                i += 2
                continue
            if a.startswith("-") and len(a) > 1:
                i += 1
                continue
            return a
        return None
    flags = _INLINE_FLAGS.get(lang, ())
    for i, a in enumerate(args):
        if lang == "js" and i == 0 and a == "eval" and len(args) > 1:
            return args[1]
        if a in flags:
            return args[i + 1] if i + 1 < len(args) else None
        if lang == "python":
            if a.startswith("-c") and len(a) > 2:
                return a[2:]          # -c'code' glued into one word
            if not a.startswith("-") or a == "-":
                return None           # a script file or stdin: not inline
        if lang in ("perl", "ruby") and re.fullmatch(r"-[A-Za-z]*[eE]", a):
            return args[i + 1] if i + 1 < len(args) else None
    return None


# ---------- a lexer per language: which spans are strings, which comments ----------

_COMMENT = {"python": ("#",), "perl": ("#",), "ruby": ("#",),
            "js": ("//",), "php": ("//", "#"), "awk": ("#",)}
_QUOTES = {"python": "'\"", "perl": "'\"`", "ruby": "'\"`", "js": "'\"`",
           "php": "'\"`", "awk": '"'}


class _Str:
    __slots__ = ("start", "end", "quote", "text", "dynamic")

    def __init__(self, start, end, quote, text, dynamic):
        self.start, self.end, self.quote = start, end, quote
        self.text, self.dynamic = text, dynamic


def _decode(lang: str, quote: str, body: str, raw: bool) -> tuple[str, bool]:
    """A literal's value, and whether interpolation makes part of it dynamic."""
    dynamic = False
    if quote == "'" and lang != "python":
        return body.replace("\\'", "'").replace("\\\\", "\\"), False
    if lang in ("perl", "php") and re.search(r"[$@][A-Za-z_{]", body):
        dynamic = True
    if lang == "ruby" and "#{" in body:
        dynamic = True
    if lang == "js" and quote == "`" and "${" in body:
        dynamic = True
    if raw:
        return body, dynamic
    return _ANSI_ESC.sub(_ansi_char, body), dynamic


def _lex(lang: str, code: str):
    """-> (code with every string body and comment blanked, [string literals])."""
    out, strs = list(code), []
    quotes = _QUOTES.get(lang, "'\"")
    comments = _COMMENT.get(lang, ())
    i, n = 0, len(code)
    while i < n:
        ch = code[i]
        if any(code.startswith(c, i) for c in comments):
            # `$#array` and `${#x}` in perl are not comments
            if not (lang == "perl" and i and code[i - 1] in "$"):
                j = code.find("\n", i)
                j = n if j < 0 else j
                for k in range(i, j):
                    out[k] = " "
                i = j
                continue
        # perl/ruby quote-like command operators: qx(...), %x(...)
        m = re.match(r"(qx|%x)([(\[{<|/!'])", code[i:]) if lang in ("perl", "ruby") \
            and (i == 0 or not (code[i - 1].isalnum() or code[i - 1] == "_")) else None
        if m:
            opener = m.group(2)
            closer = {"(": ")", "[": "]", "{": "}", "<": ">"}.get(opener, opener)
            j = code.find(closer, i + len(m.group(0)))
            if j < 0:
                return "".join(out), strs
            body = code[i + len(m.group(0)):j]
            strs.append(_Str(i, j + 1, "`", body, opener != "'" and bool(
                re.search(r"[$@][A-Za-z_{]|#\{", body))))
            for k in range(i, j + 1):
                out[k] = " "
            out[i] = "`"
            i = j + 1
            continue
        if ch in quotes:
            prefix = ""
            if lang == "python":
                k = i
                while k > 0 and code[k - 1] in "rRbBuUfF" and i - k < 2:
                    k -= 1
                if k == 0 or not (code[k - 1].isalnum() or code[k - 1] == "_"):
                    prefix = code[k:i].lower()
            q = code[i:i + 3] if lang == "python" and code[i:i + 3] in ("'''", '"""') else ch
            j = i + len(q)
            while j < n and not code.startswith(q, j):
                if code[j] == "\\" and "r" not in prefix:
                    j += 2
                    continue
                j += 1
            if j >= n:
                return "".join(out), strs   # unterminated: read what closed
            body = code[i + len(q):j]
            text, dyn = _decode(lang, ch, body, "r" in prefix)
            if "f" in prefix and "{" in body:
                dyn = True
            strs.append(_Str(i, j + len(q), ch, text, dyn))
            for k in range(i + 1, j + len(q) - 1):
                out[k] = " "
            i = j + len(q)
            continue
        i += 1
    return "".join(out), strs


# ---------- the calls that hand text to a shell ----------

# Names that only ever mean "run a program", wherever they appear outside a
# string. A generic name (run, call, exec, spawn) is read only next to the
# module that makes it a process call, so `asyncio.run(main())` and a regex's
# `.exec(text)` are not shell-outs.
_CALLS = {
    "python": re.compile(
        r"(?:\b(?:system|popen[0-9]?|getoutput|getstatusoutput|check_output|"
        r"check_call|Popen|exec[lv]p?e?|spawn[lv]p?e?|create_subprocess_"
        r"(?:shell|exec))|\bsubprocess\s*\.\s*(?:run|call)|\bpty\s*\.\s*spawn)"
        r"\s*\("),
    "perl": re.compile(r"\b(?:system|exec|readpipe)\b\s*\(?"),
    "ruby": re.compile(
        r"(?:\b(?:system|exec|spawn)\b|\bIO\s*\.\s*popen|\bOpen3\s*\.\s*\w+)"
        r"\s*\(?"),
    "js": re.compile(
        r"(?:\b(?:execSync|execFileSync|execFile|spawnSync)|"
        r"\.\s*(?:exec|spawn)|"
        r"\bDeno\s*\.\s*(?:run|Command)|\bBun\s*\.\s*spawn(?:Sync)?|"
        r"(?<![.\w])(?:exec|spawn))\s*\("),
    "php": re.compile(
        r"\b(?:system|exec|shell_exec|passthru|popen|proc_open|pcntl_exec)"
        r"\s*\("),
    "awk": re.compile(r"\bsystem\s*\("),
}


def _span(masked: str, start: int, paren: bool) -> int:
    """End of a call's arguments: the matching `)`, or for a paren-less perl or
    ruby call the end of the statement."""
    depth, i, n = 0, start, len(masked)
    while i < n:
        ch = masked[i]
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth < 0:
                return i
        elif not paren and depth == 0 and ch in ";\n":
            return i
        i += 1
    return n


def _from_args(lang: str, name: str, masked: str, a: int, b: int, strs) -> tuple[str | None, bool]:
    """The command line one call runs, read from its argument span [a, b)."""
    inside = [s for s in strs if a <= s.start < b]
    # the material that is not a literal, a keyword argument, a comma or a bracket
    rest = masked[a:b]
    for s in inside:
        rest = rest[:s.start - a] + " " * (s.end - s.start) + rest[s.end - a:]
    rest = re.sub(r"\b\w+\s*=>?\s*[\w.]+", " ", rest)          # shell=True, cwd => x
    rest = re.sub(r"\.\s*(?:split|strip)\s*\(\s*\)", " ", rest)
    dynamic = bool(re.sub(r"[\s,\[\]{}()]", "", rest)) or any(s.dynamic for s in inside)
    # keyword-argument values are not the command
    positional = [s for s in inside
                  if not re.search(r"\b\w+\s*=>?\s*$", masked[a:s.start])]
    if lang == "js":
        positional = [s for s in positional
                      if not re.search(r"\b\w+\s*:\s*$", masked[a:s.start])]
    if not positional:
        return None, True
    listed = [s for s in positional if masked[a:s.start].count("[") > masked[a:s.start].count("]")]
    if listed:
        lead = [s.text for s in positional if s not in listed and s.start < listed[0].start]
        argv = [s.text for s in listed]
        if lead and argv and argv[0].rsplit("/", 1)[-1] != lead[0].rsplit("/", 1)[-1]:
            argv = lead[:1] + argv
        return shlex.join(argv), dynamic
    texts = [s.text for s in positional]
    if re.match(r"(?:.*\.)?(?:exec|spawn)l", name):
        texts = texts[1:] or texts    # execl(path, arg0, ...): arg0 is the name
    if len(texts) == 1:
        return texts[0], dynamic      # one string: the shell reads it
    return shlex.join(texts), dynamic  # several: an argv, no shell


def shell_outs(lang: str, code: str) -> tuple[list[str], bool]:
    """-> (the shell command lines this code runs, whether any is dynamic)."""
    if not code or not lang:
        return [], False
    masked, strs = _lex(lang, code)
    cmds, dynamic = [], False
    # backticks and qx/%x are a command in perl, ruby and php (not in js,
    # where a backtick is a template string)
    if lang in ("perl", "ruby", "php"):
        for s in strs:
            if s.quote == "`":
                cmds.append(s.text)
                dynamic = dynamic or s.dynamic
    rx = _CALLS.get(lang)
    if rx is not None:
        for m in rx.finditer(masked):
            if lang == "js" and re.match(r"\.?\s*(?:exec|spawn)\s*\(", m.group(0)) \
                    and "child_process" not in code:
                continue              # a regex's .exec(), not a process
            paren = masked[m.end() - 1] == "("
            if not paren and masked[m.end():].lstrip()[:1] not in tuple("'\"`$@["):
                continue              # `/system/` in a regex, `exec` as a word
            end = _span(masked, m.end(), paren)
            if not masked[m.end():end].strip():
                continue              # platform.system(): no arguments, no command
            cmd, dyn = _from_args(lang, m.group(0), masked, m.end(), end, strs)
            if cmd is not None:
                cmds.append(cmd)
            dynamic = dynamic or dyn
    if lang == "awk":
        # `"cmd" | getline` and `print ... | "cmd"` open a shell pipe
        for s in strs:
            after = masked[s.end:s.end + 12].lstrip()
            before = masked[max(0, s.start - 3):s.start].rstrip()
            if after.startswith("|") or before.endswith("|"):
                cmds.append(s.text)
                dynamic = dynamic or s.dynamic
        # the same pipes with a command that is not a literal
        if re.search(r'[^"\s|]\s*\|\s*getline|\bprint[^;\n}]*\|\s*[^"\s&|]',
                     masked):
            dynamic = True
    if lang in ("perl", "ruby"):
        # open(F, "cmd |"), open(F, "| cmd"), open(F, "-|", "cmd")
        for m in re.finditer(r"\bopen\s*\(?", masked):
            end = _span(masked, m.end(), masked[m.end() - 1] == "(")
            args = [s for s in strs if m.end() <= s.start < end]
            texts = [s.text.strip() for s in args]
            if any(t in ("-|", "|-") for t in texts):
                k = next(i for i, t in enumerate(texts) if t in ("-|", "|-"))
                if k + 1 < len(texts):
                    cmds.append(shlex.join(texts[k + 1:]) if len(texts) > k + 2
                                else texts[k + 1])
                continue
            for s, t in zip(args, texts):
                if t.startswith("|") or t.endswith("|"):
                    cmds.append(t.strip("|").strip())
                    dynamic = dynamic or s.dynamic
    return cmds, dynamic
