# Provenance: what Solus took from other open-source agents

Reuse type: **idea** = reimplemented from scratch in Solus (all current
entries; most surveyed agents are TypeScript/Go/Rust, so their code could
not drop into a Python project anyway). **code reused** = vendored verbatim
with copyright/license headers and a NOTICE entry; only MIT/Apache-2.0/BSD
code is eligible, per the owner's rule. kern-ai has no license file, so it
stays idea-only forever, from public docs alone.

| Project | License | Reuse | What Solus ported | Where |
|---|---|---|---|---|
| Nod (nod.n8n.io) | Apache-2.0 (docs) | idea | Approvals with standing "always" rules, schedules with skip-if-overlap, bundled + learned skills, tentative worker memory, history_search, poll backoff + persisted offset, trace log | agent.py, store.py, tools.py, skills/ |
| NousResearch/hermes-agent | MIT | idea | Inline-keyboard approvals, command menu, 👀 reaction + typing keepalive, album debounce, burst-text merging, edited messages, group mention gating, reply-to-origin delivery, photos as photos, ASR hook, MarkdownV2 fallback | telegram.py, agent.py |
| HKUDS/nanobot | MIT | idea | (surveyed: web UI, MCP, Dream memory) - not ported: web UI and MCP don't fit a 66MB phone agent; memory consolidation covered by kern/Letta ideas instead | - |
| sipeed/picoclaw | MIT | idea | Rule-based light-model routing for casual chat (light provider flag), sensitive-data redaction in tool outputs, sub-agent status query (already present as task_status) | llm.py, agent.py, tools.py |
| zeroclaw-labs/zeroclaw | Apache-2.0 | idea | Provider fallback chain with cooldowns (predates this survey), data-directory workspace boundary for file tools (predates); surveyed: sandboxing, SOP engine - too heavy for Termux | llm.py, tools.py |
| oguzbilgic/kern-ai | none (all rights reserved) | idea | Heartbeat self-review loop (opt-in, speaks only when useful), /wyd status line, quiet-unless-addressed group gating (via Hermes batch) | agent.py |
| CopilotKit/openfuse | MIT | idea | Crash recovery of interrupted tasks on boot (its SQL-lease idea), URL watches with dedup alerts and failure backoff (its Goals & Tracking) | agent.py, store.py, tools.py |
| Letta / MemGPT | Apache-2.0 | idea | Core memory block: small agent-editable profile injected into every conversation (memory_update tool); archival recall + conversation history_search already present | agent.py, store.py, tools.py |
| openclaw/openclaw | MIT | idea | Surveyed: gateway/control-plane architecture - not applicable to a single-phone agent; channel philosophy matches Solus's Telegram-only front | - |
| Phone ref table + irreversible-action gate | wangzan101/mika | Apache-2.0 | idea, ported to Python (changed) | RefStabilizer, IrreversibleDetector, RiskJudge reimplemented in solus/phone.py with English tables, a short Chinese subset and a fail-closed approver; changes listed in the module docstring |

## Feature-level log (2026-12 memory/prompt/subsystem surveys)

| Feature | Source (file/doc) | License | Taken | Commit | Test | Status |
|---|---|---|---|---|---|---|
| Case-insensitive untrusted-tag neutraliser on memory/people/reports/pages | Nod src/shared/untrusted.ts | Apache-2.0 | idea | 3ce349f | test_fixes.py::test_untrusted_wrap_escapes_tag_variants | shipped |
| Per-run random token on worker owner-updates | Hermes steer marker (agent/prompt_builder.py) | MIT | idea | 3ce349f | test_fixes.py::test_worker_owner_update_carries_a_per_run_marker | shipped |
| Cache order: stable blocks first, volatile memory last | Hermes tier order; OpenClaw cache boundary | MIT | idea | 3ce349f | test_fixes.py::test_front_system_prompt_stable_prefix | shipped |
| Group observe mode (rolling in-memory buffer of unmentioned group chatter, untrusted-wrapped context on mention turns) | Hermes observe_unmentioned_group_messages | MIT | idea | - | done (b965ce6) | tests/test_pairing.py (3), tests/test_fixes.py::test_group_context_reaches_the_front_untrusted_wrapped |
| Forum topics (message_thread_id carried from inbound into every outbound payload) | Telegram Bot API forum topics; Hermes thread carry | MIT | idea | - | done (1970f9f) | tests/test_pairing.py (2) |
| Worker message-tree checkpoints + boot resume | benchmark research loop 12-08 (owner-approved); OpenFuse SQL leases (already tracked) | - | idea | - | done (ed6db0c) | tests/test_fixes.py (3) |
| Hedged front start (first two same-tier healthy providers race, first valid first byte wins, loser cancelled) + first-byte timeout independent of whole-call timeout | benchmark research loop 12-08 (owner-approved) | - | idea | - | done (pending commit) | tests/test_llm_provider.py (3) |
| FRONT rules renumbered, grab-bag rule split | prompt survey #2 (Nod structure) | Apache-2.0 (docs) | idea | 3ce349f | test_fixes.py::test_front_prompt_rules_numbered_sequentially | shipped |
| Write-time supersede: FTS top-5 candidates, one light call, superseded_by + valid_to, old row kept | Nod reflect ops; Graphiti/Zep bi-temporal edges | Apache-2.0 / Apache-2.0 | idea | 4476b59 | test_fact_dedupe.py::test_write_time_supersede_replaces_old_job, test_supersede_sets_valid_to_and_keeps_history, test_supersede_candidates_fts_top5_live_only, test_supersede_check_keeps_unrelated_fact, test_supersede_check_never_retires_owner_row_for_outside_fact, test_remember_tool_turn_runs_supersede_check | shipped |
| Dream pass reconciles confirmed rows; every op cites source msg id + verbatim quote else dropped; archive never delete | Nod reflect/repair jobs | Apache-2.0 (docs) | idea | 87ba286 | test_dream.py::test_dream_retire_confirmed_only_with_verified_quote, test_dream_adds_without_evidence_are_dropped, test_dream_adds_carry_their_verified_source_message | shipped |
| Git-versioned markdown entity vault; commit per dream run and correction; /memory-log, /memory-restore | HKUDS/nanobot gitstore.py | MIT | idea | ca383c3 | test_vault.py::test_git_commit_log_and_restore, test_git_commit_no_repo_no_git_never_raises | shipped |
| Frozen stable prompt block per session | Hermes prompt_builder | MIT | idea | - | planned | planned |
| One derived FTS5 (porter) index over pages, facts, raw messages; keyword-only, abstain on no score | sipeed/picoclaw seahorse-memory; basicmachines-co/basic-memory; OpenClaw keyword fallback | MIT / MIT / MIT | idea | - | solus/vault.py search(), store.py vault_fts_* | done |
| Cursor-based consolidator never ingests own output | HKUDS/nanobot cursors | MIT | idea | - | solus/dream.py consolidate() | done |
| Write-time injection scan on memory writes | Hermes threat scan | MIT | idea | - | solus/store.py looks_injection | done |
| Cron name ranges (MON-FRI, JAN-DEC) case-insensitive | subsystem survey 1 #1 | - | own fix | - | planned | planned |
| Missed-slot catch-up with grace clamp + late status | Hermes missed-fire handling | MIT | idea | - | planned | planned |
| One-shots deactivate after outcome, refire once on boot | OpenClaw | MIT | idea | - | planned | planned |
| Watch baseline at save; 'changed' hashes extracted text | Nod; changedetection.io | Apache-2.0 / MIT | idea | - | planned | planned |
| Permanent-request class (404/409/413/422/400) with no retry/cooldown; retired-model 24h bench | LiteLLM; nanobot NON_FALLBACK; OpenClaw | MIT / MIT / MIT | idea | - | planned | planned |
| Durable result delivery (delivered flag + boot sweep re-deliver) | OpenClaw announce; Hermes admission recovery | MIT | idea | - | planned | planned |
| Group observe mode (rolling in-memory buffer, untrusted-wrapped) | Hermes observe_unmentioned_group_messages | MIT | idea | - | planned | planned |
| Front toolset gating (use_toolsets, settings group off by default) | Nod tool loading; PicoClaw BM25 tool search | Apache-2.0 / MIT | idea | - | done (pending commit) | tests/test_toolsets.py, tests/test_fixes.py |
| Worker STATUS DONE/PARTIAL/BLOCKED line, code-validated with one retry | Mika ReportPolicy; Spacebot set_status; OpenClaw child-end | Apache-2.0 / MIT / MIT | idea | 5524017, 4118cf8, 2c7eff8 | test_fixes.py::test_worker_status_line_parsed_and_stripped, ::test_worker_missing_status_line_retries_once_then_partial, ::test_worker_weak_nudge_reply_never_replaces_the_report | shipped |
| Worker report wrapper (keep claim with source, could-not-verify stays) | nanobot subagent_announce; Spacebot retrigger | MIT | idea | 6246388 | prompt rule + relay test (prompt survey #13) | shipped |

Rejected in these surveys: vector DBs and graph engines (footprint), mem0-style ADD-only accumulation, whole-MEMORY.md single-call rewrites (nanobot PR 2717 lost facts), LiteLLM latency/cost strategies and credential pools, webhook/stream triggers, shell jobs, per-job model pin UI, progressive stream-editing to Telegram, ASCII table boxing, /sethome, clarify tools (he prefers fill-gaps), execute_code/Code Mode, Mika teams/critic loops, forked-context children, memory eating its own summaries, embeddings by default.

## Deliberately not ported
- Streaming reply edits (Hermes, OpenClaw): violates the one-ack rule.
- MCP servers (nanobot, picoclaw, zeroclaw): process overhead doesn't fit 3GB RAM.
- OS-level sandboxes (zeroclaw): Landlock/Bubblewrap unavailable in Termux.
- Crypto tool receipts (zeroclaw): overhead without a threat model that needs it.
- Voice-note replies (kern): no free TTS; ASR inbound only.
- Closed products (ChatGPT/Grok bots etc.): out of scope per owner instruction.

| 2026-12-08 | honest forced-final status (W1) | worker-tools survey of nanobot + Spacebot failure handling ("partial results or iteration limits do not mean completion") | MIT / MIT (behavior only, no code) | _forced_final returns done only for the delivered reason; caps deliver files with an honest failure line | this commit | tests/test_core.py::test_step_exhaustion_still_delivers, ::test_drifty_loop_capped_and_delivers | done |
| 2026-12-08 | no task ids in user-visible text (W2) | worker-tools survey (Mika ReportPolicy, Nod "only a checked result") | MIT / MIT (behavior only) | "Still on it", task lists, cap and approval lines name the title, never the id | this commit | grep tg.send strings for #{ = zero | done |
| 2026-12-08 | permanent-request 4xx class (provider routing 1-3) | LiteLLM + nanobot NON_FALLBACK kinds, OpenClaw | MIT (behavior only) | 404/409/413/422 and non-context 400s skip retry and cooldown, retired-model 404 benches 24h, context-length detection requires length wording | this commit | tests/test_failure_paths.py (permanent_4xx, content_filter, chain_exhaust) | done |
| 2026-12-08 | durable result delivery (subagent-pool 1) | OpenClaw announce, Hermes admission recovery | MIT (behavior only) | tasks.delivered flag, _deliver_inner marks after send, boot sweep re-delivers done-undelivered once | this commit | tests/test_restart_recovery.py (redelivered_once, no_duplicate) | done |
| 2026-12-08 | download URL policy (browser survey 3) | OpenClaw final-URL validation | MIT (behavior only) | Fetch.enable at request stage gates every request URL through check_url before continue; internal addresses fail the request and surface "download blocked" | this commit | tests/test_browser.py::test_fetch_gate_blocks_internal_download | done |
| 2026-12-08 | recall redaction + deliverable secret scan (security survey 11) | picoclaw sensitive-data filtering (redact already in-repo) | MIT (behavior only) | history_search hits and summary hits pass through redact() at read time; _final_check scans deliverable text (pdf-extracted, raw for text files) and a secret hit bounces once then fails without shipping the file | this commit | tests/test_fixes.py::test_history_recall_redacts_secrets, ::test_final_check_scans_deliverable_for_secrets | done |
| 2026-12-08 | summary-roll secret redaction at write time + prose-label patterns (dogfood 12-08 M3); question-turn save guard (dogfood 12-08 T2) | picoclaw sensitive-data filtering, MIT (behavior only, no code) | store.chat_summary_set redacts at write; redact.py prose labels; tools._remember/_auto_remember question guard | tests/test_fixes.py::test_summary_roll_redacts_secrets_at_write, ::test_question_turn_is_never_saved, ::test_auto_remember_skips_questions | done |
| 2026-12-08 | semantic recall lane (benchmark B3) | surveyed memory rebuild step 5 shipped FTS-only by design; the benchmark-approved best-idea pick adds the vector lane every serious local-memory agent pairs with lexical recall (all-MiniLM-L6-v2, local and free) | CC-BY-4.0 model card / Apache-2.0 model code (behavior only, original code) | solus/embedding.py: WordPiece + ONNX mean-pooled embeddings; store: memory_vec via sqlite-vec, embed at remember/edit time (dream adds included), cosine-floor merge after FTS with superseded rows excluded; lane optional, FTS untouched as fallback | this commit | tests/test_embed.py (paraphrase Malaka Spice, supersede respect, FTS dedupe, tokenizer, fallback) | done |
| 2026-12-08 | grouped delegate with shared kv briefcase + sibling STATUS lines (benchmark B4) | benchmark-approved pick from the subagent-pool survey line (OpenClaw announce / Hermes admission recovery shaped single-task delivery; B4 adds the sibling group) | MIT (behavior only, original code) | delegate_group front tool creates 2-6 sibling tasks with the full roster in each brief; briefcase worker tool (set/get/del/list over briefcase:<gid>: keys) with per-task STATUS lines riding every reply; depth 1 enforced by catalog (no delegate tool reaches a worker) | this commit | tests/test_grouped_delegate.py (roster, shared keys, STATUS lines, ungrouped error, depth) | done |
