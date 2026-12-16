"""Google Sheets: create one with rows in it, and only call it created when
the cells read back.

The grant he approved is `documents` + `drive.file`. Google's own scope list
for the Sheets API accepts `drive.file` ("the specific Google Drive files you
use with this app", marked non-sensitive), so a Sheet the app creates can be
written and read back without asking him for anything wider. A sheet the app
did not create is outside that scope, and is refused by Google rather than
touched.

Ported shape from gdocs.docs_create: the scope check first, the write second,
the read-back third, and "created" only after the read-back agrees.
"""
from __future__ import annotations

import re
from urllib.parse import quote

from . import gauth

DRIVE_API = gauth.DRIVE_API + "/files"
SHEETS_API = "https://sheets.googleapis.com/v4/spreadsheets"
SHEET_MIME = "application/vnd.google-apps.spreadsheet"
EDIT_LINK = "https://docs.google.com/spreadsheets/d/{}/edit"

# a single write, not a batch job: past this the caller should be told to
# split it rather than have one enormous request fail at Google
MAX_CELLS = 20000
MAX_ROWS = 2000


def _cell(v) -> str:
    """One cell as Sheets will give it back: 1 and 1.0 and "1" agree."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def _clean_rows(raw) -> tuple:
    """(rows, problem). Every row is a list of scalars, nothing nested."""
    if raw in (None, ""):
        return [], ""
    if not isinstance(raw, list):
        return [], "rows has to be a list of rows, each row a list of cells"
    out = []
    for i, row in enumerate(raw, start=1):
        if not isinstance(row, list):
            return [], f"row {i} is not a list of cells"
        cells = []
        for v in row:
            if isinstance(v, (dict, list)):
                return [], (f"row {i} has a nested value: a cell has to be "
                            f"text, a number or true/false")
            cells.append(v)
        out.append(cells)
    if len(out) > MAX_ROWS:
        return [], (f"that is {len(out)} rows, and one call writes at most "
                    f"{MAX_ROWS}: split it and write the rest in a second "
                    f"call")
    if sum(len(r) for r in out) > MAX_CELLS:
        return [], (f"that is more than {MAX_CELLS} cells for one call: split "
                    f"it and write the rest in a second call")
    return out, ""


def _same(got, want) -> bool:
    """Did every cell we wrote come back?"""
    if len(got) < len(want):
        return False
    for g_row, w_row in zip(got, want):
        g = [_cell(c) for c in g_row]
        w = [_cell(c) for c in w_row]
        if g[:len(w)] != w:
            return False
    return True


async def sheet_create(args, ctx, app=None) -> str:
    """Create a Google Sheet, write the rows, read them back, then say so."""
    refusal = gauth.write_refusal("creating a Google Sheet")
    if refusal:
        return refusal
    title = str(args.get("title") or "").strip() or "Untitled sheet"
    rows, problem = _clean_rows(args.get("rows"))
    if problem:
        return problem

    created = await gauth.call("POST", DRIVE_API,
                               json={"name": title, "mimeType": SHEET_MIME},
                               params={"fields": "id,name"})
    sheet_id = str(created.get("id") or "")
    if not sheet_id:
        return ("Google did not return a spreadsheet id, so I cannot confirm "
                "the Sheet was created.")
    link = EDIT_LINK.format(sheet_id)

    if rows:
        try:
            await gauth.call(
                "PUT", f"{SHEETS_API}/{sheet_id}/values/A1",
                params={"valueInputOption": "RAW"}, json={"values": rows})
        except gauth.GoogleError as e:
            return (f'made the Sheet "{title}" but writing the rows failed '
                    f"({e.msg}): {link}")

    try:
        back = await gauth.call(
            "GET", f"{SHEETS_API}/{sheet_id}/values/A1:Z{max(1, len(rows))}",
            params={"valueRenderOption": "UNFORMATTED_VALUE"})
    except gauth.GoogleError as e:
        return (f'made the Sheet "{title}" but reading it back failed '
                f"({e.msg}); check it before relying on it: {link}")

    got = back.get("values") or []
    if rows and not _same(got, rows):
        return (f'made the Sheet "{title}" but the cells do not read back as '
                f"they were written, so I am not calling it done: {link}")
    cells = sum(len(r) for r in rows)
    what = (f"{len(rows)} rows and {cells} cells" if rows
            else "no rows yet")
    return f'created "{title}" with {what}: {link}'


def _sheet_id(raw) -> str:
    """The id, from an id or from a link he pasted."""
    text = str(raw or "").strip()
    m = re.search(r"/spreadsheets/d/([A-Za-z0-9_-]+)", text)
    if m:
        return m.group(1)
    return text


def _range(args) -> str:
    rng = str(args.get("range") or "").strip().replace(" ", "")
    return rng or "A1:Z200"


async def sheet_read(args, ctx, app=None) -> str:
    """Read a range of a Sheet as text, rows as lines."""
    gauth.require()
    sheet_id = _sheet_id(args.get("sheet_id") or args.get("spreadsheet_id"))
    if not sheet_id:
        return "give me the Sheet's id or its link and I will read it"
    rng = _range(args)
    got = await gauth.call(
        "GET", f"{SHEETS_API}/{sheet_id}/values/{quote(rng, safe='')}",
        params={"valueRenderOption": "UNFORMATTED_VALUE"})
    values = got.get("values") or []
    link = EDIT_LINK.format(sheet_id)
    if not values:
        return f"that range is empty ({rng}): {link}"
    shown = values[:MAX_ROWS]
    body = "\n".join(str(i) + ": " + " | ".join(_cell(c) for c in row)
                     for i, row in enumerate(shown, 1))
    if len(values) > len(shown):
        body += (f"\n... and {len(values) - len(shown)} more rows: read on "
                 f"with a range")
    from . import tools as _t
    head = f'Sheet {sheet_id}, {rng}, {len(values)} rows'
    return _t.wrap_untrusted(head + "\n\n" + body, f"google sheet {sheet_id}")


async def _can_write(sheet_id: str) -> str:
    """'' when this grant can write that Sheet, else the sentence he reads.

    `drive.file` reaches files this app made or that he opened with it, so a
    Sheet of his own that the app never touched is out of reach: that is a
    stated limit, not a 403 handed over as a failure.
    """
    try:
        await gauth.call("GET", f"{DRIVE_API}/{sheet_id}",
                         params={"fields": "id,name"})
    except gauth.GoogleError as e:
        if "(404)" in e.msg or "(403)" in e.msg:
            return ("I cannot write to that Sheet: this app did not create it "
                    "and you have not opened it through the app, so the write "
                    "permission does not reach it. Open it once from here, or "
                    "I make a new Sheet with the same rows.")
        raise
    return ""


async def sheet_update(args, ctx, app=None) -> str:
    """Write cells into a range of a Sheet, then read that range back."""
    refusal = gauth.write_refusal("writing to a Google Sheet")
    if refusal:
        return refusal
    sheet_id = _sheet_id(args.get("sheet_id") or args.get("spreadsheet_id"))
    if not sheet_id:
        return "give me the Sheet's id or its link and I will update it"
    rng = str(args.get("range") or "").strip().replace(" ", "") or "A1"
    rows, problem = _clean_rows(args.get("rows"))
    if problem:
        return problem
    if not rows:
        return "there are no rows to write"
    why = await _can_write(sheet_id)
    if why:
        return why
    link = EDIT_LINK.format(sheet_id)
    path = f"{SHEETS_API}/{sheet_id}/values/{quote(rng, safe='')}"
    try:
        await gauth.call("PUT", path, params={"valueInputOption": "RAW"},
                         json={"values": rows})
    except gauth.GoogleError as e:
        return f"writing {rng} failed ({e.msg}): {link}"
    back = await gauth.call("GET", path,
                            params={"valueRenderOption": "UNFORMATTED_VALUE"})
    if not _same(back.get("values") or [], rows):
        return (f"wrote {rng} but the cells do not read back as they were "
                f"written, so I am not calling it done: {link}")
    cells = sum(len(r) for r in rows)
    return (f"updated {rng} with {len(rows)} rows and {cells} cells: {link}")
