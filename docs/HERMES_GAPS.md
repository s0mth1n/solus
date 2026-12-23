# Hermes vs Stick: agent-level feature gaps

Scope: what the owner would expect from a Hermes-class agent, checked against
Stick core on `main` (20ceb01). Hermes sources: upstream Hermes Mobile
(`Hy4ri/hermes-mobile`, Apache-2.0, a companion app whose screens and models
show Hermes's surface) and the Hermes Agent docs
(https://hermes-agent.nousresearch.com/docs/). Android UI is out of scope
here; this is the Python core.

Ratings: HAS, PARTIAL, LACKS. Effort: S under 1 day, M 1-3 days, L 1 week+.
Rough estimates for one writer. Based on a read of the module list, tool
specs, store tables and command handlers, not a line-by-line audit.

## Feature matrix

| Area | Hermes | Stick core | Rating |
| --- | --- | --- | --- |
| Skills | Skills hub, agentskills.io format, self-created and self-improved skills | Bundled `skills/*.md`, catalog, `skill_read`, `skill_save` (scrubbed, untrusted on read, 40 cap) | PARTIAL: no edit/improve, no install/import, no enable/disable |
| Cron | Cron with delivery to any platform, completion notices, blueprints | `cron.py` 5-field matcher, `schedule_task` (in/every/daily), `/schedules`, `/unschedule`, reminders, watches, heartbeat | PARTIAL: pause/resume by id and a run history exist (`manage_schedule`, `/runs <id>`); no edit of a job's time or words by id, no per-job delivery target |
| Memory | Curated memory, nudges, FTS5 recall with summaries, user modeling, providers | `memory` table with kinds and tentative status, FTS recall, `memory_update`, dream pass, daily notes | HAS (no pluggable providers, no user-model layer) |
| Sessions | Many sessions, branch tree, compress, search | One chat, `/new`, `history_search`, `history_archive`, context compression on a branch (`feat/context-compression`) | PARTIAL: no list/resume/branch |
| Channels | 20+ platforms from one gateway | Telegram plus the app socket | PARTIAL: one real channel |
| Tools | 60+ tools, toolsets, code execution | Web, browser, phone, shell, files, pdf, tasks, memory, skills | HAS broad core; no toolset on/off, no code-exec tool |
| MCP | Add/filter MCP servers | Only the phone ARC MCP client | LACKS generic MCP client |
| Approvals | Command approval, standing rules | `/approve`, `/deny`, `/rules`, `rules` table checked before ask | HAS for the tool gate; shell risk gate partial (see ARCHITECTURE known limits) |
| Personas | SOUL.md, profiles, named Bots | SOUL.md loader and `/style`, one owner profile block | PARTIAL: one persona, no profiles |
| Subagents | Isolated parallel subagents | `delegate_task`, worker pool (2), task ledger, `stop_task` | HAS |
| Models/providers | Many providers, credential pool, usage | Provider chain, cooldowns, failover, usage windows, `/model` | HAS (no credential pool UI) |
| Voice/media | Voice mode, TTS, transcription | `_transcribe` hook, some image/tts code | PARTIAL: depends on free ASR |
| Webhooks | Inbound webhooks trigger runs | None | LACKS |
| Plugins/hooks | Plugin system, lifecycle hooks | None (module `register` contract only planned) | LACKS |
| Checkpoints/rollback | File checkpoints | Plan checkpoint text only | LACKS |
| Logs/audit | Log viewer | `audit` table, `/audit`, `log.jsonl` | HAS (no app API for logs) |
| Projects/Kanban | Boards, milestones | None | LACKS (low value on a phone) |
| Multi-user / bots | Named Bots in groups | `allowed_users`, pairing branch | LACKS |

## Ranked gaps

1. **Session list, resume, branch.** (M) Biggest gap for the History screen:
   `docs/APP_INTERFACE.md` has one chat and no list-conversations endpoint.
   Needs `sessions` table, `/v1/sessions` list/get/resume, archive on `/new`.
2. **Cron management.** (S-M) Edit by id, per-job delivery target, and the
   pause/resume and run history over the app API. Pause/resume by id
   (`manage_schedule`) and the run history (`/runs <id>`) exist already.
3. **Skill improvement loop and management.** (M) Patch a skill after use,
   enable/disable, import from a URL (untrusted, scrubbed), list over app API.
4. **Generic MCP client.** (M) Config-driven servers over HTTP/stdio, tool
   filter, tools namespaced and wrapped as untrusted. Reuse `phone.py` JSON-RPC.
5. **Toolsets.** (S) Named groups of tools that can be switched per task or
   persona. Cheap, and it shrinks prompts for free-tier models.
6. **Shell risk gate.** (M) Finish the approval flow for risky commands so the
   jail is not the only guard.
7. **Profiles / multiple personas.** (M) Several SOUL files plus per-profile
   memory and skills; select with `/profile`. Add after sessions.
8. **Second channel.** (M each) WhatsApp or Discord behind a channel interface
   extracted from `telegram.py`. Not needed until a second owner channel exists.
9. **Webhooks.** (S-M) Authenticated inbound route that creates a task.
   Needs a tunnel on Termux, so lower priority.
10. **Hooks/plugins and checkpoints.** (L) Skip for now. Hooks can start as the
    planned `register(app)` contract.
11. **Projects/Kanban, billing, achievements.** Not recommended.

## Suggested order

Sessions (1), cron management (2), toolsets (5), skills (3), MCP (4). That set
closes what the Android screens already expect and costs about 2 weeks.
