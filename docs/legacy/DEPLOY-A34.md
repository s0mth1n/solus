# Deploying Solus on the A34 (Termux)

Target: Samsung Galaxy A34, plain Termux (no proot, no root), Tailscale SSH
already working, Hermes already installed and running (do not disturb it;
Solus is a separate bot and process).

## 1. Code

```sh
cd ~ && git clone https://github.com/s0mth1n/solus-agent.git solus && cd solus
```

Private repo: use the vault GitHub PAT (vault write-file on the deploying
agent's side) or copy a tarball over the existing SSH link. Never put the
token in the repo, chat, or Termux history (`HISTFILE` off or prefix the
command with a space).

## 2. Telegram bot: reuse @Itsahermesbot (Hermes is stopped)

Hermes is stopped, so Solus takes over its bot. Never run both against the
same token: two pollers on one token steal each other's updates.

- Stop Hermes fully (its run loop and watchdog) before starting Solus.
- Copy the bot token from the Hermes config on the phone into
  `~/.solus.env`: `export SOLUS_TG_TOKEN=...`
- `chmod 600 ~/.solus.env`. Token never in chat, never in config.yaml.
- To roll back: stop Solus, start Hermes. Same bot, no token churn.

Find the owner's Telegram user ID from the Hermes config on the phone
(it already restricts to his account) and put it in `config.yaml`
`telegram.allowed_users`.

## 3. Model keys

All stay on-device, sourced from `~/.solus.env`:

- `NVIDIA_API_KEY`: copy from the Hermes config already on the phone
  (same key, no chat transit) or vault write-file "Hermes phone NIM key".
- `GEMINI_API_KEY` / `GROQ_API_KEY`: optional fallbacks, vault write-file
  on the deploying agent's side if sandbox-allowed, else skip them; Solus
  runs fine on NIM alone.
- Set `providers[].model` in config.yaml to the exact model IDs that
  already work on this phone (check Hermes config for the current NIM
  model name). The example file has placeholders.

## 4. Setup + start

```sh
sh scripts/termux-setup.sh   # python, deps, Termux:Boot autostart
cp config.example.yaml config.yaml   # then edit: allowed_users, model IDs
sh scripts/run.sh                  # restart loop; Ctrl-C to stop
```

Termux has no zoneinfo database and no `tzdata` package for it, so the time
zone data has to come from Python: `pip install -r backend/requirements.txt`
installs `tzdata`, and `zoneinfo` reads it. Without it every turn refuses
with the reason named (it says the database is missing and names this fix),
which is how the first phone install died before the model was ever called
(#293).

Phone-side one-timers (already done for Hermes, verify only):
Developer Options > child process restrictions off; Termux battery
Unrestricted; Termux:Boot installed and opened once.

## 5. Smoke test (real Telegram, his account)

1. `hi` -> one short reply, nothing else.
2. `remind me in 1 minute to stretch` -> ack, reminder fires in ~1 min.
3. `compare vaultwarden and bitwarden cloud, make a PDF` -> exactly one ack
   ("On it..."), no narration; ~2 min later one verdict line + a tappable PDF.
   Open the PDF: title, pick box, table, numbered dated sources.
4. While that runs: `you there?` -> answered immediately (chat stays free).
5. `/tasks` -> ledger. `/stop` mid-task -> "Stopped 1 task(s)." and no late
   delivery. `/new` -> fresh session but memory recall still works.
6. `/model` -> provider chain health.
7. RAM: `proot`-free, expect < 200 MB RSS for the python process.

## 6. Coexistence with Hermes

Both idle-light. Solus has no fixed worker cap by default. If the phone
gets hot or RAM-tight, set `limits.workers` to 2 (or 1) in config.yaml.

## 7. Tuning knobs (config.yaml `limits:`)

Nothing is hardcoded. Each of these has a default and can be changed.

| key | default | meaning |
| --- | --- | --- |
| workers | 0 | Background tasks at once. 0 = no fixed cap. 1 or more = a cap; extras queue. The app can change it live (sub-agent `parallel`, 0 to 1000). The single browser and the task queue still serialise what must be serial. |
| llm_max_concurrent | 0 | Model calls in flight at once. 0 = no cap. 1 or more = a cap (workers then leave one slot for the front chat). |
| workers_max | 8 | Ceiling for the NIM-pool auto-scale. Only used when `workers` is 1 or more. |
| rpm_per_worker | 6 | With a cap set and 2+ NIM accounts: workers = configured rpm // this. |
| pace_start_rpm | 20 | Calls per minute for a provider that has no `rpm` set. |
| pace_floor_rpm | 2 | A 429 never cuts the learned pace below this. |
| pace_down | 0.5 | Pace is multiplied by this after a 429. |
| pace_down_gap_s | 30 | At most one cut per this many seconds, so a burst of 429s counts once. |
| pace_up | 1.25 | Pace is multiplied by this after `pace_ok_streak` successes in a row. A provider with `rpm` set never goes above it. |
| pace_ok_streak | 10 | Successes in a row before the pace eases up. |

### Memory knobs (config.yaml `memory:`)

| key | default | meaning |
| --- | --- | --- |
| roll_every | 30 | New messages past `limits.history` before the chat is re-summarised. |
| summary_cap | 2500 | Characters of running summary kept in every prompt (min 300). |
| dream_max_add | 5 | New tentative facts the nightly pass may add per night. |
| dream_max_drop | 5 | Stale tentative facts it may retire per night. |
| dream_max_fact | 240 | Characters per nightly fact. |
| constraints_max | 50 | Standing rules the owner can keep. |
| memfile_versions | 30 | Backups kept per memory file. |
| recall_limit | 8 | Facts pulled into a prompt per recall. |
| nightly_hour | 3 | Local hour of the nightly prune and dream. -1 = never. |
| nightly_catch_up | true | If that hour was missed (app off), run later the same day. |
| nightly_dream | true | Run the memory dream pass in the nightly run. The dream is at most one model call a day and skips quiet nights. |
| probe_enabled | true | Weekly check that recall finds a fact when asked in other words (one model call a week). Result at GET /v1/memory/probe. |
| probe_facts | 8 | Facts tested per probe (1 to 50). |
| probe_min_rate | 0.6 | Hit rate below this sets revisit=true: word search is not enough, embeddings are worth revisiting. |
| nightly_poll_s | 1800 | Seconds between clock checks. |

### WhatsApp import knobs (config.yaml `import:`)

| key | default | meaning |
| --- | --- | --- |
| batch_messages | 150 | Chat lines per model call (1 to 1000). |
| batch_chars | 12000 | Characters per model call (1000 to 60000). |
| pace_s | 2.0 | Minimum seconds between batches, on top of provider pacing. |
| retries | 3 | Tries per batch before the import pauses with an error. |
| facts_per_batch | 8 | Most facts one batch may add. |
| max_facts | 2000 | Most facts one import may add. |
| keep_raw | false | Keep the staged chat lines after the import ends. |
| auto_resume | true | Continue a running import after a restart. |
| date_order | dmy | Placeholder for ambiguous dates; the owner still has to choose. |

Provider pace: `rpm` on a provider is your number and the ceiling. With no `rpm`, Solus starts at `pace_start_rpm` and learns: a 429 cuts the pace, steady success eases it up. The learned pace lives in memory and is relearned after a restart. If the phone gets hot or RAM-tight, set `workers: 2` (or 1).

Egress: every model request and every MCP tool call has its arguments scanned for secrets and masked before they leave the device. Counters: `llm.egress_redacted` and the MCP manager's `egress_redacted`.
