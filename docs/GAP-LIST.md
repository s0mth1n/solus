# The gap list, ranked

Generated from the `missing=` markers in `docs/COMPARISON.md` by `backend/scripts/score_audit.py --gaps`. One line per behind row: what is missing, what would close it, the files it would touch, how it would be proved, and the lane it belongs to.

Ranked by the weight closing it moves (a weight-3 row at a tie is worth 1.5 points), then by the size of the change, so the cheap wins come first. `points` is what the score gains if the row reaches a tie.

A row a branch already does is not in this table: it is in the merge queue at the bottom, because it is a merge rather than new work. A row whose branch is only a guess by its name carries a `check first` note, and stays a gap until someone looks.

| # | Row | W | Lane | Size | +points | What is missing | Files | How it is proved |
|---|---|---|---|---|---|---|---|---|
| 1 | 107 Test suite and evals | 2 | D+PAR | M | +0.44 | `backend/evals/behaviour.py::` | `backend/evals/`, `backend/scripts/` | the PARITY checks run as scenarios and print a pass count **check first:** `origin/candidate/continuity-docs`, `origin/candidate/hermes-isolation` |
| 2 | 8 Slash commands | 1 | D | S | +0.22 | `solus/agent.py::"/compress"` | `solus/agent.py`, `solus/appapi.py` | each added command answered in chat; a command test |
| 3 | 101 Self-update / release feed | 1 | D | S | +0.22 | `solus/agent.py::"/update"` | `solus/agent.py`, `deploy/` | an /update behind an approval card that pulls and restarts; a card test |
| 4 | 102 Logging and observability | 1 | D | S | +0.22 | `solus/telemetry.py::` | `solus/agent.py` | a trace exported over OTLP; a config-gated test |
| 5 | 108 Internationalisation | 1 | G | S | +0.22 | `solus/agent.py::reply_language` | `solus/agent.py`, `solus/prompts.py` | a reply in his language to a message in that language; a prompt test |
| 6 | 63 MCP client | 1 | D+C | M | +0.22 | `solus/mcp.py::oauth` | `solus/mcp.py` | an OAuth MCP server connects; an elicitation request is handled; an mcp test |
| 7 | 68 Skills: bundled, learned, imported, curated | 1 | D+C | M | +0.22 | `solus/store.py::skill_usage` | `solus/store.py`, `solus/tools.py` | a skill run writes a usage row and the row is readable; a store test |
| 8 | 77 Kanban / projects / todo | 1 | G | M | +0.22 | `solus/kanban.py::` | `solus/appapi.py`, `solus/agent.py` | a board view over the task rows; an app API test |
| 9 | 112 Personal CRM (people, agreements, follow-up... | 1 | R | M | +0.22 | `solus/store.py::last_contact` | `solus/store.py`, `solus/agent.py` | a person fact with a last-contact date surfaced when it is due; a store test |
| 10 | 60 Credential proxy outside the agent process | 1 | D | L | +0.22 | `solus/providerenv.py::def rotate` | `solus/providerenv.py`, `deploy/` | a key that never enters the agent process; a test asserting the env has no key |
| 11 | 87 Native protocols (Anthropic, Gemini,... | 1 | C+D | L | +0.22 | `solus/llm.py::anthropic_native` | `solus/llm.py` | one native adapter (Anthropic or Gemini) answers a turn; a provider test |

## Rows that split, and rows that pair

- **Row 8 splits**: five commands: /branch, /retry, /usage, /compress, /goal. Each is small; they are five pieces of work, not one.

## Found in dogfood, not in the matrix

Two gaps the day-fact pass turned up that no matrix row covers. They are hand-added here, so the table above (regenerated from `COMPARISON.md`) does not own them, and they carry no score points because no behind row closes with them.

| # | Row | W | Lane | Size | +points | What is missing | Files | How it is proved |
|---|---|---|---|---|---|---|---|---|
| D1 | A clock time with no weekday is not stored | 2 | C | S | +0.00 | `solus/agent.py::_day_fact_time_only` | `solus/agent.py`, `solus/store.py` | "the flight from pune is at 6pm" (no weekday) stores "the flight from pune is at 6pm"; today it stores nothing and the model answers; a chat test |
| D2 | A correction with no cue is not caught when it names more | 1 | C | S | +0.00 | `solus/agent.py::_CORRECTION_CUE` | `solus/agent.py` | "dinner with sam and priya is on saturday, not friday" retires the friday row; today both rows stay live because the trailing negation is not a cue; a chat test |

| D3 | A named branch is not checked against main | 2 | D+C | S | +0.00 | `backend/scripts/score_audit.py::named_branch_landed` | `backend/scripts/score_audit.py` | a row whose branch has already landed on main leaves the merge queue; today the list sends a lane to read a branch whose work is on main (recall fusion, 12-16: `origin/fix/recall-content-magnitude` named, its relevance/recency/trust fusion already in `_rank_recall`); a script test with two branches, one landed and one not |

D1: the day composer only runs on a sentence carrying a weekday, so a time on its own is dropped. The row that exists without it is the one he trusts, which is why it is worth a row of its own rather than a note.

D3: the audit already finds branches that name a row (`exact` and `candidate` in `score_audit.py`) and already reports a named branch whose `missing=` token is absent. What it does not ask is whether that branch's work is on main, so a merged row stays in the queue and the next lane reads work that has landed. That happened twice in the context lane on 12-16.

D2: the composer lets a correction cue replace a row whose subject is shorter or fuller than the new one, but the cue list is words at the start of the sentence ("actually", "move", "instead of"). A negation at the end ("..., not friday") says the same thing and is not on the list. Widening the list on instinct is what this row is for instead.

## Done, not merged: the integration queue

These rows carry a `missing=` marker and a branch already does the work. They are not new work; they are merges, listed with what each branch is stacked on, so they land in order.

| Row | W | Branch | Stacked on | What it closes |
|---|---|---|---|---|
| 95 Durable outbound delivery | 2 | `origin/solus/delivery-ledger` (also: `origin/solus/search-index`, `origin/solus/unified-search`, `solus/delivery-ledger`, `solus/search-index`, `solus/unified-search`) | `solus/schedule-history` | `solus/delivery.py::` |
| 78 Document RAG / knowledge base | 1 | `origin/solus/search-index` (also: `solus/search-index`) | `solus/unified-search` | `solus/index.py::` |
| 92 WhatsApp | 3 | `origin/solus/cite-range` (also: `origin/solus/link-handling`, `origin/solus/long-read`, `origin/solus/message-shape`, `origin/solus/multi-hop`, `origin/solus/newline-integrity`, `origin/solus/one-conversation`, `origin/solus/recommend`, `origin/solus/search-quality`, `origin/solus/table-attribution`, `origin/solus/whatsapp`) | `origin/solus/long-read` | `solus/whatsapp.py::` |
| 125 Telegram and WhatsApp in one chat agent | 3 | `origin/solus/cite-range` (also: `origin/solus/link-handling`, `origin/solus/long-read`, `origin/solus/message-shape`, `origin/solus/multi-hop`, `origin/solus/newline-integrity`, `origin/solus/one-conversation`, `origin/solus/recommend`, `origin/solus/search-quality`, `origin/solus/table-attribution`, `origin/solus/whatsapp`) | `origin/solus/long-read` | `solus/whatsapp.py::` |

Row 18 note: the fused share of 0.15 in `solus/recall-rrf` (reciprocal rank fusion across the recall lanes) is a judgement, not a measured weight. It is enough to decide a near tie between a row both lanes found and a row one lane found, and small enough not to overturn a clear match. The semantic lane cannot run on the box this was built on (`_vec_ready()` is False: no sqlite-vec, no embedding model), so a lane with a live corpus and the extension loaded should tune it before it is treated as settled.

## Blocked on something only he can give

These rows cannot be finished by an agent, whatever the branch. The list says what is missing so nobody starts them again.

| Row | W | Blocked on |
|---|---|---|
| 62 Tool count and breadth | 3 | the write half (a Doc, a Drive file, a Sheet) needs a Google consent he has not given: the token is documents.readonly and drive.readonly, so a write tool would 403 on its first call. The read half is done, and origin/solus/tool-breadth adds weather, directions and fx. Do not start it until he says yes. |

## Named on a branch, marker not found

A commit on these branches says it does this row, and the row's `missing=` token is still absent from the branch's tree. That is a lead with a quotation, not a merge: read the branch before starting from zero.

| Row | W | Branch | What the commit says |
|---|---|---|---|
| 2 In-turn context fitting (long tool... | 3 | `origin/solus/forget` | midturn-fit: a front tool loop that hits the context cap compacts and finishes |
| 15 Write-time dedupe of reworded... | 3 | `origin/solus/reword-dedupe` | reword dedupe: one fact, one row, however he words the predicate |
| 17 Auto-remember extraction from owner... | 3 | `origin/solus/auto-remember` | auto-remember: a short fact he states is remembered, and found again |
| 62 Tool count and breadth | 3 | `origin/solus/tool-breadth` | three everyday live asks that had no tool: weather, directions, fx |
| 18 Recall: FTS5 porter bm25 + lexical... | 2 | `origin/fix/recall-content-magnitude` | a row with no bm25 takes the midpoint, so a semantic hit can still win |
| 72 Image generation and vision input | 2 | `origin/solus/vision-again` | vision: a rate-limited image is a wait, not a broken provider |
| 11 Provider prompt-cache control | 1 | `solus/behaviour-suite` | web search chain: config-ordered keyless providers (ddgs primary with >=1s spacing, exp backoff, query-variant retries;  |

11 open gaps: 4 small, 5 medium, 2 large. Closing all of them would move the score by +2.6 points.
4 row(s) are done on a branch and not merged, worth +2.0 points once merged: that is the integration queue above, not work to start.
