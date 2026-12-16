"""Photos of a document become one PDF he can send on.

He photographs a page - or three pages - and wants a file to send, not a
description. The pages go into one PDF in the order he sent them, corrected
enough to read on paper: straightened, cropped to the page, and levelled
without washing out faint print.

Two things are never invented. The text layer is what was read from the page
and nothing else, and a page that could not be read stays as its image with a
note in the reply instead of guessed text. A photo that is not a document is
left out and named, rather than becoming a blank or a wrong page.

The correction is Pillow's: a rotation estimate from the projection profile,
a crop to the ink, and a gentle autocontrast. Without Pillow the pages go in
uncorrected and the reply says so, because a scan that silently skipped its
correction is worse than one that admits it.
"""

import os
import re

try:
    from PIL import Image, ImageOps
    _HAVE_PIL = True
except Exception:       # noqa: BLE001 - a known condition on a bare box
    Image = ImageOps = None
    _HAVE_PIL = False

# A page long edge: enough for print, small enough to send.
PAGE_LONG_EDGE = 1700
JPEG_QUALITY = 86

PROMPT = """These are photographs of paper. For each one, say whether it is a page of a document and, if it is, read its text.

Return ONLY this JSON object, no prose and no code fence:
{"pages": [{"photo": 1, "is_document": true or false,
            "what": "what the photo shows, in three or four words",
            "readable": true or false,
            "text": "the page's text, line for line, exactly as it appears",
            "why_not": "when it is not readable: too blurry, cut off, too dark, not a document"}],
 "document": "what this document is, in a few words, for the filename"}

Rules that matter:
- A photo of a screen, a shelf, a person or anything that is not a page has "is_document": false and no text.
- "text" is a transcription, line for line. Never tidy it, never complete a sentence, never invent a heading.
- A character you cannot see is written [?]. A page you cannot read has "readable": false and a "why_not"."""


def wants(text: str) -> bool:
    """A scan-to-PDF ask: the photos themselves are the pages."""
    t = (text or "").strip()
    if not t or len(t) > 300:
        return False
    return bool(re.search(
        r"(?i)\b(?:scan|scanned|as a pdf|into a pdf|in a pdf|one pdf|"
        r"single pdf|pdf of (?:these|them|the photos|the pages)|"
        r"send (?:these|them) as a pdf|combine (?:these|them) into)\b", t))


def parse(reply: str) -> dict | None:
    raw = (reply or "").strip()
    raw = re.sub(r"(?s)^```(?:json)?\s*|\s*```$", "", raw).strip()
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        return None
    import json
    try:
        data = json.loads(raw[start:end + 1])
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    pages = []
    for p in (data.get("pages") or []):
        if not isinstance(p, dict):
            continue
        try:
            n = int(p.get("photo"))
        except (TypeError, ValueError):
            continue
        pages.append({"photo": n,
                      "is_document": bool(p.get("is_document")),
                      "what": str(p.get("what") or "").strip(),
                      "readable": bool(p.get("readable")),
                      "text": str(p.get("text") or "").strip(),
                      "why_not": str(p.get("why_not") or "").strip()})
    if not pages:
        return None
    return {"pages": pages,
            "document": str(data.get("document") or "").strip()}


def _otsu(gray) -> int:
    """The level that best splits the writing from the paper under it."""
    hist = gray.histogram()
    total = sum(hist)
    if not total:
        return 128
    sum_all = sum(i * h for i, h in enumerate(hist))
    sum_b, w_b, best, best_var = 0.0, 0, 128, -1.0
    for i, h in enumerate(hist):
        w_b += h
        if not w_b:
            continue
        w_f = total - w_b
        if not w_f:
            break
        sum_b += i * h
        m_b = sum_b / w_b
        m_f = (sum_all - sum_b) / w_f
        var = w_b * w_f * (m_b - m_f) ** 2
        if var > best_var:
            best, best_var = i, var
    return best


def _ink_mask(gray):
    """Where the writing is. Otsu finds it on a white page and on a grey
    photo of one; if that split lands on the background instead (a dark desk
    round a white page), fall back to a fixed dark level."""
    w, h = gray.size
    mask = gray.point(lambda v, t=_otsu(gray): 255 if v < t else 0)
    frac = mask.histogram()[255] / max(1, w * h)
    if frac > 0.7:                      # it found the surround, not the ink
        mask = gray.point(lambda v: 255 if v < 100 else 0)
        frac = mask.histogram()[255] / max(1, w * h)
    if frac > 0.7 or frac < 0.0005:     # no writing to find
        return None
    return mask


def _row_sharpness(mask) -> float:
    """How cleanly the lines of writing sit on their own rows. Straight
    writing fills rows and leaves the gaps empty; skewed writing smears
    across them. Measured on the inside of the frame so the blank corners a
    rotation adds cannot flatter a wrong angle."""
    w, h = mask.size
    px = mask.load()
    x0, x1 = int(w * 0.12), int(w * 0.88)
    y0, y1 = int(h * 0.12), int(h * 0.88)
    rows = []
    for y in range(y0, y1, 2):
        ink = 0
        for x in range(x0, x1, 2):
            if px[x, y]:
                ink += 1
        rows.append(ink)
    if not rows:
        return 0.0
    mean = sum(rows) / len(rows)
    return sum((r - mean) ** 2 for r in rows) / len(rows)


def _estimate_skew(gray) -> float:
    """The rotation that straightens the page, in degrees, found by trying
    angles and keeping the one whose rows are sharpest."""
    mask = _ink_mask(gray)
    if mask is None:
        return 0.0
    small = mask.copy()
    small.thumbnail((320, 320))
    best, best_score = 0.0, -1.0
    for angle in (-8, -7, -6, -5, -4, -3, -2, -1, 0,
                  1, 2, 3, 4, 5, 6, 7, 8):
        rot = small.rotate(angle, resample=Image.BILINEAR, expand=False,
                           fillcolor=0)
        score = _row_sharpness(rot)
        if score > best_score:
            best, best_score = float(angle), score
    return best


def correct(path_in: str, path_out: str) -> dict:
    """Straighten, crop to the writing, level it, and write a JPEG page."""
    if not _HAVE_PIL:
        return {"corrected": False, "why": "Pillow is not installed here",
                "path": path_in}
    img = Image.open(path_in).convert("RGB")
    angle = _estimate_skew(img.convert("L"))
    if abs(angle) >= 0.5:
        img = img.rotate(angle, resample=Image.BICUBIC, expand=True,
                         fillcolor=(255, 255, 255))
    # crop to the writing, keeping a margin so nothing sits on the edge
    mask = _ink_mask(img.convert("L"))
    box = mask.getbbox() if mask is not None else None
    if box:
        pad = max(12, int(0.05 * max(img.width, img.height)))
        box = (max(0, box[0] - pad), max(0, box[1] - pad),
               min(img.width, box[2] + pad), min(img.height, box[3] + pad))
        img = img.crop(box)
    # level it, but gently: a hard autocontrast erases faint print
    img = ImageOps.autocontrast(img, cutoff=1)
    if img.width > PAGE_LONG_EDGE or img.height > PAGE_LONG_EDGE:
        img.thumbnail((PAGE_LONG_EDGE, PAGE_LONG_EDGE), Image.LANCZOS)
    img.save(path_out, "JPEG", quality=JPEG_QUALITY, optimize=True)
    return {"corrected": True, "angle": angle, "path": path_out,
            "width": img.width, "height": img.height,
            "size": os.path.getsize(path_out)}


def build(pages: list, out_path: str, title: str = "") -> str | None:
    """One PDF, one page per corrected photo, in his order. The text read
    from a page goes in as an invisible layer over its image; a page that
    could not be read has no layer at all."""
    from . import docgen
    if not docgen.available():
        return None
    from fpdf import FPDF
    doc = FPDF(unit="mm", format="A4")
    doc.set_auto_page_break(False)
    doc.set_title(title or "Scanned document")
    for page in pages:
        doc.add_page()
        img = page.get("image")
        if not img or not os.path.exists(img):
            continue
        # fit the page inside the A4 margins, keeping its aspect
        margin = 8
        max_w, max_h = doc.w - 2 * margin, doc.h - 2 * margin
        try:
            from PIL import Image as _I
            w, h = _I.open(img).size
        except Exception:       # noqa: BLE001 - assume portrait
            w, h = 1, 1.4
        scale = min(max_w / w, max_h / h)
        dw, dh = w * scale, h * scale
        x = (doc.w - dw) / 2
        y = (doc.h - dh) / 2
        doc.image(img, x=x, y=y, w=dw, h=dh)
        text = (page.get("text") or "").strip()
        if text and page.get("readable"):
            # a real text layer: selectable and searchable, invisible on the
            # page (the smallest size fpdf takes, in white)
            doc.set_text_color(255, 255, 255)
            doc.set_font("helvetica", size=1)
            doc.set_xy(x, y)
            doc.multi_cell(dw, 1.2, text[:4000])
            doc.set_text_color(0, 0, 0)
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    doc.output(out_path)
    return out_path


def doc_name(raw: str) -> str:
    """The document's own name, without a page number: a two-page PDF named
    "rent agreement page 1" is wrong on its face, and the model likes to add
    the page it read first."""
    t = (raw or "").strip()
    t = re.sub(r"(?i)[\s,\-]*(?:page|pg\.?|p\.?)\s*\d+\s*$", "", t)
    return t.strip(" -_.,:")


def slug(name: str, fallback: str = "scanned-document") -> str:
    s = re.sub(r"[^\w\s-]+", " ", (name or "").lower(), flags=re.UNICODE)
    s = re.sub(r"\s+", "-", s.strip())
    s = re.sub(r"-{2,}", "-", s)[:60].strip("-")
    return s or fallback


def human_size(n: int) -> str:
    if n >= 1048576:
        return f"{n / 1048576:.1f} MB"
    return f"{max(1, round(n / 1024))} KB"
