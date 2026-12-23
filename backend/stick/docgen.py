"""Markdown-ish brief to PDF, fpdf2 only. Small files, clean layout.

Layout: title bar, optional pick box, body sections with ## headings,
pipe tables, numbered source list, footer. Helvetica core fonts keep the
binary tiny and Termux-friendly (no font files needed).
"""

from __future__ import annotations

import re
import time

_WHY = ""
try:
    from fpdf import FPDF
    from fpdf.fonts import FontFace
    _HAVE = True
except Exception as _e:      # no renderer on this box: a known condition
    FPDF = object      # type: ignore[assignment]
    FontFace = None    # type: ignore[assignment]
    _HAVE = False
    # WHY, NOT ONLY THAT (12-20). This except used to throw the exception
    # away, so every caller said "no PDF renderer on this box" whether the
    # package was absent, half-installed, or broken by a new release - and
    # seven tests went red on CI with the reason gone. A condition that
    # sounds benign and hides a fault costs hours; the reason travels with
    # the sentence now.
    _WHY = f"{type(_e).__name__}: {_e}"


def why_unavailable() -> str:
    """The import failure behind available() being False, or "" when there
    is a renderer. The whole thing, for the trace and the log."""
    return _WHY


def why_unavailable_short(limit: int = 120) -> str:
    """The same reason, cut to one line for a chat sentence.

    A sentence he reads is not a log. An ImportError arrives with a module
    path, sometimes a chained cause and a stack, and a chat bubble is the
    wrong place for machinery - so the first line, capped, and the full text
    stays in the trace where it belongs. One function rather than a cap
    repeated at each caller, so the two sentences cannot drift.
    """
    first = (_WHY.splitlines() or [""])[0].strip()
    if len(first) > limit:
        first = first[:max(0, limit - 3)].rstrip() + "..."
    return first


def available() -> bool:
    """Whether this box can build a PDF at all. Checked once at startup so
    a missing renderer is a known condition, not a hunt through the
    filesystem in the middle of a task (live 12-09: one head produced a
    real PDF, markdown under a .pdf name and a bare .txt, because the
    worker was searching for a renderer that was either there or not)."""
    return _HAVE

INK = (33, 37, 41)
ACCENT = (21, 101, 192)
MUTE = (108, 117, 125)
BOX_BG = (232, 240, 254)


class _Doc(FPDF):
    def footer(self):
        self.set_y(-12)
        self.set_font(getattr(self, "family", "helvetica"), "I", 8)
        self.set_text_color(*MUTE)
        self.cell(0, 8, f"stick - {time.strftime('%Y-%m-%d')} - page {self.page_no()}",
                  align="C")


def _mc(doc, *args, **kwargs):
    kwargs.setdefault("new_x", "LMARGIN")
    kwargs.setdefault("new_y", "NEXT")
    kwargs.setdefault("markdown", True)   # render **bold** / __italic__
    # left, not justified: fpdf2's multi_cell default stretches a line that
    # wraps to fill the width, so a body line long enough to wrap came out
    # with its words flung apart ("IndiGo 6E521: Departs 08:30 AM, arrives
    # 09:35 AM" spread across the page). The title was set to left after
    # AO1; every other call inherits it from here rather than repeating it
    # (live 12-10, REG-136)
    kwargs.setdefault("align", "L")
    doc.multi_cell(*args, **kwargs)


def _strip_md(text: str) -> str:
    """Tables and fixed cells can't render markdown; strip the markers.
    Single emphasis is stripped too: "_Fetched: 10 Dec 2026_" reached the
    page with its underscores intact (live 12-10). A lone asterisk is a
    footnote mark with no footnote, so it goes as well - a mark that
    refers to nothing must never be emitted (live 12-10: a column header
    read "Flight Number*")."""
    out = re.sub(r"\*\*(.+?)\*\*|__(.+?)__", lambda m: m.group(1) or m.group(2),
                 text)
    out = re.sub(r"(?<![\w*])\*([^*\n]+?)\*(?![\w*])", r"\1", out)
    out = re.sub(r"(?<![\w_])_([^_\n]+?)_(?![\w_])", r"\1", out)
    return out.replace("*", "")


def _plain_if_unbalanced(line: str) -> str:
    """A line whose emphasis markers do not pair cannot be rendered as
    emphasis, so the converter prints the markers themselves: a prices
    disclaimer reached the page as "**Prices are ...**" (live 12-10).
    When they do not pair, print the words and drop the markers."""
    if line.count("**") % 2 or line.count("__") % 2:
        return _strip_md(line)
    if re.search(r"(?<![\w_])_[^_\n]+?_(?![\w_])", line) or \
            re.search(r"(?<![\w*])\*[^*\n]+?\*(?![\w*])", line):
        # single emphasis: the converter renders only paired double
        # markers, so this would print its markers ("_Fetched: 10 Dec
        # 2026_" reached the page that way, live 12-10)
        return _strip_md(line)
    return line


_SUBS = {
    "\u2013": "-", "\u2014": " - ", "\u2012": "-", "\u2015": " - ",
    "\u2018": "'", "\u2019": "'", "\u201a": ",", "\u201b": "'",
    "\u201c": '"', "\u201d": '"', "\u201e": '"', "\u2026": "...",
    "\u2022": "-", "\u25cf": "-", "\u25aa": "-", "\u25e6": "-",
    "\u2023": "-", "\u00a0": " ", "\u202f": " ", "\u2009": " ",
    "\u200a": " ", "\u2002": " ", "\u2003": " ", "\u200b": "",
    "\u200d": "", "\ufe0f": "", "\u20b9": "Rs ", "\u20ac": "EUR ",
    "\u2192": "->", "\u2190": "<-", "\u21d2": "=>", "\u2194": "<->",
    "\u2713": "OK", "\u2714": "OK", "\u2705": "OK", "\u2717": "x",
    "\u2718": "x", "\u274c": "x", "\u2605": "*", "\u2606": "*",
    "\u2212": "-", "\u00d7": "x", "\u2248": "~", "\u2264": "<=",
    "\u2265": ">=", "\u2122": "(TM)", "\u2713": "OK",
}


def pdf_safe(text: str) -> str:
    """The built-in PDF fonts only cover Latin-1: map the common
    typographic and symbol characters (dashes, smart quotes, rupee sign,
    bullets, arrows) to plain equivalents and drop anything else that the
    font cannot draw, so one stray character never fails the whole file."""
    out = []
    for ch in text or "":
        ch = _SUBS.get(ch, ch)
        for c in ch:
            if ord(c) < 256:
                out.append(c)
            # emoji and other scripts are dropped
    return "".join(out)


DEV_FONT_NAME = "NotoSansDevanagari-Regular.ttf"
# sha256 of Noto Sans Devanagari Regular 2.002 (OFL, googlefonts/noto-fonts,
# hinted/ttf/NotoSansDevanagari). A file that does not match is never used.
DEV_FONT_SHA256 = ("385e78e6359a9d88a0f243d53b1209d7548361ba2194e2b9ec779bcaa"
                   "7e8949d")


def _dev_font(data_dir: str | None, log=print) -> str | None:
    """Survey 9: Noto Sans Devanagari for briefs outside Latin-1. Never
    fetched at runtime (owner rule: no surprise network fetches, same
    contract as embedding.py). The owner downloads the file once (see
    docs/HOSTING.md) into the data dir, or points SOLUS_DEVANAGARI_FONT at
    it; it is used only when its sha256 matches the pin. None means the
    caller builds with Helvetica."""
    import hashlib
    import os
    cands = []
    env = os.environ.get("SOLUS_DEVANAGARI_FONT")
    if env:
        cands.append(env)
    if data_dir:
        cands.append(os.path.join(data_dir, DEV_FONT_NAME))
    for path in cands:
        try:
            with open(path, "rb") as f:
                blob = f.read()
        except OSError:
            continue
        if hashlib.sha256(blob).hexdigest() == DEV_FONT_SHA256:
            return path
        log(f"docgen: {os.path.basename(path)} does not match the pinned "
            "sha256, ignoring it")
    return None


def _has_content_under(lines, i):
    """Whether the heading at index i has anything under it.

    A heading followed by nothing, by another heading, or only by a rule is
    a heading over an empty section. The page then says "Flight Schedule:"
    and shows nothing, which a reader takes as a table that went missing
    rather than one that was never built (live 12-10)."""
    for nxt in (lines or [])[i + 1:]:
        t = str(nxt).strip()
        if not t:
            continue
        if re.match(r"^#{1,6}\s+", t):
            return False
        if re.match(r"^(?:-{3,}|\*{3,}|_{3,})$", t):
            continue
        return True
    return False


_WORKER_MARK = re.compile(
    r"(?i)[ \t]*\bSTATUS\s*:\s*(?:DONE|PARTIAL|BLOCKED)\b\.?[ \t]*")


def strip_worker_marks(text: str) -> str:
    """What the worker says to the runtime, removed from what leaves.

    "STATUS: DONE" is bookkeeping for the pipeline, never for the person
    reading the file. One function, called by the document builder and by the
    file writer, so no artefact kind can miss it (live 12-10, AR21 pdf, AR22
    txt)."""
    if not text or "status" not in str(text).lower():
        return text
    return _WORKER_MARK.sub("", str(text))


def build_pdf(title: str, body: str, out_path: str,
              pick: str | None = None, sources: list[str] | None = None,
              data_dir: str | None = None, log=print,
              kind: str = "prose") -> str:
    # survey 9: briefs outside Latin-1 get the Devanagari TTF registered
    # for every style; without it the Helvetica core fonts and the
    # Latin-1 mapping stay, with one log line
    family = "helvetica"
    if any(ord(c) > 255 for c in (title or "") + (body or "")):
        font = _dev_font(data_dir, log)
        if font:
            family = "notodev"
        else:
            log("docgen: Devanagari font unavailable, "
                "building with Helvetica fallback")
    if family == "helvetica":
        title = pdf_safe(title)
        body = pdf_safe(body)
        pick = pdf_safe(pick) if pick else pick
        sources = [pdf_safe(x) for x in sources] if sources else sources
    # a worker's own bookkeeping never reaches the page: "STATUS: DONE" is
    # what it says to the runtime, not to the person reading the document
    # (live 12-10, AR21 printed it)
    title = strip_worker_marks(title or "").strip()
    body = strip_worker_marks(body or "")
    # the page footer must never leak into body text (copied from a PDF the
    # worker read back)
    body = re.sub(r"(?im)^.*\b(?:stick|solus)\s*-\s*\d{4}-\d{2}-\d{2}\s*-\s*page\s*\d+.*$\n?",
                  "", body)
    if sources:
        # the sources list is rendered once, at the end: drop any
        # "## Sources" section the body carries itself
        body = re.sub(r"(?ims)^[ \t]*(?:#{1,4}\s*)?(?:\*\*|__)?\s*"
                      r"(?:sources|references)\s*:?\s*(?:\*\*|__)?[ \t]*$"
                      r".*?(?=^#{1,4}\s|\Z)", "", body).rstrip() + "\n"
        # and per-entry source tags: the end section is the only place
        body = re.sub(r"(?im)^\s*[-*]?\s*(?:sources?|source url|via)\s*:.*$",
                      "", body)
        body = re.sub(r"\s*[\(\[]\s*(?:sources?|via)\s*:[^)\]\n]*[\)\]]",
                      "", body, flags=re.I)
    doc = _Doc()
    if family != "helvetica":
        # one regular TTF serves every style slot: headings lose their
        # bold draw but the build never fails on a missing variant
        for style in ("", "B", "I"):
            doc.add_font(family, style, font)
    doc.family = family
    doc.set_auto_page_break(True, margin=18)
    doc.add_page()

    # title, left aligned: fpdf's multi_cell default is justified, which
    # stretched the heading to full width with wide gaps between every word
    # and made the extracted text read as one fragment per line (live 12-10,
    # AO1)
    doc.set_font(family, "B", 18)
    doc.set_text_color(*INK)
    _mc(doc, 0, 9, title, align="L")
    doc.ln(2)
    doc.set_draw_color(*ACCENT)
    doc.set_line_width(0.8)
    doc.line(doc.l_margin, doc.get_y(), doc.w - doc.r_margin, doc.get_y())
    doc.ln(5)
    doc.set_draw_color(190, 190, 190)
    doc.set_line_width(0.2)

    if pick:
        doc.set_fill_color(*BOX_BG)
        doc.set_font(family, "B", 11)
        doc.set_text_color(*ACCENT)
        _mc(doc, 0, 7, f"Pick: {pick}", fill=True)
        doc.ln(4)

    # a prose document shows its words as words. The table layout is a shape
    # that says its rows were sent as data and checked against the pages they
    # came from; a prose body carrying a markdown table has no such rows, so
    # laying it out as columns dresses unchecked words as a checked table
    # (live 12-10, AQ6, REG-132). The pipes stay in the text, so nothing of
    # the worker's is lost and the page cannot be read as a checked table.
    lines = body.split("\n")
    i = 0
    while i < len(lines):
        line = _plain_if_unbalanced(lines[i].rstrip())
        if not line:
            doc.ln(3)
            i += 1
            continue
        if re.match(r"^\s*(?:-{3,}|\*{3,}|_{3,})\s*$", line):
            doc.ln(2)
            doc.set_draw_color(190, 190, 190)
            doc.set_line_width(0.3)
            doc.line(doc.l_margin, doc.get_y(), doc.w - doc.r_margin,
                     doc.get_y())
            doc.ln(4)
            i += 1
            continue
        if line.lstrip().startswith("```"):
            i += 1                      # fences are markers, not content
            continue
        hm = re.match(r"^(#{1,6})\s+(.*?)\s*#*\s*$", line)
        if hm:
            # a heading with nothing under it reads as a table that got lost
            # rather than one that was never built, so it is not printed at
            # all: the heading belongs to its content, and content it has
            # none of is not a section (live 12-10)
            if not _has_content_under(lines, i):
                i += 1
                continue
            level = len(hm.group(1))
            size = {1: 15, 2: 13, 3: 11.5}.get(level, 10.5)
            # keep the heading with its content: break first if less than
            # heading + two body lines remain on this page
            if doc.get_y() > doc.page_break_trigger - 24:
                doc.add_page()
            doc.ln(2 if level <= 2 else 1)
            doc.set_font(family, "B", size)
            doc.set_text_color(*(INK if level <= 3 else MUTE))
            _mc(doc, 0, 7 if level <= 2 else 6, hm.group(2))
            i += 1
            continue
        if kind != "prose" and _is_table_start(lines, i):
            i = _render_table(doc, lines, i)
            continue
        if kind == "prose" and _PIPE_SEP.match(line):
            # a row of dashes tells a reader nothing once the pipes are
            # shown as words; every other line stays byte for byte
            i += 1
            continue
        bm = re.match(r"^(\s*)[-*+]\s+(.*)", line)
        if bm:
            doc.set_font(family, "", 10.5)
            doc.set_text_color(*INK)
            pad = " " * (2 + 3 * (len(bm.group(1).replace("\t", "  ")) // 2))
            _mc(doc, 0, 5.5, f"{pad}-  {bm.group(2)}")
            i += 1
            continue
        if line.lstrip().startswith(">"):
            doc.set_font(family, "I", 10.5)
            doc.set_text_color(*MUTE)
            _mc(doc, 0, 5.5, "  " + line.lstrip()[1:].strip())
            i += 1
            continue
        m = re.match(r"^\d+[.)]\s+(.*)", line)
        if m:
            doc.set_font(family, "", 10.5)
            doc.set_text_color(*INK)
            _mc(doc, 0, 5.5, f"  {line}")
            i += 1
            continue
        doc.set_font(family, "", 10.5)
        doc.set_text_color(*INK)
        _mc(doc, 0, 5.5, line)
        i += 1

    if sources:
        if doc.get_y() > doc.page_break_trigger - 30:
            doc.add_page()
        doc.ln(3)
        doc.set_font(family, "B", 12)
        doc.set_text_color(*INK)
        _mc(doc, 0, 7, "Sources")
        doc.set_font(family, "", 9)
        doc.set_text_color(*MUTE)
        today = time.strftime("%Y-%m-%d")
        for n, src in enumerate(sources, 1):
            src = _strip_md(src).strip()
            if "accessed" not in src.lower():
                src = f"{src} (accessed {today})"
            _mc(doc, 0, 5, f"{n}. {src}")

    # private by the file's own mode (row 140): the process umask is not the
    # agent's to rely on
    from . import privatefs
    with privatefs.private_open(out_path, "wb") as f:
        f.write(bytes(doc.output()))
    return out_path


_PIPE_SEP = re.compile(r"^\s*\|?[\s:-]*(?:\|[\s:-]*)+\|?\s*$")


def _is_table_start(lines: list[str], i: int) -> bool:
    if i + 1 >= len(lines):
        return False
    cur, nxt = lines[i].strip(), lines[i + 1].strip()
    # leading/trailing pipes are optional in markdown tables
    return "|" in cur and "|" in nxt and "-" in nxt \
        and set(nxt) <= set("|-: ")


def _col_widths(doc, rows) -> list[float]:
    """Column weights, in millimetres of wanted text, so the ratio between
    columns is the ratio between what they need to print.

    The floor is the widest unbreakable word in the column, not its longest
    cell: a column narrower than its own header splits the header mid-word
    ("Duratio / n"), which is a break our layout caused and the language did
    not. The cap stops one long airline name from starving the clock columns.
    """
    ncol = len(rows[0])
    pad = 3.0
    cap = 85.0
    widths = []
    for c in range(ncol):
        cells = [str(r[c]) for r in rows]
        word = max((doc.get_string_width(w) for cell in cells
                    for w in cell.split()), default=0.0)
        whole = max((doc.get_string_width(cell) for cell in cells), default=0.0)
        widths.append(max(word + pad, min(cap, whole + pad)))
    return widths


def _render_table(doc, lines: list[str], i: int) -> int:
    family = getattr(doc, "family", "helvetica")
    rows = []
    while i < len(lines) and "|" in lines[i] and lines[i].strip():
        cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
        if not set("".join(cells)) <= set("-: "):
            rows.append(cells)
        i += 1
    if not rows:
        return i
    doc.set_font(family, "", 9)
    doc.set_text_color(*INK)
    ncol = max(len(r) for r in rows)
    rows = [r + [""] * (ncol - len(r)) for r in rows]
    widths = _col_widths(doc, rows)
    with doc.table(
            col_widths=widths,
            first_row_as_headings=True,
            headings_style=FontFace(emphasis="BOLD", fill_color=BOX_BG),
            line_height=5.5) as table:
        for row in rows:
            tr = table.row()
            for cell in row:
                tr.cell(_strip_md(cell))
    doc.ln(4)
    return i
