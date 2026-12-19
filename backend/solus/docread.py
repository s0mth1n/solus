"""Read text out of attached documents. Stdlib only for Office formats
(they are zip files of XML); PDFs use pypdf when it is installed.
Phone-friendly: caps everywhere, no heavy deps.
"""

from __future__ import annotations

import os
import re
import zipfile
from xml.etree import ElementTree as ET

MAX_CHARS = 20000
#: how much of a document one continuation read may pull, so "the next part"
#: on a long .docx really is the next part of its text (12-19)
MAX_READ = 400000

TEXT_EXTS = {".txt", ".md", ".csv", ".tsv", ".json", ".py", ".js", ".html",
             ".css", ".log", ".yaml", ".yml", ".toml", ".ini", ".sh", ".xml"}


def _xml_text(xml: str) -> str:
    """Pull visible text out of Office XML: paragraph/run boundaries become
    spaces/newlines, tags and entities are stripped."""
    xml = re.sub(r"</w:p>|</a:p>", "\n", xml)
    xml = re.sub(r"<[^>]+>", "", xml)
    for ent, ch in (("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"),
                    ("&quot;", '"'), ("&apos;", "'")):
        xml = xml.replace(ent, ch)
    return re.sub(r"\n{3,}", "\n\n", xml).strip()


def _xlsx_text(path: str) -> str:
    """Survey 9: row-structured xlsx - sharedStrings resolved, one CSV-ish
    line per row (commas in values become spaces) under a header per
    sheet. Dates stay serial numbers, noted once up front. Stdlib
    ElementTree; openpyxl is too heavy for a phone."""
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    rns = "{http://schemas.openxmlformats.org/officeDocument/2006/" \
          "relationships}"
    out = ["(dates are serial numbers)"]
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        shared = []
        if "xl/sharedStrings.xml" in names:
            root = ET.fromstring(z.read("xl/sharedStrings.xml"))
            for si in root.findall(f"{ns}si"):
                shared.append("".join(t.text or ""
                                       for t in si.iter(f"{ns}t")))
        rels = {}
        if "xl/_rels/workbook.xml.rels" in names:
            for rel in ET.fromstring(z.read("xl/_rels/workbook.xml.rels")):
                rels[rel.get("Id")] = rel.get("Target") or ""
        sheets = []
        if "xl/workbook.xml" in names:
            wroot = ET.fromstring(z.read("xl/workbook.xml"))
            for sh in wroot.iter(f"{ns}sheet"):
                target = rels.get(sh.get(f"{rns}id"), "")
                if target and not target.startswith("xl/"):
                    target = "xl/" + target.lstrip("/")
                sheets.append((sh.get("name") or "sheet", target))
        if not sheets:            # odd files: the sheet parts on disk
            sheets = [(n, n) for n in sorted(names)
                      if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)]
        for name, target in sheets:
            if target not in names:
                continue
            out.append(f"[{name}]")
            sroot = ET.fromstring(z.read(target))
            for row in sroot.iter(f"{ns}row"):
                vals = []
                for c in row.findall(f"{ns}c"):
                    t = c.get("t")
                    if t == "inlineStr":
                        vals.append("".join(x.text or ""
                                             for x in c.iter(f"{ns}t")))
                        continue
                    v = c.find(f"{ns}v")
                    text = v.text if v is not None and v.text else ""
                    if t == "s" and text.isdigit() \
                            and int(text) < len(shared):
                        text = shared[int(text)]
                    # a tab separates the columns: replacing commas with
                    # spaces kept the columns apart but turned an amount
                    # "4,182" into "4 182", two numbers (12-16)
                    vals.append(str(text).replace("\t", " "))
                out.append("\t".join(vals))
    return "\n".join(out)


def _zip_member_text(path: str, members) -> str:
    out = []
    with zipfile.ZipFile(path) as z:
        names = [n for n in z.namelist()
                 if any(re.fullmatch(m, n) for m in members)]
        for n in sorted(names):
            out.append(_xml_text(z.read(n).decode("utf-8", errors="replace")))
    return "\n".join(t for t in out if t)


# The notes extract_text writes when there is no content to give. A file is
# called unreadable only when the answer IS one of these, matched by the
# reader's own words: a length rule on bracketed text called a short real
# document "(notes)" unreadable, and any rule that guessed would be wrong in
# one direction or the other (main 12-16).
# THE CHILD'S REFUSALS ARE REFUSALS (main 12-19). Since the parse moved into
# its own process (solus/untrusted.py) the note extract_text writes for a
# refused file is one plain sentence - "(refused: part.xyz is a malformed
# archive ...)". That shape was not in the list below, so every refusal - a
# malformed archive, a file past the size limit, a macro, a format nothing
# reads - read as content: the turn was asked about a file nothing had opened
# and answered from a guess. The prefix alone decides, whatever the sentence
# after it says, so no future refusal can fall through the same hole.
_REFUSED = "(refused:"

_UNREADABLE_NOTES = (
    ("(unsupported file type)", "unsupported file type"),
    ("(PDF text extraction needs pypdf", "needs pypdf"),
    ("(this PDF looks scanned:", "looks scanned"),
    ("(could not read:", "could not read"),
)

#: the prefix every refusal from solus/untrusted.py carries
_REFUSED = "(refused:"


def unreadable_reason(extracted: str) -> str:
    """Why this extraction is a note rather than content, or "" when it is
    content. Matched against the notes this module writes, by their own
    words, so a real document that happens to be short or to open with a
    bracket is read as the content it is."""
    s = (extracted or "").strip()
    if not s:
        return "it came through empty"
    if s.startswith(_REFUSED):
        # the reader's own sentence, without the bracket and the prefix: it
        # names the file and the reason, and it is never content
        # THE READER'S REFUSALS ARE REFUSALS (12-19). A file the child would
        # not open comes back as one plain sentence - "(refused: part.xyz is
        # a malformed archive ...)" - and a refusal read as content is a turn
        # asked about a file nothing opened. The prefix alone decides,
        # whatever the sentence after it says.
        inner = s[len(_REFUSED):].strip()
        if inner.endswith(")"):
            inner = inner[:-1].rstrip()
        return inner or "it could not be read"
    for marker, reason in _UNREADABLE_NOTES:
        if s.startswith(marker):
            if reason == "could not read":
                # "(could not read: BadZipFile)": the type is the detail
                return "could not read: " + s[len(marker):].strip(" )")
            return reason
    return ""


def _pdf_open(path: str, max_pages: int):
    """(reader, total pages, note) - a PDF opened, or the reason it was not.

    ONLY EVER CALLED INSIDE THE UNTRUSTED CHILD (solus/untrusted.py): pypdf
    walks the file's object graph, and that walk is the parse. Here it runs
    under the child's rlimits; in the agent's own process it used to run with
    nothing between a pathological file and the agent."""
    try:
        from pypdf import PdfReader
    except ImportError:
        return None, 0, "PDF text extraction needs pypdf: pip install pypdf"
    try:
        reader = PdfReader(path)
        total = len(reader.pages)
    except Exception as e:              # noqa: BLE001 - a broken file is a note
        return None, 0, f"could not read: {type(e).__name__}"
    if total > int(max_pages):
        from . import untrusted as _untrusted
        return None, total, _untrusted.refused(
            path, f"has {total} pages (limit {int(max_pages)})")
    return reader, total, ""


def _pdf_window(path: str, first: int = 1, last: int = 30,
                max_pages: int = 300,
                max_chars: int = MAX_CHARS):
    """(text, meta, note) - one window of a PDF's pages.

    ONLY EVER CALLED INSIDE THE UNTRUSTED CHILD, the same one every other
    format is read in. `meta` is what read_document tells him: pages read of
    pages total, and whether there is more, so a half-read document is never
    presented as the whole one. `note` is "" when the window was read, and
    otherwise the reader's own sentence - a refusal, a scan with no text
    layer, a file that will not open - which is never content."""
    size = 0
    try:
        size = os.path.getsize(path)
    except OSError:
        size = 0
    reader, total, note = _pdf_open(path, max_pages)
    if note:
        return "", {}, note
    first = max(1, int(first))
    last = min(total, int(last))
    out = []
    for i in range(first - 1, last):
        try:
            out.append(reader.pages[i].extract_text() or "")
        except Exception:       # noqa: BLE001 - one bad page is not the file
            out.append("")
    text = "\n".join(out)[:int(max_chars)]
    if last > first and len(text.strip()) / (last - first + 1) < 10:
        return "", {}, ("this PDF looks scanned: no text layer; photograph "
                         "the pages instead")
    return text, {"kind": "pages", "from": first, "to": last,
                  "total": total, "more": last < total, "size": size}, ""


def _pdf_pages(path: str, max_pages: int = 300):
    """([[page number, text], ...], note) - every page, separately.

    ONLY EVER CALLED INSIDE THE UNTRUSTED CHILD. The document index needs the
    pages apart to cite them; this is the same reader the window uses, so a
    PDF is opened in one place under one set of limits."""
    reader, total, note = _pdf_open(path, max_pages)
    if note:
        return [], note
    out = []
    for i in range(total):
        try:
            out.append([i + 1, reader.pages[i].extract_text() or ""])
        except Exception:       # noqa: BLE001 - one bad page is not the file
            out.append([i + 1, ""])
    return out, ""


def read_document(path: str, start: int = 0, pages: tuple | None = None):
    """(text, how much of it this is).

    A 300-page PDF used to come back as its first 30 pages and a 200,000-row
    sheet as its first 1,129 rows, with nothing anywhere saying so: the turn
    then answered about "the document" as though it had all of it, which is
    the same lie as a summary of the first thirty seconds presented as a
    summary of the whole (12-16).

    The meta says exactly what was read - pages read of pages total, or
    characters read of the file's size, and whether there is more - so the
    caller can tell him rather than guess."""
    lower = path.lower()
    ext = "." + lower.rsplit(".", 1)[-1] if "." in lower else ""
    size = 0
    try:
        size = os.path.getsize(path)
    except OSError:
        size = 0
    if ext == ".pdf":
        # THE PDF IS PARSED IN THE SAME CHILD AS EVERY OTHER FORMAT (12-19).
        # This branch used to parse here, in the agent's own process, because
        # it answers with page numbers and a page window rather than one blob
        # of text: a hostile or pathological PDF could take the agent's
        # memory, CPU or time with it, where a .docx of the same shape was
        # contained and killed. The window and the page meta now come back
        # from the child (solus/untrusted.py), so there is one parsing route
        # and one set of limits. A refusal is the reader's own sentence, a
        # note like any other - never content.
        from . import untrusted as _untrusted
        text, meta, note = _untrusted.extract_pages(path, pages)
        if note:
            return (f"({note})", {})
        return (text, meta)
    # A DOCUMENT IS NOT ITS OWN BYTES (12-19). "More" used to mean "the file
    # on disk is bigger than the text it gave", which is true of every .docx
    # and .xlsx and false about their contents: a short Word document was
    # offered a "next part" that read the zip as text. It means the reader
    # stopped at its cap, which is the only way there is more text to give.
    cap = MAX_CHARS if not start else min(int(start) + MAX_CHARS, MAX_READ)
    text = extract_text(path, cap=cap)
    if start:
        text = text[int(start):]
    read = int(start) + len(text)
    truncated = (int(start) + len(text)) >= cap and cap < MAX_READ
    meta = {"kind": "chars", "from": int(start), "to": read, "total": read,
            "more": truncated, "size": size}
    if ext in (".csv", ".tsv", ".txt") and read:
        rows = text.count("\n")
        if size and read:
            meta["rows_read"] = rows
            meta["rows_about"] = max(rows, int(rows * size / max(1, read)))
    return (text, meta)


def _read(path: str, cap: int = MAX_CHARS, max_pages: int = 300) -> str:
    """The readers themselves, exactly as they were: a note in brackets when
    there is no content, and the text otherwise."""

    lower = path.lower()
    ext = "." + lower.rsplit(".", 1)[-1] if "." in lower else ""
    try:
        if ext in TEXT_EXTS:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                return f.read(cap)
        if ext == ".docx":
            return _zip_member_text(path, [r"word/document\.xml"])[:cap]
        if ext == ".pptx":
            return _zip_member_text(path, [r"ppt/slides/slide\d+\.xml"])[:cap]
        if ext == ".xlsx":
            return _xlsx_text(path)[:cap]
        if ext == ".pdf":
            text, _meta, note = _pdf_window(path, 1, 30, max_pages, cap)
            return f"({note})" if note else text
    except (zipfile.BadZipFile, KeyError, OSError, ET.ParseError) as e:
        return f"(could not read: {type(e).__name__})"
    return "(unsupported file type)"


def _max_depth(text: str) -> int:
    """Deepest nesting of brackets/XML in a text blob: a document nested
    thousands deep is an attack on the parser, not a document."""
    depth = best = 0
    blob = text[:2_000_000]
    for m in re.finditer(r"<\?[^<>]*?\?>|<(/)?[^<>]*?(/)?>|[\[{]", blob):
        tok = m.group(0)
        if tok.startswith("<?"):       # <?xml ...?>: a declaration, opens nothing
            continue
        if tok in "[{":
            depth += 1
            best = max(best, depth)
            continue
        if m.group(1):                 # a closing tag
            depth = max(0, depth - 1)
        elif not m.group(2):           # an opening tag (not self-closing)
            depth += 1
            best = max(best, depth)
    return best


def _extract(path: str, max_pages: int = 300, max_depth: int = 12,
             max_chars: int = MAX_CHARS):
    """(text, why) for solus.untrusted's child: the readers above, with the
    child's own limits applied.

    The child applies its shape limits and rlimits before this is called; the
    reader's own caps (30 pages, MAX_CHARS) still bound what comes back, so
    the two agree rather than one overriding the other. A scanned PDF's
    reader note is preserved as a note, not converted to a refusal: it gives
    the user different advice from a file the reader could not open. Other
    unreadable notes become refusals, matched by the reader's own words, so a
    short real document is never mistaken for one (main 12-16).
    """
    lower = str(path).lower()
    ext = "." + lower.rsplit(".", 1)[-1] if "." in lower else ""
    try:
        if ext in (".json", ".xml", ".html"):
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                if _max_depth(f.read(2_000_000)) > max_depth:
                    return "", f"nested more than {max_depth} deep"
        elif ext in (".docx", ".pptx", ".xlsx"):
            # the guard is about one part nested thousands deep; the bytes
            # read here are capped, so the check cannot itself be the bomb
            with zipfile.ZipFile(path) as z:
                for n in [n for n in z.namelist() if n.endswith(".xml")][:200]:
                    if _max_depth(z.read(n)[:2_000_000].decode(
                            "utf-8", "replace")) > max_depth:
                        return "", f"nested more than {max_depth} deep"
    except Exception:                  # noqa: BLE001 - the reader says why
        pass
    text = _read(path, int(max_chars or MAX_CHARS), int(max_pages))
    if str(text).startswith("(refused:"):
        # a PDF the window would not open: the reader's one sentence is
        # already complete, so it is not wrapped a second time
        return "", (str(text)[1:-1] if str(text).endswith(")") else str(text)[1:])
    why = unreadable_reason(text)
    if why == "looks scanned":
        # A scan is not a failed parse: keep the reader's own note so the
        # caller can tell him to photograph the pages rather than resend the
        # file in another format. unreadable_reason still marks it as a note.
        return (text or "")[:int(max_chars or MAX_CHARS)], None
    if why:
        return "", why
    return (text or "")[:int(max_chars or MAX_CHARS)], None


def extract_text(path: str, cap: int = MAX_CHARS) -> str:
    """Best-effort text extraction, capped at MAX_CHARS (or `cap`), in a
    child process.

    A DOCUMENT HE SENT IS PARSED IN A CHILD (review of
    solus/code-exec-loop-order, 12-19). The readers in _extract ran inside the
    agent's own process, so a malformed structure, a zip bomb or a page count
    in the millions took the agent down with it. solus/untrusted.py sniffs
    the shape, bounds the sizes and runs the parse in its own process with
    rlimits and no sockets; where `unshare -n` is not permitted the socket
    block is what stands and isolation() says which was in force rather than
    pretending they are the same. A refusal is one plain sentence naming the
    shape, and it is not retried: a bomb is not a transient failure.
    """
    from . import untrusted
    text, why = untrusted.extract(path, max_chars=int(cap or MAX_CHARS))
    if why:
        return f"({why})"
    return (text or "")[:int(cap or MAX_CHARS)]
