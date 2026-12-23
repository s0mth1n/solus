# What Solus can do

What it is supposed to be, and the rules every capability here follows, are in [VISION.md](VISION.md).

Everything Solus can do on main, one line each, grouped. Each line names the
code behind it, and the tests keep that honest:

- `backend/tests/test_readme.py` resolves every `check:` marker in the tables
  (the module imports, and the symbol is there), and fails the README if it
  claims a capability id that is not declared here.
- `backend/tests/test_capabilities_doc.py` fails when a module lands in
  `backend/stick/` that is neither named in a table nor listed under
  [Internal modules](#internal-modules). A new feature has to get a line.
- `backend/scripts/docs-check.sh` checks every `claim:` marker: a line that
  says a feature is off by default is checked against the config default.

A marker names a module and, optionally, a symbol in it (separated by a
colon), or a path when the thing is a file rather than Python. Only markers
inside table rows are read. "Off by default" means it ships off and he turns
it on in the config; the key is named.

## Talking to it

| id | what it does | backed by |
| --- | --- | --- |
| chat | talks to him on Telegram, one process, long polling, no inbound port | `<!-- check: solus.telegram:Telegram -->` |
| app | a local API and a phone app talk to the same process; off by default (`app_api`) <!--claim: cap_app_off \| config=app_api=False --> | `<!-- check: solus.appapi:AppAPI -->` |
| android | Android app: chat with the reply shown as it is written, approval cards, alarms, keep-alive, and it can host the agent on the phone | `<!-- check: file:android/app -->` `<!-- check: solus.embed -->` |
| app-mirror | everything sent on Telegram also lands in the app's event stream | `<!-- check: solus.mirror -->` |
| whatsapp | WhatsApp Cloud API as a second channel; off by default (`whatsapp.enabled`) <!--claim: cap_whatsapp_off \| config=whatsapp_on=False --> | `<!-- check: solus.whatsapp -->` `<!-- check: solus.waonboard -->` |
| userbot | sends from his own Telegram account; off by default (`userbot.enabled`) <!--claim: cap_userbot_off \| config=userbot_on=False --> | `<!-- check: solus.userbot -->` |
| groups | sits in a group chat, off per group until he turns it on | `<!-- check: solus.groups -->` |
| pairing | a stranger gets a one-time code he approves; Telegram setup from the app | `<!-- check: solus.pairing -->` `<!-- check: solus.onboarding -->` |
| first-run | a fresh box asks in chat for what it cannot infer | `<!-- check: solus.firstrun -->` |
| voice | speaks (text to speech) and listens (voice notes transcribed) | `<!-- check: solus.tts -->` `<!-- check: solus.asr -->` |
| hinglish | Devanagari speech turned into the Latin script he writes in | `<!-- check: solus.translit -->` |
| reactions | reacts the way he does, from his real reaction history | `<!-- check: solus.reacts -->` |
| reply-shape | long replies split where they still read; plain text where markdown is not shown | `<!-- check: solus.msgshape -->` |
| reply-style | no praise openers, no emoji unless he used one, his formatting rules, in code | `<!-- check: solus.style -->` `<!-- check: solus.outgoing -->` |
| send-to-others | messages someone else only after he sees the exact words and taps | `<!-- check: solus.outbound -->` `<!-- check: solus.channels -->` |
| webhooks | one authenticated POST /hook that runs a job; a burst of deliveries for one name becomes one turn, and an MCP server's events can arrive on the same path (off by default) | `<!-- check: solus.hook -->` `<!-- check: solus.hooks -->` `<!-- check: solus.hook_coalesce:Coalescer -->` `<!-- check: solus.hook_mcp_events -->` |
| plain words | nothing in a chat is a command: a message starting with "/" is read as the words after it, and every former job answers from what he says (a readout, a card, or a matcher for stop and pause). Telegram keeps two, /start and /help, and no other surface has any | `<!-- check: solus.agent:_plain_from_slash -->` `<!-- check: file:backend/tests/test_no_commands.py -->` |
| why | "why did you say that" answered from the record, not the transcript | `<!-- check: solus.why -->` `<!-- check: solus.receipts -->` |
| retry | saying "retry" replays a turn that was dropped, and the agent offers the last ask again when it is safe to | `<!-- check: solus.retrycmd -->` |

## Memory

| id | what it does | backed by |
| --- | --- | --- |
| memory | remembers across sessions: layered memory files plus a searchable store; recall finds a fact he typed differently, and a reworded repeat stays one fact; after a turn, a second look may keep one tentative memory of what the turn taught | `<!-- check: solus.store:Store -->` `<!-- check: solus.memfiles -->` `<!-- check: solus.turnreview:review -->` |
| vault | one markdown page per person, place or thing, which he can read | `<!-- check: solus.vault -->` |
| people | who people are to him and what he owes them; a weekly owed-threads review | `<!-- check: solus.people -->` `<!-- check: solus.threads -->` |
| fact-history | what a fact says now and what it used to say | `<!-- check: solus.facthistory -->` |
| fact-age | facts that go stale are said as old, and he is asked once to refresh them | `<!-- check: solus.decay -->` `<!-- check: solus.refresh -->` |
| provenance | where each fact came from, in a few words | `<!-- check: solus.provenance -->` |
| timeline | "what did you learn last month", in his words, with day folds that keep their sources | `<!-- check: solus.timeline -->` `<!-- check: solus.periods -->` |
| export | everything it holds about him in one readable file | `<!-- check: solus.export -->` |
| dream | nightly memory upkeep: proposes durable facts, drops stale ones | `<!-- check: solus.dream -->` |
| long-chat | one endless chat: rolling summary and mid-loop compaction for small windows | `<!-- check: solus.summ -->` `<!-- check: solus.compact -->` |
| history-search | searches and reopens past conversation | `<!-- check: solus.tools:_history_search -->` |
| chat-import | imports a WhatsApp export as tentative facts, resumable | `<!-- check: solus.waimport -->` |
| semantic-recall | optional local embeddings for recall by meaning | `<!-- check: solus.embedding -->` |
| wal-recovery | recovers facts from a parked SQLite WAL without touching the live file | `<!-- check: solus.walimport -->` `<!-- check: solus.walcompare -->` |
| context-files | the files that go into every prompt are scanned before they do: his own SOUL.md is warned about and loaded, text that ships with the product is refused when it carries an injection pattern | `<!-- check: solus.contextfiles:vet -->` |

## Work and tasks

| id | what it does | backed by |
| --- | --- | --- |
| workers | runs a task in the background and reports back when it is done | `<!-- check: solus.workerd -->` |
| background-commands | a long command runs detached and survives the turn; a dead one is said | `<!-- check: solus.bgjob -->` `<!-- check: solus.procs -->` |
| board | task board and todo list: running, queued, done, stopped | `<!-- check: solus.kanban -->` |
| goals | standing goals, worked on a little each heartbeat | `<!-- check: solus.goals -->` |
| recipes | a multi-step job taught once and run by name | `<!-- check: solus.recipes -->` |
| plans | step tracking and repeat detection inside a long tool loop | `<!-- check: solus.plan -->` |
| resume | a killed worker resumes from a checked checkpoint | `<!-- check: solus.checkpoint -->` |
| verify | a worker's "done" is checked against what the run actually did | `<!-- check: solus.verify -->` |
| worktrees | a worker gets its own git checkout | `<!-- check: solus.worktree -->` |
| skills | learned skills: drafts from finished tasks, a hub, URL import, lint, an undo ledger | `<!-- check: solus.curator -->` `<!-- check: solus.skillhub -->` `<!-- check: solus.skillimport -->` `<!-- check: solus.skilllint -->` `<!-- check: solus.skillledger -->` `<!-- check: solus.skillprovenance -->` |
| plugins | owner-installed plugins; nothing loads unless named in `plugins.enabled` | `<!-- check: solus.plugins -->` |
| tool-search | finds a tool the turn was not offered | `<!-- check: solus.toolsearch -->` |

## Shell, code and files

| id | what it does | backed by |
| --- | --- | --- |
| tools | shell, files, web reads, documents, images, voice, and a sandboxed shell | `<!-- check: solus.tools -->` `<!-- check: solus.sandbox -->` `<!-- check: solus.shellrun -->` |
| confinement | bubblewrap, then landlock, then firejail, then a refusal list when nothing confines | `<!-- check: solus.confinement -->` `<!-- check: solus.landlock -->` `<!-- check: solus.unconfined -->` |
| code-exec | runs a snippet inside the same sandbox | `<!-- check: solus.codeexec -->` |
| wasm-tools | a tool as a sandboxed WebAssembly module | `<!-- check: solus.wasm -->` |
| explain | says what a pasted command would do, step by step, without running it | `<!-- check: solus.explain -->` `<!-- check: solus.effect -->` |
| command-history | what was run, what was refused, and a way to repeat one | `<!-- check: solus.cmdhist -->` |
| file-search | finds a phrase across his files, and maps a project tree in one call | `<!-- check: solus.filefind -->` `<!-- check: solus.projindex -->` |
| code-edit | region-checked edits, multi-file all-or-none changes, patches he applies himself | `<!-- check: solus.codepatch -->` `<!-- check: solus.editset -->` `<!-- check: solus.patchfile -->` |
| script-check | a script he asks for is run before it is handed over | `<!-- check: solus.codecheck -->` |
| code-review | ranked review of a file or a diff, one-finding fixes, a fix branch, a pre-push hook | `<!-- check: solus.review -->` `<!-- check: solus.diffreview -->` `<!-- check: solus.reviewfix -->` `<!-- check: solus.fixbatch -->` `<!-- check: solus.prepush -->` |
| repo-hygiene | dead code and duplicate helpers, and a gate on what a change adds | `<!-- check: solus.hygiene -->` `<!-- check: solus.hygienegate -->` |
| conventions | checks a repo's written rules, or derives a conventions file from the code | `<!-- check: solus.conventions -->` `<!-- check: solus.conventionsfile -->` `<!-- check: solus.repo -->` |
| file-undo | keeps the copy of a file from before a tool overwrote it, and lists or undoes every file one task changed | `<!-- check: solus.checkpoints -->` `<!-- check: solus.tools:_task_changes -->` |
| file-links | a short-lived link for a file too big for the channel | `<!-- check: solus.filelinks -->` |
| downloads | a file the browser finishes on its own still reaches him | `<!-- check: solus.downloads -->` |

## Web

| id | what it does | backed by |
| --- | --- | --- |
| web-search | keyless web search chain, no account or API key | `<!-- check: solus.search -->` |
| web-read | reads a page's article, not its chrome | `<!-- check: solus.webread -->` |
| research | multi-step research with sources | `<!-- check: solus.research -->` |
| sources | answers from pages end with the pages they came from | `<!-- check: solus.sources -->` |
| browser | drives a real browser for sites with no API; off by default (`browser_enabled`) <!--claim: cap_browser_off \| config=browser_enabled=False --> | `<!-- check: solus.browser -->` `<!-- check: solus.browser_ax -->` `<!-- check: solus.browser_ops -->` |
| page-values | flight times and fares parsed by the tool, never written by the model | `<!-- check: solus.pageparse -->` |
| watches | watches a page or topic, ignores clocks and counters, can watch one part or a rule like "drops below 2000", and names what changed | `<!-- check: solus.tools:_watch_add -->` `<!-- check: solus.pagewatch -->` |
| net-policy | domain allow and deny lists for everything it fetches | `<!-- check: solus.netpolicy -->` |
| world-facts | weather, unit conversion and date arithmetic without a model | `<!-- check: solus.world -->` `<!-- check: solus.dates -->` |

## Documents and photos

| id | what it does | backed by |
| --- | --- | --- |
| docs | builds and edits documents from what he asks for | `<!-- check: solus.docgen -->` |
| doc-read | reads PDFs and Office files he sends, parsed outside the agent's process | `<!-- check: solus.docread -->` `<!-- check: solus.untrusted -->` |
| doc-answer | answers about his files with the file and page for every sentence | `<!-- check: solus.docindex -->` `<!-- check: solus.docanswer -->` `<!-- check: solus.index -->` |
| doc-edit | edits an existing document and never leaves it half-written | `<!-- check: solus.docedit -->` |
| office-files | writes .xlsx and .pptx, and PDFs rendered from rows it holds | `<!-- check: solus.sheetwrite -->` `<!-- check: solus.slidewrite -->` `<!-- check: solus.rows -->` |
| photos | reads photos he sends and keeps them for a second look | `<!-- check: solus.vision -->` `<!-- check: solus.photocache -->` |
| photo-to-file | photos of pages become one PDF, or an editable document | `<!-- check: solus.photo_pdf -->` `<!-- check: solus.photo_doc -->` |
| receipts | reads the numbers off a receipt or bill, and builds an expense sheet | `<!-- check: solus.receipt -->` `<!-- check: solus.tools:_expense_sheet -->` |
| images | generates an image from a description, from a keyless provider | `<!-- check: solus.tools:_image_generate -->` |

## His accounts and devices

| id | what it does | backed by |
| --- | --- | --- |
| calendar | reads and writes his Google Calendar | `<!-- check: solus.gcal -->` |
| mail | searches, reads, drafts and sends his Gmail | `<!-- check: solus.gmail -->` |
| imap-mail | any mailbox over IMAP and SMTP: search, read, send | `<!-- check: solus.mail -->` |
| drive | reads and writes Google Drive files | `<!-- check: solus.gdrive -->` |
| google-docs | reads a Google Doc's text and structure; creates Sheets that read back | `<!-- check: solus.gdocs -->` `<!-- check: solus.gsheets -->` `<!-- check: solus.gauth -->` |
| smart-home | lights, plugs and sensors through a Home Assistant style API; off until `home.base_url` is set | `<!-- check: solus.home -->` |
| phone | phone tools over ARC MCP or the app socket; off by default (`phone_enabled`) <!--claim: cap_phone_off \| config=phone_enabled=False --> | `<!-- check: solus.phone -->` |
| mcp | connects MCP servers as tools, with OAuth through the official SDK | `<!-- check: solus.mcp:McpManager -->` `<!-- check: solus.mcp_sdk -->` `<!-- check: solus.mcp_auth -->` |
| mcp-server | offers a few of his tools to another MCP client; off by default (`mcp_server`) <!--claim: cap_mcp_server_off \| config=mcp_server=False --> | `<!-- check: solus.mcp_server -->` |
| a2a | takes requests from pinned peer agents; off by default (`a2a.enabled`) <!--claim: cap_a2a_off \| config=a2a_enabled=False --> | `<!-- check: solus.a2a -->` |

## Schedules and speaking first

| id | what it does | backed by |
| --- | --- | --- |
| reminders | reminders and scheduled jobs, in cron form, delivered where he is | `<!-- check: solus.cron -->` |
| quiet-hours | nothing wakes him at a bad hour unless it cannot wait | `<!-- check: solus.quiet -->` |
| heartbeat | a quiet periodic self-review, only when there is something to say | `<!-- check: solus.heartbeat:Heartbeat -->` |
| brief | one short daily brief built from real rows, which he can turn off | `<!-- check: solus.brief -->` |
| clock-skew | a jumped or wrong clock does not misfire schedules | `<!-- check: solus.clockskew -->` |
| incidents | open schedule incidents shown where he will see them | `<!-- check: solus.incidents -->` |
| back-online | after downtime, one line on how long and what came due | `<!-- check: solus.backonline -->` |

## Models and cost

| id | what it does | backed by |
| --- | --- | --- |
| providers | free model providers first, with failover and cooldowns | `<!-- check: solus.offline -->` `<!-- check: solus.llm -->` |
| offline | answers what local state can answer when every provider is down | `<!-- check: solus.offline -->` |
| key-pool | several keys per provider, tracked as one pool | `<!-- check: solus.keys -->` `<!-- check: solus.providerenv -->` |
| key-gateway | one process owns the keys for every instance; off by default (`gateway_enabled`) <!--claim: cap_gateway_off \| config=gateway_enabled=False --> | `<!-- check: solus.gateway -->` |
| usage | tokens and cost per day, provider and task, with a daily cap | `<!-- check: solus.usage -->` `<!-- check: solus.pricing -->` `<!-- check: solus.rollup -->` |
| model-caps | probes which models take images; fits the prompt to the model's window | `<!-- check: solus.modelcaps -->` `<!-- check: solus.sysprompt -->` `<!-- check: solus.windowcheck -->` |
| native-apis | Anthropic and Gemini native APIs; off by default (`anthropic_native`, `gemini_native`) <!--claim: cap_anthropic_off \| config=anthropic_native=False --> <!--claim: cap_gemini_off \| config=gemini_native=False --> | `<!-- check: solus.llm -->` |
| telemetry | OTLP traces to his collector; off unless `telemetry.otlp_endpoint` is set | `<!-- check: solus.telemetry -->` |

## Safety

| id | what it does | backed by |
| --- | --- | --- |
| approvals | risk tiers with an approval card; hidden content in a command is shown on the card, and shell calls inside `python -c` style code are scored too | `<!-- check: solus.risk -->` `<!-- check: solus.carddisplay -->` `<!-- check: solus.shellgate -->` `<!-- check: solus.shellmask -->` |
| consent-links | one-time approval and secret-entry links outside the chat | `<!-- check: solus.consent -->` |
| second-factor | a second factor for actions that cannot be taken back | `<!-- check: solus.secondfactor -->` |
| secrets | model-blind secrets: the model sees a name, the value is swapped in per host; a fill on a site the item is not saved for sends him a one-time allow-once / always-allow link (revocable) and types nothing until he taps; a password it generates or changes is saved straight into the store and shown to him once on a one-time link | `<!-- check: solus.secrets -->` `<!-- check: solus.secretpaths -->` `<!-- check: solus.vaultgate -->` |
| redaction | scrubs secrets from what reaches the model and the logs, and audits stores for them | `<!-- check: solus.redact -->` `<!-- check: solus.audit -->` |
| protected-paths | paths no tool may touch, and files a worker must not write | `<!-- check: solus.deny -->` `<!-- check: solus.protect -->` |
| egress | outbound calls checked for credentials and allowed destinations | `<!-- check: solus.egress -->` |
| injection-guard | injected instructions in pages, mail, documents and forwarded messages are flagged, also when disguised or encoded | `<!-- check: solus.threatscan -->` |
| leak-guard | a tool call written as prose is never sent; internal ids are never shown | `<!-- check: solus.leakguard -->` `<!-- check: solus.visible -->` |
| private-files | everything it writes for him is readable only by him | `<!-- check: solus.privatefs -->` `<!-- check: solus.modes -->` |
| approval-suggestions | proposes a standing approval from the cards he already approved, in a sentence he can act on; it never grants one, a denied card never counts, and a key he already granted is left out | `<!-- check: solus.approvals_suggest -->` |

## Running the box

| id | what it does | backed by |
| --- | --- | --- |
| install | one command from a fresh VPS, with upgrade, rollback and uninstall | `<!-- check: file:deploy/install.sh -->` |
| install-proof | the install proves the chat path works; a smoke test and a full deploy rehearsal | `<!-- check: solus.installcheck -->` `<!-- check: solus.smoke -->` `<!-- check: solus.rehearsal -->` |
| update | an update asked for in plain words, behind a card; upgrades that roll back if they go wrong | `<!-- check: solus.update -->` `<!-- check: solus.upgrade -->` |
| releases | a version number, a build hash, and a changelog written for him | `<!-- check: solus.releases:version -->` `<!-- check: solus.buildinfo -->` |
| doctor | a self-check with the repairs that cannot lose data | `<!-- check: solus.doctor:doctor -->` |
| health | a health check that tells the truth about process, store, channel, providers | `<!-- check: solus.watch:Watcher -->` `<!-- check: solus.health -->` |
| box-report | one screen: is the box fine, and where is it not | `<!-- check: solus.boxreport -->` |
| budget | every store that grows has a bound and a rollup | `<!-- check: solus.budget:enforce -->` |
| disk | says what is filling the disk; a full disk never half-writes | `<!-- check: solus.diskguard -->` `<!-- check: solus.diskfull -->` |
| memory-pressure | stops taking work before the kernel kills it | `<!-- check: solus.mempressure -->` |
| backups | weekly backups that are restore-tested; ask what backups there are, and say which one to put back | `<!-- check: solus.backupcheck -->` |
| migrations | a schema version, numbered migrations, one way back | `<!-- check: solus.migrations:apply -->` |
| config-safety | a bad config edit rolls back to the last good one; changes from chat land in the file | `<!-- check: solus.configguard -->` `<!-- check: solus.generations -->` `<!-- check: solus.settings -->` |
| crash-notes | why the last process died, said at the next boot | `<!-- check: solus.crashnote -->` `<!-- check: solus.unitrecord -->` |
| loops | every background loop supervised, and a run that ends silently is caught, including a background task nobody awaited, whose failure is named to the thing that started it | `<!-- check: solus.loops -->` `<!-- check: solus.silence -->` `<!-- check: solus.bgtasks -->` |
| score | the project's parity score from the board, on request | `<!-- check: solus.scoreboard -->` `<!-- check: solus.scoreline -->` |
| soak | drives the app on fakes for a long run and measures what grows, so a leak shows up here and not on his box after weeks | `<!-- check: solus.soak -->` |

## Internal modules

Plumbing that backs the lines above rather than being a capability of its own.
The coverage test reads this list; a module goes here only if it adds nothing
he could ask for.

`__init__` `__main__` `atomicwrite` `config` `crashdump` `deadmark` `dirlock`
`elide`
`envcheck` `figures` `ftsquery` `lookup` `lookup_asks` `lookup_devset`
`lookup_exam` `lookup_metrics` `mcpshape` `messaging` `prompts`
`runningbuild` `runstate` `shellheredoc` `shelllex` `shellquotes`
`gitrun` `shellresolve` `shellshape` `unreadable` `words`

## What is not claimed

These are deliberately absent because they are not there yet, and a marker
cannot be written for them:

- multi-tenant. One agent, one owner, one data dir. There is no account
  model, no per-user isolation, and the app API trusts its loopback caller.
- a hosted service. Nothing here signs up, hosts or bills for anything.
- a store release of the phone app. It is built from source
  ([docs/ANDROID-BUILD.md](ANDROID-BUILD.md)).
- any provider that costs money by default. Keys for paid providers work,
  but the default chain is the free tiers, and a paid key is his choice.
