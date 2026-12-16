# The gap list, ranked

Generated from the `missing=` markers in `docs/COMPARISON.md` by `backend/scripts/score_audit.py --gaps`. One line per behind row: what is missing, what would close it, the files it would touch, how it would be proved, and the lane it belongs to.

Ranked by the weight closing it moves (a weight-3 row at a tie is worth 1.5 points), then by the size of the change, so the cheap wins come first. `points` is what the score gains if the row reaches a tie.

A row a branch already does is not in this table: it is in the merge queue at the bottom, because it is a merge rather than new work. A row whose branch is only a guess by its name carries a `check first` note, and stays a gap until someone looks.

| # | Row | W | Lane | Size | +points | What is missing | Files | How it is proved |
|---|---|---|---|---|---|---|---|---|
| 1 | 2 In-turn context fitting (long tool loops) | 3 | C | M | +0.66 | `solus/agent.py::compact_midturn` | `solus/compact.py`, `solus/agent.py` | a worker loop that hits the context cap summarises mid-turn and still finishes; test asserts the run completes **check first:** `origin/candidate/continuity-docs`, `origin/candidate/hermes-isolation` **the file says:** row2 = self.store.db.execute( |
| 2 | 15 Write-time dedupe of reworded repeats | 3 | C+PAR | M | +0.66 | `solus/store.py::reworded` | `solus/store.py` | two reworded facts ('expires 22nd dec' / 'expires on 22nd december') resolve to one row; a store test **check first:** `origin/candidate/continuity-docs`, `origin/candidate/hermes-isolation` |
| 3 | 17 Auto-remember extraction from owner turns,... | 3 | PAR | M | +0.66 | `solus/agent.py::extract_facts` | `solus/agent.py`, `solus/store.py` | the message "mom's flight lands 6pm sunday" is remembered and recalled; a chat test **check first:** `origin/candidate/continuity-docs`, `origin/candidate/hermes-isolation` |
| 4 | 89 Credential pool / multi-key rotation per... | 3 | G | M | +0.66 | `solus/providerenv.py::def rotate` | `solus/providerenv.py`, `solus/llm.py`, `solus/config.py` | two keys for one provider, a 429 on the first, the next call uses the second; a test with a fake provider **check first:** `origin/candidate/continuity-docs`, `origin/candidate/hermes-isolation` |
| 5 | 62 Tool count and breadth | 3 | D+R | L | +0.66 | `solus/tools.py::"image_generate"` | `solus/tools.py` | each added tool has its own test; the row moves when the named tools exist |
| 6 | 52 Outbound secret redaction + deliverable scan | 2 | D | S | +0.44 | `solus/redact.py::PATTERNS_BREADTH` | `solus/redact.py` | new patterns caught in a redaction test, none of the old ones lost **check first:** `origin/candidate/continuity-docs`, `origin/candidate/hermes-isolation` **the file says:** # --- wider set (comparison row 52; shapes from Hermes redact_*) --- |
| 7 | 58 Filesystem deny rules and path policy | 2 | D | S | +0.44 | `solus/deny.py::shell_deny` | `solus/deny.py`, `solus/shellrun.py` | a shell command touching ~/.ssh or data/*.db is refused; a deny test **check first:** `origin/candidate/continuity-docs`, `origin/candidate/hermes-isolation` |
| 8 | 18 Recall: FTS5 porter bm25 + lexical bridge +... | 2 | C | M | +0.44 | `solus/store.py::rrf` | `solus/store.py` | recall returns a fused ranking; a test with two lanes and a known best answer **check first:** `origin/candidate/continuity-docs`, `origin/candidate/hermes-isolation` |
| 9 | 72 Image generation and vision input | 2 | D | M | +0.44 | `solus/tools.py::"image_generate"` | `solus/tools.py`, `solus/llm.py` | an image_generate tool returning a real file on a free provider; a tool test **check first:** `origin/candidate/continuity-docs`, `origin/candidate/hermes-isolation` |
| 10 | 107 Test suite and evals | 2 | D+PAR | M | +0.44 | `backend/evals/behaviour.py::` | `backend/evals/`, `backend/scripts/` | the PARITY checks run as scenarios and print a pass count **check first:** `origin/candidate/continuity-docs`, `origin/candidate/hermes-isolation` |
| 11 | 8 Slash commands | 1 | D | S | +0.22 | `solus/agent.py::"/compress"` | `solus/agent.py`, `solus/appapi.py` | each added command answered in chat; a command test |
| 12 | 11 Provider prompt-cache control | 1 | G | S | +0.22 | `solus/llm.py::cache_control` | `solus/llm.py` | cache_control fields sent where the provider prices them; a request-shape test **check first:** `origin/candidate/continuity-docs`, `origin/candidate/hermes-isolation` |
| 13 | 101 Self-update / release feed | 1 | D | S | +0.22 | `solus/agent.py::"/update"` | `solus/agent.py`, `deploy/` | an /update behind an approval card that pulls and restarts; a card test |
| 14 | 102 Logging and observability | 1 | D | S | +0.22 | `solus/telemetry.py::` | `solus/agent.py` | a trace exported over OTLP; a config-gated test |
| 15 | 108 Internationalisation | 1 | G | S | +0.22 | `solus/agent.py::reply_language` | `solus/agent.py`, `solus/prompts.py` | a reply in his language to a message in that language; a prompt test |
| 16 | 63 MCP client | 1 | D+C | M | +0.22 | `solus/mcp.py::oauth` | `solus/mcp.py` | an OAuth MCP server connects; an elicitation request is handled; an mcp test |
| 17 | 68 Skills: bundled, learned, imported, curated | 1 | D+C | M | +0.22 | `solus/store.py::skill_usage` | `solus/store.py`, `solus/tools.py` | a skill run writes a usage row and the row is readable; a store test |
| 18 | 77 Kanban / projects / todo | 1 | G | M | +0.22 | `solus/kanban.py::` | `solus/appapi.py`, `solus/agent.py` | a board view over the task rows; an app API test |
| 19 | 112 Personal CRM (people, agreements, follow-up... | 1 | R | M | +0.22 | `solus/store.py::last_contact` | `solus/store.py`, `solus/agent.py` | a person fact with a last-contact date surfaced when it is due; a store test |
| 20 | 60 Credential proxy outside the agent process | 1 | D | L | +0.22 | `solus/providerenv.py::def rotate` | `solus/providerenv.py`, `deploy/` | a key that never enters the agent process; a test asserting the env has no key |
| 21 | 87 Native protocols (Anthropic, Gemini,... | 1 | C+D | L | +0.22 | `solus/llm.py::anthropic_native` | `solus/llm.py` | one native adapter (Anthropic or Gemini) answers a turn; a provider test |

## Rows that split, and rows that pair

- **Row 62 splits**: several tools: image generation, a few Google writes and messaging-app tools. Closing one of them does not close the row - split it before working on it.
- **Row 8 splits**: five commands: /branch, /retry, /usage, /compress, /goal. Each is small; they are five pieces of work, not one.

## Done, not merged: the integration queue

These rows carry a `missing=` marker and a branch already does the work. They are not new work; they are merges, listed with what each branch is stacked on, so they land in order.

| Row | W | Branch | Stacked on | What it closes |
|---|---|---|---|---|
| 95 Durable outbound delivery | 2 | `origin/solus/delivery-ledger` (also: `origin/solus/search-index`, `origin/solus/unified-search`, `solus/delivery-ledger`, `solus/search-index`, `solus/unified-search`) | `solus/schedule-history` | `solus/delivery.py::` |
| 78 Document RAG / knowledge base | 1 | `origin/solus/search-index` (also: `solus/search-index`) | `solus/unified-search` | `solus/index.py::` |
| 92 WhatsApp | 3 | `origin/solus/whatsapp` | `origin/integ/all-fixes` | `solus/whatsapp.py::` |
| 125 Telegram and WhatsApp in one chat agent | 3 | `origin/solus/whatsapp` | `origin/integ/all-fixes` | `solus/whatsapp.py::` |

21 open gaps: 7 small, 11 medium, 3 large. Closing all of them would move the score by +7.9 points.
4 row(s) are done on a branch and not merged, worth +2.0 points once merged: that is the integration queue above, not work to start.
