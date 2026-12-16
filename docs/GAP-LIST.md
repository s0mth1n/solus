# The gap list, ranked

Generated from the `missing=` markers in `docs/COMPARISON.md` by `backend/scripts/score_audit.py --gaps`. One line per behind row: what is missing, what would close it, the files it would touch, how it would be proved, and the lane it belongs to.

Ranked by the weight closing it moves (a weight-3 row at a tie is worth 1.5 points), then by the size of the change, so the cheap wins come first. `points` is what the score gains if the row reaches a tie.

| # | Row | W | Lane | Size | +points | What is missing | Files | How it is proved |
|---|---|---|---|---|---|---|---|---|
| 1 | 2 In-turn context fitting (long tool loops) | 3 | C | M | +0.66 | `solus/agent.py::compact_midturn` | `solus/compact.py`, `solus/agent.py` | a worker loop that hits the context cap summarises mid-turn and still finishes; test asserts the run completes |
| 2 | 15 Write-time dedupe of reworded repeats | 3 | C+PAR | M | +0.66 | `solus/store.py::reworded` | `solus/store.py` | two reworded facts ('expires 22nd dec' / 'expires on 22nd december') resolve to one row; a store test |
| 3 | 17 Auto-remember extraction from owner turns,... | 3 | PAR | M | +0.66 | `solus/agent.py::extract_facts` | `solus/agent.py`, `solus/store.py` | the message "mom's flight lands 6pm sunday" is remembered and recalled; a chat test |
| 4 | 89 Credential pool / multi-key rotation per... | 3 | G | M | +0.66 | `solus/providerenv.py::def rotate` | `solus/providerenv.py`, `solus/llm.py`, `solus/config.py` | two keys for one provider, a 429 on the first, the next call uses the second; a test with a fake provider |
| 5 | 62 Tool count and breadth | 3 | D+R | L | +0.66 | `solus/tools.py::"image_generate"` | `solus/tools.py` | each added tool has its own test; the row moves when the named tools exist |
| 6 | 92 WhatsApp | 3 | C | L | +0.66 | `solus/whatsapp.py::` | `solus/whatsapp.py`, `solus/agent.py`, `solus/config.py` | a signature-verified webhook test, a media message and a reply-to round trip |
| 7 | 125 Telegram and WhatsApp in one chat agent | 3 | D | L | +0.66 | `solus/whatsapp.py::` | `solus/whatsapp.py`, `solus/agent.py` | the same adapter test as 92, plus a message on each channel reaching the same conversation |
| 8 | ~~52 Outbound secret redaction + deliverable scan~~ **closed 12-16** | 2 | D | S | +0.44 | **closed**: the pattern list is broad (vendor shapes, JWTs, PEM blocks, connection strings, JSON keys, dotenv lines, masked prefixes). Was: `solus/redact.py::PATTERNS_BREADTH` | `solus/redact.py` | new patterns caught in a redaction test, none of the old ones lost |
| 9 | ~~58 Filesystem deny rules and path policy~~ **closed 12-16** | 2 | D | S | +0.44 | **closed**: wired at the tool dispatch, and the key files outside the data dir plus the snippet path closed in `solus/shell-deny` 19e5237. Was: `solus/deny.py::shell_deny` | `solus/deny.py`, `solus/shellrun.py` | a shell command touching ~/.ssh or data/*.db is refused; a deny test |
| 10 | 18 Recall: FTS5 porter bm25 + lexical bridge +... | 2 | C | M | +0.44 | `solus/store.py::rrf` | `solus/store.py` | recall returns a fused ranking; a test with two lanes and a known best answer |
| 11 | 72 Image generation and vision input | 2 | D | M | +0.44 | `solus/tools.py::"image_generate"` | `solus/tools.py`, `solus/llm.py` | an image_generate tool returning a real file on a free provider; a tool test |
| 12 | 95 Durable outbound delivery | 2 | D | M | +0.44 | `solus/delivery.py::` | `solus/delivery.py`, `solus/agent.py` | a send that fails is retried on the same row and a confirmed one is not sent twice |
| 13 | 107 Test suite and evals | 2 | D+PAR | M | +0.44 | `backend/evals/behaviour.py::` | `backend/evals/`, `backend/scripts/` | the PARITY checks run as scenarios and print a pass count |
| 14 | 8 Slash commands | 1 | D | S | +0.22 | `solus/agent.py::"/compress"` | `solus/agent.py`, `solus/appapi.py` | each added command answered in chat; a command test |
| 15 | 11 Provider prompt-cache control | 1 | G | S | +0.22 | `solus/llm.py::cache_control` | `solus/llm.py` | cache_control fields sent where the provider prices them; a request-shape test |
| 16 | 101 Self-update / release feed | 1 | D | S | +0.22 | `solus/agent.py::"/update"` | `solus/agent.py`, `deploy/` | an /update behind an approval card that pulls and restarts; a card test |
| 17 | 102 Logging and observability | 1 | D | S | +0.22 | `solus/telemetry.py::` | `solus/agent.py` | a trace exported over OTLP; a config-gated test |
| 18 | 108 Internationalisation | 1 | G | S | +0.22 | `solus/agent.py::reply_language` | `solus/agent.py`, `solus/prompts.py` | a reply in his language to a message in that language; a prompt test |
| 19 | 63 MCP client | 1 | D+C | M | +0.22 | `solus/mcp.py::oauth` | `solus/mcp.py` | an OAuth MCP server connects; an elicitation request is handled; an mcp test |
| 20 | 68 Skills: bundled, learned, imported, curated | 1 | D+C | M | +0.22 | `solus/store.py::skill_usage` | `solus/store.py`, `solus/tools.py` | a skill run writes a usage row and the row is readable; a store test |
| 21 | 77 Kanban / projects / todo | 1 | G | M | +0.22 | `solus/kanban.py::` | `solus/appapi.py`, `solus/agent.py` | a board view over the task rows; an app API test |
| 22 | ~~78 Document RAG / knowledge base~~ **closed 12-17** | 1 | D | M | +0.22 | **closed**: `solus/index.py` is on main and is the whole row - `retrieve()` is the single decider (word index, or both halves through `hybrid()` when an embedder is configured), `status()` names which of the three states is live, `index_chunks()` fills the vectors, and the hashed local embedder is the only registered one. It is wired where it matters: the /docs handler in `solus/agent.py` (the `_index.retrieve` call, 9986 at main bd13f357) and `solus/docanswer.py` 98 for answers, and `tests/test_index_vectors.py::test_a_configured_embedder_routes_to_hybrid` proves the routing. Was: `solus/index.py::`. One decision stays open and it is his, not ours: which semantic embedder to name. The default state is no embedder at all, with the word index answering, and `index.status` says so | `solus/index.py`, `solus/search.py` | a query finds a passage in a chunked file and cites the page; an index test |
| 23 | 112 Personal CRM (people, agreements, follow-up... | 1 | R | M | +0.22 | `solus/store.py::last_contact` | `solus/store.py`, `solus/agent.py` | a person fact with a last-contact date surfaced when it is due; a store test |
| 24 | 60 Credential proxy outside the agent process | 1 | D | L | +0.22 | `solus/providerenv.py::def rotate` | `solus/providerenv.py`, `deploy/` | a key that never enters the agent process; a test asserting the env has no key |
| 26 | (ops) The first uninstall on a box installed before the manifest | - | D | S | - | `deploy/install.sh::uninstall`: the shell user, its folder, the swapfile and the rotation rule made by an install that recorded nothing | `deploy/install.sh`, `docs/UNINSTALL.md` | an install from before the manifest, then an uninstall, leaves the shell user and the swapfile behind; the fix is either a fallback list or an install that can be re-run first, and the test asserts nothing the old install made survives | | 1 | C+D | L | +0.22 | `solus/llm.py::anthropic_native` | `solus/llm.py` | one native adapter (Anthropic or Gemini) answers a turn; a provider test |

## Rows that split, and rows that pair

- **Row 62 splits**: several tools: image generation, a few Google writes and messaging-app tools. Closing one of them does not close the row - split it before working on it.
- **Row 92 splits**: webhook, media and reply-to are one adapter, not three rows.
- **Row 92 pairs**: 125 - the same adapter puts both channels in one agent, so one change moves two rows.
- **Row 125 pairs**: 92 - same adapter; do not schedule this twice.
- **Row 8 splits**: five commands: /branch, /retry, /usage, /compress, /goal. Each is small; they are five pieces of work, not one.

25 gaps: 7 small, 13 medium, 5 large. Closing all of them would move the score by +9.9 points.

## Closed since this list was made

Two rows read as open when they were done, and a lane that works from this list
will spend a day on merged work. Check these before picking one:

| Row | Closed by | What closed it |
|---|---|---|
| 52 Outbound secret redaction | a 12-16 row in `solus/redact.py` | the pattern list covers vendor shapes, JWTs, PEM blocks, connection strings, JSON and dotenv keys, and masked prefixes |
| 58 Filesystem deny rules | the tool dispatch (12-16) plus `solus/shell-deny` 19e5237 | `deny.check_call` runs on every tool call; the key files outside the data dir (env file, config, git token) and a code snippet's text are refused as of shell-deny |
| (ops) First uninstall before the manifest | row 26 above | named in docs/UNINSTALL.md as the line to read first; the answer is to re-run the installer once |

Regenerating this list from `docs/COMPARISON.md` does not know about these:
the markers still read as behind. When a row is closed, strike it here in the
same commit that closes it, or the list drifts.

## Found in dogfood, not in the matrix

Two gaps the day-fact pass turned up that no matrix row covers. They are hand-added here, so the table above (regenerated from `COMPARISON.md`) does not own them, and they carry no score points because no behind row closes with them.

| # | Row | W | Lane | Size | +points | What is missing | Files | How it is proved |
|---|---|---|---|---|---|---|---|---|
| ~~D1 A clock time with no weekday is not stored~~ **closed 12-16, measured** | 2 | C | S | +0.00 | **not a gap**: "the flight from pune is at 6pm" is stored confirmed as "the flight from pune is at 6pm" | `solus/agent.py::_day_fact` | the claim was that it stores nothing; it stores the row, and `tests/test_documented_day_claims.py::test_every_sentence_in_the_doc_behaves_as_the_doc_says` runs that sentence against the path every time |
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
| ~~78 Document RAG / knowledge base~~ **closed 12-17** | 1 | landed on main as 03786b9c and bf8174cc | `solus/unified-search` | `solus/index.py::` - see the re-score at #22 |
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
