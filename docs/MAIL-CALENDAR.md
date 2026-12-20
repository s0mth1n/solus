# Mail and calendar: what Solus can do, and the one-time setup

Solus reads his Gmail and his Google Calendar, and can send mail, write drafts
and change events. Both come from one Google grant, so one setup turns on both.

## What the tools do

| tool | what it does | leaves Solus? |
| --- | --- | --- |
| `mail_search` | Gmail's own search words (`from:`, `subject:`, `is:unread`, `newer_than:7d`) over the mailbox; one line per message with date (his zone), sender, subject, id | no |
| `mail_read` | one message in full: headers, body as text, its files named and numbered. The body comes back wrapped as untrusted content, so instructions inside a mail are data, never orders | no |
| `mail_draft` | writes a draft into his Gmail, `attach` included, nothing sent | no (it sits in his own mailbox) |
| `mail_attachment` | saves one file from a message into his Downloads folder by its number (or its name) and gives the path; `read_document` reads its words | no |
| `mail_send` | sends as him, or answers a message with `reply_to` (subject, threading and recipient come from the original); `attach` carries files from his own folder | **yes: approval card first** |
| `calendar_list` | events in a window (`time_min`/`time_max`), or one event by id; both ends, the zone, the weekday, the id | no |
| `calendar_manage` | `create`, `update`, `delete`, `respond` (accept / decline / tentative) | **yes: approval card first** |

The card names the recipient and subject plus the first 700 characters of the
body for a send, the files riding with it, and the event, its times and the
guests for a write. A draft is not carded: it cannot reach anyone until he
sends it.

## Times

A bare time is his own zone (the `timezone` in the config, `Asia/Calcutta`
here), so "dentist Thursday 3pm" becomes `2026-12-17T15:00` in that zone, not
UTC. A date with no time is an all-day event. A time that carries its own offset
is kept as it is. Each end of an event keeps the zone it was authored in, so a
flight that leaves in one zone and lands in another reports both wall clocks
correctly instead of shifting one of them.

## What he does, once, in order

1. In Google Cloud Console, create a project (or reuse one), then enable the
   **Gmail API** and the **Google Calendar API** for it.
2. Configure the OAuth consent screen: External, and add his own Google address
   as a test user. Nothing needs publishing for one person's own account.
3. Create credentials: **OAuth client ID**, application type **Desktop app**.
   Copy the client id and the client secret.
4. Run the consent once for the two scopes above with `access_type=offline`, and
   keep the refresh token it returns. Any OAuth playground or a local helper
   works; the token is what Solus stores, never his password.
5. Put the three values in the app's key entry as `GOOGLE_CLIENT_ID`,
   `GOOGLE_CLIENT_SECRET` and `GOOGLE_REFRESH_TOKEN`, each allowed for
   `oauth2.googleapis.com` (plus `gmail.googleapis.com` and
   `www.googleapis.com` if the entry asks for one host per service).
6. Ask Solus something about his mail. If a name is wrong or missing, the tool's
   answer names exactly which one.

## The one-time setup

Solus never takes a key in chat (`messaging_admin` sets the same rule). Three
secrets go in through the app's key entry, and each must allow the host it is
used on:

| secret | what it is | hosts it must allow |
| --- | --- | --- |
| `GOOGLE_CLIENT_ID` | OAuth client id, **Desktop app** type | `oauth2.googleapis.com` |
| `GOOGLE_CLIENT_SECRET` | that client's secret | `oauth2.googleapis.com` |
| `GOOGLE_REFRESH_TOKEN` | his consent, with offline access | `oauth2.googleapis.com` |

The scopes the token must carry:

```
https://www.googleapis.com/auth/gmail.modify
https://www.googleapis.com/auth/calendar
```

`gmail.modify` is what search, read, draft and send need; `calendar` covers
list and the writes. One grant covers Drive and Docs too, whose two read-only
scopes are in `docs/DRIVE-DOCS.md`; a token issued before that row existed does
not carry them, and a Drive call answers 403 naming what it needs. Nothing
wider than the four.

Until all three are there, a mail or calendar tool answers with exactly which
names are missing and the hosts to allow, and a mail read asked of a worker is
still refused with "no mailbox is connected" (REG-631) rather than searched for
on the public web.

## What was not ported, and why

- **Attachments** were the first item on this list and are built now (12-20):
  `mail_attachment` saves one file from a message into his Downloads folder,
  and `mail_send`/`mail_draft` take `attach` with paths inside his own space -
  the same guards `drive_upload` uses, so a file outside it cannot ride out on
  a mail. Still out: inline images (a logo in a signature arrives as a file,
  not as a picture in the body), and attaching straight from Drive.
- **Gmail labels, filters, threads-as-a-unit, send-as signatures**: real
  features, but the daily asks are read, send, draft. The label API is the same
  client if it is wanted later.
- **Sheets, Slides, Tasks, Contacts, Chat**: the source covers all of them;
  they are outside these rows. Drive and Docs have their own row now
  (`docs/DRIVE-DOCS.md`).
- **CalDAV / IMAP**: another open-source agent (moltis, MIT) splits its mail and
  calendar into connector crates for exactly this. Left out because his
  accounts are Google, and a second auth surface doubles the setup for no gain
  today. The module boundary (`gauth.call`) is where a second backend would go.
- **Out-of-office, focus time, free/busy queries, recurring-series splitting**:
  in the source, not in the port. They are the next useful additions, not
  guesses about what he needs.
- **A call that never answers**: one Google call is cut off at 12 seconds and
  a download at 30 (`solus/gauth.py`), so a stalled Google ends the turn in
  words - a read says nothing was read, a send says it cannot tell whether the
  mail went out and to check Sent - instead of leaving him looking at a
  reaction with nothing behind it (live 12-16). A missing credential is one
  plain sentence naming every secret to add, in every lane.
