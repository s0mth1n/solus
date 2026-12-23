"""Write an .xlsx workbook with the standard library only.

A PORTED CAPABILITY, OUR FORMAT (docs/COMPARISON.md row 67, main 12-17). The
peer that has this is Agent Zero's Office/ODS work; ours writes xlsx rather
than ODS because a phone opens xlsx by default and an ODS needs an extra app.
It exists because the Google Sheet tools need an account, a connection and a
granted permission, and a file on the box needs none of the three.

One sheet, a header row, and cells that are text, a number or a bool - nothing
more. No styling: a styled workbook needs a styles part, and nothing in this
tree reads one back to check that it landed.

WHY THIS ONE IS NOT A PORT (checked main 12-17): Agent Zero's xlsx read and
edit go through openpyxl, imported lazily by _require_openpyxl
(plugins/_office/helpers/artifact_editor.py 413, 625, 787), and their ODS path
is built for their own document store rather than for a file we hand over. A
port would add openpyxl to a box whose requirements do not carry it, so this
stays standard library. That is the answer that shows the check happened, not a
port, and it is written here so the next reader does not redo it.

The reader that checks this writer is docread._xlsx_text, which predates it and
was not written to agree with it. That is the point of the round-trip test: a
reader written beside a writer only proves the two agree with each other.
"""
import os
import zipfile
from xml.sax.saxutils import escape

SHEET = "Sheet1"
MAX_ROWS = 20000
MAX_COLS = 200

_CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>
</Types>"""

_ROOT_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>"""

_WORKBOOK = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
<sheets><sheet name="{sheet}" sheetId="1" r:id="rId1"/></sheets>
</workbook>"""

_WORKBOOK_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>
</Relationships>"""

_SHEET_HEAD = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>"""
_SHEET_TAIL = "</sheetData></worksheet>"


def column_name(index: int) -> str:
    """0 -> A, 25 -> Z, 26 -> AA. Excel's own column letters, not an index."""
    name = ""
    n = int(index) + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        name = chr(65 + rem) + name
    return name


def _cell_xml(ref: str, value, shared: list, seen: dict) -> str:
    if isinstance(value, bool):
        return f'<c r="{ref}" t="b"><v>{1 if value else 0}</v></c>'
    if isinstance(value, (int, float)):
        return f'<c r="{ref}"><v>{value}</v></c>'
    text = "" if value is None else str(value)
    if text not in seen:
        seen[text] = len(shared)
        shared.append(text)
    return f'<c r="{ref}" t="s"><v>{seen[text]}</v></c>'


def write_xlsx(path: str, rows, sheet: str = SHEET) -> dict:
    """Write rows (a list of lists) to path as a one-sheet workbook.

    Answers {"ok": True, "path", "bytes", "rows", "columns", "sheet"} or
    {"ok": False, "error"} with the reason in his terms. It never raises for a
    shape it cannot write: a caller that gets an exception has to guess whether
    a file was left behind, and a half-written workbook is worse than none.
    """
    grid = [list(r) for r in (rows or [])]
    if not grid:
        return {"ok": False, "error": "there are no rows to write"}
    if len(grid) > MAX_ROWS:
        return {"ok": False,
                "error": f"that is {len(grid)} rows and this writes at most "
                         f"{MAX_ROWS}: a sheet that big is a database, not a "
                         f"file to open on a phone"}
    width = max(len(r) for r in grid)
    if width > MAX_COLS:
        return {"ok": False,
                "error": f"that is {width} columns and this writes at most "
                         f"{MAX_COLS}"}
    shared: list = []
    seen: dict = {}
    body = []
    for r_i, row in enumerate(grid, start=1):
        cells = "".join(_cell_xml(f"{column_name(c_i)}{r_i}", value, shared,
                                  seen)
                        for c_i, value in enumerate(row))
        body.append(f'<row r="{r_i}">{cells}</row>')
    strings = "".join(f'<si><t xml:space="preserve">{escape(s)}</t></si>'
                      for s in shared)
    parts = {
        "[Content_Types].xml": _CONTENT_TYPES,
        "_rels/.rels": _ROOT_RELS,
        "xl/workbook.xml": _WORKBOOK.format(sheet=escape(sheet)),
        "xl/_rels/workbook.xml.rels": _WORKBOOK_RELS,
        "xl/worksheets/sheet1.xml": _SHEET_HEAD + "".join(body) + _SHEET_TAIL,
        "xl/sharedStrings.xml":
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/'
            f'main" count="{len(shared)}" uniqueCount="{len(shared)}">'
            f"{strings}</sst>",
    }
    tmp = f"{path}.tmp"
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            for name, text in parts.items():
                z.writestr(name, text.encode("utf-8"))
        os.replace(tmp, path)
    except OSError as e:
        for leftover in (tmp,):
            try:
                os.unlink(leftover)
            except OSError:
                pass
        return {"ok": False, "error": f"the file could not be written: {e}"}
    return {"ok": True, "path": path, "bytes": os.path.getsize(path),
            "rows": len(grid), "columns": width, "sheet": sheet}
