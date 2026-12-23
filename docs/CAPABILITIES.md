# What Stick can do

What it is supposed to be, and the rules every capability here follows, are in [VISION.md](VISION.md).

Everything Stick can do on main, one line each, grouped. Each line names the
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
| chat | talks to him on Telegram, one process, long polling, no inbound port | `<!-- check: stick.telegram:Telegram -->` |
| app | a local API and a phone app talk to the same process; off by default (`app_api`) <!--claim: cap_app_off \| config=app_api=False --> | `<!-- check: stick.appapi:AppAPI -->` |
| android | Android app: chat with the reply shown as it is written, approval cards, alarms, keep-alive, and it can host the agent on the phone | `<!-- check: file:android/app -->` `<!-- check: stick.embed -->` |
| app-mirror | everything sent on Telegram also lands in the app's event stream | `<!-- check: stick.mirror -->` |
| whatsapp | WhatsApp Cloud API as a second channel; off by default (`whatsapp.enabled`) <!--claim: cap_whatsapp_off \| config=whatsapp_on=False --> | `<!-- check: stick.whatsapp -->` `<!-- check: stick.waonboard -->` |
| userbot | sends from his own Telegram account; off by default (`userbot.enabled`) <!--claim: cap_userbot_off \| config=userbot_on=False --> | `<!-- check: stick.userbot -->` |
| groups | sits in a group chat, off per group until he turns it on | `<!-- check: stick.groups -->` |
| pairing | a stranger gets a one-time code he approves; Telegram setup from the app | `<!-- check: stick.pairing -->` `<!-- check: stick.onboarding -->` |
| first-run | a fresh box asks in chat for what it cannot infer | `<!-- check: stick.firstrun -->` |
| voice | speaks (text to speech) and listens (voice notes transcribed) | `<!-- check: stick.tts -->` `<!-- check: stick.asr -->` |
| hinglish | Devanagari speech turned into the Latin script he writes in | `<!-- check: stick.translit -->` |
| reactions | reacts the way he does, from his real reaction history | `<!-- check: stick.reacts -->` |
| reply-shape | long replies split where they still read; plain text where markdown is not shown | `<!-- check: stick.msgshape -->` |
| reply-style | no praise openers, no emoji unless he used one, his formatting rules, in code | `<!-- check: stick.style -->` `<!-- check: stick.outgoing -->` |
| send-to-others | messages someone else only after he sees the exact words and taps | `<!-- check: stick.outbound -->` `<!-- check: stick.channels -->` |
| webhooks | one authenticated POST /hook that runs a job; a burst of deliveries for one name becomes one turn, and an MCP server's events can arrive on the same path (off by default) | `<!-- check: stick.hook -->` `<!-- check: stick.hooks -->` `<!-- check: stick.hook_coalesce:Coalescer -->` `<!-- check: stick.hook_mcp_events -->` |
| plain words | nothing in a chat is a command: a message starting with "/" is read as the words after it, and every former job answers from what he says (a readout, a card, or a matcher for stop and pause). Telegram keeps two, /start and /help, and no other surface has any | `<!-- check: stick.agent:_plain_from_slash -->` `<!-- check: file:backend/tests/test_no_commands.py -->` |
| why | "why did you say that" answered from the record, not the transcript | `<!-- check: stick.why -->` `<!-- check: stick.receipts -->` |
| retry | saying "retry" replays a turn that was dropped, and the agent offers the last ask again when it is safe to | `<!-- check: stick.retrycmd -->` |

## Memory

| id | what it does | backed by |
| --- | --- | --- |
| memory | remembers across sessions: layered memory files plus a searchable store; recall finds a fact he typed differently, and a reworded repeat stays one fact; after a turn, a second look may keep one tentative memory of what the turn taught | `<!-- check: stick.store:Store -->` `<!-- check: stick.memfiles -->` `<!-- check: stick.turnreview:review -->` |
| vault | one markdown page per person, place or thing, which he can read | `<!-- check: stick.vault -->` |
| people | who people are to him and what he owes them; a weekly owed-threads review | `<!-- check: stick.people -->` `<!-- check: stick.threads -->` |
| fact-history | what a fact says now and what it used to say | `<!-- check: stick.facthistory -->` |
| fact-age | facts that go stale are said as old, and he is asked once to refresh them | `<!-- check: stick.decay -->` `<!-- check: stick.refresh -->` |
| provenance | where each fact came from, in a few words | `<!-- check: stick.provenance -->` |
| timeline | "what did you learn last month", in his words, with day folds that keep their sources | `<!-- check: stick.timeline -->` `<!-- check: stick.periods -->` |
| export | everything it holds about him in one readable file | `<!-- check: stick.export -->` |
| dream | nightly memory upkeep: proposes durable facts, drops stale ones | `<!-- check: stick.dream -->` |
| long-chat | one endless chat: rolling summary and mid-loop compaction for small windows | `<!-- check: stick.summ -->` `<!-- check: stick.compact -->` |
| history-search | searches and reopens past conversation | `<!-- check: stick.tools:_history_search -->` |
| chat-import | imports a WhatsApp export as tentative facts, resumable | `<!-- check: stick.waimport -->` |
| semantic-recall | optional local embeddings for recall by meaning | `<!-- check: stick.embedding -->` |
| wal-recovery | recovers facts from a parked SQLite WAL without touching the live file | `<!-- check: stick.walimport -->` `<!-- check: stick.walcompare -->` |
| context-files | the files that go into every prompt are scanned before they do: his own SOUL.md is warned about and loaded, text that ships with the product is refused when it carries an injection pattern | `<!-- check: stick.contextfiles:vet -->` |

## Work and tasks

| id | what it does | backed by |
| --- | --- | --- |
| workers | runs a task in the background and reports back when it is done | `<!-- check: stick.workerd -->` |
| background-commands | a long command runs detached and survives the turn; a dead one is said | `<!-- check: stick.bgjob -->` `<!-- check: stick.procs -->` |
| board | task board and todo list: running, queued, done, stopped | `<!-- check: stick.kanban -->` |
| goals | standing goals, worked on a little each heartbeat | `<!-- check: stick.goals -->` |
| recipes | a multi-step job taught once and run by name | `<!-- check: stick.recipes -->` |
| plans | step tracking and repeat detection inside a long tool loop | `<!-- check: stick.plan -->` |
| resume | a killed worker resumes from a checked checkpoint | `<!-- check: stick.checkpoint -->` |
| verify | a worker's "done" is checked against what the run actually did | `<!-- check: stick.verify -->` |
| worktrees | a worker gets its own git checkout | `<!-- check: stick.worktree -->` |
| skills | learned skills: drafts from finished tasks, a hub, URL import, lint, an undo ledger | `<!-- check: stick.curator -->` `<!-- check: stick.skillhub -->` `<!-- check: stick.skillimport -->` `<!-- check: stick.skilllint -->` `<!-- check: stick.skillledger -->` `<!-- check: stick.skillprovenance -->` |
| plugins | owner-installed plugins; nothing loads unless named in `plugins.enabled` | `<!-- check: stick.plugins -->` |
| tool-search | finds a tool the turn was not offered | `<!-- check: stick.toolsearch -->` |

## Shell, code and files

| id | what it does | backed by |
| --- | --- | --- |
| tools | shell, files, web reads, documents, images, voice, and a sandboxed shell | `<!-- check: stick.tools -->` `<!-- check: stick.sandbox -->` `<!-- check: stick.shellrun -->` |
| confinement | bubblewrap, then landlock, then firejail, then a refusal list when nothing confines | `<!-- check: stick.confinement -->` `<!-- check: stick.landlock -->` `<!-- check: stick.unconfined -->` |
| code-exec | runs a snippet inside the same sandbox | `<!-- check: stick.codeexec -->` |
| wasm-tools | a tool as a sandboxed WebAssembly module | `<!-- check: stick.wasm -->` |
| explain | says what a pasted command would do, step by step, without running it | `<!-- check: stick.explain -->` `<!-- check: stick.effect -->` |
| command-history | what was run, what was refused, and a way to repeat one | `<!-- check: stick.cmdhist -->` |
| file-search | finds a phrase across his files, and maps a project tree in one call | `<!-- check: stick.filefind -->` `<!-- check: stick.projindex -->` |
| code-edit | region-checked edits, multi-file all-or-none changes, patches he applies himself | `<!-- check: stick.codepatch -->` `<!-- check: stick.editset -->` `<!-- check: stick.patchfile -->` |
| script-check | a script he asks for is run before it is handed over | `<!-- check: stick.codecheck -->` |
| code-review | ranked review of a file or a diff, one-finding fixes, a fix branch, a pre-push hook | `<!-- check: stick.review -->` `<!-- check: stick.diffreview -->` `<!-- check: stick.reviewfix -->` `<!-- check: stick.fixbatch -->` `<!-- check: stick.prepush -->` |
| repo-hygiene | dead code and duplicate helpers, and a gate on what a change adds | `<!-- check: stick.hygiene -->` `<!-- check: stick.hygienegate -->` |
| conventions | checks a repo's written rules, or derives a conventions file from the code | `<!-- check: stick.conventions -->` `<!-- check: stick.conventionsfile -->` `<!-- check: stick.repo -->` |
| file-undo | keeps the copy of a file from before a tool overwrote it, and lists or undoes every file one task changed | `<!-- check: stick.checkpoints -->` `<!-- check: stick.tools:_task_changes -->` |
| file-links | a short-lived link for a file too big for the channel | `<!-- check: stick.filelinks -->` |
| downloads | a file the browser finishes on its own still reaches him | `<!-- check: stick.downloads -->` |

## Web

| id | what it does | backed by |
| --- | --- | --- |
| web-search | keyless web search chain, no account or API key | `<!-- check: stick.search -->` |
| web-read | reads a page's article, not its chrome | `<!-- check: stick.webread -->` |
| research | multi-step research with sources | `<!-- check: stick.research -->` |
| sources | answers from pages end with the pages they came from | `<!-- check: stick.sources -->` |
| browser | drives a real browser for sites with no API; off by default (`browser_enabled`) <!--claim: cap_browser_off \| config=browser_enabled=False --> | `<!-- check: stick.browser -->` `<!-- check: stick.browser_ax -->` `<!-- check: stick.browser_ops -->` |
| page-values | flight times and fares parsed by the tool, never written by the model | `<!-- check: stick.pageparse -->` |
| watches | watches a page or topic, ignores clocks and counters, can watch one part or a rule like "drops below 2000", and names what changed | `<!-- check: stick.tools:_watch_add -->` `<!-- check: stick.pagewatch -->` |
| net-policy | domain allow and deny lists for everything it fetches | `<!-- check: stick.netpolicy -->` |
| world-facts | weather, unit conversion and date arithmetic without a model | `<!-- check: stick.world -->` `<!-- check: stick.dates -->` |

## Documents and photos

| id | what it does | backed by |
| --- | --- | --- |
| docs | builds and edits documents from what he asks for | `<!-- check: stick.docgen -->` |
| doc-read | reads PDFs and Office files he sends, parsed outside the agent's process | `<!-- check: stick.docread -->` `<!-- check: stick.untrusted -->` |
| doc-answer | answers about his files with the file and page for every sentence | `<!-- check: stick.docindex -->` `<!-- check: stick.docanswer -->` `<!-- check: stick.index -->` |
| doc-edit | edits an existing document and never leaves it half-written | `<!-- check: stick.docedit -->` |
| office-files | writes .xlsx and .pptx, and PDFs rendered from rows it holds | `<!-- check: stick.sheetwrite -->` `<!-- check: stick.slidewrite -->` `<!-- check: stick.rows -->` |
| photos | reads photos he sends and keeps them for a second look | `<!-- check: stick.vision -->` `<!-- check: stick.photocache -->` |
| photo-to-file | photos of pages become one PDF, or an editable document | `<!-- check: stick.photo_pdf -->` `<!-- check: stick.photo_doc -->` |
| receipts | reads the numbers off a receipt or bill, and builds an expense sheet | `<!-- check: stick.receipt -->` `<!-- check: stick.tools:_expense_sheet -->` |
| images | generates an image from a description, from a keyless provider | `<!-- check: stick.tools:_image_generate -->` |

## His accounts and devices

| id | what it does | backed by |
| --- | --- | --- |
| calendar | reads and writes his Google Calendar | `<!-- check: stick.gcal -->` |
| mail | searches, reads, drafts and sends his Gmail | `<!-- check: stick.gmail -->` |
| imap-mail | any mailbox over IMAP and SMTP: search, read, send | `<!-- check: stick.mail -->` |
| drive | reads and writes Google Drive files | `<!-- check: stick.gdrive -->` |
| google-docs | reads a Google Doc's text and structure; creates Sheets that read back | `<!-- check: stick.gdocs -->` `<!-- check: stick.gsheets -->` `<!-- check: stick.gauth -->` |
| smart-home | lights, plugs and sensors through a Home Assistant style API; off until `home.base_url` is set | `<!-- check: stick.home -->` |
| phone | phone tools over ARC MCP or the app socket; off by default (`phone_enabled`) <!--claim: cap_phone_off \| config=phone_enabled=False --> | `<!-- check: stick.phone -->` |
| mcp | connects MCP servers as tools, with OAuth through the official SDK | `<!-- check: stick.mcp:McpManager -->` `<!-- check: stick.mcp_sdk -->` `<!-- check: stick.mcp_auth -->` |
| mcp-server | offers a few of his tools to another MCP client; off by default (`mcp_server`) <!--claim: cap_mcp_server_off \| config=mcp_server=False --> | `<!-- check: stick.mcp_server -->` |
| a2a | takes requests from pinned peer agents; off by default (`a2a.enabled`) <!--claim: cap_a2a_off \| config=a2a_enabled=False --> | `<!-- check: stick.a2a -->` |

## Schedules and speaking first

| id | what it does | backed by |
| --- | --- | --- |
| reminders | reminders and scheduled jobs, in cron form, delivered where he is | `<!-- check: stick.cron -->` |
| quiet-hours | nothing wakes him at a bad hour unless it cannot wait | `<!-- check: stick.quiet -->` |
| heartbeat | a quiet periodic self-review, only when there is something to say | `<!-- check: stick.heartbeat:Heartbeat -->` |
| brief | one short daily brief built from real rows, which he can turn off | `<!-- check: stick.brief -->` |
| clock-skew | a jumped or wrong clock does not misfire schedules | `<!-- check: stick.clockskew -->` |
| incidents | open schedule incidents shown where he will see them | `<!-- check: stick.incidents -->` |
| back-online | after downtime, one line on how long and what came due | `<!-- check: stick.backonline -->` |

## Models and cost

| id | what it does | backed by |
| --- | --- | --- |
| providers | free model providers first, with failover and cooldowns | `<!-- check: stick.offline -->` `<!-- check: stick.llm -->` |
| offline | answers what local state can answer when every provider is down | `<!-- check: stick.offline -->` |
| key-pool | several keys per provider, tracked as one pool | `<!-- check: stick.keys -->` `<!-- check: stick.providerenv -->` |
| key-gateway | one process owns the keys for every instance; off by default (`gateway_enabled`) <!--claim: cap_gateway_off \| config=gateway_enabled=False --> | `<!-- check: stick.gateway -->` |
| usage | tokens and cost per day, provider and task, with a daily cap | `<!-- check: stick.usage -->` `<!-- check: stick.pricing -->` `<!-- check: stick.rollup -->` |
| model-caps | probes which models take images; fits the prompt to the model's window | `<!-- check: stick.modelcaps -->` `<!-- check: stick.sysprompt -->` `<!-- check: stick.windowcheck -->` |
| native-apis | Anthropic and Gemini native APIs; off by default (`anthropic_native`, `gemini_native`) <!--claim: cap_anthropic_off \| config=anthropic_native=False --> <!--claim: cap_gemini_off \| config=gemini_native=False --> | `<!-- check: stick.llm -->` |
| telemetry | OTLP traces to his collector; off unless `telemetry.otlp_endpoint` is set | `<!-- check: stick.telemetry -->` |

## Safety

| id | what it does | backed by |
| --- | --- | --- |
| approvals | risk tiers with an approval card; hidden content in a command is shown on the card, and shell calls inside `python -c` style code are scored too | `<!-- check: stick.risk -->` `<!-- check: stick.carddisplay -->` `<!-- check: stick.shellgate -->` `<!-- check: stick.shellmask -->` |
| consent-links | one-time approval and secret-entry links outside the chat | `<!-- check: stick.consent -->` |
| second-factor | a second factor for actions that cannot be taken back | `<!-- check: stick.secondfactor -->` |
| secrets | model-blind secrets: the model sees a name, the value is swapped in per host; a fill on a site the item is not saved for sends him a one-time allow-once / always-allow link (revocable) and types nothing until he taps; a password it generates or changes is saved straight into the store and shown to him once on a one-time link | `<!-- check: stick.secrets -->` `<!-- check: stick.secretpaths -->` `<!-- check: stick.vaultgate -->` |
| redaction | scrubs secrets from what reaches the model and the logs, and audits stores for them | `<!-- check: stick.redact -->` `<!-- check: stick.audit -->` |
| protected-paths | paths no tool may touch, and files a worker must not write | `<!-- check: stick.deny -->` `<!-- check: stick.protect -->` |
| egress | outbound calls checked for credentials and allowed destinations | `<!-- check: stick.egress -->` |
| injection-guard | injected instructions in pages, mail, documents and forwarded messages are flagged, also when disguised or encoded | `<!-- check: stick.threatscan -->` |
| leak-guard | a tool call written as prose is never sent; internal ids are never shown | `<!-- check: stick.leakguard -->` `<!-- check: stick.visible -->` |
| private-files | everything it writes for him is readable only by him | `<!-- check: stick.privatefs -->` `<!-- check: stick.modes -->` |
| approval-suggestions | proposes a standing approval from the cards he already approved, in a sentence he can act on; it never grants one, a denied card never counts, and a key he already granted is left out | `<!-- check: stick.approvals_suggest -->` |

## Running the box

| id | what it does | backed by |
| --- | --- | --- |
| install | one command from a fresh VPS, with upgrade, rollback and uninstall | `<!-- check: file:deploy/install.sh -->` |
| install-proof | the install proves the chat path works; a smoke test and a full deploy rehearsal | `<!-- check: stick.installcheck -->` `<!-- check: stick.smoke -->` `<!-- check: stick.rehearsal -->` |
| update | an update asked for in plain words, behind a card; upgrades that roll back if they go wrong | `<!-- check: stick.update -->` `<!-- check: stick.upgrade -->` |
| releases | a version number, a build hash, and a changelog written for him | `<!-- check: stick.releases:version -->` `<!-- check: stick.buildinfo -->` |
| doctor | a self-check with the repairs that cannot lose data | `<!-- check: stick.doctor:doctor -->` |
| health | a health check that tells the truth about process, store, channel, providers | `<!-- check: stick.watch:Watcher -->` `<!-- check: stick.health -->` |
| box-report | one screen: is the box fine, and where is it not | `<!-- check: stick.boxreport -->` |
| budget | every store that grows has a bound and a rollup | `<!-- check: stick.budget:enforce -->` |
| disk | says what is filling the disk; a full disk never half-writes | `<!-- check: stick.diskguard -->` `<!-- check: stick.diskfull -->` |
| memory-pressure | stops taking work before the kernel kills it | `<!-- check: stick.mempressure -->` |
| backups | weekly backups that are restore-tested; ask what backups there are, and say which one to put back | `<!-- check: stick.backupcheck -->` |
| migrations | a schema version, numbered migrations, one way back | `<!-- check: stick.migrations:apply -->` |
| config-safety | a bad config edit rolls back to the last good one; changes from chat land in the file | `<!-- check: stick.configguard -->` `<!-- check: stick.generations -->` `<!-- check: stick.settings -->` |
| crash-notes | why the last process died, said at the next boot | `<!-- check: stick.crashnote -->` `<!-- check: stick.unitrecord -->` |
| loops | every background loop supervised, and a run that ends silently is caught, including a background task nobody awaited, whose failure is named to the thing that started it | `<!-- check: stick.loops -->` `<!-- check: stick.silence -->` `<!-- check: stick.bgtasks -->` |
| score | the project's parity score from the board, on request | `<!-- check: stick.scoreboard -->` `<!-- check: stick.scoreline -->` |
| soak | drives the app on fakes for a long run and measures what grows, so a leak shows up here and not on his box after weeks | `<!-- check: stick.soak -->` |

## Internal modules

Plumbing that backs the lines above rather than being a capability of its own.
The coverage test reads this list; a module goes here only if it adds nothing
he could ask for.

`__init__` `__main__` `atomicwrite` `config` `crashdump` `deadmark` `dirlock`
`elide`
`envcheck` `figures` `ftsquery` `lookup` `lookup_asks` `lookup_devset`
`lookup_exam` `lookup_metrics` `mcpshape` `messaging` `prompts`
`runningbuild` `runstate` `shellheredoc` `shelllex` `shellquotes`
`gitrun` `labels` `shellresolve` `shellshape` `unreadable` `words`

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
