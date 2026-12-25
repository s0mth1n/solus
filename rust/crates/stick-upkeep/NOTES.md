# `stick-upkeep` Port Notes

Ported from `backend/stick/` to keep the running Rust Telegram daemon self-guarding without touching either excluded area (background jobs/delivery or memory/knowledge).

## Ported

| Rust module | Python reference | Daemon wiring / notes |
| --- | --- | --- |
| `src/providerenv.rs` | `providerenv.py` | Loaded in `stick/src/main.rs::run_daemon` before `any_usable`, `ProviderChain`, and `TelegramClient`. Writes `provider_env.json` atomically (`0600`), tracks `_rotated` so app-rotated values beat stale deploy env, and registers keys in both `stick_safety::redact` and `stick_core::redact`. |
| `src/pricing.rs` | `pricing.py` | Cached snapshot loaded at boot in `run_daemon`; non-blocking best-effort `refresh()` spawned through `stick_web::Egress::guarded_get` with `MAX_BODY` cap (16 MiB) and last-good fallback. Includes `usage_rates_map()` bridge to `stick_store::usage::Rates`. |
| `src/dirlock.rs` | `dirlock.py` | Claimed in `run_daemon` before `SqliteStore::open` and released on shutdown; `stick/src/ops/health.rs::lock_state` now delegates to `dirlock::state`. Uses a minimal `#[cfg(unix)] extern "C"` block for `flock`/`fcntl`/`kill` (no `libc` dep, works on Rust 1.75). Reentrant per real path, supports inherited claims (`STICK_DIRLOCK_FD`/`STICK_DIRLOCK_DIR`), falls back to `unlocked <reason>` when locking is unsupported. |
| `src/diskguard.rs` | `diskguard.py` | `boot_line()` runs at boot in the `jobs` loop and notifies via `autonomous_say(..., "safety", ...)`. Uses portable `df -Pk` instead of `statvfs` FFI; never deletes anything. |
| `src/diskfull.rs` | `diskfull.py` | `say_once()` runs at boot in the `jobs` loop. Recognizes `ENOSPC`, `EFBIG`, `EDQUOT`, and SQLite/OS full-disk strings; bounded KV spill (`MAX_SPILL = 200`); atomic `.part` + `fsync` + rename `write_file`. |
| `src/receipts.rs` | `receipts.py` | Queries `turns`, `messages`, `audit`, `constraints`, `memory`, `tasks` via `SqliteStore::with_conn` plus `log.jsonl`, formatting times in owner timezone via `stick_core::tz`. |
| `src/unitrecord.rs` | `unitrecord.py` | Runs `systemctl show <unit> -p Result -p ExecMainCode -p ExecMainStatus` with a bounded timeout at boot (off-loop via `spawn_blocking`) when `prev_exit` indicates an unclean stop without a clean-stop marker or crash note. `line()` returns `Err` on unknown cause; caller falls back to `killed_line()`. |
| `src/review.rs` | `review.py` | Per-file checks (`swallowed exception`, `resource leak`, `unhandled path`, `race`, `unsupported claim`, `test cannot fail`) backing `hygiene` and `hygienegate`. Read-only; Rust regexes rewritten without lookarounds. |
| `src/hygiene.rs` | `hygiene.py` | Conservative repo-wide Python sweep with `skipped` accounting (`string`, `public`, `decorated`, `dunder`, `entry`, `test`), duplicate normalized top-level defs, `review_text` findings, and `TODO`/`FIXME`/`XXX`/`HACK`. |
| `src/hygienegate.rs` | `hygienegate.py` | Read-only `git diff --name-only` / `git show` per-file debt delta scorer (bounded 60s timeout); never judges dead code or untracked files. |
| `src/configguard.rs` | `configguard.py` | Wired into `run_daemon`: snapshots last-good config on clean load, performs at most one rollback on load error (keeping `config.rejected-*.yaml`), and emits the one-shot restore note in the `jobs` loop. |
| `src/crashnote.rs` | `crashnote.py` | Wired into `run_daemon`: reads `last_crash.json` / `last_stop.json` at boot to distinguish deploys from kills independently of SQLite, and writes `last_stop.json` on clean shutdown. |
| `src/modes.rs` | `modes.py` | Wired into `run_daemon` right after `SqliteStore::open`: tightens `data_dir` to `0700` and files to `0600` (group-shared subdirs like shell `out/` keep `0640` for files; symlinks skipped). |
| `src/windowcheck.rs` | `windowcheck.py` | Boot-time context-window floor formatter (library export, awaiting measured floor hookup). |
| `src/contextfiles.rs` | `contextfiles.py` | Context-file threat scanner over `stick_core::threatscan::scan(..., "context")` (owner warns and loads; product/project refused). |

Workspace and daemon files updated: `rust/Cargo.toml`, `rust/crates/stick/Cargo.toml`, `rust/crates/stick/src/main.rs` (`#![deny(unsafe_code)]` preserved), `rust/crates/stick/src/ops/health.rs`. No chat commands were added, and no existing tests were modified or deleted.

## Skipped (why)

- **`update.py` (and `upgrade.py`, `releases.py`)**: Wraps `git` + `sudo -n bash deploy/install.sh --upgrade` for the Python checkout installer. The Rust daemon is a single compiled binary, adding a user command is forbidden, and `stick_core::buildinfo` already handles version/sha reporting.
- **Developer / operator CLI tooling** (not imported by the running Telegram agent): `boxreport.py`, `envcheck.py` (checks `requirements.txt`), `crashdump.py` (Python `faulthandler`), `prepush.py`, `walimport.py`, `walcompare.py`, `workerd.py` (Rust runs workers as Tokio tasks), `installcheck.py`, `rehearsal.py`, `soak.py`, `scoreboard.py`, `scoreline.py`, `lookup_asks.py`, `lookup_devset.py`, `lookup_exam.py`, `lookup_metrics.py`, `diffreview.py`, `reviewfix.py`, `fixbatch.py`.
- **Phone app, WhatsApp, and off-by-default extras**: `embed.py` (Android), `messaging.py` (app Messaging page), `onboarding.py` (app Telegram setup), `mirror.py` (app event mirror), `whatsapp.py` / `waimport.py` / `waonboard.py`, `userbot.py`, `hooks.py` / `hook.py` / `hook_coalesce.py` / `hook_mcp_events.py`, `channels.py` (Matrix/Teams), `pairing.py` (off by default when `unknown_senders: "silent"`), `gateway.py`, `telemetry.py`, `home.py`, `a2a.py`, `mcp_sdk.py`, `mcp_server.py`, `plugins.py`, `wasm.py`, `embedding.py`, `browser_ax.py`, `browser_ops.py`, `skillhub.py`, `skillimport.py`, `skilllint.py`, `skillledger.py`, `skillprovenance.py`.
- **Excluded areas (owned by others — untouched)**:
  - Background jobs & message delivery: `bgjob`, `rows`, `watch`, `outgoing`, `outbound`, `silence`, `reacts`, `bgtasks`, `runstate`.
  - Memory & knowledge: `index`, `vault`, `memfiles`, `curator`, `dream`, `people`, `groups`, `periods`, `pageparse`, `sysprompt`, `prompts`, `style`, `timeline`.

## Missing / Not Yet Wired

- **Blocked on excluded areas**: `why.py` (depends on `said`/`outbound` delivery records), `procs.py` (depends on `bgjob`), `threads.py` (depends on `people`).
- **Awaiting integration points**:
  - `pricing::usage_rates_map(&pricing::current())` is not yet passed into `stick-llm` / `stick_store::usage::record_call`.
  - `windowcheck::line` is ready for startup once `stick-agent` reports its measured rules+tool-schema token floor.
  - `contextfiles::vet` is ready for the memory/knowledge team's `sysprompt`/`prompts` loader.
  - `diskfull::spill` / `diskfull::drain` are not yet hooked into every store write path.
  - `stick/src/ops/doctor.rs` still has its own per-file permission check rather than calling `modes::harden` directly.
- **Unported agent conveniences** (not required for daemon startup/upkeep; `facthistory`, `incidents`, and shell quoting already exist in `stick-store`/`stick-agent`/`stick-safety`): `verify.py`, `plan.py`, `cmdhist.py`, `filefind.py`, `projindex.py`, `codecheck.py`, `patchfile.py`, `conventions.py`, `conventionsfile.py`, `toolsearch.py`, `gitrun.py`, `worktree.py`, `filelinks.py`, `downloads.py`, `recipes.py`, `board.py`, `generations.py`, `retrycmd.py`, `turnreview.py`, `refresh.py`, `export.py`, `approvals_suggest.py`, `deadmark.py`, `modelcaps.py`, `summ.py`.
- **Build/test status**: `cargo build` and `cargo test` were not run in this session (file-only access; no shell execution permitted).
