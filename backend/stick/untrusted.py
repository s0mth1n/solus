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

EVERY FORMAT GOES THROUGH THAT CHILD, PDF INCLUDED (12-19). PDF was the one
reader that parsed here, in the agent's own process, because it answers with
page numbers and a page window rather than one blob of text. A hostile PDF - a
deep object graph, a decompression bomb, a page count in the millions - could
therefore take the agent's memory, CPU or time with it, while a .docx of the
same shape was contained and killed. The child now answers with the window and
the page meta too (`extract_pages`), so there is one parsing route and one set
of limits, not a second route with its own.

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
#
# THE LIMITS ARE ARGUMENTS, NOT LITERALS IN HERE (12-19). The constants above
# are the numbers production uses and they are what the child is handed, so a
# test can drive this same child with a smaller number and show the rlimit is
# what bites - rather than a copy of this program carrying its own limits,
# which is the second route this module exists to prevent.
#
# Three modes, one program: `text` is every non-PDF format, `window` is one
# range of a PDF's pages (what read_document needs), `pages` is every page
# separately (what the document index needs). All three parse in this process
# and nowhere else.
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

path, backend = sys.argv[1:3]
mode, max_pages, max_depth, max_chars = sys.argv[3:7]
mem_mb, cpu_s, fsize_mb, nofile = sys.argv[7:11]
first, last = (int(sys.argv[11]), int(sys.argv[12])) \
    if mode == "window" else (0, 0)
resource.setrlimit(resource.RLIMIT_AS, (int(mem_mb) * 1024 * 1024,) * 2)
resource.setrlimit(resource.RLIMIT_CPU, (int(cpu_s), int(cpu_s)))
resource.setrlimit(resource.RLIMIT_FSIZE, (int(fsize_mb) * 1024 * 1024,) * 2)
resource.setrlimit(resource.RLIMIT_NOFILE, (int(nofile), int(nofile)))
sys.path.insert(0, backend)
try:
    from stick import docread
    if mode == "window":
        text, meta, note = docread._pdf_window(
            path, first, last, int(max_pages), int(max_chars))
        # reader_note marks a sentence the reader wrote about the file (a
        # scan with no text, a refusal, a file that will not open) as against
        # a crash in here, which the parent turns into a refusal itself
        print(json.dumps({"ok": not note, "text": text or "",
                          "meta": meta or {}, "why": note or "",
                          "reader_note": bool(note)}))
    elif mode == "pages":
        pages, note = docread._pdf_pages(path, int(max_pages))
        print(json.dumps({"ok": not note, "pages": pages or [],
                          "text": "", "meta": {}, "why": note or "",
                          "reader_note": bool(note)}))
    else:
        text, why = docread._extract(path, int(max_pages), int(max_depth),
                                     int(max_chars))
        print(json.dumps({"ok": why is None, "text": text or "",
                          "meta": {}, "why": why or ""}))
except MemoryError:
    print(json.dumps({"ok": False, "text": "", "pages": [], "meta": {},
                      "why": "out of memory"}))
except BaseException as e:
    print(json.dumps({"ok": False, "text": "", "pages": [], "meta": {},
                      "why": f"{type(e).__name__}: {e}"[:200]}))
'''


def refused(path: str, why: str) -> str:
    """The one sentence a refusal is: which file, the reason, and that
    nothing came out of it. Every reader that refuses says it this way, so the
    gate in docread.unreadable_reason recognises it by its prefix alone."""
    why = str(why or "unreadable").strip().rstrip(".")
    return (f"refused: {os.path.basename(path)}: {why}. Nothing was "
            "extracted.")


def _child_argv(path: str, mode: str, first: int = 0, last: int = 0,
                max_chars: int = MAX_CHARS) -> list:
    return [sys.executable, "-I", "-c", _CHILD, str(path), BACKEND, mode,
            str(MAX_PAGES), str(MAX_DEPTH), str(int(max_chars or MAX_CHARS)),
            str(MEM_MB), str(CPU_S), str(FSIZE_MB), str(NOFILE),
            str(first), str(last)]


def _run_child(path: str, mode: str, first: int = 0, last: int = 0,
               timeout: float = TIMEOUT_S,
               max_chars: int = MAX_CHARS) -> tuple[dict | None, str]:
    """(payload, refusal). One parse, in one child, under the limits above.

    Every format and every PDF mode goes through here: the child is built,
    wrapped in its network isolation and watched in exactly one place, so a
    limit added here is added to every reader at once."""
    cmd = _child_argv(path, mode, first, last, max_chars)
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
    name = os.path.basename(path)
    try:
        res = subprocess.run(cmd, capture_output=True, text=True,
                             timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, (f"refused: reading {name} took longer "
                      f"than {int(timeout)}s, so it was stopped. A document "
                      "that cannot be read in that time is not retried.")
    if res.returncode != 0 and not res.stdout.strip():
        return None, (f"refused: {name} could not be read "
                      "safely (the reader stopped with code "
                      f"{res.returncode}). Nothing was extracted.")
    try:
        payload = json.loads(res.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return None, (f"refused: {name} produced nothing a "
                      "reader could trust. Nothing was extracted.")
    return payload, ""


# THE CHILD'S SUCCESS IS `why is None` (review, 12-19). The child reports
# ok = (why is None), so a reader that answers "" for a successful read makes
# every good document come back as "unreadable" - it did, for two rounds,
# before the seam was read. docread._extract returns None on success and one
# plain sentence on a refusal, and nothing else is success.
def extract(path: str, timeout: float = TIMEOUT_S,
            max_chars: int = MAX_CHARS) -> tuple[str, str]:
    """(text, refusal). The parse runs in a child with the limits above; a
    crash, a hang or a bomb in there cannot reach the agent.

    `max_chars` is how much text the caller wants back: the reader's default is
    one read's worth, and a continuation of a long document asks for more
    (docread.read_document, 12-19)."""
    why = refuse_reason(path)
    if why:
        return "", why
    payload, why = _run_child(path, "text", timeout=timeout,
                              max_chars=max_chars)
    if why:
        return "", why
    if not payload.get("ok"):
        why = str(payload.get("why") or "unreadable")
        # a reader that refused with its own complete sentence (a PDF past the
        # page cap, from docread._pdf_window) is not wrapped a second time
        return "", (why if why.startswith("refused:") else refused(path, why))
    return str(payload.get("text") or ""), ""


def extract_pages(path: str, pages: tuple | None = None,
                  timeout: float = TIMEOUT_S) -> tuple[str, dict, str]:
    """(text, meta, note) for one window of a PDF's pages, read in the same
    child as every other format.

    A PDF is not read as one blob: it is read as pages, and the answer says
    which pages this is of how many. That is the whole reason its branch used
    to parse in the agent's own process, and the reason the child now answers
    with the meta as well as the text. `note` is "" when the window was read,
    and otherwise the reader's own sentence - a refusal, a scan with no text
    layer, a file that will not open - which is never content."""
    why = refuse_reason(path)
    if why:
        return "", {}, why
    first, last = (1, 30) if not pages else (int(pages[0]), int(pages[1]))
    payload, why = _run_child(path, "window", first, last, timeout=timeout)
    if why:
        return "", {}, why
    if not payload.get("ok"):
        why = str(payload.get("why") or "could not be read")
        # a sentence the reader wrote about the file is shown as it is; a
        # crash inside the child (out of memory, a limit, a bug) is a refusal
        return "", {}, (why if payload.get("reader_note") else refused(path, why))
    return (str(payload.get("text") or ""),
            dict(payload.get("meta") or {}), "")


def extract_all_pages(path: str,
                      timeout: float = TIMEOUT_S) -> tuple[list, str]:
    """([[page number, text], ...], note) for every page of a PDF, in the
    same child. The document index needs each page separately; asking here is
    what stops it being a second parser in the agent's process."""
    why = refuse_reason(path)
    if why:
        return [], why
    payload, why = _run_child(path, "pages", timeout=timeout)
    if why:
        return [], why
    if not payload.get("ok"):
        return [], (payload.get("why") or "could not be read")
    return list(payload.get("pages") or []), ""
