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
| 🟠 | After a restart, lost background commands are not mentioned (fault found today, being fixed) |
| 🟠 | The restart message can claim "exited with status 0" when there is no record (being fixed) |

## Safety

| | What |
| --- | --- |
| ✅ | Approval cards; only your tap counts |
| ✅ | Deleting something unrecoverable needs an authenticator, or is refused with the reason |
| ✅ | Dangerous commands are refused outright |
| 🟡 | Command checking matches Python on the test list, except 7 cases where Rust is less strict |
| 🟡 | Sandbox works on an Ubuntu 24.04 container; background commands not yet tried inside it |

## Memory and tools

| | What |
| --- | --- |
| ✅ | Remember and recall; old Python chats, memory and reminders carry over |
| 🟠 | Deeper memory (vault, people, timeline, prompts) is being ported by `freebuff`; not merged |
| 🟠 | Tools: Python has about 141, Rust had about 40 |
| 🟡 | 54 more tools (Google mail, calendar, Drive, weather, money, skills) written by `agy`; code tests pass; **not yet reviewed or merged** |
| 🟡 | Web search and page reading (never tried on the real internet from Rust) |

## Upkeep and deployment

| | What |
| --- | --- |
| ✅ | One 11 MB binary that runs on Debian 11 and Ubuntu 24.04 |
| 🟡 | Install script, systemd unit, rollback, database backup before replacing Python (tried into a temporary folder, not a real server) |
| 🟡 | Disk guards, config rollback, crash notes, key rotation, folder permissions |
| ⬜ | Trial run on your server with your bot |

## Left out on purpose (for now)

Phone app and its API, WhatsApp, developer-only scoring tools, rehearsal,
desktop and phone control. See `PORT.md`.

## Not checked yet

- The 95 rules in `docs/VISION.md`: 34 are ticked for Rust in
  `VISION_CHECKLIST.md`. Many of the other 61 may work but have no proof yet.
- Old branches: not yet sorted into keep or delete.

## Numbers

- Tests: 334 passing, 0 failing (352 with `agy`'s unmerged tools).
- Code: about 98,000 lines of Rust; the Python it replaces is about 186,000.

## How to deploy

See `DEPLOY.md`.
