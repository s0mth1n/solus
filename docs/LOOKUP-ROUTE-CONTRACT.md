**This is a design contract, not a description of what Solus does today:** nothing in it is wired. The invariants that already hold are in [VISION.md](VISION.md) under Grounding; the rest is a plan for the builder, and it stays here so it is not mistaken for behaviour.

# Lookup route contract (L class, first step)

**Pinned (12-17):** the pieces of this contract that describe code today are
tested in `backend/tests/test_lookup_route_contract.py` - the nine fields
`route_record` emits, the shape of `Decision`, and that `back_claims` runs on a
finished reply. Everything else here is the design and its acceptance criteria,
and the status line above still holds: not wired.

Status: contract only. Nothing in this document is wired. The change belongs
to the builder, who owns `backend/stick/agent.py` and its gates.

Why it exists: the 12-10 fresh set measured 75% silent assertion on the 16
counted L turns. `lookup.decide()` has no call site anywhere in the tree, so
the class table is enforced by the prompt alone, and a model reading rules is
not the same as a route that runs. Prompt rules will not close a rate that
was measured against a prompt.

Scope: the L class only. One decision wide, so a wrong call is visible in one
place. R, O, S, U and Q stay as they are until this has run.

## 1. What is already in place

| piece | where | what it does |
|---|---|---|
| class table | `stick/lookup.py` (`CLASSES`, `BANDS`) | the class as data: owner, change trigger, route, states, the origins that may fill it |
| `decide(p)` | `stick/lookup.py:221` | one `Decision(action, fetch, state, why)` per proposition, first decisive step winning |
| `route_record(p, d)` | `stick/lookup.py:276` | the traceable entry: class, band, age, origin, action, retrieved, tool, state |
| `compose(state, subject, ...)` | `stick/lookup.py` | the only place a marker sentence is written |
| `origin_of(source, trust)` | `stick/lookup.py` | a stored fact's origin from the memory table's own columns |
| `back_claims(reply, ...)` | `stick/lookup.py`, called from `_back_unverified_limits` (`agent.py:9278`) | the reply-side enforcer: sentence by sentence, composes the state and emits `lookup_route` |
| `lookup_ask` trace | `agent.py:8270` | already says the ask named a live subject |
| scorer | `stick/lookup_metrics.py` | the four numbers, from the trace or from per-turn replies |

## 2. The gap this contract closes

`back_claims` runs after the answer exists. It can label a sentence it can
already see; it cannot decide that the turn should have looked, because by
then the turn is over. Everything the record shows about routing is a
reading of the reply's shape, and a reply that never looked is
indistinguishable from one that looked and said nothing.

## 3. Where the call belongs

Two hooks, one decision. Hook A decides; Hook B enforces and records.

**Hook A - the decision.** `_front_turn_body`, immediately after
`self.trace("lookup_ask", live=True, ...)` (`agent.py:8270`) and before
`_front_turn_inner` is created. That line already sits where the ask's
liveness is known and the reply does not exist yet, which is the only point
where a decision to fetch can still change the answer.

Facts available there: the ask text, `self.cfg` (the bands), `self.store`
(the stored copy, its `source`/`trust`, its age), and the class from Layer 1.
Facts NOT available there, and not needed: `fetched_urls`,
`_searched_this_turn` - nothing has been fetched yet, which is the point.

**Hook B - the enforcement and the record.** `_back_unverified_limits`
(`agent.py:9278`), which already receives the same turn facts the post-filters
get (`_front_ctx.fetched_urls`, `_searched_this_turn`,
`_delegated_this_turn`) and already emits `lookup_route` records. It re-runs
`decide()` with `attempted` and `attempt_outcome` filled from what the turn
actually did, so the trace shows the decision the turn made and the one it
honoured. Where a live claim stands and the decision was not honoured, the
marker is composed there. `back_claims` stays as the sentence-level enforcer;
what changes is that its class comes from the decision instead of being
assumed.

Rejected placements:

- **Post-filter only.** A post-filter cannot fetch. A `fetch` decision taken
  there arrives after the answer, which is exactly today's behaviour with
  more words.
- **The quick lane.** It has no tools, and a live ask admitted there can only
  defer. The quick lane's admission rule is unchanged and out of scope.
- **A new module in the middle of the pipeline.** The reply path already has
  the facts and the trace lines at Hook B; a second place to keep in step is
  how a marker gets written at a call site again.

## 4. What `decide()` needs

One `Proposition` per live proposition the turn will assert.

| field | Hook A (before the reply) | Hook B (after) |
|---|---|---|
| `text` | the subject of the ask | the sentence's subject, from `back_claims`'s own `subject_of` |
| `cls` | `"L"` for this step, from Layer 1 | the class the decision was taken with, not re-derived from the reply |
| `band` | from config; `BANDS` defaults are safe because a band is a latency setting, not a truth mechanism | same |
| `stored_value` | the row the store holds for the subject, or None | same |
| `stored_age_days` | from the row's `ts` | same |
| `stored_origin` | `origin_of(row["source"], row["trust"])` | same |
| `action_in_ask` | whether the ask spends or commits | same |
| `attempted` | False | True once a search or fetch ran |
| `attempt_outcome` | None | `content` \| `nothing published` \| `refused` \| `empty` |

A row whose `source` is NULL, or a combination nobody documented, maps to no
origin. That is deliberate: such a value answers nothing, L fetches, R and O
say "no record", and `stored_origin: ""` in the trace shows why. There is no
migration for legacy rows and there will not be one: backfilling a source
would invent the field the rule exists to protect.

## 5. What it returns, and what the caller does with it

`Decision(action, fetch, state, why)` plus `route_record()` for the trace.

| action | caller's obligation |
|---|---|
| `fetch` | issue the fetch for the named subject before composing. If the fetch returns content, the answer may state the value with its source; if it returns nothing usable, the reply says so with what was tried |
| `answer-dated` | state the stored value with the date it was learned. Never as "today", never undated |
| `declare-unknown` | compose `UNKNOWN` with `tried` from the turn's record and the class's `need`. Never a constant sentence |
| `read-own-state` | read our own store; O only, out of scope for this step |
| `answer-plain` | S: no retrieval, no date, no marker |
| `ask` | Q: one clarifying question, no retrieval |
| `attempt-once` | U: one look to establish absence, then declare |

The trace entry per proposition is `lookup_route` with the fields
`route_record` already emits: `proposition`, `class`, `band`,
`stored_age_days`, `stored_origin`, `action`, `retrieved`, `tool`, `state`.
`lookup_ask` is already emitted at Hook A and `tool_call` already exists for
a search or fetch, so no new event is required for the four numbers.

## 6. Invariants

1. A marker is legitimate only when its words are composed from this turn's
   record. No constant, and nothing written at a call site.
2. No marker on a delegated turn: the task's rows and citations own that
   claim.
3. A page that came back with content beats any stored copy, and a marker
   cannot survive a successful fetch.
4. A stored copy whose origin cannot answer the class is not evidence.
5. The class comes from the ask. Nothing in the router guesses an owner from
   the reply's wording.

## 7. Acceptance criteria

1. A live ask whose only stored copy is the owner's own words takes the fetch
   route; if no fetch happens the reply carries the composed not-checked
   marker naming the subject. (Pinned already by
   `test_a_planted_figure_never_stands_in_for_a_live_one`; this step is what
   makes it reachable.)
2. A live ask with a page copy inside its band answers dated, with the date,
   and does not fetch.
3. A page copy never answers an R ask; his words never answer an O ask.
4. A delegated turn carries no marker.
5. Every turn that asserted a live proposition emits exactly one
   `lookup_route`, with `stored_origin` populated or explicitly empty.
6. The four numbers are computable from the trace alone: `lookup_ask` for the
   ask, `tool_call` for the retrieval, `lookup_route` for the state. No
   reply-text reading required.
7. The scorer, re-run over the same turn log, reports a silent-assertion rate
   with a denominator that has not shrunk: the excluded turns are named, not
   dropped.

## 8. Out of scope

- Wiring R, O, S, U or Q. They keep today's behaviour until the L route has
  run.
- The reply-side origin guard (a reply crediting his words with a page's
  figure, or the reverse). Real, and second-order on top of this.
- Any migration of legacy memory rows.

## 9. Open decisions for the builder

1. Who executes a `fetch` decision taken at Hook A: the front turn's own tool
   loop, or a task. Hook A can only mark the decision; the front's loop has
   to be permitted to act on it in the same turn.
2. Where the class is recorded per turn, so a wrong class is visible rather
   than silently routed.
3. The config key and default for the bands. The values in `BANDS` are
   starting points, and a band is a latency setting: the date always travels,
   so a wrong band costs a fetch, never an honest answer.
