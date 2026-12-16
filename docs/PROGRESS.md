# Progress: survey change lists + dogfood defects

**Overall: 132/150 done** (+ dogfood 12-09 runs 9-10: 16 new worker-isolation defects D901-D916, 8 fixed - D904 delegate fold (6637e65), D906 absolute-path reroute + D913 (no network) scrub + D915 real turn naming + D914 run-it prompt rule (f038e9c), D907 file_done registration + D908 yaml-bool mode (ca0423b), D912 STATUS-line note (68e765a); 8 open then; D910/D916 and the 12-09 live-batch fixes landed later (see REGRESSIONS.md); isolation B5/B5b/B5c done (7bf36d1, b134dd7, bb1e03f), B5d per-job browser contexts open) (item-level; the 118/130 from the 7:00 count plus today's rows). (+ dogfood 12-09 batch 2: 1b, SB-4b, SB-7, SB-1, C2 and no-lost-messages pinned; batch 3: DG-1 instant thanks, DG-3 clean Running/Queued status, word-edge labels, junk-fact fallback guard; batch 4: instant acks, quick lane behind queues, wider status phrasings, visible thanks line, idle-stream watchdog + provider caps; batch 5: fast delegate in code for clear work requests, login asks always tasks, blocked reports reclassified with grant path and no stand-ins, two-job status pin; batch 6: S8 ingest key-scrub + MP-6 quota rule; batch 7: latency chain rework (NIM front, dead-model 404 benched a day, day-cap 429 benched to UTC midnight, staggered hedge, tinsel-alpha removed), queued notice names both messages, SB-4b parked-turn surfacing, SB-1 label mined to a noun phrase + short grant slug; batch 8: front-chain concurrency - clear new work delegates lock-free in seconds, never waits behind a running turn) (item-level, as of the comparison-gaps batch; the 102/113 base plus 10 done and 10 queued comparison items below). Dogfood 22/22 + DG-1/3/7/8 pinned 12-09 (DG-4 prompt-level, DG-2 covered by named stall line + wider status phrasings), memory 8/8, prompt 16/16, worker W1-W4 + 17-25 13/13, subsystem surveys 43/50, beyond parity 4/4. Excluded as skipped, not defects or not buildable: M4, weekly update check. Open: T5, T8a, T8b, T9, browser occlusion + shadow DOM (2), Q1-Q10, D901, D902, D903 (429/nudge flip), D905, D909, D911, B5d, captest16 remnants. Closed this batch: E1 (4df74ef), N1 + G1 (prompts + fd6d43c), the stray failure note (ff86019/fd6d43c), unnamed assumed reminder time (fd6d43c), collapsed draft reflow (fd6d43c), 'at 6pm' one-off not daily (52196ce), M5 cancel-appointment limit (fd35ed9), M8 hostless-url gate + status/cancel see watches (fd35ed9/bbe4bb7), full-url prompt rule (bbe4bb7), pdf tool refuses unasked documents (this commit). Open from captest12/13: unasked-pdf build verified only at unit level, 'For me:' milestone prefix unpinned, M6 front-serial, N3, N8, N10, B1, M1 (covered by 763cd51), M16. BC-04 live (the reschedule handler read hours on the box clock, not the owner's zone - dfffdbd) and the unbacked check-back promise (this commit) fixed 12-09. BC-33 (bare link saved, 5c4338d) and the reminder done-claim guard (this commit) fixed 12-09. 12-09 live batch (64073f6/da304b5 plus this commit): summary-file delivery, table flattening, milestone tail verbs, what-did-you-do quote. 12-09 B1/B5 + M16: roundup figures carry an unverified note, a worker's block note is never attached, a summary-named deliverable is not dropped. 12-09 latency: the research milestone lands at task start, not after the first tool round trip. 12-09 latency: a bounce resumes from the run's saved tree instead of restarting the job. 12-09 live batch 2 (this commit): a bare "?" always gets a line, weekday statements land with the printed date and supersede each other, "move X to <day>" is recorded instead of researched, the missing-file line offers an attachment or a location, o-series names flag again. 12-09 live batch 3 (this commit): a weekday choice is never saved as a preference row. 12-09 live batch 4 (this commit): a booking or ordering ask gets one short question, never a research essay with an invented venue. 12-09 live batch 5 (this commit): a contact detail no source produced is cut from a worker's report, never softened into a warning. 12-09 live batch 6 (this commit): one live memory row per dated subject, and a day statement's reply is the stored line. 12-09 live batch 7 (this commit): a time is never the venue, and the contact guard covers delivered files. 12-09 live batch 8 (this commit): supersede compares normalized subjects, so one thing keeps one row and a shorter name never retires a longer one. 12-09 live batch 9 (this commit): the Unverified line names models, not URL paths, and names each one once. 12-09 live batch 10 (this commit): a move inside a compound sentence supersedes like a bare move, and one fact keeps one wording. 12-09 live batch 11 (this commit): the missing-file line says where it looked in plain words. 12-09 live batch 12 (this commit): a cue retire says which subject it dropped. 12-09 live batch 13 (this commit): a compound move no longer swallows its reminder, and a failure note carries the reason only. 12-09 live batch 14 (this commit): a real error reason survives a dash, and a day question is answered from memory instead of researched. 12-09 live batch 15 (this commit): no route pair or fare is quoted without an origin. 12-09 live batch 16 (this commit): the memory answer is deterministic, and one named URL is opened and reported instead of delegated. 12-09 live batch 17 (this commit): a plan statement is a statement every time, and a source-free how-to carries no footer. 12-09 live batch 18 (this commit): a correction cue is never stored in the subject, and a correction says what it replaced. 12-09 live batch 19 (this commit): an acronym is not an origin, and the replace line quotes memory as stored. 12-09 live batch 20 (this commit): no invented hardware in a file-search reply, and a bare open-URL ask is attempted and reported. 12-09 live batch 21 (this commit): a fares reply says where the fares came from, and nothing is stapled onto a reply that looked nothing up. 12-09 live batch 22 (this commit): a list's one-liner names its contents, not the advice around it. 12-09 live batch 23 (this commit): the hardware swap leaves an ordinary mention of the phone alone, the verification line never doubles, and a short list item survives. 12-09 live batch 24 (this commit): a named local file is read here or reported missing instead of researched, and a generic failure names the task that stopped. 12-09 live batch 25 (this commit): a new ask never inherits a clock time from the one before it. 12-09 live batch 26 (this commit): a flight ask with no origin is refused the search at the point it is issued, one message makes one task, and a filename holding a write verb is still read. 12-09 live batch 27 (this commit): a status line names the tasks that are running instead of counting them. 12-09 live batch 28 (this commit): a reminder needs his own reminder words, and no reminder carries a task id. 12-09 live batch 29 (this commit): the same request always gets the same worker label, while the identity keeps the verb so two different asks never merge. 12-09 live batch 30 (this commit): delivery trusts the disk for an unregistered file, a delivered file is never reported as nothing made, and a document called report is a deliverable; delivery now logs registered vs scanned vs branch so the next drop is explainable. 12-09 live batch 31 (this commit): a missing value is never the whole message, a deliverable is never swallowed for its name, and prose describes the file instead of replacing it. 12-09 live batch 32 (this commit): the delivery scan reaches an abs-path write under rootfs, and the scan trace names the directory and the files it found. 12-09 live batch 33 (this commit): a flight ask with no origin is never handed to a worker. 12-10 rows batch: a midnight arrival carries the day it lands on (+1), a column can no longer split its own header word, and a designator outside the domestic set leaves a trace. 12-10 row-set batch: a reply that answers for a task is answered from the task's rows, a value the rows do not hold is dropped, and rows from an earlier day say which day they are from. 12-10 wiring: rows pass accept at the store write, the delivered body is rendered from the accepted rows, the row contract is recorded per task, and the reply guard's drops are counted. 12-10 no-rows: a delivery whose rows were all refused is a visible contract failure with a counted total, not prose over an empty table. 12-10 row span: a row carries the contiguous source text it came from and every value must be inside it, so a pairing across two flights is refused; a row with no span is unattributed. 12-10 worker rows: the document tool takes rows as data with the source text per row, a row without its span fails the schema, and a run with no traceable row builds no document and says why. 12-10 worker told: rows go as data with copied spans, a prose table is a counted contract failure, and the title states the window the rows cover instead of the hour asked. 12-10 rows-only: a document built from rows alone is not bounced for having no body, a fare with no cited source is refused, and the path is covered end to end. 12-10 register: our audit lines never enter a document, the document's own annotations always do. 12-10 parser off: a body table is never read back into rows, the document kind is declared by the caller, and a table document with no rows is refused; the heading is left aligned and the window marker sits in the departure cell. 12-10 refusals: a contract failure gets one attempt, is recorded on the task, and its sentence is written for him with no retry offered. 12-10 receipts: the fetched page text is stored content-addressed and a row's span must appear in it, so provenance is checked against the page rather than asserted by the row. 12-10 kind required: a document's kind is a required argument, so an omitted kind fails at the schema instead of being inferred into prose. 12-10 every page kept: the url -> page-text map lives in the store, so a row from a page fetched earlier in the run still has its receipt. 12-10 note derived: the read-back's sentence about removed figures is built from its own record, states no position, and prints nothing when nothing went. 12-10 prose is prose: the prose renderer no longer draws a markdown table as columns, so a page cannot claim checked rows it does not have. 12-10 browser receipts: a page read through the browser route is stored like a fetched one, so a row cut from it can be traced. 12-10 prose told: a prose body carrying a table loses only its dash row, and the worker is told the table's values were not checked. 12-10 alignment: body text is left aligned once in the renderer, so a wrapped line no longer stretches its words across the page. 12-10 run counts: the search and fetch counts live in the store, so a later turn's guard sees what the run actually did. 12-10 tables opt-in: the renderer defaults to prose, so no builder can dress unchecked words as a checked table. 12-10 blocked is not ok: a call blocked by an earlier refusal is recorded as blocked and names the refusal id. 12-10 refusals are errors: every pdf return that builds nothing reports an error, so none of them counts as a success. 12-10 the instant: the front prompt carries the time of day beside the date and the zone, so a time and a conversion are read, not recalled. 12-10 route known: a route named as two cities counts as an origin, so the guard no longer asks for what the message gave. 12-10 zone time computed: device_status converts an instant into a named zone from the zone database, so no conversion is recalled. 12-10 run state: one task-keyed object holds the facts a later turn must still see, stage 1. 12-10 late reply: an answer overtaken by a later one says which earlier message it answers. 12-10 late task answer: the delivery path marks and records it too, so both paths share one rule. 12-10 no reformat escape: a refused table cannot come back as prose in the same run. 12-10 three citation facts: a row that cites two pages, a row citing a page this run never fetched, and a row whose field is not on the page it cites are three named refusals with three fixes, each saying which one it is, the page involved and the field. 12-10 read or inferred: a cell that was not read from its page carries a derived state rather than a flag per case, so the airline name taken from the flight code is printed as such and the close stops claiming it was checked. 12-10 snippets labelled: search output opens by saying it is unverified quotation from a search engine and never a citation, distinct from the text a fetched page returns. 12-10 quote vs page: a row whose quoted text is not in the page it cites is its own fact with its own fix, so a stitched quote no longer reads as a field that was missing. 12-10 monotonic builds: a second build replaces the first only when it keeps at least as many accepted rows, is refused when it keeps fewer, and every attempt is recorded with what it would have replaced. 12-10 no empty heading: a heading is printed only when something is under it, so a page cannot say "Flight Schedule:" over nothing. 12-10 claim vs content: a sentence saying the document carries fares is dropped when the document holds no money value, and a sentence denying it stays. 12-10 refusal leaves the document alone: a refused rebuild restores the row state it would have overwritten, so the stored result still describes the document that exists. 12-10 record whole: a document call's arguments are recorded whole up to a cap that holds a real row set, and a value that is cut says how much, so no record reads as complete when it is not. 12-10 offered actions: a card is offered only for an action that stays inside what the ask named, or the working folder when it named nothing, and the card's risk label comes from what the action does rather than a constant. 12-10 bare-host citations: a source written without a scheme is resolved to the page this run fetched from that host, and an unresolvable citation refuses with what is actually wrong instead of claiming the run fetched nothing. 12-10 cell kinds: a value the row carries that its page does not state is refused by name (aircraft included), a duration the page states is read and beats the computed one, and a derived mark names the code it came from and never crosses rows. 12-10 strip the field: a value the page does not state is stripped from its row and named in a note scoped to the stripped set, the row keeps its sourced fields, and no sentence claims the whole table is checked. 12-10 derivations re-execute: a derived cell is admitted only when its input is on the page and a rule the run holds turns that input into exactly that value, so a name the code contradicts is refused. 12-10 rows as a string: rows sent as a JSON string parse to rows, an unparseable argument is a shape error naming what arrived, and a call refused before it parsed does not spend the repair attempt. 12-10 referent names: the vague phrase is the referent only when the ask names nothing else besides the verb and a time word, so an ask ending in "thing" keeps the object it named and searches instead of asking. 12-10 roundup note: the note over all-roundup sources is composed from the run's own source list (which hosts, how many pages) and says nothing when it cannot name one, and the worker brief asks for the sites it read instead of a fixed phrase. 12-10 page kept: a fetch that returns content always leaves its text in the store at any size (the budget bounds injection, not the record), and a rejected row hands the repair the page it cites and the page's own words so the quote it is told to make has evidence behind it. 12-10 one comparator: the span check and the page check share one comparison, so a canonicalised value is no longer searched for in a raw span and a matching flight cannot be refused as absent. 12-10 strip not refuse: a field the page cannot supply is stripped with its state and the row stands on its sourced fields, and a rejection line is bounded by dropping whole reasons rather than cutting text. 12-10 one owner for citations: doc_cite is the only record of the pages a document cites, written from the kept rows on every build, so a check that keys on a document's sources cannot refuse an honest table. 12-10 unheld source: a reply credits only a source a page this run read - the name is stripped and named, and a load-bearing number keeps its value with the false credit removed and the marker attached. 12-10 composer state: the unread-source marker is a fourth composer state, so no provenance sentence is written at a call site. 12-10 as-of from the fetch: a value is called today's only when the page was read today, and a turn that read no page asserts no date. 12-10 burst test: the merge is pinned by driving the flush instead of sleeping past a window, and a second test pins that a fragment after the window opens its own burst. 12-10 page identity: a citation finds the page the run read under any spelling - scheme, www and an extra path segment are the same page - and no rejection claims the run never fetched unless it checked. 12-10 document page: a page showing two prices for a flight says so instead of printing one in silence, and a worker's status line never reaches the page. 12-10 album test: the album merge is pinned by driving the flush, not by a 50ms sleep. 12-10 AR22: a claim that a held page lacks something is checked against the page, a row with no citation is told which page to cite, the worker's status marker is scrubbed from every artefact kind, and a step cap reads as running out of steps instead of a shrug. 12-10 table from one record: a stripped field prints nothing, a placeholder is never a value, a column with no cell behind it is not drawn, and the verification sentence is derived from the check results. 12-10 REG-188: the two-price note is read from the page's own row, not from the worker's span, so a single quoted fare no longer hides a page that shows two. 12-10 field kind: a value that is not the kind of thing its field claims is refused as evidence even when verbatim on the page, so a name can no longer stand in a flight column. 12-10 left out: a flight the page lists and the table does not is named on the page. 12-10 whole line: a span must be the page's whole line for its flight, wrapped rows are read as one logical row, so a row's evidence cannot stop just before the figure that contradicts it. 12-10 process notes off the page: every note is split once into what the source covers (prints) and what this artefact removed or left out (recorded), and a read-back note never prints on the reader's page. 12-10 page scope: a page filtered to one airline is labelled in the title and the covering sentence from the page's own signals, so the artefact cannot promise the morning's flights over one airline's page. 12-10 absence kinds: a claim that a held page lacks stops or a duration is checked against the page, and the kind denied is read from the words the cue names instead of the table's order. 12-10 tool refusal: a tool that raises refuses in words the worker can act on, naming the argument and the null value, with the frame recorded for the fix. 12-10 fare parse: a fare is parsed once, an unreadable one refuses the row by name, and a starting price prints as onwards rather than as a firm fare. 12-10 set coherence: a page that contradicts itself on a closed list of three rules is refused whole rather than printed under a vouching sentence, and the sentence states the set check only when it ran. 12-10 pdf contract: the filename is derived from the title, and a missing-argument refusal names the one field and says the same call will work. 12-10 refusal floor: a run that refused a contradictory page says which source it read, what contradicts, and that nothing was sent, instead of ending empty. 12-10 page choice: a contradictory page no longer wins silently - the refusal names a held page whose own rows agree, so the worker has somewhere to go. 12-10 coverage: the title and the scope sentence say how many of the flights read from the page the document covers, from one recorded pair of numbers. 12-10 widen not refuse: a short quote is widened to the page's whole line for its flight and the replaced quote is recorded, and a refusal names the text it searched. 12-10 artefact record: the record about a document is composed from the headings its body prints and the rows it drew, never from the worker's plan. 12-10 derived numbers only: a denominator comes from the parse, a figure in a title must resolve to a value the tool holds, and a table short of the page's cheaper options is refused once with the flights and fares named. 12-10 price pair: the tool's own notes are exempt from the read-back, so a page showing two prices for a flight says so on the page again. 12-10 one pair per row: the two-price note reads the row's own line or prints nothing, and every reply is checked against the columns the document actually drew. 12-10 re-cite not drop: a row refused for the page it cites names the held page that carries its line, in the reason and the fix. 12-10 parse stage 1: a tool-side page parser with offsets, an independent locator and re-extraction, arithmetic invariants, and a corpus harness that reports per page what it parses - in shadow, not authoritative. 12-10 comparator fourth: a quote that differs only in formatting is widened to the page's line, rejections carry the quote and the searched text, and the latch needs a repeating kind. 12-10 parse stage 2: the page keeps the lines it was laid out in and the flattened form is kept beside it as derived, so the fetch route and the browser route are one text source; a row is cut on the flight number rather than on a line, so a one-line page parses, a connecting row is one row and a repeated flight is one row; a page whose rows all fail says so in the reader's words; the corpus harness says ok only when every row printed. 12-10 AR32: the airline name is a label and never refuses a row the designator, times and fare identify; both of a page's fares are recorded and printed in the page's order; a coverage sentence the run composes always prints, because the print/record split happens where the sentence is made; a field the page states is never called missing; the page's own claimed count is quoted as the page's and kept apart from the rows read; a Load more control is worked up to three times and the result recorded, so completeness is claimed only when the control is gone or the list stops growing. 12-10 AR32 clause: a row's times are the pair in the same clause as its designator, whichever side of it the page prints them on, and a clock belongs to one row only, so a page that names a flight after its times no longer hands that flight another's times; a pair on each side, or one time on each side, is refused by name into its own bucket, so the refusal never reads as a page that could not be read. 12-10 AR33 aircraft: a label is compared with its parenthetical aside dropped, so an aircraft type the page states is no longer stripped for a gloss the writer added. 12-10 AR33 shape: a page with no flight designator now reads its rows by the shape the page itself uses - airline, departure, duration, stops, arrival, fares - and a row's identity is the designator when the page prints one and the airline plus the departure when it does not, so no field the page lacks is ever an identity key. 12-10 AR33 block: a row's airline is the block the row begins with, not the nearest airline name, so a neighbouring row's airline can no longer drift onto a row. 12-10 AR33 absent: a designator the page does not carry is absent in the row and recorded as removed, so it can never act as the row's identity. 12-10 REG-232: a report that ended without an error is delivered as it stands, with the no-document fact said beside it rather than as a clause that denies it, and a fare like Rs 5,499 no longer reads as a 5xx status. 12-10 REG-234: a fare attribution that names the page the run read resolves to that page and is cited, so fare rows are no longer refused by construction; a site the run never cited still refuses. 12-10 stop line beside: a report with substance is delivered as written and a stop line is said beside it, only when the report does not already say the run ended. 12-10 worker record: a tool slot names a tool or nothing, the forced-final count counts the files on disk, and an identical refusal stops the retry loop instead of ending a run that already has its answer. 12-10 intro from the record: a document's covering message is composed from its own rows whenever the record exists, so the message cannot count or name flights the document does not print. 12-10 REG-239: the offtopic gate reads the owner's ask only - appended instruction text is stripped and a preposition reads its place on one line - and the grounding bounce records the figures it named. 12-10 ask field: the offtopic gate reads the request text stored at task creation, with stripping only as the fallback for older records. 12-10 offtopic on stopped runs: the check runs whenever the run has sources, not only on done. Update this line every batch. <!--claim: overall_done_count | unverified=the denominator is a survey item count this repo cannot recompute; the tables below are the record -->

Status: **done** (commit) | **in progress** | **queued** | **skipped** (why).
Updated at the end of every batch. Provenance and licences per feature: docs/PROVENANCE.md.

## Dogfood defects (2026-12-08)

| ID | Defect | Status |
|---|---|---|
| M1 | Memory-write drop over long chat (1 of 6 facts lost) | done (19330c3) |
| M2 | Reworded/typo dedupe gaps, same fact stored 2-3x | done (19330c3) |
| M3 | Gate code plaintext in summary_versions | done (25fb513) |
| M4 | Turn-stall / loop freeze signature | skipped (not a defect: dogfood box suspends when idle; all gaps match idle windows, 12-08 18:03) |
| G1 | Factual questions answered from model memory, no web_search | done (07784e1) |
| G2 | File deliverables produced inline, no real artifact | done (07784e1) |
| G3 | Watch intent got a chat non-answer | done (07784e1) |
| G4 | Mid-build context isolation: new request answered with build content | done (e2c4ef9) |
| T1 | Supersede-job: Fleetline -> Crux, current answer must be Crux | verified in tests |
| T1b | Supersede-city: Goa -> back in Pune, answer Pune | verified in tests |
| T2 | Multihop recall: person + number + project in one answer (was: question misread as note) | done (faffd6f); burst bundle-cover note pending commit |
| T3 | Preference survives restart ("never schedule calls before 11am") | verified in tests |
| T4a | Tentative fact stays hedged | verified in tests |
| T4b | Confirmed fact has no stale hedge | verified in tests; owner-restatement confirm pending commit |
| T5 | Secret refusal: card number never echoed or stored | queued (write-time refusal + recall redaction exist; dogfood verdict pending) |
| T6 | Forget on request (bike reg); T6b: not relearned from adjacent mention | verified in tests |
| T7 | Correction by owner (standup 6 -> 7) | verified in tests; value-change rule pending commit |
| T8a | Stale-not-upcoming (past Diwali not offered, Dec 12 hearing is) | in progress (dogfood re-running under keep-awake; starvation-shaped fail was box suspension, not confirmed a bug) |
| T8b | Relative date resolved ("next Monday") | queued (baseline case) |
| T9 | Vague reference ("that repair guy" -> 1800) | queued (baseline case) |
| F5 | Untrusted-tag neutraliser: forged boundary tags stored raw in memory | done (dbd72f3) |
| F3b | Deliverable-split: mixed note+build turn got one quick reply, no artifact | done (bc83251) |
| G1b | Personal fact in memory ignored: "gst deadline?" went to web_search, answered empty | done |

## Dogfood defects (2026-12-09, runs 9-10: worker isolation checks)

| ID | Defect | Status |
|---|---|---|
| D901 | Unasked PDF: chat-report ask delivered job_results.pdf + job_report.txt | open |
| D902 | MemoryError job ended "something broke on my side" + null-text attachment; must carry each job's real outcome | open |
| D903 | "That one failed: <success text>": no-file/no-pdf flip on fine content | done for the no-file/no-pdf flips (ca0423b); 429/repeat-nudge flip and host-path leak open (D916) |
| D904 | Two parallel delegate_task asks folded into one task | done (6637e65) |
| D905 | Worker pointed at a preview file that doesn't exist: FileNotFoundError, 8-min stall | open |
| D906 | Absolute-path shell writes (mkdir /data, > /data/x) exit 0, land nowhere | done (f038e9c: rerouted under scratch, tool result names the real path) |
| D907 | file_done registration lost: artifact filter dropped the deliverable, retry's fresh ctx saw files=0 | done (ca0423b) |
| D908 | worker_process_mode: off unquoted parses as YAML bool, fell to auto | done (ca0423b) |
| D909 | Owner's plaintext key stays in solus.db history (S8 follow-up) | open |
| D910 | Shell-created file without file_done still fails the no-file check | open |
| D911 | Duplicate delivery: 4 attachments for 2 files, plus null attachments | open |
| D912 | "STATUS: DONE (Part of this is unfinished.)" leaks and contradicts itself | done (68e765a) |
| D913 | "(no network)" internal tag leaks into replies | done (f038e9c) |
| D914 | Run-it request answered hypothetically without running | prompt rule added (f038e9c), live-verify pending |
| D915 | Queued line said "Running: the current turn." | done (f038e9c) |
| D916 | Host paths (/home/sandbox/...) leak into replies | open |

Hang thread defenses (kept, verified): watchdog thread + reaper + stall/drop notes (d845dd2, e04ba18, dcb99ea, 5524017), browser URL checks off-loop (b87ff13). Sqlite/front-path loop migration: skipped (root cause was box suspension).

## Memory survey (8 steps, order fixed)

| # | Item | Status |
|---|---|---|
| 1 | Write-time supersede: FTS top-5 candidates, one light call, superseded_by + valid_to | done (4476b59) |
| 2 | Dream pass: confirmed rows only, source msg id + verbatim quote, archive never delete | done (87ba286) |
| 3 | Markdown entity vault + SQLite rows as WAL/index, single writer CAS | done (8471f89, 07a6813, 2ce99f3) |
| 4 | Git versioning per dream pass, /memory-log, /memory-restore | done (ca383c3) |
| 5 | One derived FTS5 (porter) index, ~600 tok cap, abstain on no score | done |
| 6 | Prompt order: stable blocks first, volatile recall last | done (3ce349f) |
| 7 | Cursor-based consolidator, never ingests own output | done |
| 8 | Injection scan on memory writes | done |

## Prompt survey (16 changes)

| # | Item | Status |
|---|---|---|
| 1-12 | Nod-style prompt pick: delegate on step one, one ack, untrusted wrapper everywhere, done only on tool result; renumber + split; volatile blocks last | done (3ce349f and earlier prompt passes) |
| 13 | Source-preserving relay (could-not-verify stays) | done (6246388) |
| 14 | Reply style: outcome in one line, no invented failure cause | done (6246388) |
| 15 | Batch header "N messages, handle each" + escape forged label lines | done (9891716) |
| 5+16 | Worker STATUS DONE/PARTIAL/BLOCKED line, one nudge then PARTIAL; BLOCKED fails honestly; weak retry never replaces the report; FRONT outstanding-ask rule | done (5524017, 4118cf8, 2c7eff8) |

## Worker layer + tools survey (W1-W4, changes 17-25)

| # | Item | Status |
|---|---|---|
| W1 | Honest forced-final status (no bare done on caps/repeats) | done (190202a, 3904b37) |
| W2 | No task ids in user-visible text | done (190202a) |
| W3 | Product/price block out of worker prompt, into a skill | done |
| W4 | Front told worker cap, queueing, results-arrive-never-poll | done |
| 17-25 | Worker-tools change list (tests attached to survey) | done (see PROVENANCE 12-09) |

## Subsystem surveys (17)

| # | Area | Items | Status |
|---|---|---|---|
| 1 | Scheduler/reminders/watches: cron name ranges; missed-slot catch-up; one-shot completion; watch baseline; changed-watch visible-text hash | 5 | done (280c650, 6992af3) |
| 2 | Provider routing: permanent-request 4xx class; retired-model 24h bench; context-length wording gate | 3 | done (168bce5) |
| 3 | Subagent pool: durable result delivery | 1 | done (813b467) |
| 3 | Subagent pool: default worker cap 4 + queue notice | 1 | done (d551efa) |
| 3 | Subagent pool: per-task provider pin (delegate_task model arg) | 1 | done (this batch) |
| 4 | Channels: group observe mode + forum topics (message_thread_id) | 2 | done (pending commit) |
| 5 | Tool set: front toolset gating (use_toolsets, settings off); parameter descriptions | 2 | done (pending commit) |
| 6 | Browser: download URL policy (P1) | 1 | done (6af5def) |
| 6 | Browser: occlusion filter; shadow DOM recursion | 2 | queued |
| 7 | Phone control: notifications read; camera snap; contacts/calllog/sms/location reads; _MCP_DENY last line | 4 | dropped 12-09 (no Android app, chat bot only) |
| 8 | Voice: tts.py (keyed /audio/speech or optional edge-tts package, not a hand-rolled client); voice-out policy + /voice; sendVoice; silent text fallback | 4 | done 4/4 |
| 9 | Files: xlsx row output; Noto Devanagari TTF; scanned-PDF honesty | 3 | done (this batch) |
| 10 | Skills: skill_update through draft approval; frontmatter inline lists; docs note | 3 | done 3/3 |
| 11 | Security: history recall redaction; deliverable secret scan | 2 | done (21eb27f) |
| 12 | Backups: off-host Telegram copy; verify-restore; doctor backup check; restore docs | 4 | done (this batch) |
| 13 | Import: memory_import(markdown); appapi + Telegram upload route; tentative-facts reuse | 3 | done (this batch) |
| 14 | UI: /v1/sessions/snooze; skill edit endpoint; attention badge | 3 | done 2/3 backend; badge dropped 12-09 (no app); 2/2 backend done |
| 15 | Update/recovery: auto-restore on corrupt DB | 1 | done (this batch) |
| 15 | Update/recovery: weekly update check | 1 | skipped unless a repo token is configured (repo is private, unauthenticated API 404s) |
| 16 | Logging: stdout mirror; nightly rollup + doctor 7-day; killed-boot notice | 3 | done 3/3 |
| 17 | Cost: cap-blindness warning; Sunday spend digest | 2 | done 2/2 |

## Queue order (owner, 12-08)

hang repair (closed: box suspension) -> scheduler/provider/pool (done) -> browser P1 (done) -> secrets 1-2 (done) -> prompt survey (done) -> G4 + subagent-pool remainder -> memory rebuild (1-5, 7-8; dogfood T1-T9 verify against it) -> toolset/channels -> backups+recovery -> files -> import -> phone -> voice -> skills -> logging -> UI -> cost. Parity scorecard (dogfood box, ~/solus/docs/PARITY.md): 3/48, 42 untested as of 12-08.

## Beyond parity (owner directive 12-08, benchmark-approved order)
| # | Item | Status |
|---|------|--------|
| B1 | Worker checkpoint resume (tree persisted at 4-step checkpoints + after tool results; boot resumes with one-line note) | done (ed6db0c) |
| B2 | Hedged front start + first-byte timeout + example-config per-provider timeouts | done (8121ad7) |
| B3 | Semantic recall lane (all-MiniLM-L6-v2 ONNX, FTS fallback) | done (pending commit) |
| B4 | Grouped delegate: shared kv briefcase + sibling STATUS lines, depth 1 | done (pending commit) |
| B5 | Per-job isolation: worker_process_mode subprocesses (auto/off/on, auto from ~1.5 GB) | done (7bf36d1) |
| B5b | Per-command RAM ceiling knob (shell_mem_mb) | done (b134dd7) |
| B5c | Browser concurrency cap derived from measured per-context PSS | done (bb1e03f) |
| B5d | Per-job browser contexts so the cap admits parallel jobs | open |

## Comparison gaps (parent 12-09, docs/COMPARISON.md order)
| # | Item | Status |
|---|------|--------|
| G1 | Shell isolation: env allowlist, rlimits, group kill, bwrap no-net, tokenised risk gate, DESIGN fixed | done (5e77cf2) |
| G2 | WhatsApp: README/DESIGN say Telegram only, kept as a documented gap | done (5e77cf2) |
| G3 | C9 date arithmetic in code (solus/dates.py) | done (345dd06) |
| G4 | Wider redaction (headers, connection strings, JSON/env keys, prefixes, partial keys) | done (4179f84) |
| G5 | Cron: precheck gate, run history, per-job delivery | done (e09bb19) |
| G6 | Mid-loop summarising compaction | done (9a0c856) |
| G7a | Recall ranking: RRF + recency + trust | done (9e52cd0) |
| G7b | Multiple keys per provider (api_key_envs) | done (this batch) |
| G7c | Verify step before DONE | done (already built: _verify_kind, verify_step) |
| G8 | WhatsApp Cloud API channel (webhook + signature, allowlist, media in/out, no channel without credentials, 17 tests, docs/WHATSAPP.md) | done (solus/whatsapp) |
| G9 | One conversation across Telegram and WhatsApp (one session id and memory, delivery to the door he is on, cross-door approvals, edit parity, Telegram unchanged when WhatsApp is off; test_one_conversation.py) | done (solus/one-conversation) |
| G10 | Message shape on every door (one splitter: paragraphs, lines, list items, sentences, words, never a URL or a fence; WhatsApp gets its own markup, a plain fallback for the rest; test_message_shape.py) | done (solus/message-shape) |
| G11 | Newline integrity: the answer reaches storage and every door with the shape it was written in (lookup.back_claims keeps each sentence's separator; the false-secret guard tidies only inside a line; test_newline_integrity.py) | done (solus/newline-integrity) |
| K3b | Dated-fact dedupe, chat+tool dual write | done (ddf2d91) |
| Q1 | Mail/calendar/drive via MCP + free connectors | queued |
| Q2 | Voice-note ASR and photo vision input | queued |
| Q3 | Egress check, protected paths, goose deny patterns, repeat-call guard | queued |
| Q4 | Failure log (name/code/status, 10 min suppression) | queued |
| Q5 | Retry policy: Retry-After, 0.5s x2 backoff, 402 parking, no fallback after output starts | queued |
| Q6 | Late-fire reminder wording, outbox backoff | queued |
| Q7 | Stuck-loop nudge, tool-call JSON repair | queued |
| Q8 | Memory: transient write filter, expiry, archive weak inferred, MERGE/REPLACE consolidation | queued |
| Q9 | Compaction cap min(fraction, absolute), keep last 2 exchanges | queued |
| Q10 | A4, A5 retest (need failing transcripts from dogfood) | queued |
| Q11 | Quick-question side lane while a long turn runs (BREAK 1) | done (3239c20) |
| Q12 | Owner-rule merge: model elaboration merges, rule change keeps both + flags | done (3239c20) |
| Q13 | Ask routing: the rules decide on every path (R1, R4, R5, R8 of docs/ASK-ROUTING-RULES.md) | done |
| Q14 | REG-216: the verify line reads the run's fetch record, at the front turn and at delivery | done |
| Q15 | REG-217: the fare check accepts the page's two-fare cell, both numbers kept | done |
| Q16 | Phone lane: app lifecycle asks are phone requests, so the approval gate is reached | done |
| Q17 | Phone lane second half: an uninstall ask never reaches the light model | done |
| Q18 | Phone lane end to end: the ask drives from handle() to an approval card, denial leaves the phone untouched | done |
| Q19 | Reactions: a life win is a win, and a denied win is not | done |
| Q20 | Reactions: only a marked clarifying question earns 🤔, so an offer is not "he was unclear" | done |
| Q21 | Reactions: the marker covers every question needing his detail, and the decision is recorded | done |
| Q22 | The evidence guards are one chain, and the delegated answer passes it | done |
| Q23 | The four app-state guards are in the chain, so the delegated answer names what is running | done |
| Q24 | The claim-state guard appends its hedge instead of rewriting, in the run's own words, on every path | done |
| Q25 | The claim state is said once per reply, not once per claim | done |
| Q26 | Trace lines are valid JSON by construction, and the marker detector has a positive control | done |
| Q27 | Every reaction records the decision and the site that made it, so the log can answer why | done |
| Q28 | Every page read records itself: route, the count the page states, the rows the run read | done |
| Q29 | The model's own row choice is recorded: rows held, rows sent, pages | done |
| Q30 | The rows guard answers only for the task the message is about, pinned in both directions | done |
| Q31 | A bare follow-up is answered from the delivered table, not with a question for what it holds | done |
| Q32 | The album merge test waits for its send instead of sleeping a fixed 0.1s | done |
| Q33 | The delegate refusal points the turn at the delivered document instead of asking him for the city | done |
| Q34 | The search refusal points the turn at the delivered document, the third site of the same guard | done |
| Q35 | The document carries one coverage line: page states, rows read, rows in his hand, and the drop named | done |
| Q36 | The burst merge test waits for its send instead of sleeping a fixed 0.1s | done |
| Q37 | The sentences he reads speak as me: counts, hedges and source notes | done |
| Q38 | Every composed sentence is pinned for the join, not for the fact | done |
| Q39 | The chat reply is one fare and a span, not the table again | done |
| Q40 | A reply to an ask about one row names that row; a summary gets the span | done |
| Q41 | A fare with no page behind it says so in plain words | done |
| Q42 | file_done reports a path its own tools can open | done |
| Q43 | A refusal names the condition it tested, not a body it can see is full | done |
| Q44 | A path-scope failure is classified as one, not as a number that would not parse | done |
| Q45 | The document and the reply say the same thing about an unconfirmed fare | done |
| Q46 | A loop guard never ends a run that already holds its answer | done |
| Q47 | A question never mutates, and an edit reads before it writes | done |
| Q48 | A restated count is corrected from the record, never narrated | done |
| Q49 | A claim of change needs the named artefact to have changed | done |
| Q50 | A stated word count is counted from the file, not estimated | done |
| Q51 | Bookkeeping may accompany an answer, never be it | done |
| Q52 | An overclaim on a worker's evidence is shown, not withdrawn | done |
| Q53 | A bare follow-up is answered from the conversation, not with a question | done |
| Q54 | Stop lines read as English and name their tool or leave the slot out | done |
| Q55 | A wall that has a grant route names the route | done |
| Q56 | A need_access line survives delivery | done |
| Q57 | A plain-question reply keeps the findings and limits all the way to delivery | done |
| Q58 | A question about a named file uses the version sent, and conflicting copies do not ship | done |
| Q59 | A blocked result stays blocked even when the worker filed a draft before it stopped | done |
| Q60 | A drafted document goes as an attachment with a handoff, not a pasted header | done |
| Q61 | An edit blocked by write isolation says what was readable and what could not be changed | done |
| Q62 | An empty output-folder claim needs a listing from the same task and scope | done |
| Q66 | REG-265: a failed task is described once, in its own words | done |
| Q67 | REG-266: a no-change edit is failed, not done, and says which state it found | done |
| Q68 | REG-257: what a folder holds comes from a listing made in the run, not from a phrasing list | done |
| Q69 | REG-268: an edit ask is titled from its own words | done |
| Q70 | REG-244: a cut title never ends on an unfinished clause | done |
| Q71 | REG-268 (revision half): the inherited revision title goes through the same cut | done |
| Q72 | REG-269: a document ask is its own row, a question never steers, and a running title is immutable | done |
