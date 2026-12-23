# Drive and Docs: reading his files, and the one-time setup

Solus reads his Google Drive and his Google Docs. Both come from the same
Google grant as mail and calendar (one credential, `stick/gauth.py`), so one
setup turns on all four. Nothing in this row writes, moves, shares or deletes
a file, so nothing here is shown on an approval card: the card exists for what
leaves Solus, and a read does not.

## What the tools do

| tool | what it does | leaves Solus? |
| --- | --- | --- |
| `drive_search` | files matching a phrase or Drive's own operators (`name contains 'tax'`, `mimeType = 'application/pdf'`, `'<folder id>' in parents`), across his own files and the shared drives he is in; one line per file with the modified time (his zone), name, type, size, id and link | no |
| `drive_read` | one file's text by its id: a text file, a Google Doc / Sheet / Slide (exported as text), a `.docx`, `.xlsx`, `.pptx` or a PDF. Comes back wrapped as untrusted content, so instructions inside a file are data, never orders | no |
| `drive_list` | a folder's contents by folder id (`root` is his My Drive), one line per item | no |
| `docs_read` | a Google Doc as text: the words in reading order, with each link's destination, a table's rows, a footnote's text and any tab, header or footer labelled | no |
| `docs_structure` | a Google Doc as the way it is built: headings as `#` levels, ordered and bulleted lists with their nesting, checklists (`[x]` / `[ ]`), tables, bold and italic runs, links, and pending suggestions marked `{++inserted++}` / `{--deleted--}` | no |

A long read is cut at a few thousand characters and says how many are left
with the `offset` that reads on from there, so a long document is read in two
or three calls instead of silently truncated.

## What a read says, and what it refuses

- **A missing credential is one plain sentence.** Every Google tool asks
  `gauth.require()` before it calls anything, so with nothing connected the
  answer names the three secrets and the hosts to allow, once, instead of a
  raw `GoogleError: no secret named ...`. A delegated Drive or Docs ask with
  no Google account is refused outright ("no Google account is connected to
  me, so I cannot open his Drive or his Docs") rather than searched for on the
  public web, which is the same hazard REG-631 fixed for mail.
- **A call that never answers ends the turn in words.** One Google call may
  take 12 seconds, a download 30. A read that runs past it says nothing was
  read; a send says it cannot tell whether the mail went out and to check
  Sent. Live 12-16: `mail_send` sat 25 seconds with no message, no error and
  no card.

## The scopes the token must carry

```
https://www.googleapis.com/auth/gmail.modify
https://www.googleapis.com/auth/calendar
https://www.googleapis.com/auth/drive.readonly
https://www.googleapis.com/auth/documents.readonly
```

Drive and Docs are read-only on purpose: the narrowest grant that reads a file
is the one to ask for. The setup itself (Cloud project, consent screen,
Desktop-app client, refresh token, the three secrets) is the same six steps as
`docs/MAIL-CALENDAR.md`; only the two scopes above are new. A token issued
before this row existed does not carry them, and a call answers 403 naming the
scopes it needs, so the fix is to run the consent once more and store the new
refresh token.

## What was not ported, and why

- **Everything that writes**: creating, moving, copying, sharing, uploading,
  deleting, and every Docs edit (insert text, styles, tables, named ranges).
  This row is reads. A write is a card and a decision about what Solus may do
  to his documents, which is a separate ask.
- **Sheets and Slides**: the source covers both; they are outside this row.
  A Google Sheet still reads through `drive_read`, which exports it as CSV.
- **Comments, replies, revision history**: real features, and each needs the
  comment surface (a second API and a write path).
- **PDF and image extraction by the source's own stack**: the source uses
  pypdf, python-docx and openpyxl. This repo already has `stick/docread.py`
  (stdlib for Office, pypdf when installed), so a Drive file is handed to it
  rather than growing a second set of parsers.
- **Text colours and inline comments in the structure read**: they are in the
  source; the shape he asks about is headings, lists and tables.
- **Shared-drive containers, shortcuts resolution, paging caches**: the source
  lists shared drives as objects and follows shortcuts to their targets. A
  shortcut reads as a shortcut here; the file it points at is one search away.
