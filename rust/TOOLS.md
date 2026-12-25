# Stick Rust Tool Inventory

Comparison against the Python reference in `backend/stick/tools.py` (~141 declared tools).

## Build Status

`cargo build` and `cargo test` could not be executed in this environment (file-only editing session). Run the build/test script next (for example `cargo test -p stick-agent`).

## Registration Architecture

All newly ported tools live in new modules under `rust/crates/stick-agent/src/`:

- `tools_approval.rs` — shared single-use, args-bound owner approval nonce helper (`ApprovalNonces`), untrusted output wrapper, RFC 3986 encoder, secret detector, and local-day parser.
- `tools_everyday.rs` — Group 1 (10 tools).
- `tools_files.rs` — Group 2 (6 tools).
- `tools_google.rs` — Group 3 (21 conditional tools).
- `tools_money.rs` — Group 4 (9 tools).
- `tools_skills.rs` — Group 5 (8 tools).
- `tools_extra.rs` — single `register(shared)` entry point wired into `lib.rs` at `Agent::new`, `rebind_ops`, and `with_config`.

Every mutating external action (`mail_send`, `mailbox_send`, `calendar_manage`, `drive_upload`, `docs_create`, `sheet_create`, `sheet_update`) and sensitive local action (`manage_schedule` `delete`/`resume`/`done`, `schedule_task` from worker, `set_setting` when `settings::card_for` returns `Some`, `edit_code`, `verify` when `risk::needs_ask`) gates through `ApprovalNonces`:

- Mint a 32-byte CSPRNG nonce (`stick_safety::crypto::random_hex(32)`) bound strictly to `(tool_name, clean_args)`.
- Strip any model-supplied `__stick_approved_nonce` before matching or running.
- Pass `risk_tier: risk::CONSENT` and empty `action_key` so Telegram never displays an "Always allow" button.
- Consume the nonce on first valid use; expired (15 min), mismatched, or replayed nonces fail closed.

No changes were made to `bgjob.rs`, `doctools.rs`, `tools.rs`, outgoing message guards, or `Cargo.toml`.

## Ported in This Pass (54 tools)

### Group 1 — Everyday (`tools_everyday.rs`, 10 tools)
| Tool | Roles | Notes |
| --- | --- | --- |
| `date_math` | front, worker | Pure `stick_core::dates` arithmetic (weekday, between, add/shift/plus/minus) matching Python phrasing. |
| `convert` | front, worker | Units offline via `stick_web::world::convert`; currencies live via `open.er-api.com` through `WebRuntime.egress`. |
| `weather` | front, worker | Open-Meteo geocoding + forecast via `WebRuntime.egress`, formatted with `stick_web::world::weather_line`, wrapped untrusted. |
| `maps` | front, worker | Nominatim geocode + OSRM driving route + haversine fallback via `WebRuntime.egress`, wrapped untrusted. |
| `day_view` | front | Combines reminders, active schedules, open commitments, open todos, and Google Calendar when connected; names unreadable sources explicitly. |
| `schedule_task` | front, worker | Uses `parse_when_simple` / `cron_next` + `store.schedule_add` with 20-active-job cap; worker calls require approval card. |
| `manage_schedule` | front | Refuses workers. Supports `list`, `pause`, `resume`, `delete`, `done`, `move`. Word-overlap + time-of-day matching with ambiguity refusal. Cards `delete`/`resume`/`done`. Tracks paused jobs in `paused_schedules` KV. **Limitation:** `action="change"` refuses honestly because `Store` trait lacks `schedule_set_cadence` (no duplicate job is created). |
| `set_setting` | front | Wraps `crate::settings` (`set`, `undo`, `list`), updates live `cfg_snapshot`; cards widening changes (`shell`, `browser`, `allowlist`). |
| `agent_settings` | front | Reads/writes `chat_settings` KV (`model`, `reasoning_level`, `fast`) and `quiet_hours` (via `settings::apply` when `loaded_from` is set, else KV + `cfg_snapshot`). |
| `react` | front, worker | Validates emoji per Python `_reaction_refusal` (incl. invisible Unicode), calls `channel.react`. |

### Group 2 — Files & Documents (`tools_files.rs`, 6 tools)
| Tool | Roles | Notes |
| --- | --- | --- |
| `read_document` | front, worker | Path-confined + `deny::refuse`, uses `stick_media::docread::read_document` + `unreadable_reason`, wrapped untrusted. |
| `search_files` | front, worker | Recursive case-insensitive substring walk skipping symlinks, binary/large files, `.git`/`target`/`node_modules`; reports total vs shown/omitted counts, wrapped untrusted. |
| `documents` | front, worker | Uses `stick_media::docanswer::{passages, ground, said}`; checks optional `claims` array and reports grounded vs NOT grounded per claim with citations. |
| `edit_document` | front, worker | Appends a slide to `.pptx` via `stick_media::docedit::edit_document_append_slide`; snapshots first via `checkpoints::snapshot` and reports rebuild note. |
| `restore_file` | front, worker | Restores one file in `out/` from `checkpoints/index.json` + `objects/<ref>`; refuses overwriting external edits unless `force=true` (snapshots current file first). |
| `send_download` | front, worker | Copies finished download from `data_dir/downloads/<name>` atomically into `work_dir`; rejects slashes, `..`, dotfiles, `.crdownload`, `.tmp`, escaping symlinks. |

### Group 3 — Google & Mailbox (`tools_google.rs`, 21 conditional tools)
- **`google_connect`** (front): offered **only** when `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` are configured. Never echoes the OAuth code back.
- **Google Workspace** (front): offered **only** when `data_dir/google_token.json` exists with a non-empty access or refresh token.
  - Mail: `mail_search`, `mail_read`, `mail_draft`, `mail_send` (always carded; supports `draft_id`, `reply_to`, `cc`, `bcc`; verifies `SENT` label on read-back).
  - Calendar: `calendar_list`, `calendar_freebusy` (with `duration` gap filtering + blind-calendar warnings), `calendar_manage` (always carded; card uses `gcal::notify_words`; enforces recurring `scope: one|following|all`; supports `create`, `update`, `delete` incl. `following` RRULE cut, `respond`).
  - Drive: `drive_search`, `drive_list`, `drive_read`, `drive_upload` (always carded; confines local path + `deny::refuse`; never overwrites; supports target `folder` id; reads back name + size).
  - Docs: `docs_read`, `docs_structure`, `docs_create` (always carded; verifies read-back).
  - Sheets: `sheet_read`, `sheet_create` (always carded; validates shape + optional initial rows with read-back), `sheet_update` (always carded; validates shape + reads back `UNFORMATTED_VALUE`).
- **Generic Mailbox** (front): `mailbox_search`, `mailbox_read`, `mailbox_send` (always carded; refuses non-empty `cc`/`bcc` instead of dropping them silently). Offered **only** when configured via `data_dir/mailbox.json` or `STICK_MAILBOX_*` env vars **and** both IMAP/SMTP hosts are loopback.

### Group 4 — Money & Plans (`tools_money.rs`, 9 tools)
| Tool | Roles | Notes |
| --- | --- | --- |
| `expense_sheet` | front, worker | Confines every path + `deny::refuse`. Reads text docs via `docread` and receipt photos via vision `Provider` when `supports_vision()` is true (otherwise marks row `[check]`, never guesses). Applies saved vendor currency only when unprinted. Exact `Dec` totals per currency (never summed across currencies). Writes CSV atomically. |
| `expense_total` | front, worker | Reads both extended and `receipt::write_sheet` CSV formats. Filters by `month` and/or `category`. Exact `Dec` arithmetic per currency; lists excluded rows and currency source counts. |
| `receipt_currency` | front, worker | Validates 3-letter ISO code, stores `receipt_currency:<vendor_key>` KV, updates non-printed vendor rows in sheet without overwriting printed currencies. |
| `commitment` | front | Refuses workers and secrets. `add`/`done`/`cancel`/`list` via `Store` trait; refuses ambiguous `find` matches. |
| `constraint` | front | Refuses workers and secrets. `add`/`remove`/`list` via `Store` trait; passes `owner=false` on remove; refuses ambiguous `find` matches. |
| `plan_update` | front, worker | Stores/updates per-task/chat checklist in KV and renders `[x]` / `[ ]`. |
| `recipe_save` | front | KV-backed (`recipes:registry`). Requires explicit `steps` (returns honest message if omitted because `lib.rs` does not capture per-turn tool logs). Rejects recursive `recipe_run`. |
| `recipe_run` | front | Recursive `{arg}` substitution in string values only. Dispatches through `front_tools` `ToolRegistry` (preserving deny/egress checks). Stops immediately at first failed step and logs per-step output in `recipes:runs` KV. |
| `recipe_list` | front | Lists saved recipes with step count, required argument, uses, and last status. |

### Group 5 — Skills & Code Help (`tools_skills.rs`, 8 tools)
| Tool | Roles | Notes |
| --- | --- | --- |
| `skill_read` | front, worker | Reads `data_dir/skills/learned/` and `bundled/`, checks disabled KV and lint/secret/injection gate, wraps learned skill body untrusted, tracks uses in KV. |
| `skill_save` | front, worker | Validates name/description/body, screens secrets and injection text, enforces 40-file cap (drops oldest), writes atomically. |
| `skill_manage` | front, worker | `create`, `edit`, `patch` (exact unique body match) with same lint/secret/injection gate. |
| `use_toolsets` | front, worker | Validates against Python `TOOLSETS` map, enforces one-way `disable` per scope in `ToolsetState`. **Limitation:** `lib.rs::run_front_loop` is not yet filtering offered specs by `ToolsetState`. |
| `tool_search` | front, worker | Searches live front + worker specs with Python-style keyword hints and `[group, role]` tags. |
| `edit_code` | front, worker | Refuses multi-file args (`paths`/`files`/`path_list`/`targets`). Plans via `codepatch::plan`, requires approval card showing unified diff, applies with snapshot + syntax-check rollback, runs optional `test` command via `codepatch::run_tests`. |
| `verify` | front, worker | Runs `deny::refuse_command`, `egress::inspect_shell`, `unconfined::refusal`, `risk::classify_shell` (cards if `risk::needs_ask`, refuses `BLOCK`), executes via `run_shell_raw`, logs to `task_event_add` and `last_verify` KV. |
| `command_history` | front, worker | Reads and renders `cmdhist:recent` KV per `cmdhist.py`. **Limitation:** `ShellTool` in `tools.rs` was not modified to append to `cmdhist:recent`, so only entries written to that KV appear. |

## Already Ported Prior to This Pass (Untouched)

Existing tools registered in `lib.rs`, `tools.rs`, `web_tools.rs`, `bgjob.rs`, `doctools.rs`, `watches.rs`:

- Core & files: `write_file`, `read_file`, `list_files`, `file_done`, `ask_document`
- Shell & code: `shell`, `execute_code`, `code_patch`, `edit_set`, `task_changes`, `explain_command`, `start_command`, `command_status`, `stop_command`, `list_commands`
- Docs & voice: `pdf`, `spreadsheet`, `slides`, `speak` (conditional)
- Web: `web_search`, `web_fetch`, `web_research`, `world_facts`, `watch_add`, `watch_list`, `watch_stop`
- Memory & decisions: `remember`, `recall`, `forget`, `fact_history`, `record_decision`, `decisions`, `history_search`
- Tasks & ops: `delegate_task`, `list_tasks`, `task_status`, `stop_task`, `note_task`, `redirect_task`, `resume_task`, `need_access`, `wait_note`, `handback`, `work_state`, `standing_rules`, `request_secret`, `generate_password`
- Scheduling & incidents: `set_reminder`, `list_reminders`, `schedule_job`, `list_schedules`, `incidents_list`, `incident_ack`

## Skipped (Why)

- **Owned by another worker (do not touch):** `memory_update`, `memory_file`, `memory_list`, `memory_pin`, `memory_age`, `memory_refresh`, `memory_export`, `memory_timeline`, `people_audit`, `person`, `group_state`, `group_memory`, `group_digest`, `his_things`.
- **Remote TLS IMAP/SMTP (`mailbox_*` on non-loopback hosts):** `tokio-rustls` is not in `rust/Cargo.toml`; `PlainImapTransport` and `PlainSmtpTransport` fail closed for non-loopback hosts, so `mailbox_*` is only offered for loopback relays (for example Proton Bridge, a local TLS tunnel, or tests).
- **Phone control (`phone_*`):** Out of scope (phone app / ADB control, not Telegram VPS backend).
- **Browser automation (`browser_*`):** Not wired in this pass (CDP lifecycle hooks are not connected in `lib.rs`).
- **Home hub (`home_*`):** `home_devices`, `home_state`, `home_turn_on`, `home_turn_off`, `home_set_temperature` require a Home Assistant client not yet ported to Rust.
- **Plugins / WASM (`plugin__*`, `wasm_tool`):** Plugin loader and WASM runtime are not yet ported.

## Still Missing (Compared to ~141 Python Tools)

- **People / messaging / recall diagnostics / misc:** `send_person`, `recall_why`, `mark_new_topic`, `follow_up`, `briefcase`, `delegate_group`, `device_status`.
- **Admin / lifecycle:** `skills_admin`, `skill_hub`, `messaging_admin`, `service_set`, `change`, `project_score`, `repeat_command`, `worktree`.
- **Code review / hygiene / patch export:** `edit_code_set`, `export_patch`, `verify_code`, `review_code`, `fix_finding`, `review_change`, `fix_change_finding`, `hygiene_sweep`, `hygiene_gate`, `hygiene_fix`, `fix_batch`, `review_conventions`, `propose_conventions`, `pre_push_review`.
- **Files / media extras:** `read_receipt` (standalone; receipt parsing is wired inside `expense_sheet`), `project_map`, `image_generate`.
- **Dynamic families:** `browser_*`, `phone_*`, `mcp__*`, `home_*`, `plugin__*`, `wasm_tool`.

## Follow-Up Integration Hooks

1. Add `Store::schedule_set_cadence` and `Store::schedules_all` so `manage_schedule change` mutates repeat cadence in place and `list`/`resume` see schedules paused before this build.
2. Have `ShellTool` (`tools.rs`) append redacted run/refusal rows to `cmdhist:recent` KV for `command_history`.
3. Capture per-turn tool calls in `lib.rs` if `recipe_save` without explicit `steps` is needed.
4. Filter `run_front_loop` offered specs using `ToolsetState` for runtime enforcement of `use_toolsets`.
5. Add `tokio-rustls` if remote TLS IMAP/SMTP is needed without a local tunnel.
6. Confirm a vision-capable provider is wired for `expense_sheet` photo transcription (non-vision setups safely mark image rows `[check]`).
