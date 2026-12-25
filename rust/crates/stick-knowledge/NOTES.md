# stick-knowledge port notes

Ported from `backend/stick` into the new workspace crate `rust/crates/stick-knowledge`.
The Python is the source of truth for behavior; every module has unit tests with no
live network. All 13 requested modules were ported and the whole workspace tests pass.

| Module | Status | Ported / skipped |
| --- | --- | --- |
| `index` | ported | `hashed_embedder`, chunk vectors (`document_vectors`), `index_chunks`, keyword/hybrid search, `retrieve`, `encode_vec`/`decode_vec`. Skipped: Gemini network embedder (no live network in tests; deterministic local trigram embedder gives the same interface and cosine search). |
| `vault` | ported | `slugify`, render/parse, read/write pages, `route`, `append_fact`, `archive_fact`, `scrub`, `page_recall`, `search`, `list_pages`, `subgraph`, `vault_pages`/`vault_fts` indexing. Skipped: git versioning and git commits (single-process Rust build has no git dependency; files are still the source of truth). |
| `memfiles` | ported | SOUL/USER/MEMORY/PEOPLE/PROJECTS read/write, size caps, backups/versions/restore, stale-mtime check, `agent_edit`, settings, `prompt_block`, `seed`, `forget`, `recall_lines`. |
| `curator` | ported | `make_name`, `build_draft`, `propose`/`approve`/`delete`/listing/get, injection/secret gate, approved skill files, `context_for`. Skipped: Hermes/GitHub skill sync (developer-only tooling, network). |
| `dream` | ported | `parse_proposal`, evidence-gated `apply_proposal` (tentative adds, archive-only drops/retires, people), `dream` nightly pass, `consolidate`, `fold_steps`, `recovery_note`, `parse_probe`. Skipped: `paraphrase_probe` quality harness (developer-only diagnostic). |
| `people` | ported | ensure/find/merge/split, facts, summary/answer, `mentions_in`, `promises_in`, `follow_up`, `close`, `due`, `render_due` over `people`/`person_facts`/`commitments`. |
| `groups` | ported | `strip_address`, `addressed`, opt-in `gate`, state, `note_invite`, enable/disable, `log_message`, `digest`, `render`, bounded `memory`, `group_notes`, `forget`. Skipped: WhatsApp invite plumbing (WhatsApp is off). |
| `periods` | ported | `estimate_tokens`, `day_bounds`, `week_days`, `input_hash`, `transcript`, night gate/ceiling (`NightGate`, `FoldError::NightCeiling`/`UnknownUsage`), `fold_day`, `fold_week` with change re-hash. |
| `pageparse` | ported | `page_text`, Cell/ParsedRow/ParseResult, `parse_page`, `locate`, `re_extract`, `check_row`, `stated_minutes`, `reader_sentence`, repeats/claim/loose tracking. Skipped: Python's non-flight fallback heuristics (owner need is flight pages). |
| `sysprompt` | ported | `budget_chars`, `min_window`, `fit`, `render`, `classify`, `Recorder`, `assemble`, `DROP_ORDER`, `MARKERS`, never-dropped rules. |
| `prompts` | ported | FRONT rules (phone-specific commands/rules dropped), WORKER rules, `capabilities`, `now_block`, `front_system`, `worker_system`. Preserves the owner-word/verify-records rule. Skipped: phone/Android control rules (phone control is off by owner decision). |
| `style` | ported | `case_lead`, `narrates_machinery`, `clean_reply` (openers, restated opening, emoji/markup outside code fences), fence-safe mapping. |
| `timeline` | ported | `period`, `learned` (facts, corrections, commitments), `render` (honest empty answer, oldest left-out count). |

## Wiring into stick-agent

- `style::clean_reply` runs on front replies before delivery.
- `prompts::front_system` + `prompts::now_block` + `memfiles::prompt_block` feed the front system prompt.
- `memfiles::seed` runs on first owner message.
- `curator::context_for` adds approved skills to the worker prompt.
- `index::index_chunks` runs after document indexing; `index::hybrid` powers `ask_document`.
- `vault::append_fact` records extracted facts from the owner.
- `people::promises_in`/`follow_up` capture owner promises.
- `groups::log_message`/`gate` handle group chats (opt-in only).
- `dream::recovery_note` is added after history compaction.
- A background `knowledge` loop runs `dream`, `consolidate`, and `periods::fold_day` every 6 hours when not paused.
- `Store::db_path()` was added to `stick-core::Store` (default `None`) and implemented in `SqliteStore`, so knowledge modules open the same SQLite file without editing `stick-safety`.
