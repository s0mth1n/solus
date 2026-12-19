"""A file he sends is hostile until it has been read.

He gets PDFs and Office documents from strangers, and the parser used to open
them in the agent's own process: a malformed structure, a zip bomb or a page
count in the millions took the agent down with it. Three layers now, and the
numbers are stated so they can be argued with:

  sniff     magic bytes against the extension, a macro part, an embedded
            executable, a PDF that carries JavaScript or a launch action
  limits    MAX_BYTES 40 MB, MAX_ENTRIES 2000 zip members, MAX_RATIO 120:1
            compressed-to-expanded, MAX_PAGES 300, MAX_DEPTH 12 nested
            objects, MAX_CHARS 20000 of text back
  child     the parse itself runs in its own process: RLIMIT_AS 512 MB,
            RLIMIT_CPU 20 s, RLIMIT_FSIZE 64 MB, RLIMIT_NOFILE 64, a wall
            clock of 30 s, and sockets blocked. Where `unshare -n` is
            permitted the child also gets an empty network namespace; where it
            is not (a container without CAP_SYS_ADMIN), the socket block is
            what stands, and `isolation()` says which one was in force instead
            of pretending they are the same.

Nothing extracted is executed, and no link inside a document is fetched: the
child only ever reads bytes from the one file it was given, and the text it
returns is handed to the model as data.

A refusal is one plain sentence naming the shape. It is not retried: a bomb is
not a transient failure.
"""
from __future__ import annotations

import json
import os
import shlex
import tempfile
import re
import subprocess
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)

# the stated numbers
MAX_BYTES = 40 * 1024 * 1024
MAX_ENTRIES = 2000
MAX_RATIO = 120               # expanded / compressed, per archive
MAX_PAGES = 300
MAX_DEPTH = 12
MAX_CHARS = 20000
TIMEOUT_S = 30
MEM_MB = 512
CPU_S = 20
FSIZE_MB = 64
NOFILE = 64

_MAGIC = [
    (b"%PDF-", "pdf"),
    (b"PK\x03\x04", "zip"),
    (b"\x7fELF", "elf"),
    (b"MZ", "pe"),
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"\xff\xd8\xff", "jpeg"),
    (b"GIF8", "gif"),
    (b"\xd0\xcf\x11\xe0", "ole"),          # legacy .doc/.xls
]

EXT_KIND = {
    ".pdf": "pdf", ".docx": "zip", ".xlsx": "zip", ".pptx": "zip",
    ".docm": "zip", ".xlsm": "zip", ".pptm": "zip", ".odt": "zip",
    ".ods": "zip", ".epub": "zip", ".doc": "ole", ".xls": "ole",
    ".ppt": "ole", ".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg",
    ".gif": "gif",
}

_MACRO_PART = re.compile(r"(?i)(vbaProject\.bin|word/vbaData\.xml|"
                         r"xl/vbaProject\.bin|ppt/vbaProject\.bin)")
_EXEC_PART = re.compile(r"(?i)\.(exe|dll|scr|com|bat|cmd|ps1|vbs|js|jar|so)$")
_PDF_ACTIVE = re.compile(rb"/(Launch|JavaScript|JS|EmbeddedFile|RichMedia)")


def _unshare_ok() -> bool:
    try:
        r = subprocess.run(["unshare", "-n", "true"], capture_output=True,
                           timeout=5)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _box_launcher() -> str:
    """The bwrap launcher, when this box can prove it confines. The same
    probe the shell sandbox uses, so a box that cannot confine is never
    claimed as confining."""
    try:
        from . import sandbox as _sb
        launcher = _sb.resolve_launcher()
        ok, _why = _sb.probe(tempfile.mkdtemp(prefix="untrusted-probe-"),
                             launcher)
        return launcher if ok else ""
    except Exception:                 # noqa: BLE001 - no box, not a crash
        return ""


def isolation() -> str:
    """Which network isolation the child actually gets on this box.

    Three levels, named for what they are: a network namespace from unshare,
    a network namespace from bwrap when unshare is not permitted (the common
    container case), and - only when neither works - the socket block, which
    stops the reader's own sockets and not a C library's."""
    if _unshare_ok():
        return "network namespace (unshare -n)"
    if _box_launcher():
        return "network namespace (bwrap --unshare-net)"
    return "sockets blocked in the child (no network namespace available)"


def sniff(path: str) -> dict:
    """What the file says it is, against what its name says. Never parses."""
    out = {"kind": "", "ext": os.path.splitext(path)[1].lower(),
           "size": 0, "mismatch": False, "macro": False, "exec": False,
           "active": False, "entries": 0, "ratio": 0.0}
    try:
        out["size"] = os.path.getsize(path)
        with open(path, "rb") as f:
            head = f.read(8)
    except OSError:
        return out
    for magic, kind in _MAGIC:
        if head.startswith(magic):
            out["kind"] = kind
            break
    want = EXT_KIND.get(out["ext"], "")
    out["mismatch"] = bool(want and out["kind"] and want != out["kind"])
    if out["kind"] == "zip":
        try:
            with zipfile.ZipFile(path) as z:
                names = z.namelist()[:MAX_ENTRIES + 1]
                out["entries"] = len(names)
                expanded = sum(i.file_size for i in z.infolist()[:MAX_ENTRIES])
                packed = sum(max(1, i.compress_size)
                             for i in z.infolist()[:MAX_ENTRIES])
                out["ratio"] = round(expanded / packed, 1)
                out["macro"] = any(_MACRO_PART.search(n) for n in names)
                out["exec"] = any(_EXEC_PART.search(n) for n in names)
        except (zipfile.BadZipFile, OSError):
            out["malformed"] = True
    if out["kind"] == "pdf":
        try:
            with open(path, "rb") as f:
                blob = f.read(400_000)
            out["active"] = bool(_PDF_ACTIVE.search(blob))
        except OSError:
            pass
    return out


def refuse_reason(path: str) -> str | None:
    """The refusal for a file that is hostile by construction, or None.

    Checked before any parser touches the bytes, so a bomb costs one
    directory read and not the box."""
    info = sniff(path)
    name = os.path.basename(path)
    if info.get("size", 0) > MAX_BYTES:
        return (f"refused: {name} is {info['size'] // (1024 * 1024)} MB and "
                f"the limit for a file I read is {MAX_BYTES // (1024 * 1024)} "
                "MB. Nothing was opened.")
    if info["mismatch"]:
        return (f"refused: {name} is named {info['ext']} but the bytes are "
                f"{info['kind']}, so I have not opened it. A file whose type "
                "does not match its name is not read.")
    if info["macro"]:
        return (f"refused: {name} carries a macro (a vbaProject part), so I "
                "will not open it. Send the document as PDF or without "
                "macros.")
    if info["exec"]:
        return (f"refused: {name} has an executable inside it, so I will not "
                "open it. Nothing was run and nothing was extracted.")
    if info["active"]:
        return (f"refused: {name} is a PDF with a launch or JavaScript action "
                "in it, so I will not open it. A document is read as text, "
                "never as something that runs.")
    if info["entries"] > MAX_ENTRIES:
        return (f"refused: {name} is an archive with more than "
                f"{MAX_ENTRIES} parts, which is not a document. Nothing was "
                "opened.")
    if info["ratio"] > MAX_RATIO:
        return (f"refused: {name} expands {info['ratio']:.0f} times over "
                f"(limit {MAX_RATIO}), which is a zip bomb shape, not a "
                "document. Nothing was extracted.")
    if info.get("malformed"):
        return (f"refused: {name} is a malformed archive and I could not read "
                "its index. Nothing was opened.")
    return None


# ---- the child ------------------------------------------------------------
# Runs one parse, in its own process, with the limits above. It imports the
# extractor only after sockets are blocked, and it never writes anywhere but
# its own stdout.
_CHILD = r'''
import json, os, resource, socket, sys

def _no_net(*a, **k):
    raise OSError("network is disabled while reading an untrusted file")

class _Blocked(socket.socket):
    def __init__(self, *a, **k):
        _no_net()

socket.socket = _Blocked
socket.create_connection = _no_net
socket.getaddrinfo = _no_net

path, backend, max_pages, max_depth, max_chars = sys.argv[1:6]
resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024,) * 2)
resource.setrlimit(resource.RLIMIT_CPU, (20, 20))
resource.setrlimit(resource.RLIMIT_FSIZE, (64 * 1024 * 1024,) * 2)
resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
sys.path.insert(0, backend)
try:
    from solus import docread
    text, why = docread._extract(path, int(max_pages), int(max_depth),
                                 int(max_chars))
    print(json.dumps({"ok": why is None, "text": text or "", "why": why or ""}))
except MemoryError:
    print(json.dumps({"ok": False, "text": "", "why": "out of memory"}))
except BaseException as e:
    print(json.dumps({"ok": False, "text": "",
                      "why": f"{type(e).__name__}: {e}"[:200]}))
'''


# THE CHILD'S SUCCESS IS `why is None` (review, 12-19). The child reports
# ok = (why is None), so a reader that answers "" for a successful read makes
# every good document come back as "unreadable" - it did, for two rounds,
# before the seam was read. docread._extract returns None on success and one
# plain sentence on a refusal, and nothing else is success.
def extract(path: str, timeout: float = TIMEOUT_S,
            max_chars: int = MAX_CHARS) -> tuple[str, str]:
    """(text, refusal). The parse runs in a child with the limits above; a
    crash, a hang or a bomb in there cannot reach the agent.

    `max_chars` is how much text the caller wants back: the reader's default
    is one read's worth, and a continuation of a long document asks for more
    (docread.read_document, 12-19)."""
    why = refuse_reason(path)
    if why:
        return "", why
    cmd = [sys.executable, "-I", "-c", _CHILD, str(path), BACKEND,
           str(MAX_PAGES), str(MAX_DEPTH), str(int(max_chars or MAX_CHARS))]
    iso = isolation()
    if iso.startswith("network namespace (unshare"):
        cmd = ["unshare", "-n"] + cmd
    elif iso.startswith("network namespace (bwrap"):
        # the same box the shell tools go through: the child keeps a real
        # network namespace, so a parser's own C library has nothing to
        # reach either
        from . import sandbox as _sb
        launcher = _box_launcher()
        if launcher:
            ws = tempfile.mkdtemp(prefix="untrusted-")
            argv = _sb.build_argv(
                "exec " + shlex.join(cmd), ws, ws, launcher=launcher,
                net=False, late_ro=[os.path.abspath(path), BACKEND])
            cmd = argv
    try:
        res = subprocess.run(cmd, capture_output=True, text=True,
                             timeout=timeout)
    except subprocess.TimeoutExpired:
        return "", (f"refused: reading {os.path.basename(path)} took longer "
                    f"than {int(timeout)}s, so it was stopped. A document "
                    "that cannot be read in that time is not retried.")
    if res.returncode != 0 and not res.stdout.strip():
        return "", (f"refused: {os.path.basename(path)} could not be read "
                    "safely (the reader stopped with code "
                    f"{res.returncode}). Nothing was extracted.")
    try:
        payload = json.loads(res.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return "", (f"refused: {os.path.basename(path)} produced nothing a "
                    "reader could trust. Nothing was extracted.")
    if not payload.get("ok"):
        return "", (f"refused: {os.path.basename(path)}: "
                    f"{payload.get('why') or 'unreadable'}. Nothing was "
                    "extracted.")
    return str(payload.get("text") or ""), ""
