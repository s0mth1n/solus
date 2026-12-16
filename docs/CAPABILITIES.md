# Capabilities, with their check markers

Every line the README claims has to be backed by something in the code. This
file is that link: one row per capability, and a marker naming what backs it.
`backend/tests/test_readme.py` resolves every marker (the module imports, and
the symbol exists), and fails the README if it claims a capability id that is
not here.

A marker names a module and, optionally, a symbol in it (separated by a
colon), or a path when the thing is a file rather than Python. Only the
markers inside the table below are read.

| id | what it does | backed by |
| --- | --- | --- |
| chat | talks to him on Telegram, one process, long polling, no inbound port | `<!-- check: solus.telegram:Telegram -->` |
| memory | remembers across sessions: layered memory files plus a searchable store | `<!-- check: solus.store:Store -->` `<!-- check: solus.memfiles -->` |
| workers | runs a task in the background and reports back when it is done | `<!-- check: solus.workerd -->` |
| tools | shell, files, web reads, documents, images, voice, and a sandboxed shell | `<!-- check: solus.tools -->` `<!-- check: solus.sandbox -->` `<!-- check: solus.shellrun -->` |
| reminders | reminders and scheduled jobs, in cron form, delivered where he is | `<!-- check: solus.cron -->` |
| calendar | reads and writes his Google Calendar | `<!-- check: solus.gcal -->` |
| mail | reads and searches his Gmail | `<!-- check: solus.gmail -->` |
| drive | reads and writes Google Drive files | `<!-- check: solus.gdrive -->` |
| docs | builds and edits documents from what he asks for | `<!-- check: solus.docgen -->` |
| voice | speaks (text to speech) and listens (voice notes transcribed) | `<!-- check: solus.tts -->` `<!-- check: solus.asr -->` |
| browser | drives a real browser for sites with no API | `<!-- check: solus.browser -->` |
| research | multi-step research with sources | `<!-- check: solus.research -->` |
| app | a local API and a phone app talk to the same process | `<!-- check: solus.appapi:AppAPI -->` |
| providers | free model providers first, with failover and cooldowns | `<!-- check: solus.offline -->` |
| mcp | connects MCP servers as tools | `<!-- check: solus.mcp:McpManager -->` |
| health | a health check that tells the truth about process, store, channel, providers | `<!-- check: solus.watch:Watcher -->` |
| budget | every store that grows has a bound and a rollup | `<!-- check: solus.budget:enforce -->` |
| migrations | a schema version, numbered migrations, one way back | `<!-- check: solus.migrations:apply -->` |
| releases | a version number, a build hash, and a changelog written for him | `<!-- check: solus.releases:version -->` |
| heartbeat | a quiet periodic self-review, only when there is something to say | `<!-- check: solus.heartbeat:Heartbeat -->` |
| doctor | a self-check with the repairs that cannot lose data | `<!-- check: solus.doctor:doctor -->` |
| install | one command from a fresh VPS, with upgrade, rollback and uninstall | `<!-- check: file:deploy/install.sh -->` |

## What is not claimed

These are deliberately absent from the README's capability list because they
are not there yet, and a marker cannot be written for them:

- multi-tenant. One agent, one owner, one data dir. There is no account
  model, no per-user isolation, and the app API trusts its loopback caller.
- a hosted service. Nothing here signs up, hosts or bills for anything.
- a phone-first install. The Android tree is kept for reference, not shipped.
- any provider that costs money by default. Keys for paid providers work,
  but the default chain is the free tiers, and a paid key is his choice.
