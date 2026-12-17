# The rows without a check

Read at main ace82e40 on 2026-12-17; the table itself is unchanged by the corrections made that evening.

Area G (rows 82, 85, 86, 88, 89 and 90) is marked on branch solus/g-rows-marked 8ff674de, which is not an ancestor of main at that commit. When it lands the count is 54 of 106 unmarked rather than 60, and area G's six lines come off this list.

**46 of the 106 scored rows carry a claim marker. 60 do not, and those 60 carry 120 of the table's 224 weight.** All 60 are Ties.

A marker is a claim the audit can follow to a symbol or a test. A row without one rests on prose, and prose has been wrong about this tree in both directions tonight: it claimed built work was missing, and it claimed behaviour that nothing proved.

This is the work queue for 'complete'. One lane takes one row, adds the check the row needs, and the fraction moves. A row leaves this list when its check exists and reds when the code it describes is reverted.

The assertion column says what the check has to prove, not what the row currently says. Where the two disagree, the row is wrong and the check will say so.

## A. Conversation core (6 rows, weight 13)

| Row | W | What the row claims | What a check would have to assert |
|---|---|---|---|
| 1 | 3 | the summary guard re-inserts verbatim codes and numbers by code and strips invented plans (summ.py, agent._roll_summary, /v1/summary/rebuild\|restore\|versions) | a summary that drops a code present in the transcript comes back with the code re-inserted, an invented plan line is stripped, and rebuild/restore/versions round-trip one conversation |
| 6 | 2 | fragment chain routing with note_task, and stop_task needs a stop cue in his message | two fragments in one burst become one turn, 'stop' with no cue in the sentence does not stop, and a cue does |
| 7 | 3 | /stop and the stop_task guard, with the D3 pass answering 'Stopped. Nothing got started' | a mid-turn /stop ends the turn, no tool call starts after it, and the reply is that sentence when nothing started |
| 8 | 1 | /retry and /skills are in the dispatch table and handled (agent.py 2004/2006, handled at 14482/14547) | /retry re-runs the last turn through retrycmd and honours rerun_offer, /skills lists the packs, and an unknown /x is answered as text rather than dispatched |
| 9 | 2 | a SOUL.md loader plus /style over a one-owner profile block | editing the profile block changes the next turn's system prompt, and /style both shows the current style and sets a new one |
| 10 | 2 | the FRONT prompt carries 20 rules and the WORKER prompt 15, with admin tools hidden until use_toolsets | the built front prompt contains the 20 rules and the worker prompt the 15, and an admin tool is absent from the front tool list until use_toolsets names it |

## B. Memory (8 rows, weight 14)

| Row | W | What the row claims | What a check would have to assert |
|---|---|---|---|
| 16 | 2 | FTS top-5 candidates go to one light call that writes superseded_by and valid_to | a contradicting fact supersedes the old one with valid_to set and the old row kept, and a supersede over a word value (not only a code) is caught |
| 18 | 2 | recall ranking is the union of two lanes' shares with a half-life and a trust term | a row both lanes rank high beats a row one lane ranks highest, and a month-old row loses to a fresh one at equal bm25 |
| 20 | 2 | dream.py's cursor consolidator never ingests its own output, and /prune-report says what the last pass kept | a second dream pass reads no row the first one wrote, and /prune-report names what was kept and why |
| 21 | 1 | vault.py and memfiles.py hold USER/MEMORY/PEOPLE/PROJECTS with versions, one git commit per dream run | a dream run produces exactly one commit and a memory file's previous version is retrievable |
| 22 | 2 | the memory_file tool and the /v1/memory/* routes edit, pin, note and tombstone | each route changes the store, and a tombstoned fact does not come back on the next recall |
| 23 | 2 | forget scrubs facts, archive, summaries and memory files, and tombstones block relearning | after forget no surface returns the text, and a write that would relearn it is refused |
| 25 | 1 | the memory_update tool and a core block injected every turn | the core block is in every turn's prompt and a memory_update changes what the next turn injects |
| 27 | 2 | history_search over raw messages, redacted at read | a search returns matching messages with secrets scrubbed in the returned text |

## C. Agents, tasks and reports (2 rows, weight 3)

| Row | W | What the row claims | What a check would have to assert |
|---|---|---|---|
| 31 | 2 | delegate_task with a default cap of 4 and a queue notice | the fifth concurrent delegate returns a queue notice instead of running, and a child's result reaches the parent turn |
| 35 | 1 | note_task retry where the new id carries the old result | retrying a finished task returns the previous result under a new id rather than re-running it |

## D. Scheduling and proactivity (3 rows, weight 6)

| Row | W | What the row claims | What a check would have to assert |
|---|---|---|---|
| 40 | 2 | missed slots are counted, clamped, marked late, and refired once on boot | three missed slots produce one clamped fire with a late marker, and a boot after downtime refires once |
| 43 | 2 | the HEARTBEAT.md checklist runs free pre-checks before any model call, speaks only when useful, and honours quiet hours | inside quiet hours the heartbeat makes no model call and says nothing, and a pre-check that finds nothing spends no call |
| 44 | 2 | goals.py makes one bounded pass per heartbeat tick and stops on the owner's word | a goal makes at most one pass per tick, 'stop' ends it, and a closed parent produces the child notice the policy describes |

## E. Approvals and security (8 rows, weight 14)

| Row | W | What the row claims | What a check would have to assert |
|---|---|---|---|
| 51 | 2 | one untrusted wrapper over web, pages, MCP, memory, reports and group chatter, with a case-insensitive escape and a write-time injection scan on memory | a page carrying a fake close tag cannot end the block, and a memory write carrying an injection pattern is flagged when written |
| 52 | 2 | redact.py's pattern set covers the wider secret shapes, with the egress check and the deliverable scan | each pattern class is redacted in a reply, in a tool argument and in a file the agent writes |
| 53 | 2 | egress.check and check_addresses are the one address rule, and guarded_get checks every redirect hop | a redirect to a private address is refused at the hop, not only at the first URL |
| 54 | 3 | allowed_users plus one-time 8-character /pair codes approved by the owner | an unknown chat id is refused, a spent pair code is refused, and only the owner's id is admitted |
| 55 | 1 | /audit, a redacted log.jsonl, the daily rollup and secret-audit | /audit returns the day's events with secrets scrubbed, and secret-audit finds a planted secret and reports it |
| 58 | 2 | deny.refuse_command refuses a command naming a denied place, and deny.check_call runs before any tool | a shell command naming a denied path is refused before it runs, and a file tool aimed at one is refused too |
| 60 | 1 | secrets.py injects {{secret:NAME}} inside the same process so the model never holds the value | the trace shows the placeholder and the outbound request carries the value |
| 132 | 1 | the same wrapper with a per-turn boundary id | a block carrying another turn's id is wrapped again rather than trusted, and a tag in any case is escaped |

## F. Tools, skills and integrations (6 rows, weight 11)

| Row | W | What the row claims | What a check would have to assert |
|---|---|---|---|
| 61 | 2 | use_toolsets decides what the front sees, with admin tools hidden by default | the front tool list omits admin tools until use_toolsets names them |
| 67 | 2 | read_document (pdf, docx, xlsx rows with the serial-date note, scanned-PDF honesty), an fpdf2 PDF builder with a Devanagari TTF, file_done and export | a PDF comes out with the font embedded and Devanagari readable, and read_document returns xlsx rows with the serial-date note |
| 69 | 2 | browser.py and browser_ax.py: stdlib CDP, 14 tools, an accessibility-tree state with one id per control | a click by node id hits that control, an occluded control is not clicked, and a control inside a same-origin frame is addressable |
| 72 | 2 | a vision flag per provider, modelcaps probing of OpenRouter modalities, and image_generate on a keyless provider | a photo turn routes only to a model whose modalities include vision, and image_generate returns an image |
| 73 | 2 | tts.py with a keyed endpoint or edge-tts, the voice policy, /voice and sendVoice, and an ASR hook only | a voice note gets a voice reply, a long answer gets a spoken one-liner, and /voice toggles it |
| 76 | 1 | restore_file puts back the copy taken before a tool overwrote a file, refuses plainly, and force restores after snapshotting | restore returns the pre-write bytes, refuses when the file changed since the run wrote it, and force restores without destroying the current bytes |

## G. Providers and cost (6 rows, weight 15)

| Row | W | What the row claims | What a check would have to assert |
|---|---|---|---|
| 82 | 3 | llm.py fails by kind (billing/429/5xx/auth) with cooldowns, Retry-After precedence and a retired-model list | a 429 sets a cooldown and the next call moves to the next provider, a 422 is not retried, and a retired model is not chosen |
| 85 | 3 | the light provider is asked for by the caller, and nothing classifies a turn as casual chat | a side task asks for the light provider and a casual turn is not routed by a detector |
| 86 | 2 | usage.py enforces a USD cap and daily and weekly windows and sends the Sunday digest | the cap stops a call at the limit and the digest sums the window it names |
| 88 | 2 | modelcaps probes modalities from the public OpenRouter list, behind /v1/models and /v1/provider/models | a model's modalities come from that list, and an unknown model reports unknown rather than a guess |
| 89 | 3 | _available rotates within a provider's interchangeable keys | a 429 on the first key moves to the second before any failover to another provider |
| 90 | 2 | reasoning_levels per provider, applied by _apply_reasoning | the reasoning parameter is set only for a provider that has a level, and the level asked for is the one applied |

## H. Channels and delivery (5 rows, weight 12)

| Row | W | What the row claims | What a check would have to assert |
|---|---|---|---|
| 91 | 3 | telegram.py: long poll or webhook, reactions, albums, edits, forum topics, inline keyboards, voice, documents, group mention gating with observe mode, HTML parse mode | a group message without a mention is observed rather than answered, a reaction and an album are handled, and HTML is escaped on the way out |
| 92 | 3 | whatsapp.py: the Cloud API behind the same abstraction, signature-verified, text and media in, text and document out | a signed webhook produces one turn, a bad signature is refused, and media round-trips |
| 95 | 2 | an outbox table with _flush_outbox and _retry_after, and failure classes per error kind | a flood wait sets the delay from Retry-After, and a dead target is marked dead rather than retried forever |
| 96 | 2 | msgshape.split is one rule for every channel and never splits inside a URL, a fence or a list marker | a split of a long answer lands only at an allowed boundary and the length is measured in the channel's own units |
| 98 | 2 | fragment stitching and burst merge, from config.py burst_debounce and chain_hold | two messages inside the burst window become one turn |

## I. Operations and quality (6 rows, weight 11)

| Row | W | What the row claims | What a check would have to assert |
|---|---|---|---|
| 100 | 2 | snapshot plus integrity_check, an off-host copy, the staleness doctor line, and newest-good restore at boot | a corrupt database is caught by integrity_check and boot restores the newest good copy |
| 103 | 3 | interrupted inputs are enumerated, queued work continues, the boot message says whether the host killed it, and an interrupted turn is reported rather than re-run | a killed host produces that boot message and the interrupted turn is reported to him |
| 104 | 1 | config.yaml with a default for every knob, and config-derived changes become a new generation at a turn boundary | a changed config field is held while a turn is open and applied at the boundary |
| 106 | 2 | one process and SQLite, with the systemd unit in the tree | the unit starts, restarts and reports, and state survives the restart |
| 107 | 2 | 394 test files, eval scenarios, and backend/evals/parity.py running the PARITY register as conversations | parity.py runs the register end to end and reports a count that matches the register |
| 108 | 1 | _reply_language detects his language, keeps the last one and the reply path uses it | a message in another language gets a reply in that language, and the next turn keeps it |

## J. Chat-first peers (Iva, Bryti, humux, Rook, Khoj, LettaBot) (10 rows, weight 21)

| Row | W | What the row claims | What a check would have to assert |
|---|---|---|---|
| 111 | 2 | a typed fact store, a cited nightly pass and the core block, with no week/month/year rollups | a fact written by the nightly pass carries its citation, and no rollup rows exist |
| 113 | 1 | supersede keeps old versions with valid_to, and the chain is held by tests that red when the retired rows are deleted | the chain shows the superseded value with the date it stopped being current |
| 114 | 2 | asr.transcribe over a configured provider, wired into the voice-note path | a voice note yields its transcript inside the turn that received it |
| 118 | 3 | boot resume of workers and the queue | a worker running when the process dies resumes with its queue after restart |
| 119 | 1 | the cost and usage digest inside chat | the digest reports cost and usage for the window it names |
| 121 | 2 | brief.py builds the daily brief from rows he can trace | the brief carries a running task or waiting approval, today's schedule, and the oldest open thread |
| 123 | 2 | DONE/PARTIAL/BLOCKED reports with code-verified claims | a worker that claims a file it did not write is sealed PARTIAL |
| 125 | 3 | Telegram and WhatsApp share one session id and one memory, and a worker result goes to the door he is on now | an approval raised on one channel is answered on the other and the result lands on the current door |
| 128 | 2 | the search chain with fallbacks | when the first provider fails the chain uses the next and the reply names the source it used |
| 131 | 3 | three confinement paths behind one helper, with the setting deciding whether a wall is wanted and the probe deciding whether it can be built | with the setting off no wall is built, and with it on and the probe failing the command is refused at rc 126 |

Rows listed: 60. Weight listed: 120. A row is listed once; the areas are the document's own.
