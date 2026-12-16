"""Google Drive: finding a file, reading its text, listing a folder.

Three tools, all reads: drive_search (files matching a query), drive_read (one
file's text, by id) and drive_list (a folder's contents). Nothing here writes,
moves, shares or deletes anything, so nothing here is shown on an approval
card: the card in agent.py is for what leaves Solus, and a read does not.

Ported from taylorwilsdon/google_workspace_mcp (MIT, Copyright (c) Taylor
Wilsdon), gdrive/drive_helpers.py and gdrive/drive_tools.py: the query build
(a free-text query becomes fullText contains, a structured one is kept, API v2
field names are rewritten to their v3 names, trashed items are hidden unless
asked for, a friendly file type becomes its MIME type), the files.list
parameters (the fields list, the corpora default that reaches shared drives,
supportsAllDrives), the incompleteSearch warning, the export MIME map for the
native Google file types, and the resolve-then-read shape of a single file.
The google-api-python-client service objects are replaced by gauth.call and
gauth.fetch_bytes against the same REST endpoints; binary extraction goes
through this repo's own docread (stdlib for Office, pypdf when installed)
instead of the source's python-docx/pypdf/openpyxl stack.
"""
from __future__ import annotations

import os
import re
import tempfile
from datetime import datetime, timezone
from urllib.parse import quote

from . import gauth

API = gauth.DRIVE_API + "/files"

# what a single read hands the model: past the first few thousand characters
# a file costs context and teaches nothing, and the tail is cut with a count
# and the offset that reads on from there.
BODY_CAP = 6000
LIST_CAP = 25

FOLDER_MIME = "application/vnd.google-apps.folder"
DOC_MIME = "application/vnd.google-apps.document"
SHEET_MIME = "application/vnd.google-apps.spreadsheet"
SLIDES_MIME = "application/vnd.google-apps.presentation"

# a native Google file has no bytes to download: it is exported, and this is
# what each kind exports as (ported: get_drive_file_content's export map)
EXPORT_MIME = {DOC_MIME: "text/plain",
               SHEET_MIME: "text/csv",
               SLIDES_MIME: "text/plain"}

# the extensions docread reads, by the file name's own suffix
_READABLE_EXT = (".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".py",
                 ".js", ".html", ".css", ".log", ".yaml", ".yml", ".toml",
                 ".ini", ".sh", ".xml", ".docx", ".pptx", ".xlsx", ".pdf")

_TEXTUAL = ("text/", "application/json", "application/xml",
            "application/x-yaml", "application/javascript")


class DriveError(ValueError):
    """A refusal that is safe to show the model."""


def _q(value: str) -> str:
    return quote(str(value), safe="")


def _zone(ctx):
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(str(getattr(getattr(ctx, "cfg", None), "timezone",
                                    "") or "UTC"))
    except Exception:
        return timezone.utc


def _when(stamp: str, ctx) -> str:
    """An API timestamp in his zone; the raw string when it will not parse."""
    raw = str(stamp or "")
    if not raw:
        return "date unknown"
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(_zone(ctx)).strftime("%a %d %b %H:%M")
    except (TypeError, ValueError):
        return raw


def _size(value) -> str:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return ""
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0
    return ""


# ---------- the query (ported: search_drive_files' query build) ----------

_QUERY_LITERAL = re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"")
_TRASHED_CLAUSE = re.compile(
    r"\btrashed\s*(?:=|!=)\s*(?:true|false)\b", re.IGNORECASE)

# Drive API v2 query field names and their v3 replacements, see
# https://developers.google.com/drive/api/guides/v2-to-v3-reference
_V2_TO_V3 = {"title": "name", "createddate": "createdTime",
             "modifieddate": "modifiedTime",
             "lastviewedbymedate": "viewedByMeTime"}
_V2_FIELD = re.compile(
    rf"({_QUERY_LITERAL.pattern})"
    rf"|\b({'|'.join(_V2_TO_V3)})\b", re.IGNORECASE)

# what makes a query structured rather than free text (ported:
# DRIVE_QUERY_PATTERNS, same operators, one pattern per shape)
_QUERY_SHAPES = (
    re.compile(r"\b\w+\s*(=|!=|[<>]=?)\s*['\"].*?['\"]", re.IGNORECASE),
    re.compile(r"\b\w+\s*(=|!=|>|<)\s*\d+", re.IGNORECASE),
    re.compile(r"\bcontains\b", re.IGNORECASE),
    re.compile(r"\bin\s+parents\b", re.IGNORECASE),
    re.compile(r"\bhas\s*\{", re.IGNORECASE),
    _TRASHED_CLAUSE,
    re.compile(r"\bstarred\s*=\s*(true|false)\b", re.IGNORECASE),
    re.compile(r"['\"][^'\"]+['\"]\s+in\s+parents", re.IGNORECASE),
    re.compile(r"\bfullText\s+contains\b", re.IGNORECASE),
    re.compile(r"\bname\s*(=|contains)\b", re.IGNORECASE),
    re.compile(r"\bmimeType\s*(=|!=)\b", re.IGNORECASE),
)


def escape_query_value(value: str) -> str:
    """Escape a value for a single-quoted Drive query literal."""
    return str(value).replace("\\", "\\\\").replace("'", "\\'")


def has_trashed_clause(query: str) -> bool:
    """True when the query already filters on trash state. Quoted values are
    blanked first, so a file named `trashed=false` is not mistaken for one."""
    return bool(_TRASHED_CLAUSE.search(_QUERY_LITERAL.sub("''", query)))


def normalize_v2(query: str) -> str:
    """Rewrite v2 field names outside string literals: `title contains 'x'`
    becomes `name contains 'x'`, and the value `'title'` is left alone."""
    return _V2_FIELD.sub(
        lambda m: m.group(1) or _V2_TO_V3[m.group(2).lower()], query)


def looks_structured(query: str) -> bool:
    return any(p.search(query) for p in _QUERY_SHAPES)


FILE_TYPE_MIME = {
    "folder": FOLDER_MIME, "folders": FOLDER_MIME,
    "document": DOC_MIME, "doc": DOC_MIME, "documents": DOC_MIME,
    "docs": DOC_MIME,
    "spreadsheet": SHEET_MIME, "sheet": SHEET_MIME,
    "spreadsheets": SHEET_MIME, "sheets": SHEET_MIME,
    "presentation": SLIDES_MIME, "slide": SLIDES_MIME,
    "presentations": SLIDES_MIME, "slides": SLIDES_MIME,
    "form": "application/vnd.google-apps.form",
    "forms": "application/vnd.google-apps.form",
    "drawing": "application/vnd.google-apps.drawing",
    "drawings": "application/vnd.google-apps.drawing",
    "pdf": "application/pdf", "pdfs": "application/pdf",
    "shortcut": "application/vnd.google-apps.shortcut",
    "shortcuts": "application/vnd.google-apps.shortcut",
    "script": "application/vnd.google-apps.script",
    "scripts": "application/vnd.google-apps.script",
    "site": "application/vnd.google-apps.site",
    "sites": "application/vnd.google-apps.site",
    "jam": "application/vnd.google-apps.jam",
    "jamboard": "application/vnd.google-apps.jam",
    "jamboards": "application/vnd.google-apps.jam",
}

# a raw MIME type is safe in a query only as an RFC 6838 token pair
_MIME_OK = re.compile(r"^[A-Za-z0-9!#$&^_.+-]+/[A-Za-z0-9!#$&^_.+-]+$")


def file_type_mime(file_type: str) -> str:
    """A friendly type name or a raw MIME type, as the MIME type to filter on."""
    name = str(file_type or "").strip().lower()
    if not name:
        raise DriveError("file_type was empty: give a name such as folder, "
                         "document, spreadsheet, presentation or pdf.")
    if "/" in name:
        if not _MIME_OK.match(name):
            raise DriveError(f"{file_type!r} is not a MIME type.")
        return name
    mime = FILE_TYPE_MIME.get(name)
    if not mime:
        known = ", ".join(sorted({k for k in FILE_TYPE_MIME
                                  if not k.endswith("s")}))
        raise DriveError(f"{file_type!r} is not a file type. Use one of "
                         f"{known}, or a MIME type such as application/pdf.")
    return mime


def _final_query(query: str, file_type=None, include_trashed=False) -> str:
    """The `q` a files.list call sends (ported: search_drive_files)."""
    q = str(query or "").strip()
    if not q:
        raise DriveError("drive_search needs a query: a phrase to look for, "
                         "or Drive's own operators (name contains 'tax', "
                         "mimeType = 'application/pdf', "
                         "'<folder id>' in parents).")
    final = normalize_v2(q) if looks_structured(q) \
        else f"fullText contains '{escape_query_value(q)}'"
    if not include_trashed and not has_trashed_clause(final):
        final = f"({final}) and trashed=false"
    if file_type:
        final = f"({final}) and mimeType = '{file_type_mime(file_type)}'"
    return final


def build_list_params(query: str, limit: int, *, page_token: str = "",
                      order_by: str = "") -> dict:
    """The files.list parameters (ported: build_drive_list_params). The
    corpora default matters: the API's own default skips shared drives even
    with includeItemsFromAllDrives set."""
    params = {
        "q": query,
        "pageSize": str(limit),
        "fields": ("nextPageToken, incompleteSearch, files(id, name, "
                   "mimeType, webViewLink, modifiedTime, createdTime, size, "
                   "driveId, lastModifyingUser(displayName, emailAddress))"),
        "supportsAllDrives": "true",
        "includeItemsFromAllDrives": "true",
        "corpora": "allDrives",
    }
    if page_token:
        params["pageToken"] = page_token
    if str(order_by or "").strip():
        params["orderBy"] = str(order_by).strip()
    return params


INCOMPLETE_SEARCH = (
    "(Google Drive did not search every corpus this time, so the list may be "
    "missing files from some shared drives. Narrow it - a folder id, or "
    "corpora 'user' - to reach the rest.)")


def flag_incomplete(text: str, got: dict) -> str:
    """A partial result set is never presented as a complete one."""
    if got.get("incompleteSearch"):
        return f"{text}\n{INCOMPLETE_SEARCH}"
    return text


def _line(item: dict, ctx) -> str:
    name = str(item.get("name") or "(no name)")
    mime = str(item.get("mimeType") or "unknown type")
    bits = [f'- {_when(item.get("modifiedTime"), ctx)} | "{name}" | {mime}']
    size = _size(item.get("size"))
    if size:
        bits.append(size)
    bits.append(f"id={item.get('id', '')}")
    if item.get("driveId"):
        bits.append(f"drive={item['driveId']}")
    link = str(item.get("webViewLink") or "")
    if link:
        bits.append(link)
    return " | ".join(bits)


def _limit(args, default: int = 10) -> int:
    try:
        n = int(args.get("limit") or default)
    except (TypeError, ValueError):
        n = default
    return max(1, min(n, LIST_CAP))


# ---------- tools ----------

async def drive_search(args, ctx, app=None) -> str:
    gauth.require()
    query = str(args.get("query") or "").strip()
    final = _final_query(query, args.get("file_type"),
                         bool(args.get("include_trashed")))
    limit = _limit(args)
    params = build_list_params(final, limit,
                               page_token=str(args.get("page_token") or ""),
                               order_by=str(args.get("order_by") or ""))
    got = await gauth.call("GET", API, params=params)
    items = [i for i in (got.get("files") or []) if isinstance(i, dict)]
    if not items:
        return flag_incomplete(f'no files match "{query}"', got)
    head = (f'{len(items)} file{"" if len(items) == 1 else "s"} for '
            f'"{query}":')
    out = [head] + [_line(i, ctx) for i in items]
    if got.get("nextPageToken"):
        out.append(f"more: page_token={got['nextPageToken']}")
    return flag_incomplete("\n".join(out), got)


async def drive_list(args, ctx, app=None) -> str:
    gauth.require()
    folder = str(args.get("folder_id") or "root").strip() or "root"
    query = f"'{escape_query_value(folder)}' in parents and trashed=false"
    file_type = args.get("file_type")
    if file_type:
        query = f"({query}) and mimeType = '{file_type_mime(file_type)}'"
    limit = _limit(args, 25)
    params = build_list_params(query, limit,
                               page_token=str(args.get("page_token") or ""),
                               order_by=str(args.get("order_by") or ""))
    got = await gauth.call("GET", API, params=params)
    items = [i for i in (got.get("files") or []) if isinstance(i, dict)]
    if not items:
        return flag_incomplete(f"no items in folder {folder}", got)
    head = (f'{len(items)} item{"" if len(items) == 1 else "s"} in folder '
            f'{folder}:')
    out = [head] + [_line(i, ctx) for i in items]
    if got.get("nextPageToken"):
        out.append(f"more: page_token={got['nextPageToken']}")
    return flag_incomplete("\n".join(out), got)


def _readable_name(name: str, mime: str) -> str:
    """The name docread will key on: its suffix decides the extractor, so a
    file whose name lost its suffix gets one from the MIME type."""
    base = str(name or "file")
    if os.path.splitext(base)[1].lower() in _READABLE_EXT:
        return base
    ext = {"application/pdf": ".pdf",
           "application/vnd.openxmlformats-officedocument.wordprocessingml"
           ".document": ".docx",
           "application/vnd.openxmlformats-officedocument.presentationml"
           ".presentation": ".pptx",
           "application/vnd.openxmlformats-officedocument.spreadsheetml"
           ".sheet": ".xlsx"}.get(str(mime or ""))
    return base + ext if ext else base


def _text_of(raw: bytes, mime: str, name: str) -> tuple:
    """(text, note) for a downloaded file's bytes."""
    from . import docread
    mime = str(mime or "")
    if any(mime.startswith(t) or mime == t for t in _TEXTUAL):
        return raw.decode("utf-8", errors="replace"), ""
    suffix = os.path.splitext(_readable_name(name, mime))[1].lower()
    if suffix in _READABLE_EXT and suffix not in (
            ".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".py", ".js",
            ".html", ".css", ".log", ".yaml", ".yml", ".toml", ".ini",
            ".sh", ".xml"):
        fd, path = tempfile.mkstemp(suffix=suffix, prefix="drive-")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(raw)
            return docread.extract_text(path), \
                f"(read from the {suffix} file itself)"
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
    if suffix in _READABLE_EXT:
        return raw.decode("utf-8", errors="replace"), ""
    return ("", f"[binary file: {mime or 'unknown type'}, "
                f"{len(raw)} bytes. drive_read reads text files, Google "
                "Docs, Sheets, Slides, Office files and PDFs; this one is "
                "neither.]")


def _page(text: str, offset: int) -> str:
    body = text[offset:offset + BODY_CAP]
    if len(text) > offset + BODY_CAP:
        body += (f"\n[... {len(text) - offset - BODY_CAP} more characters; "
                 f"call again with offset={offset + BODY_CAP} to read on]")
    elif offset:
        body += "\n[... end of the file]"
    return body


async def drive_read(args, ctx, app=None) -> str:
    gauth.require()
    fid = str(args.get("file_id") or "").strip()
    if not fid:
        raise DriveError("drive_read needs file_id (from drive_search or "
                         "drive_list).")
    try:
        offset = max(0, int(args.get("offset") or 0))
    except (TypeError, ValueError):
        offset = 0
    meta = await gauth.call(
        "GET", f"{API}/{_q(fid)}",
        params={"fields": "id, name, mimeType, webViewLink, modifiedTime, "
                          "size, version",
                "supportsAllDrives": "true"})
    mime = str(meta.get("mimeType") or "")
    name = str(meta.get("name") or fid)
    if mime == FOLDER_MIME:
        return (f'"{name}" is a folder, not a file. Use drive_list with '
                f"folder_id={fid} to see what is in it.")
    export = EXPORT_MIME.get(mime)
    if export:
        raw = await gauth.fetch_bytes(f"{API}/{_q(fid)}/export",
                                      params={"mimeType": export})
        text = raw.decode("utf-8", errors="replace")
        note = f"(exported from a Google file as {export})"
    else:
        raw = await gauth.fetch_bytes(
            f"{API}/{_q(fid)}",
            params={"alt": "media", "supportsAllDrives": "true"})
        text, note = _text_of(raw, mime, name)
    head = [f'File: "{name}" (id {fid}, {mime or "unknown type"}, '
            f"modified {_when(meta.get('modifiedTime'), ctx)})"]
    link = str(meta.get("webViewLink") or "")
    if link:
        head.append(f"Link: {link}")
    if note:
        head.append(note)
    body = _page(text.strip(), offset) if text.strip() \
        else "(no text in this file)"
    from . import tools as _t
    return _t.wrap_untrusted("\n".join(head) + "\n\n" + body,
                             f"drive file {fid}")


async def status() -> str:
    """One line for the doctor and for a tool that finds no credential."""
    miss = gauth.missing()
    if miss:
        return gauth.setup_hint()
    try:
        await gauth.call("GET", API, params={"pageSize": "1",
                                             "fields": "files(id)"})
    except gauth.GoogleError as e:
        return f"Google Drive is not working: {e.msg}"
    return "Drive reads work."
