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
_UNREADABLE_NOTES = (
    ("(unsupported file type)", "unsupported file type"),
    ("(PDF text extraction needs pypdf", "needs pypdf"),
    ("(this PDF looks scanned:", "looks scanned"),
    ("(could not read:", "could not read"),
)


def unreadable_reason(extracted: str) -> str:
    """Why this extraction is a note rather than content, or "" when it is
    content. Matched against the notes this module writes, by their own
    words, so a real document that happens to be short or to open with a
    bracket is read as the content it is."""
    s = (extracted or "").strip()
    if not s:
        return "it came through empty"
    for marker, reason in _UNREADABLE_NOTES:
        if s.startswith(marker):
            if reason == "could not read":
                # "(could not read: BadZipFile)": the type is the detail
                return "could not read: " + s[len(marker):].strip(" )")
            return reason
    return ""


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
        try:
            from pypdf import PdfReader
        except ImportError:
            return ("(PDF text extraction needs pypdf: pip install pypdf)", {})
        try:
            reader = PdfReader(path)
        except Exception as e:      # noqa: BLE001 - a broken file is a note
            return (f"(could not read: {type(e).__name__})", {})
        total = len(reader.pages)
        if pages:
            first = max(1, int(pages[0]))
            last = min(total, int(pages[1]))
        else:
            first, last = 1, min(total, 30)
        out = []
        for i in range(first - 1, last):
            try:
                out.append(reader.pages[i].extract_text() or "")
            except Exception:       # noqa: BLE001
                out.append("")
        text = "\n".join(out)[:MAX_CHARS]
        if last > first and len(text.strip()) / (last - first + 1) < 10:
            return ("(this PDF looks scanned: no text layer; photograph the "
                    "pages instead)", {})
        return (text, {"kind": "pages", "from": first, "to": last,
                       "total": total, "more": last < total, "size": size})
    text = extract_text(path)
    read = len(text)
    meta = {"kind": "chars", "from": 0, "to": read, "total": read,
            "more": size > read * 2, "size": size}
    if ext in (".csv", ".tsv", ".txt") and read:
        rows = text.count("\n")
        if size and read:
            meta["rows_read"] = rows
            meta["rows_about"] = max(rows, int(rows * size / max(1, read)))
    return (text, meta)


def extract_text(path: str) -> str:
    """Best-effort text extraction, capped at MAX_CHARS."""
    lower = path.lower()
    ext = "." + lower.rsplit(".", 1)[-1] if "." in lower else ""
    try:
        if ext in TEXT_EXTS:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                return f.read(MAX_CHARS)
        if ext == ".docx":
            return _zip_member_text(path, [r"word/document\.xml"])[:MAX_CHARS]
        if ext == ".pptx":
            return _zip_member_text(path, [r"ppt/slides/slide\d+\.xml"])[:MAX_CHARS]
        if ext == ".xlsx":
            return _xlsx_text(path)[:MAX_CHARS]
        if ext == ".pdf":
            try:
                from pypdf import PdfReader
            except ImportError:
                return ("(PDF text extraction needs pypdf: "
                        "pip install pypdf)")
            reader = PdfReader(path)
            out = []
            pages = 0
            for page in reader.pages[:30]:
                out.append(page.extract_text() or "")
                pages += 1
                if sum(len(t) for t in out) > MAX_CHARS:
                    break
            text = "\n".join(out)[:MAX_CHARS]
            # survey 9: a photo of a page is not text - say so instead of
            # handing the model a near-empty read it would hallucinate over
            if pages and len(text.strip()) / pages < 10:
                return ("(this PDF looks scanned: no text layer; "
                        "photograph the pages instead)")
            return text
    except (zipfile.BadZipFile, KeyError, OSError, ET.ParseError) as e:
        return f"(could not read: {type(e).__name__})"
    return "(unsupported file type)"
