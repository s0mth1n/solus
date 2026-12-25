# Stick in Rust: what is done

Last updated: 26 Dec 2026. Branch `work/rust`. Nothing has been pushed.

**Read this first:** nothing here has run against real Telegram, a real model,
or a real server. "Works" below means it passed against a fake Telegram and a
fake model on this computer. Nothing is called perfect.

| Mark | Meaning |
| --- | --- |
| ✅ | Works, checked end to end with the fake Telegram and fake model |
| 🟡 | Built, checked only by code tests |
| 🟠 | Partly done, or has a known fault |
| ⬜ | Not done |

## Chatting on Telegram

| | What |
| --- | --- |
| ✅ | Replies to you; strangers are ignored |
| ✅ | Long replies are split to fit Telegram |
| ✅ | "typing…" while an answer is being written |
| ✅ | Emoji reactions (❤ thanks, 👀 work started, 💯 done, 😢 failed) |
| ✅ | "stop" acts at once, even while a command is running |
| ✅ | Messages are read while a turn runs; yours are answered in order |
| ✅ | Forwarded messages are labelled as someone else's words |
| ✅ | You hear something when the model is down, and get told when it is back |
| 🟠 | A second question waits until the first is answered (Python answers both at once) |

## Files, pictures, voice

| | What |
| --- | --- |
| ✅ | Files you send are saved and their text reaches the model |
| ✅ | A hostile file name cannot leave the inbox folder |
| ✅ | Pictures reach a model marked `vision: true`, with metadata removed |
| ✅ | PDF, spreadsheet and slides are made and sent to you |
| 🟡 | Voice notes are transcribed (never tried with a real speech service) |
| 🟡 | Spoken replies (never tried with a real speech service) |

## Jobs, commands, reminders

| | What |
| --- | --- |
| ✅ | Background jobs: start, list, stop, result delivered |
| ✅ | A job that fails is reported as failed |
| ✅ | Background commands: start, status, list, stop, told when done |
| ✅ | Reminders fire; memory survives a restart |
| ✅ | A hard kill recovers; a second copy refuses to start |
| ✅ | After a restart you are told which background commands were lost |
| 🟡 | The restart message no longer claims an exit status it has no record of |

## Safety

| | What |
| --- | --- |
| ✅ | Approval cards; only your tap counts |
| ✅ | Deleting something unrecoverable needs an authenticator, or is refused with the reason |
| ✅ | Dangerous commands are refused outright |
| 🟡 | Test commands given to the code tools run in the shell sandbox with its checks (until 26 Dec they ran unchecked, with your keys visible) |
| 🟡 | Command checking matches Python on the test list, except 7 cases where Rust is less strict |
| 🟡 | Sandbox works on an Ubuntu 24.04 container; background commands not yet tried inside it |

## Memory

| | What |
| --- | --- |
| ✅ | Facts are saved from plain chat, without asking (this was switched off until today) |
| ✅ | A newer fact retires the older one ("I moved to Pune") |
| ✅ | Each message gets your standing rules, kept-for-good facts and the facts that match it (before: only the 12 newest) |
| ✅ | Conversation older than 60 messages is kept as a running summary |
| ✅ | Recall answers 21 of 21 on the old Python recall test, with nothing invented |
| ✅ | Old Python chats, memory and reminders carry over |
| ⬜ | Search by meaning: a question sharing no word with the fact can still miss |
| ⬜ | Nightly tidy-up of memory (merging, cleaning) |
| 🟠 | A correction like "no wait, 7pm not 6" relies on the model (Python handles it in code) |
| 🟠 | Vault, people, timeline: being ported by `freebuff`; not merged |

How well facts are picked out of a message depends on the model, and no real
model has been tried. The recall test is small (21 questions, invented).

## Tools

| | What |
| --- | --- |
| 🟡 | 54 more tools merged (Google mail, calendar, Drive, weather, money, skills), written by `agy`; code tests pass |
| ✅ | Turning something on asks first, including when "undo" would turn it back on |
| 🟡 | Those 54 were reviewed for approvals and command running, not line by line |
| 🟠 | Every message sends all 74 front tools to the model (about 31,000 characters); free models may struggle. Python loads them in groups |
| 🟠 | Google tools have never run against a real account |
| 🟡 | Web search and page reading (never tried on the real internet from Rust) |

## Upkeep and deployment

| | What |
| --- | --- |
| ✅ | One 11 MB binary that runs on Debian 11 and Ubuntu 24.04 |
| 🟡 | Install script, systemd unit, rollback, database backup before replacing Python (tried into a temporary folder, not a real server) |
| 🟡 | Disk guards, config rollback, crash notes, key rotation, folder permissions |
| ⬜ | Trial run on your server with your bot |

## The name

The old name is gone from the files. An install made under the old name is no
longer upgraded by itself: its folders, database and settings would have to be
renamed by hand first. Git history and old branches still carry the old name.

## Left out on purpose (for now)

Phone app and its API, WhatsApp, developer-only scoring tools, rehearsal,
desktop and phone control. See `PORT.md`.

## Not checked yet

- The 95 rules in `docs/VISION.md`: 34 are ticked for Rust in
  `VISION_CHECKLIST.md`. Many of the other 61 may work but have no proof yet.
- Old branches: not yet sorted into keep or delete.

## Numbers

- Tests: 363 passing, 0 failing.
- Code: about 98,000 lines of Rust; the Python it replaces is about 186,000.

## How to deploy

See `DEPLOY.md`.
