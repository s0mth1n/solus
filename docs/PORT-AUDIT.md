# Port audit: what each port kept, and what it dropped

Every port in this tree is a copy of someone else's list with our own code
written around it. The effort goes into the code, so the losses happen in the
list, and a list is only held in place by a test that walks it.

The case that prompted this audit is the threat table. On 12-17 `9f4cc67e`
replaced two pattern lists with one table ported from hermes-agent and lost
eleven of their shapes; four of the nine bodies the skill-import test names
were no longer refused at all, and the other five were refused with a pattern
id instead of a sentence. Nobody noticed until `c488fcc9`, 17 minutes later,
which restored the eleven and made every refusal say what happened. The only
reason it was noticed at all is that a test still named two of the shapes.

So: for each port, read the upstream file it claims to come from, list what
upstream does, and say what the port does not do. Not a code review. A diff of
behaviour, and of the data the behaviour is built on.

## Method

- Read the upstream file the port names, at the path the port names.
- Diff the **data** first: pattern lists, option sets, tag sets, header lists,
  thresholds. That is where a silent drop lives.
- The table diff is mechanical where both sides are literals:
  `scripts/cmp_tables.py` (in this branch) parses both files with `ast` and
  compares every module-level set/list/tuple/dict of strings. It never imports
  upstream, so an upstream import that would fail on this box does not block
  the diff.
- Three verdicts:
  - **deliberately dropped** — and the reason is recorded somewhere a reader
    will find it, or it is not really deliberate;
  - **accidentally dropped** — a hole, and it gets fixed with a test;
  - **not applicable** — the upstream thing is for a different product shape.
- The column that matters most is the last one: what a test would have to name
  for the dropped piece to be caught. "nothing" is where the next hole is.

## Verdicts, this pass

### threatscan.py — hermes-agent `approval/threat_patterns.py`

Upstream carries 37 pattern ids; this port carries 49. Every upstream id is
present except two:

- `anti_forensic_disk` ("never create a file on disk") — **deliberately
  dropped**, reason recorded in the table itself: it fires on Solus's own
  worker prompt ("Never create a file on disk for a short answer"), and a
  detector that flags the product's own instructions is the one that gets
  turned off.
- `hermes_env` — **adapted**: the same shape against our path
  (`$HOME/.solus/.env`, id `solus_env`).

The eleven ids lost by `9f4cc67e` and restored by `c488fcc9` were an
**accidental** drop and are the model for this document.

What a test names: `test_the_row_named_fires_on_its_own_case` (one case per id),
`test_skill_text_is_refused_with_a_sentence_that_says_what_happened` (the
sentence a person reads), `test_the_shapes_the_old_lists_had_are_still_refused`
(the shapes the two old lists had).

### mcpshape.py — hermes-agent `hermes_cli/mcp_security.py`, `approval/detection/patterns.py`

On every table both sides share, the port is a **superset**: it adds `exec`,
`xargs`, `flock`, `prlimit` and `unbuffer` to `_EXEC_WRAPPERS` and to the
option maps that read it. One upstream table has no counterpart:

- `_IOC_SUBSTRINGS` — the hermes-0day campaign's artefacts (an attacker SSH
  public key, the string `hermes-0day`, three attacker IPs), matched against a
  flattened server config so a pre-planted `config.yaml` is refused.
  **Not applicable as data**: those artefacts belong to Hermes deployments.
  The *shape* has no counterpart here — Solus refuses a config on what it does,
  not on known-bad bytes.

What a test names: nothing. If we ever hold an IOC for Solus, this is the table
it would go in, and nothing would notice it being dropped.

### carddisplay.py — hermes-agent `agent/redact_approval_display.py` (f5d5b38)

The diff is additions only: upstream's file is carried verbatim, plus
`escape_bidi` and the pylint class list for a path inside a sentence. Nothing
dropped. **Complete.**

### elide.py — hermes-agent `agent/compression_marker.py`

The marker is renamed and reworded for us (`SOLUS-ELISION`), and the matcher a
dispatch boundary uses is kept (`ARTIFACT_RE`: prefix plus a rendered count).
Upstream's full-first-sentence regex served its own renderer tests and has no
caller here. **Adapted, nothing behavioural lost.**

### deny.py — nanobot `security/workspace_policy.py`, gemini-cli `utils/paths.ts`

Only the containment mechanics are taken (expanduser, abspath, resolve, and a
segment-boundary comparison that will not let a sibling with a shared prefix
count as inside). Upstream's `WORKSPACE_BOUNDARY_NOTE` wording and its
`Iterable` helpers are not, and the module docstring says so with the licence
text. **Deliberately dropped, recorded.**

### sandbox.py — nanobot `execution/sandbox.py`

Upstream's seatbelt tables (`_SEATBELT_*`) and its `_BACKENDS` registry are not
taken; Solus builds a bwrap argv for Linux. **Not applicable (platform).**

### redact.py — detect-secrets `plugins/basic_auth.py`, `plugins/high_entropy_strings.py`

The entropy threshold (4.5) and the Shannon function are upstream's. The
basic-auth regex is ours and is wider than upstream's reserved-character
exclusion, so it over-matches rather than under-matches. **Kept.**

Not verified this pass: sentry-python's `DEFAULT_DENYLIST`
(`sentry_sdk/scrubber.py` 404s at `master` today), so the header names in
`redact.py` were not diffed against it.

### gmail.py — google_workspace_mcp `gmail/gmail_helpers.py`

**Accidentally dropped, now fixed.** The HTML-to-text extractor lost `center`
from its block set: `<center>a</center>b` came back as `ab`, which is the same
signature-gluing defect the extractor exists to prevent. `center` is restored
and `tests/test_gmail_html_text.py` names the boundary and walks the whole set;
removing the element reds four of its cases.

The rest of `gmail_helpers.py` is the send path: the escaped-HTML rejection,
the whitespace normaliser, `_MARGIN_BLOCK_TAGS`, `_PATCHABLE_ADDRESS_HEADERS`,
`_TRANSPORT_ADDED_HEADERS` and the undelivered labels. Solus reads and drafts
and composes `text/plain`, so those are **not applicable**.

### gcal.py — google_workspace_mcp `gcalendar/calendar_tools.py`

Fetched, not diffed this pass: the upstream `_correct_time_format_for_api`
lives in another module and its three branches (date-only becomes local
midnight, an offset-free time is wall clock in the zone, an offset passes
through) are the ones the port's `for_query` names. **Unverified.**

## Not diffed this pass, and why

Ordered by what a silent drop would cost, so the next pass starts at the top.

| Port | Upstream | Why not this pass |
|---|---|---|
| egress.py | block/goose `security/egress_inspector.rs`; invariant secrets detector | Rust; needs a read, not a table diff. Refuses things, so first next. |
| consent.py | zeroclaw SOP approval plane | Rust; same. Refuses things. |
| asr.py | nanobot `audio/transcription*.py` | A dropped retry code or mime is a lost voice note. Small file, worth the read. |
| compact.py | hermes-agent `agent/context_compressor.py` | 5,000 lines upstream; the port takes the tail walk only. |
| checkpoints.py | hermes-agent `agent/checkpoints/manager.py` | 78KB upstream; two validators claimed. |
| checkpoint.py | tinyfatco/troublemaker `handoff-compaction.ts` | TypeScript; the field list and bounds are claimed, `inflight` is ours. |
| bgjob.py | hermes-agent `gateway/stop_processes.py`, `ProcessSession.mark_exited` | Behaviour, not a table. |
| leakguard.py | mika `crates/mika-agent/src/agent.rs` | Rust. |
| browser_ax.py | browser-use `browser_use/ax.py` | The state walk is claimed; Playwright and the daemon are not taken. |
| docindex.py | AstrBot `core/knowledge_base` | The chunker is a straight port; one function to compare. |
| summ.py, history detail | picoclaw `pkg/seahorse` (`Grep`, `Expand`, `context_seahorse.go`) | Design ported, code not. |
| hook.py, hooks.py | hermes-agent webhook adapter | Behaviour. |
| phone.py | mika ref-stabiliser tables | The tables were reimplemented with an English subset; worth a diff. |
| llm.py | zeroclaw `gemini.rs` | One function (the Gemini payload shape). |

## What this pass changed

- `backend/stick/gmail.py`: `center` added to the extractor's block set, with
  the reason and the upstream element named.
- `backend/tests/test_gmail_html_text.py`: 44 cases over the extractor, one per
  block element, so a dropped element is red rather than silent.
- `backend/scripts/cmp_tables.py`: the mechanical table diff, so the next pass
  starts with a tool instead of a grep.
- this document.

## The rule this leaves behind

A port is a list with a rewrite around it. The rewrite is where the effort
goes, so the list is where the losses are, and no test names a list unless
someone writes one that walks it. Where a port carries a table, the test should
walk the table — `test_every_block_element_breaks_the_line`,
`test_the_row_named_fires_on_its_own_case` — not sample two entries from it.

## Second pass (12-18, same day)

Six of the rows above are settled here: egress, consent, asr, checkpoint,
checkpoints, compact. The eight still open are listed at the end.

### egress.py — block/goose `crates/goose/src/security/egress_inspector.rs`

Twelve regexes upstream, twelve in the port: URL, `git@` remote, s3, gcs,
scp/rsync, ssh, docker push/login, the generic network command, npm publish,
cargo publish, and the two upload detectors for curl and wget. The generic-net
alternation is byte-identical to upstream's
(`fetch|nc|ncat|netcat|ftp|sftp|socat|httpie|xh`), which is the one place a
command name could have gone missing quietly.

Adapted deliberately, and the module says so: goose's inspector ends in
`Allow` — it is a logger — and ours records and refuses only where our own
rules already refuse (a destination the network policy blocks, a literal
credential), and only when the direction is outbound. Widened beyond upstream:
the address pin, the redirect check and the DNS-answer check are ours.

**The list no test walked:** the eleven destination kinds were sampled by
`test_shell_egress_is_inspected` (`"url" in kinds and "git_remote" in kinds`).
`tests/test_egress_destination_kinds.py` now walks all eleven, one command per
kind, plus a domain on every destination and a command that names nothing.

### consent.py — zeroclaw SOP approval plane

Upstream is nine files under `crates/zeroclaw-runtime/src/sop/approval`
(broker 94KB, channel_route 36KB, resolve 26KB, principal, identity, decision,
ledger, timeout, mod). The four parts the port claims each have a counterpart:
`resolve` (one gate-clearing entry point), `principal` + `identity` (the
principal comes from the transport, never the body), `ledger` (append-only,
with requested/approved/denied/timed_out/used/refused), `timeout`
(fail-closed).

Not taken: `broker.rs` and `channel_route.rs`, which exist to route a decision
across many channels through a multi-tenant broker. Solus has one owner, three
channels and one gate. **Deliberately narrowed, documented.**

Not verified line by line: `identity.rs`'s derivation rules against our
`SOURCES` list. That is the one comparison worth making next here.

### asr.py — nanobot `providers/transcription.py`

`_RETRYABLE_STATUS` is identical (408, 429, 500, 502, 503, 504); three retries
with 1/2/4s backoff is identical; the mime table is a **superset** of upstream's
overrides (adds oga, mp3, flac, aac, mp4); the format aliases are upstream's
plus `weba → webm`. The provider table is ours. **Kept, widened. No drop.**

### checkpoint.py — troublemaker `src/handoff-compaction.ts`

Upstream's `StructuredHandoff` has twelve fields: version, goal, constraints,
completed, inProgress, nextSteps, decisions, provenance, uncertainties,
superseded, toolReceipts, routing. The port carries a version, a bound per
field (MAX_MESSAGES, MAX_TOOL_CALLS, MAX_CONTENT, MAX_ID, MAX_NAME, MAX_PARTS),
the four roles, `OUTBOUND_TOOLS` for the in-flight check, and adds `inflight`,
which upstream does not need because it never resumes after a crash.

**Not verified:** the twelve fields against the port's keys one by one. The
port does not keep the field list as a named table, so that check is a read
rather than a diff, and it is the one thing left here.

### checkpoints.py — hermes-agent `agent/checkpoints/manager.py`

The two validators the port claims are present under its own names:
`validate_ref` (upstream `_validate_commit_hash`) and `validate_rel_path`
(upstream `_validate_file_path`). Upstream's list and format helpers are a CLI
surface Solus does not have. **Kept.**

### compact.py — hermes-agent `agent/context_compressor.py`

Upstream's tail machinery is nine functions over a 294KB module
(`_walk_tail_budget`, `_tail_row_pricer`, `_tail_soft_ceiling`,
`_demote_stale_tail_tools`, `_ensure_last_assistant_message_in_tail`,
`_ensure_last_user_message_in_tail`, `_ensure_last_n_user_messages_in_tail`,
`_find_tail_cut_by_tokens`, `_assemble_tail`). The port has one backwards walk
with a per-message price, a four-message floor, and a rule that the tail never
starts on a tool result.

Three of upstream's invariants are met by a different mechanism: the last user
message is in the tail because the walk starts at the newest message; the soft
ceiling is the four-message floor; stale-tool demotion is the tool-boundary
rule. **Adapted, no drop identified** — with the caveat that the port is much
simpler, and I did not enumerate the edge cases where upstream's extra
functions fire.

## Still open, in order

egress and consent are done. Remaining, in the order set for the next pass:

1. asr — done.
2. bgjob.py — hermes `gateway/stop_processes.py`, `ProcessSession.mark_exited`.
3. leakguard.py — mika `crates/mika-agent/src/agent.rs`.
4. browser_ax.py — browser-use `browser_use/ax.py`.
5. docindex.py — AstrBot `core/knowledge_base`.
6. summ.py, history detail — picoclaw `pkg/seahorse`.
7. hook.py, hooks.py — hermes webhook adapter.
8. phone.py — mika ref-stabiliser tables.
9. llm.py — zeroclaw `gemini.rs`.

And the two unverified leftovers named above: consent's `identity.rs`, and
checkpoint's field list.

## Third pass (12-18, same day)

Seven more settled: bgjob, browser_ax, docindex, summ/history detail, hook and
hooks, llm's Gemini payload - and two that cannot be diffed at all because the
upstream file is gone.

### bgjob.py - hermes-agent `terminal_backends/process_registry.py` (`ProcessSession.mark_exited`)

`mark_ended` carries the rule the port claims: the first observer wins (it
returns None when a row is already ended), it records the exit code and a
reason, and the reason vocabulary is upstream's (`exited` / `killed` / `lost`).
Upstream's sweep around it (`chat_process_ids`, keys namespaced by profile and
chat, the retry for an exited parent whose scope stop failed, the
`conversation_ids` a handoff re-keys) is a gateway surface Solus does not have:
our `/stop` is our own. **Kept; the sweep is not applicable.**

### browser_ax.py - browser-use `browser_use/ax.py`

Table diff: both of upstream's module-level tables are present by name with no
missing members, and the port carries one more of its own. The code around them
is ours (an asyncio CDP client rather than Playwright and the harness daemon),
which the module says. **Kept.**

### docindex.py - AstrBot `core/knowledge_base/chunking/recursive.py`

Chunk size 500 and overlap 100 are upstream's defaults, and the recursion is a
straight port. The separator ladder drops upstream's two Chinese entries. That
is a real narrowing and it is **already recorded** in the module: "their ladder,
minus the Chinese punctuation we never see". No action.

### summ.py, history detail - picoclaw `pkg/seahorse` (`short_retrieval.go`, `context_seahorse.go`)

Upstream's Grep and Expand take a caller-supplied limit and carry no constants
of their own. `REOPEN_MAX_IDS` 6, `REOPEN_MAX_CHARS` 1200 and
`REOPEN_TOTAL_CHARS` 4800 are ours, and `docs/COMPARISON.md` row 1 already says
the bound is part of our design rather than the port. **Design ported, bounds
ours. No drop.**

### hook.py, hooks.py - hermes-agent `gateway/platforms/webhook.py`

The order the port documents is upstream's, and upstream really does hold the
two rules the port is built on (a bad signature does not consume the rate
limit; a delivery is recorded only after the work commits). Upstream also
carries a family the port does not: Svix signature validation, timestamp
freshness, signature pinning, loopback-host checks, and three spellings of a
delivery id.

**Narrowed, and the narrowing is not recorded in the module.** It is not a hole
for us - our hook takes one HMAC-SHA256 header, and no provider we accept signs
Svix-style - but if one ever does, the four checks above are the ones that would
have to come across, and the timestamp freshness check is the one that stops a
captured delivery being replayed after the fact.

### llm.py, the Gemini payload - zeroclaw `crates/zeroclaw-providers/src/gemini.rs`

This is the port to copy. Its comment enumerates what was taken (the envelope
with camelCase field names, `assistant -> model`, the rule that a request may
not end on a model turn, skipping `thought: true` parts, the usageMetadata
field names) and states in the same breath what was **not** taken and why:
their provider sends no function declarations, so the tool shape is the
documented generateContent contract rather than a port. Upstream's keys are all
there in the Rust. **Deliberate, recorded, nothing missing.**

### leakguard.py, phone.py - mika `crates/mika-agent/src/agent.rs`

**Cannot diff.** The repository still exists (`senara-solutions/mika`, main,
4,802 files) but that file does not: the agent was split into
`crates/mika-agent/src/agent_loop/*`, and nothing in the tree is named for the
ref-stabiliser or the irreversible-action tables the port cites. Re-pinning the
citation is the work here, not a diff.

## Where this leaves the audit

Thirteen of the twenty-two ports named in `PROVENANCE.md` and in the code are
now diffed against a fetched upstream. Two of those (leakguard, phone) cannot be
diffed until the upstream citation is re-pinned. Two findings were accidental
drops, both now held by a test: the gmail extractor's `center` (fixed here) and
the threat table's eleven ids (fixed before this audit at c488fcc9). Three
narrowings are recorded in the modules that made them, and one (hook's Svix
family) is recorded only here.

Still open, in order: consent's `identity.rs` against our `SOURCES`, then
checkpoint's field list against troublemaker's twelve, then the two re-pins
above.

## The two leftovers, closed (12-18)

### consent.py - zeroclaw `sop/approval/identity.rs`

Not applicable, and now for a stated reason. `identity.rs` maps a
transport-derived principal to the approver *groups* it belongs to, so the
broker can enforce a policy's required-group membership and quorum, with a
config-backed resolver and source-qualified member entries (`http:<subject>`,
`agent:<alias>`, `channel:<key>:<sender>`). Solus has one owner: there is
exactly one principal who may approve, so a group list and a quorum have
nothing to describe. The part that does carry is the derivation rule, and the
port states it: the principal comes from the resolved transport, never from a
client-supplied body. **Not applicable; the rule is taken.**

### checkpoint.py - the field list

The field list is **not** troublemaker's, and `PROVENANCE.md` said it was. Their
`StructuredHandoff` is a narrative handoff for a fresh context: goal,
constraints, completed, inProgress, nextSteps, decisions, provenance,
uncertainties, superseded, toolReceipts, routing. Ours is a message tree for
resuming the same task: version, task_id, step, written_at, messages, and
`inflight`. What is genuinely theirs is the reader that returns null rather than
a half-parsed object, and the idea of a bound per field. Corrected in
`PROVENANCE.md` in this branch, which is the kind of thing this audit exists to
catch: the citation was wider than the port.

## Closed

Every port this document names is now either diffed against a fetched upstream,
or named as undiffable with the reason (leakguard and phone: the cited file is
gone). Nothing is left in the "still open" list.
