# Progress: survey change lists + dogfood defects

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
| G4 | Mid-build context isolation: new request answered with build content | queued |
| T1 | (canonical T-list lives with dogfood) | pending list |
| T2 | Question misread as note ("who do i call..." -> "Saved.") | done (faffd6f) |
| T3-T7 | (canonical T-list lives with dogfood) | pending list |
| T8 | T8a starvation-shaped fail | skipped (unproven: timer-dependent, box suspension) |

Hang thread defenses (kept, verified): watchdog thread + reaper + stall/drop notes (d845dd2, e04ba18, dcb99ea, 5524017), browser URL checks off-loop (b87ff13). Sqlite/front-path loop migration: skipped (root cause was box suspension).

## Memory survey (8 steps, order fixed)

| # | Item | Status |
|---|---|---|
| 1 | Write-time supersede: FTS top-5 candidates, one light call, superseded_by + valid_to | queued |
| 2 | Dream pass: confirmed rows only, source msg id + verbatim quote, archive never delete | queued |
| 3 | Markdown entity vault + SQLite rows as WAL/index, single writer CAS | queued |
| 4 | Git versioning per dream pass, /memory-log, /memory-restore | queued |
| 5 | One derived FTS5 (porter) index, ~600 tok cap, abstain on no score | queued |
| 6 | Prompt order: stable blocks first, volatile recall last | done (3ce349f) |
| 7 | Cursor-based consolidator, never ingests own output | queued |
| 8 | Injection scan on memory writes | queued |

## Prompt survey (16 changes)

| # | Item | Status |
|---|---|---|
| 1-12 | Nod-style prompt pick: delegate on step one, one ack, untrusted wrapper everywhere, done only on tool result; renumber + split; volatile blocks last | done (3ce349f and earlier prompt passes) |
| 13 | Source-preserving relay (could-not-verify stays) | done (6246388) |
| 14 | Reply style: outcome in one line, no invented failure cause | done (6246388) |
| 15 | Batch header "N messages, handle each" + escape forged label lines | in progress |
| 5+16 | Worker STATUS DONE/PARTIAL/BLOCKED line, one nudge then PARTIAL; BLOCKED fails honestly; weak retry never replaces the report; FRONT outstanding-ask rule | done (5524017, 4118cf8, 2c7eff8) |

## Worker layer + tools survey (W1-W4, changes 17-25)

| # | Item | Status |
|---|---|---|
| W1 | Honest forced-final status (no bare done on caps/repeats) | done (190202a, 3904b37) |
| W2 | No task ids in user-visible text | done (190202a) |
| W3 | Product/price block out of worker prompt, into a skill | queued |
| W4 | Front told worker cap, queueing, results-arrive-never-poll | queued |
| 17-25 | Worker-tools change list (tests attached to survey) | in progress (shipped with W batches 190202a, 3904b37; remainder queued) |

## Subsystem surveys (17)

| # | Area | Items | Status |
|---|---|---|---|
| 1 | Scheduler/reminders/watches: cron name ranges; missed-slot catch-up; one-shot completion; watch baseline; changed-watch visible-text hash | 5 | done (280c650, 6992af3) |
| 2 | Provider routing: permanent-request 4xx class; retired-model 24h bench; context-length wording gate | 3 | done (168bce5) |
| 3 | Subagent pool: durable result delivery | 1 | done (813b467) |
| 3 | Subagent pool: default worker cap 4 + queue notice; per-task provider pin | 2 | queued |
| 4 | Channels: group observe mode; forum topics (message_thread_id) | 2 | queued |
| 5 | Tool set: front toolset gating (use_toolsets, settings off); parameter descriptions | 2 | queued |
| 6 | Browser: download URL policy (P1) | 1 | done (6af5def) |
| 6 | Browser: occlusion filter; shadow DOM recursion | 2 | queued |
| 7 | Phone control: notifications read; camera snap; contacts/calllog/sms/location reads; _MCP_DENY last line | 4 | queued (after phone_mcp list=true on the real path) |
| 8 | Voice: tts.py (Edge TTS); voice-out policy + /voice; sendVoice; silent text fallback | 4 | queued |
| 9 | Files: xlsx row output; Noto Devanagari TTF; scanned-PDF honesty | 3 | queued |
| 10 | Skills: skill_update through draft approval; frontmatter inline lists; docs note | 3 | queued |
| 11 | Security: history recall redaction; deliverable secret scan | 2 | done (21eb27f) |
| 12 | Backups: off-host Telegram copy; verify-restore; doctor backup check; restore docs | 4 | queued |
| 13 | Import: memory_import(markdown); appapi + Telegram upload route; tentative-facts reuse | 3 | queued (after memory rebuild) |
| 14 | UI: /v1/sessions/snooze; skill edit endpoint; attention badge | 3 | queued |
| 15 | Update/recovery: auto-restore on corrupt DB | 1 | queued |
| 15 | Update/recovery: weekly update check | 1 | skipped unless a repo token is configured (repo is private, unauthenticated API 404s) |
| 16 | Logging: stdout mirror; nightly rollup + doctor 7-day; killed-boot notice | 3 | queued |
| 17 | Cost: cap-blindness warning; Sunday spend digest | 2 | queued |

## Queue order (owner, 12-08)

hang repair (closed: box suspension) -> scheduler/provider/pool (done) -> browser P1 (done) -> secrets 1-2 (done) -> prompt 15 -> G4 + subagent-pool remainder -> memory rebuild (1-5, 7-8) -> toolset/channels -> backups+recovery -> files -> import -> phone -> voice -> skills -> logging -> UI -> cost.
