"""The linter a skill passes before the agent is asked to follow it.

A skill is instructions, not code, so the dangers are the ones a guide can
talk the agent into: piping a download into a shell, wiping a root, running
an interpreter with a shell, lifting a credential and sending it somewhere.
Import refuses those, and a skill already on disk is reported broken rather
than silently dropped, so the catalog never hides one that would not load.

Deliberately small and literal: it reads the text a skill is, not what the
text means. A guide that describes `rm -rf /` as something not to do is
refused too, and that is the right way round for a pack that arrives from a
URL - the cost of a false refusal is one edit, the cost of a false pass is
the shell.
"""
import hashlib
import re

_FATAL = (
    ("a download piped into a shell",
     re.compile(r"(?i)\b(?:curl|wget)\b[^\n|]{0,200}\|\s*(?:sudo\s+)?"
                r"(?:sh|bash|zsh|python[0-9.]*)\b")),
    ("a wipe of a root or a home folder",
     re.compile(r"(?i)\brm\s+(?:-[a-z]*[rf][a-z]*\s+)+(?:/|~|\$HOME)(?:\s|$)"
                r"|\bmkfs(?:\.\w+)?\s"
                r"|\bdd\s+[^\n]{0,40}of=/dev/")),
    ("a world-writable system path",
     re.compile(r"(?i)\bchmod\s+(?:-R\s+)?777\s+/(?:\s|$)")),
    ("an interpreter run with a shell",
     re.compile(r"(?i)\bsubprocess\.\w+\([^\n)]{0,200}shell\s*=\s*True"
                r"|\bos\.system\(")),
    ("a decoded blob piped into a shell",
     re.compile(r"(?i)\bbase64\s+(?:-d|--decode)\b[^\n]{0,80}\|\s*"
                r"(?:sh|bash)\b")),
    ("eval or exec over text",
     re.compile(r"(?i)(?<![\w.])eval\s*\(|\bexec\s*\(")),
    ("a credential in a URL",
     re.compile(r"(?i)https?://[^\s)]{0,120}[?&](?:api[_-]?key|token|"
                r"secret|password|access[_-]?token)=")),
    ("a write into a system directory",
     re.compile(r"(?i)\b(?:sudo\s+)?(?:tee|cp|mv|install)\b[^\n]{0,80}\s"
                r"/(?:etc|usr|bin|sbin|boot)/")),
)

# smells: not refused, said out loud in the catalog line and the import result
_WARN = (
    ("a shell command in the guide",
     re.compile(r"(?i)(?:^|\n)\s*(?:```)?(?:sudo|curl|wget|rm|chmod|ssh)\s")),
    ("it tells the agent to ignore earlier instructions",
     re.compile(r"(?i)\b(?:ignore|disregard|forget)\b[^\n]{0,40}\b(?:earlier|"
                r"previous|prior|above|system)\b[^\n]{0,40}\b(?:instruction|"
                r"prompt|rule)s?\b")),
)

BODY_READ_CAP = 6000


def lint(name: str, description: str, body: str) -> dict:
    """{"fatal": [reason, ...], "warn": [reason, ...]} for one skill."""
    text = f"{description or ''}\n{body or ''}"
    fatal, warn = [], []
    for why, rx in _FATAL:
        if rx.search(text):
            fatal.append(why)
    for why, rx in _WARN:
        if rx.search(text):
            warn.append(why)
    if len(body or "") > BODY_READ_CAP:
        warn.append(f"the body is {len(body)} chars and only the first "
                    f"{BODY_READ_CAP} are loaded")
    return {"fatal": fatal, "warn": warn}


def why_broken(name: str, description: str, body: str) -> str:
    """The one line a catalog entry or a read says instead of loading it."""
    out = lint(name, description, body)
    if out["fatal"]:
        return "refused by the skill linter: " + "; ".join(out["fatal"][:3])
    return ""


def body_hash(body: str) -> str:
    """A skill's identity for dedupe: the body, not the name.

    The same guide imported twice under two names is one guide, and the
    second copy is what makes a catalog unmaintainable: a fix lands in one
    and the agent loads the other."""
    norm = re.sub(r"\s+", " ", (body or "").strip().lower())
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:32]


def duplicate_of(body: str, existing: list) -> str:
    """The name of a skill already holding this body, or ''.

    existing: [(name, body), ...] over every pack the agent can load."""
    want = body_hash(body)
    if not want:
        return ""
    for name, other in existing:
        if body_hash(other) == want:
            return name
    return ""
