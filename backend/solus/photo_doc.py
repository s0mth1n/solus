"""A photo of a page becomes a file he can open and edit.

He photographs a form, a bill or a page of notes and says "put this in a doc".
A description is not that: he wants the page as a file he can edit and send
on. So the page is read into structure - headings, paragraphs, and a table
with the columns it actually had - and written out as a real .docx (or a PDF
when he asked for one).

Two things are stated rather than smoothed over, because a document built from
a photograph is a transcription and not the original:

- the file says on its first line that it was read from a photo, so nobody
  mistakes it for the source;
- a word the model could not read with confidence is written as [?word?] in
  the output and listed at the end. A guessed digit in a bill is worse than a
  visible gap.

The file is named for the document, never "output".
"""

import json
import os
import re
import zipfile

# The ask. A make verb near a document word, or "type this up": "what does
# this document say" is a question about a page, not a request for a file.
_MAKE = re.compile(
    r"(?i)\b(?:put|type|write|turn|make|save|convert|get|give|create|"
    r"transcribe|export|need|want)\b[^\n]{0,60}?\b(docx|doc|document|word|"
    r"pdf|file)\b"
    r"|\btype (?:this|it) up\b|\bwrite (?:this|it) up\b"
    r"|\b(?:docx|pdf) (?:of|version of|copy of) (?:this|it)\b"
    # the oblique ways, measured 12-16 (twenty phrasings, six missed): a goal
    # rather than a format - something to print, printable, on paper
    r"|\bsomething (?:i can|to) print\b|\bprintable\b|\bon paper\b")
# THE ASKS ABOUT THE FILE, NOT FOR A DOCUMENT MADE FROM IT (12-16, the gate's
# two): "make sense of this file" is a request to read and explain, and "save
# this file for me" may mean keep the photo. Both matched make/save + file.
_ABOUT_THE_FILE = re.compile(
    r"(?i)\bmake sense of\b|\bsave (?:this|that|the) file\b")
_PDF = re.compile(r"(?i)\bpdf\b")

UNREADABLE = "[?"

# WHICH SIDE OF THE FRAME THE PAGE RUNS PAST (12-16). Ported from pagescan
# (7RPlus-GmbH/pagescan, src/pagescan/edges.py @ 0baa2d62): a page is found by
# its paper mask - bright, low-saturation pixels, S<100 and V>100 in HSV - and
# pagescan reports how much of the image that mask covers. Its own use is to
# cross-validate a corner detector ("if ML detects a small region but paper
# fills most of the image, the ML corners are probably wrong"). The shape we
# take is the mask itself: if the paper reaches an edge of the photo, the page
# continues past the frame and part of it was never photographed.
#
# Measured on three framings of one bill (photo lane notes, measure_paper.py):
#   whole page on a desk    coverage 0.307  edges ()
#   page off the bottom     coverage 0.367  edges ('bottom',)
#   page fills the frame    coverage 0.976  edges all four
PAPER_S_MAX = 100          # pagescan's saturation ceiling for paper
PAPER_V_MIN = 100          # pagescan's brightness floor for paper
PAPER_EDGE_PX = 3          # how thick a strip counts as "the edge"
# A PAGE IS FLAT. Brightness and saturation alone cannot tell paper from noise:
# measured 12-16, pure per-pixel noise is bright and desaturated often enough to
# pass a fill floor of 0.67, which is above anything a page on a desk needs. What
# separates them is local variance - paper is a large uniform region, noise is
# high variance everywhere - so a pixel only counts as paper when its 3x3
# luminance spread is at most PAPER_FLAT_MAX. Measured with it: per-pixel noise
# at 600x450, 1200x900, 2400x1800 and 4000x3000 leaves no paper at all (fill
# 0.00) and block noise leaves 0.09, while a page on a desk fills its box 1.00
# at every width from 18% to 95% of the frame.
PAPER_FLAT_MAX = 12
# How full the paper is inside its own bounding box, and how big that box has to
# be. The box is the page's, not the frame's: a long receipt is 18% of a phone
# frame, and measuring against the frame is what produced a false negative on
# this lane before (a page cut off at the bottom got no warning at all).
PAPER_FILL_MIN = 0.55
PAPER_MIN_BOX = 0.02


def paper_edges(data: bytes) -> tuple:
    """Sides of the photo the page runs past: any of top/right/bottom/left.

    Only the border strips are read, so this costs four thin scans rather than
    one over a twelve-megapixel photo. A file that is not an image, or one no
    paper reaches, returns ().
    """
    import io
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data)).convert("HSV")
    except Exception:                                      # noqa: BLE001
        return ()
    w, h = im.size
    if not w or not h:
        return ()
    px = im.load()

    lum = im.convert("L").load()

    def paper(x: int, y: int) -> bool:
        _, s, v = px[x, y]
        if s >= PAPER_S_MAX or v < PAPER_V_MIN:
            return False
        # flat, not just bright: see PAPER_FLAT_MAX
        lo = hi = lum[x, y]
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                xx, yy = x + dx, y + dy
                if 0 <= xx < w and 0 <= yy < h:
                    vv = lum[xx, yy]
                    lo = min(lo, vv)
                    hi = max(hi, vv)
        return (hi - lo) <= PAPER_FLAT_MAX

    # IS THERE A PAGE IN THIS PHOTO AT ALL? Scattered flat bright specks are
    # not a page: the box they span is the frame and the fill inside it is a
    # fraction. Sampled on a grid, because a full pass over a twelve-megapixel
    # photo is the one thing this must not cost.
    step = max(1, min(w, h) // 160)
    pts = 0
    x0 = y0 = 10 ** 9
    x1 = y1 = -1
    for y in range(0, h, step):
        for x in range(0, w, step):
            if paper(x, y):
                pts += 1
                x0, y0 = min(x0, x), min(y0, y)
                x1, y1 = max(x1, x), max(y1, y)
    if not pts:
        return ()
    box = ((x1 - x0) // step + 1) * ((y1 - y0) // step + 1)
    if pts / box < PAPER_FILL_MIN:
        return ()
    if box * step * step < PAPER_MIN_BOX * w * h:
        return ()

    strips = {
        "top": [(x, y) for y in range(min(PAPER_EDGE_PX, h))
                for x in range(w)],
        "bottom": [(x, y) for y in range(max(0, h - PAPER_EDGE_PX), h)
                   for x in range(w)],
        "left": [(x, y) for x in range(min(PAPER_EDGE_PX, w))
                 for y in range(h)],
        "right": [(x, y) for x in range(max(0, w - PAPER_EDGE_PX), w)
                  for y in range(h)],
    }
    return tuple(side for side in ("top", "right", "bottom", "left")
                 if any(paper(x, y) for x, y in strips[side]))


INK_LUM_MAX = 110         # dark enough to be ink rather than paper
INK_PAPER_NEAR = 6        # ink must sit this close to paper to count


def ink_edges(data: bytes) -> tuple:
    """Sides where text ON PAPER reaches the border: content cut by the frame.

    The paper mask alone cannot see a page photographed from too close: the
    paper fills the frame, so every border is paper, and the text still runs
    off an edge. This is the second signal, and it has to be dark AND on
    paper - a dark desk beside a page is not ink. (The first version of this
    counted any dark border pixel and fired on the desk in the whole-page
    case; the paper-near test is what fixed it.)
    """
    import io
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data))
        lum = im.convert("L").load()
        hsv = im.convert("HSV").load()
    except Exception:                                      # noqa: BLE001
        return ()
    w, h = im.size
    if not w or not h:
        return ()
    strip = PAPER_EDGE_PX
    near = range(-INK_PAPER_NEAR, INK_PAPER_NEAR + 1)

    def is_paper(x: int, y: int) -> bool:
        _, s, v = hsv[x, y]
        return s < PAPER_S_MAX and v >= PAPER_V_MIN

    def ink(x: int, y: int) -> bool:
        if lum[x, y] >= INK_LUM_MAX:
            return False
        for dy in near:
            yy = y + dy
            if yy < 0 or yy >= h:
                continue
            for dx in near:
                xx = x + dx
                if 0 <= xx < w and is_paper(xx, yy):
                    return True
        return False

    strips = {
        "top": [(x, y) for y in range(min(strip, h)) for x in range(w)],
        "bottom": [(x, y) for y in range(max(0, h - strip), h)
                   for x in range(w)],
        "left": [(x, y) for x in range(min(strip, w)) for y in range(h)],
        "right": [(x, y) for x in range(max(0, w - strip), w)
                  for y in range(h)],
    }
    return tuple(side for side in ("top", "right", "bottom", "left")
                 if any(ink(x, y) for x, y in strips[side]))


def cut_off_sides(data: bytes) -> tuple:
    """Which sides prove the page continues past the frame.

    Paper on 1-3 edges is proof on its own: background on one side and paper
    on another cannot happen on a page that is wholly inside the photo. Paper
    on all four is not proof either way - a clean capture and a screenshot
    look the same - so there the ink decides, which is what covers the page
    photographed from too close.
    """
    paper = paper_edges(data)
    if not paper:
        return ()
    if len(paper) < 4:
        return paper
    return ink_edges(data)


def cut_off_line(sides: tuple) -> str:
    """What he is told when the page ran past the frame.

    It names the side, says what that means (part of the page was never in the
    photo), and gives the fix - the same shape the lanes use for a page they
    could not read: what happened, what it means, what to do.
    """
    if not sides:
        return ""
    where = " and ".join(f"the {s}" for s in sides)
    edge = "edge" if len(sides) == 1 else "edges"
    return (f"The page runs past {where} {edge} of the photo, so part of it "
            f"was never in the frame - send it again with the whole page in "
            f"view and I'll redo it.")

PROMPT = """Read the photograph of a document and return its content as JSON.

Return ONLY this object, no prose and no code fence:
{"title": "the document's own title if it has one, otherwise a short name "
          "from its content, in the page's own words",
 "blocks": [ ... in the order they appear on the page ... ],
 "unclear": ["every word or number you could not read with confidence"]}

A block is exactly one of:
{"type": "heading", "text": "..."}
{"type": "paragraph", "text": "..."}
{"type": "table", "columns": ["...", "..."], "rows": [["...", "..."], ...]}

Rules that matter:
- Transcribe what is on the page, nothing else. No commentary, no summary, no
  "here is the document".
- A table keeps its own columns and its header row. Never merge or invent a
  column, and never reorder the rows.
- A word or number you cannot read with confidence is written as [?word?] in
  the text (use ? for the characters you cannot see) AND listed in "unclear".
  Never guess a digit or a name: a visible gap is checkable, a guess is not.
- A field that is there but illegible keeps its label and gets a marked value:
  "Stamp: [?illegible?]", never a blank that reads as an empty field.
- Keep the page's own order."""


def wants_document(text: str) -> str | None:
    """'docx' for a document he can edit, 'pdf' when he named a PDF, else
    None. A question about a document is not an ask for one."""
    t = (text or "").strip()
    if not t or len(t) > 300:
        return None
    if re.search(r"(?i)\bwhat(?:'s| is| does| do)\b.*\b(?:document|page|"
                 r"photo|say|says|read)\b", t) and not _MAKE.search(t):
        return None
    if _ABOUT_THE_FILE.search(t) and not _PDF.search(t):
        # "save this file for me" is not "save this as a doc"; a named PDF
        # still wins, because then the format is the ask
        return None
    if not _MAKE.search(t):
        return None
    return "pdf" if _PDF.search(t) else "docx"


def parse(reply: str) -> dict | None:
    """The model's JSON, or None when it did not give one."""
    raw = (reply or "").strip()
    raw = re.sub(r"(?s)^```(?:json)?\s*|\s*```$", "", raw).strip()
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(raw[start:end + 1])
    except ValueError:
        return None
    blocks = []
    for b in (data.get("blocks") or []):
        if not isinstance(b, dict):
            continue
        kind = str(b.get("type") or "").lower()
        if kind in ("heading", "paragraph"):
            text = str(b.get("text") or "").strip()
            if text:
                blocks.append({"type": kind, "text": text})
        elif kind == "table":
            cols = [str(c or "").strip() for c in (b.get("columns") or [])]
            rows = []
            for r in (b.get("rows") or []):
                if not isinstance(r, list):
                    continue
                row = [str(c if c is not None else "").strip() for c in r]
                if len(row) < len(cols):
                    row += [""] * (len(cols) - len(row))
                rows.append(row[:len(cols)] if cols else row)
            if cols or rows:
                blocks.append({"type": "table",
                               "columns": cols or [f"Column {i + 1}"
                                                   for i in range(
                                                       max((len(r) for r in
                                                            rows), default=0))],
                               "rows": rows})
    if not blocks:
        return None
    title = str(data.get("title") or "").strip()
    unclear = [str(u).strip() for u in (data.get("unclear") or [])
               if str(u).strip()]
    return {"title": title, "blocks": blocks, "unclear": unclear}


def first_heading(blocks: list) -> str:
    """The page's own first heading, for a filename when the model gave no
    title of its own."""
    for b in blocks or []:
        if b.get("type") == "heading" and (b.get("text") or "").strip():
            return b["text"].strip()
    for b in blocks or []:
        if b.get("type") == "paragraph" and (b.get("text") or "").strip():
            return b["text"].strip().split("\n")[0][:60]
    return ""


def _text_of(blocks: list) -> str:
    out = []
    for b in blocks:
        if b["type"] == "table":
            out.extend(b.get("columns") or [])
            for row in b.get("rows") or []:
                out.extend(row)
        else:
            out.append(b.get("text") or "")
    return "\n".join(out)


def words(blocks: list) -> int:
    return len(re.findall(r"\S+", _text_of(blocks)))


def marks(blocks: list, unclear: list) -> int:
    """How many places in the output are marked as not read with
    confidence. The marker in the text is what a reader sees, so it is
    counted; the model's own list is a floor for a page where it forgot the
    inline mark."""
    inline = _text_of(blocks).count(UNREADABLE)
    return max(inline, len(unclear))


def slug(title: str, fallback: str = "photo-document") -> str:
    """The document's own name, not "output": lowercase words, hyphens,
    nothing a filesystem or a chat client will mangle."""
    s = re.sub(r"[^\w\s-]+", " ", (title or "").lower(), flags=re.UNICODE)
    s = re.sub(r"\s+", "-", s.strip())
    s = re.sub(r"-{2,}", "-", s)[:60].strip("-")
    return s or fallback


def provenance(source: str = "") -> str:
    where = f"a photo ({source})" if source else "a photo he sent"
    return (f"Read from {where}. This file is a transcription, not the "
            f"original: check anything marked {UNREADABLE}like this?] "
            f"against the photo before you rely on it.")


# ---------- .docx, stdlib only ----------

_CT = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>"""

_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""


def _x(text: str) -> str:
    return (str(text).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def _run(text: str, bold: bool = False, italic: bool = False,
         size: int | None = None) -> str:
    props = ""
    if bold:
        props += "<w:b/>"
    if italic:
        props += "<w:i/>"
    if size:
        props += f'<w:sz w:val="{size}"/><w:szCs w:val="{size}"/>'
    rpr = f"<w:rPr>{props}</w:rPr>" if props else ""
    return (f'<w:r>{rpr}<w:t xml:space="preserve">{_x(text)}</w:t></w:r>')


def _para(text: str, bold: bool = False, italic: bool = False,
          size: int | None = None, after: int = 120) -> str:
    return (f'<w:p><w:pPr><w:spacing w:after="{after}"/></w:pPr>'
            f"{_run(text, bold, italic, size)}</w:p>")


def _cell(text: str, width: int, bold: bool = False) -> str:
    return (f'<w:tc><w:tcPr><w:tcW w:w="{width}" w:type="dxa"/></w:tcPr>'
            f"{_para(text, bold=bold, after=40)}</w:tc>")


def _table(cols: list, rows: list) -> str:
    n = max(1, len(cols))
    width = max(1200, 9000 // n)
    grid = "".join(f'<w:gridCol w:w="{width}"/>' for _ in range(n))
    border = "".join(
        f'<w:{side} w:val="single" w:sz="4" w:space="0" w:color="BFBFBF"/>'
        for side in ("top", "left", "bottom", "right", "insideH", "insideV"))
    out = [f'<w:tbl><w:tblPr><w:tblW w:w="0" w:type="auto"/>'
           f"<w:tblBorders>{border}</w:tblBorders></w:tblPr>"
           f"<w:tblGrid>{grid}</w:tblGrid>"]
    out.append("<w:tr>" + "".join(_cell(c, width, bold=True) for c in cols)
               + "</w:tr>")
    for row in rows:
        out.append("<w:tr>" + "".join(_cell(c, width) for c in row)
                   + "</w:tr>")
    out.append("</w:tbl>")
    # Word wants a paragraph between a table and whatever follows it
    out.append('<w:p><w:pPr><w:spacing w:after="80"/></w:pPr></w:p>')
    return "".join(out)


def build_docx(title: str, blocks: list, out_path: str,
               source: str = "", unclear: list | None = None) -> str:
    body = [_para(title or "Document", bold=True, size=32, after=80)]
    body.append(_para(provenance(source), italic=True, size=18, after=200))
    for b in blocks:
        if b["type"] == "heading":
            body.append(_para(b["text"], bold=True, size=26, after=100))
        elif b["type"] == "table":
            body.append(_table(b.get("columns") or [], b.get("rows") or []))
        else:
            body.append(_para(b["text"]))
    unclear = unclear or []
    if unclear:
        body.append(_para("Not read with confidence", bold=True, size=24,
                          after=60))
        body.append(_para("These are the places marked " + UNREADABLE +
                          "in the text above, as they appear on the page:",
                          italic=True, size=18, after=60))
        for u in unclear:
            body.append(_para("- " + u, after=40))
    xml = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
           '<w:document xmlns:w="http://schemas.openxmlformats.org/'
           'wordprocessingml/2006/main"><w:body>' + "".join(body) +
           '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
           '<w:pgMar w:top="1134" w:right="1134" w:bottom="1134" '
           'w:left="1134"/></w:sectPr></w:body></w:document>')
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", _CT)
        z.writestr("_rels/.rels", _RELS)
        z.writestr("word/document.xml", xml)
    return out_path


def build_pdf(title: str, blocks: list, out_path: str,
              source: str = "", unclear: list | None = None,
              data_dir: str | None = None) -> str | None:
    """A PDF through the same renderer every other document uses. None when
    this box has no renderer (the caller says so rather than shipping a
    markdown file under a .pdf name)."""
    from . import docgen
    if not docgen.available():
        return None
    lines = [f"*{provenance(source)}*", ""]
    for b in blocks:
        if b["type"] == "heading":
            lines += [f"## {b['text']}", ""]
        elif b["type"] == "table":
            cols = b.get("columns") or []
            if cols:
                lines.append("| " + " | ".join(cols) + " |")
                lines.append("|" + "|".join("---" for _ in cols) + "|")
                for row in b.get("rows") or []:
                    lines.append("| " + " | ".join(row) + " |")
                lines.append("")
        else:
            lines += [b["text"], ""]
    unclear = unclear or []
    if unclear:
        lines += ["## Not read with confidence",
                  "These are the places marked " + UNREADABLE +
                  "in the text above:", ""]
        lines += [f"- {u}" for u in unclear]
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    docgen.build_pdf(title or "Document", "\n".join(lines), out_path,
                     data_dir=data_dir, log=lambda *a: None)
    return out_path
