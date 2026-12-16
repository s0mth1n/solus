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
