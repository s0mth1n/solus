"""What would actually bite him in a piece of code, ranked by what it costs.

A review that lists style is a lecture. This lists the failures that ship:
an error path nobody handles, an exception that disappears, a claim the code
cannot support, a test that cannot fail, a file left open, a race between a
check and the thing it checks.

Every finding carries the file, the line, the failure class and one sentence
of what it would cost him. A check that cannot state a consequence does not
produce a finding, and when nothing is worth fixing the answer says that
instead of inventing something.

Nothing here writes, edits or runs anything: a review is a report. Fixing is
the edit path's job.
"""
from __future__ import annotations

import os
import re

MAX_FILES = 200
MAX_BYTES = 400_000
MAX_DEPTH = 4
MAX_FINDINGS = 40

HIGH, MEDIUM, LOW = "high", "medium", "low"
_RANK = {HIGH: 0, MEDIUM: 1, LOW: 2}

CODE_EXT = (".py", ".js", ".mjs", ".ts", ".tsx", ".jsx", ".sh", ".bash",
            ".go", ".rb")


class _Finding(dict):
    pass


# a docstring that says the quiet is the point. A swallow behind one of
# these is a decision somebody wrote down, not an accident to report.
_INTENDED = re.compile(
    r"never raise|must not raise|cannot raise|best effort|best-effort|"
    r"ignore[sd]? (any|all) (error|failure)|swallow|silently|"
    r"never a turn blocker|never a blocker", re.I)

_TRIPLE = chr(34) * 3
_SINGLE = chr(39) * 3


def _function_body(lines: list, at: int) -> str:
    """The lines of the function this line is inside, and nothing after it.

    A claim is about the code under it: scanning a fixed window instead
    picked up the next function's try/except and made a true sentence look
    false.
    """
    start = None
    for i in range(min(at, len(lines) - 1), -1, -1):
        m = re.match(r"(\s*)(async )?def \w+", lines[i])
        if m:
            start = i
            indent = len(m.group(1))
            break
    if start is None:
        return "\n".join(lines[at:at + 40])
    out = [lines[start]]
    for j in range(start + 1, len(lines)):
        line = lines[j]
        if line.strip() and len(line) - len(line.lstrip()) <= indent \
                and not line.strip().startswith(("#", ")", "]")):
            break
        out.append(line)
    return "\n".join(out)


def _enclosing_intent(lines: list, at: int) -> str:
    """The docstring of the function this line is inside, if it has one."""
    for i in range(min(at, len(lines) - 1), -1, -1):
        m = re.match(r"(\s*)(async )?def \w+", lines[i])
        if not m:
            continue
        indent = len(m.group(1))
        for j in range(i + 1, min(i + 6, len(lines))):
            head = lines[j].strip()
            if head.startswith(_TRIPLE) or head.startswith(_SINGLE):
                quote = head[:3]
                chunk = [head[3:]]
                for k in range(j + 1, min(j + 6, len(lines))):
                    chunk.append(lines[k].strip())
                    if quote in lines[k]:
                        break
                return " ".join(chunk)
            if head and len(lines[j]) - len(lines[j].lstrip()) <= indent \
                    and not head.startswith("#"):
                break
        return ""
    return ""


def _f(cls: str, path: str, line: int, sev: str, cost: str) -> dict:
    return {"class": cls, "path": path, "line": line, "severity": sev,
            "cost": cost}


# ---- the checks ----------------------------------------------------------
# Each returns findings. A check never guesses: it looks at what is written.

def _swallowed(text: str, path: str) -> list:
    out = []
    lines = text.splitlines()
    for i, line in enumerate(lines):
        m = re.match(r"\s*except\b[^:]*:\s*$", line)
        if not m:
            m2 = re.match(r"\s*except\b[^:]*:\s*(pass|continue|return None|"
                          r"return)\s*(#.*)?$", line)
            if m2:
                out.append(_f("swallowed exception", path, i + 1, HIGH,
                              "an error disappears here, so a failure will "
                              "look like a success and he will not know to "
                              "look"))
            continue
        body = []
        for nxt in lines[i + 1:i + 6]:
            # A COMMENT IS NOT THE BODY. Counting the explanatory comment
            # above a handler as its statements made a handler that sets two
            # flags look empty.
            if not nxt.strip() or nxt.strip().startswith("#"):
                continue
            if not nxt.startswith((" ", "\t")):
                break
            body.append(nxt.strip())
        if body and all(b in ("pass", "continue", "return", "return None",
                              "...", "raise") or b.startswith("#")
                        for b in body):
            if body[0] == "raise":
                continue
            # THE QUIET MAY BE THE POINT. If the function says it must not
            # raise, a silent handler is the documented behaviour, and
            # reporting it as a defect is the lecture this review is not
            # supposed to give.
            if _INTENDED.search(_enclosing_intent(lines, i)):
                continue
            out.append(_f("swallowed exception", path, i + 1, HIGH,
                          "the handler does nothing, so this failure is "
                          "invisible from the outside"))
    return out


def _leaks(text: str, path: str) -> list:
    out = []
    lines = text.splitlines()
    closed = ".close(" in text
    for i, line in enumerate(lines):
        if not re.search(r"(?<![\w.])open\(", line):
            continue
        if re.search(r"\bwith\b", line):
            continue
        if closed:
            continue
        out.append(_f("resource leak", path, i + 1, MEDIUM,
                      "this file is opened without a with block and nothing "
                      "in the file closes it, so a long run leaks handles"))
    for i, line in enumerate(lines):
        if re.search(r"subprocess\.(run|Popen|call)\(", line):
            if "timeout" not in line and "timeout" not in text:
                out.append(_f("unhandled path", path, i + 1, MEDIUM,
                              "this can wait forever if the child hangs, and "
                              "nothing here bounds it"))
    return out


def _in_a_string(line: str, at: int) -> bool:
    """Is this position inside quotes on this line? `line.replace(
    "os.makedirs(", ...)` is a string about a call, not a call."""
    quote = ""
    for i, ch in enumerate(line[:at]):
        if ch in "\"'":
            if not quote:
                quote = ch
            elif quote == ch:
                quote = ""
    return bool(quote)


def _races(text: str, path: str) -> list:
    out = []
    lines = text.splitlines()
    for i, line in enumerate(lines):
        pos = min([p for p in (line.find("os.path.exists("),
                               line.find("os.path.isfile(")) if p >= 0]
                  or [-1])
        if pos >= 0 and _in_a_string(line, pos):
            continue
        if "os.path.exists(" in line or "os.path.isfile(" in line:
            window = "\n".join(lines[i:i + 4])
            if re.search(r"os\.makedirs\(|open\(", window) and \
                    "exist_ok=True" not in window:
                out.append(_f("race", path, i + 1, MEDIUM,
                              "the check and the use are separate, so the "
                              "thing can vanish between them and the run "
                              "fails on a path it just confirmed"))
    for i, line in enumerate(lines):
        pos = line.find("os.makedirs(")
        if pos >= 0 and _in_a_string(line, pos):
            continue
        if "os.makedirs(" in line and "exist_ok" not in line:
            out.append(_f("unhandled path", path, i + 1, LOW,
                          "this raises if the folder already exists, which "
                          "is the normal case on a second run"))
    return out


_CLAIM = re.compile(
    r"(never (raises|fails|crashes)|cannot fail|always (succeeds|returns)|"
    r"guaranteed to|no errors? possible)", re.I)
# a promise that names the case it is about is not the absolute claim this
# rule is looking for: "never raises for a doc fault" is a statement about one
# input, and a reader who takes it that way is reading it right
_QUALIFIED = re.compile(
    r"(?i)\b(for|except|unless|when|if|only|apart from|other than|barring|"
    r"as long as|provided)\b")


def _is_qualified(line: str, match) -> bool:
    """Does the sentence say which case the promise holds for?"""
    tail = line[match.end():]
    head = line[:match.start()]
    return bool(_QUALIFIED.search(tail.split(";")[0].split(".")[0])) or \
        bool(_QUALIFIED.search(head.rsplit(".", 1)[-1]))


def _claims(text: str, path: str) -> list:
    """A docstring or comment that promises something the body can break."""
    out = []
    lines = text.splitlines()
    for i, line in enumerate(lines):
        m = _CLAIM.search(line)
        if not m or _is_qualified(line, m):
            continue
        body = _function_body(lines, i)
        risky = ("raise " in body or "open(" in body or "[0]" in body
                 or "int(" in body)
        # a function that catches everything and does nothing cannot raise,
        # so the sentence is true and there is nothing to report
        catches_all = re.search(r"except\s+(Exception|BaseException)?\s*:",
                                body) is not None
        if risky and not catches_all:
            out.append(_f("unsupported claim", path, i + 1, MEDIUM,
                          'this says "%s" while the code under it can raise, '
                          "so a reader will trust the sentence instead of "
                          "the code" % m.group(0)))
    return out


def _tests_cannot_fail(text: str, path: str) -> list:
    if not (os.path.basename(path).startswith("test_") or
            "_test." in os.path.basename(path) or
            "/tests/" in path.replace(os.sep, "/")):
        return []
    out = []
    lines = text.splitlines()
    starts = [i for i, ln in enumerate(lines)
              if re.match(r"\s*def test_", ln) or
              re.match(r"\s*async def test_", ln)]
    for n, i in enumerate(starts):
        end = starts[n + 1] if n + 1 < len(starts) else len(lines)
        body = [ln for ln in lines[i + 1:end]
                if ln.strip() and not ln.strip().startswith("#")]
        joined = "\n".join(body)
        if not body or all(ln.strip() in ("pass", "...") for ln in body):
            out.append(_f("test cannot fail", path, i + 1, HIGH,
                          "this test has no body that could fail, so it "
                          "passes whether the code works or not"))
            continue
        if "assert" not in joined and "pytest.raises" not in joined \
                and "raises(" not in joined:
            out.append(_f("test cannot fail", path, i + 1, HIGH,
                          "nothing in this test can fail, so it reports "
                          "success for code that does nothing"))
            continue
        for ln in body:
            if re.match(r"\s*assert True\s*$", ln) or \
                    re.match(r"\s*assert \d+ == \d+\s*$", ln):
                out.append(_f("test cannot fail", path, i + 1, MEDIUM,
                              "this assertion is a constant, so it proves "
                              "nothing about the code"))
                break
        if re.search(r"skipif\(\s*True|@pytest\.mark\.skip\b", joined):
            out.append(_f("test cannot fail", path, i + 1, HIGH,
                          "this test is skipped unconditionally, so it is "
                          "in the suite without ever running"))
    return out


CHECKS = (_swallowed, _leaks, _races, _claims, _tests_cannot_fail)


# ---- what to read --------------------------------------------------------

def _is_code(path: str) -> bool:
    return path.endswith(CODE_EXT)


def _walk(root: str, budget: dict) -> tuple:
    files, skipped = [], []
    for dirpath, dirnames, filenames in os.walk(root):
        depth = dirpath[len(root):].count(os.sep)
        dirnames[:] = [d for d in dirnames
                       if not d.startswith(".") and d != "__pycache__"
                       and d != "node_modules"]
        if depth >= MAX_DEPTH:
            dirnames[:] = []
            skipped.append("deeper than %d folders under %s" % (MAX_DEPTH,
                                                                root))
        for name in sorted(filenames):
            p = os.path.join(dirpath, name)
            if not _is_code(p):
                continue
            if len(files) >= MAX_FILES:
                skipped.append("more than %d files" % MAX_FILES)
                return files, skipped
            try:
                if os.path.getsize(p) > MAX_BYTES:
                    skipped.append("%s (larger than %d bytes)"
                                   % (p, MAX_BYTES))
                    continue
            except OSError:
                continue
            files.append(p)
    return files, skipped


def _from_patch(text: str, label: str) -> list:
    """Review what a patch would add: (path, line, added text) triples."""
    out, cur, lineno = [], "", 0
    for line in text.splitlines():
        if line.startswith("+++ "):
            cur = line[4:].strip()
            if cur.startswith("b/"):
                cur = cur[2:]
            lineno = 0
            continue
        if line.startswith("@@"):
            m = re.search(r"\+(\d+)", line)
            lineno = int(m.group(1)) - 1 if m else 0
            continue
        if line.startswith("+") and not line.startswith("+++"):
            lineno += 1
            out.append((cur or label, lineno, line[1:]))
        elif not line.startswith("-"):
            lineno += 1
    return out


def review_text(text: str, path: str = "<text>") -> list:
    """Every finding in this text, with the path used for the test checks."""
    out = []
    for check in CHECKS:
        out.extend(check(text, path))
    return out


def review(target: str, diff_text: str = "") -> dict:
    """Read what was asked for and report what would cost him."""
    res = {"what": "", "files": [], "skipped": [], "findings": [],
           "text": ""}
    if diff_text.strip():
        res["what"] = "a diff"
        pieces = _from_patch(diff_text, "the diff")
        per_file = {}
        for path, line, added in pieces:
            per_file.setdefault(path, []).append((line, added))
        for path, rows in per_file.items():
            text = "\n".join(r[1] for r in rows)
            first = rows[0][0] if rows else 1
            for check in CHECKS:
                for f in check(text, path):
                    f["line"] = first + f["line"] - 1
                    res["findings"].append(f)
        res["files"] = sorted(per_file)
        res["text"] = _render(res)
        return res

    if not target:
        res["what"] = "nothing"
        res["text"] = ("I need something to review: a file, a folder, or the "
                       "patch you exported.")
        return res
    if not os.path.exists(target):
        res["what"] = "nothing"
        res["text"] = ("There is nothing at %s, so there is nothing to "
                       "review." % os.path.basename(target))
        return res

    if os.path.isdir(target):
        res["what"] = "the folder %s" % os.path.basename(target.rstrip("/"))
        files, skipped = _walk(target, res)
        res["skipped"] = skipped
    else:
        res["what"] = "the file %s" % os.path.basename(target)
        files = [target]
        if target.endswith(".patch"):
            with open(target, encoding="utf-8", errors="replace") as fh:
                return review("", fh.read())

    res["files"] = [os.path.basename(f) for f in files]
    for path in files:
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read(MAX_BYTES)
        except OSError:
            res["skipped"].append("%s (could not read it)" % path)
            continue
        res["findings"].extend(review_text(text, path))
    res["findings"].sort(key=lambda f: (_RANK.get(f["severity"], 9),
                                        f["path"], f["line"]))
    res["findings"] = res["findings"][:MAX_FINDINGS]
    res["text"] = _render(res)
    return res


def _render(res: dict) -> str:
    head = "I reviewed %s" % (res["what"] or "nothing")
    if res.get("files"):
        head += " (%d file%s)" % (len(res["files"]),
                                  "" if len(res["files"]) == 1 else "s")
    head += ". I did not change anything."
    lines = [head]
    if res.get("skipped"):
        lines.append("I did not read: " + "; ".join(res["skipped"][:6]) +
                     (" ..." if len(res["skipped"]) > 6 else "") + ".")
    finds = res.get("findings") or []
    if not finds:
        lines.append("")
        lines.append("Nothing here looks like it would cost you anything. "
                     "That is the whole finding: I would rather say that than "
                     "invent one.")
        return "\n".join(lines)
    lines.append("")
    lines.append("%d thing%s worth fixing, worst first:"
                 % (len(finds), "" if len(finds) == 1 else "s"))
    for f in finds:
        lines.append("")
        lines.append("%s - %s:%d - %s"
                     % (f["severity"].upper(), os.path.basename(f["path"]),
                        f["line"], f["class"]))
        lines.append("  " + f["cost"])
    return "\n".join(lines)
