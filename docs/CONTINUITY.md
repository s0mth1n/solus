**The rules this records are in [VISION.md](VISION.md).** What stays here is the incident log: the defects that produced them, each with the case that found it, because a rule with no story behind it gets deleted by the next person who finds it inconvenient.

# Continuity

## STANDING RULES - read these before anything else

The owner has stated these repeatedly, across sessions, and they keep getting
lost between them. They are not suggestions and they do not expire.

1. **Lift from other open-source agents.** Take the working code, not the
   idea: "dont just take ideas if you want you can pick up the entire code as
   well" (2026-12-05 20:35). Record what came from where in PROVENANCE.md.
2. **Usable features first, polish later.** "Make solus uable dirst then othet
   things can be done like safety checks" (2026-12-09 03:19). The one
   exception is shell sandbox enforcement, which is never deferred.
3. **Make it behave like Instinct with him, and judge it by behaviour**, not by
   architecture: "The end goal of solus should be like u" (2026-12-09),
   compared by behaviour only ("Dont share just compare", 2026-12-08 15:19).
4. **Chat only, on the VPS and Telegram. No Android app.** "No bro didnt I
   tell u there will be no android app" / "U will be hosted on a vps and
   connected to telegram" (2026-12-09 03:17-03:18). Deployed on cloud, never
   the phone (2026-12-12).
5. **Zero cost.** Free providers only, keys from the vault, never in code or
   logs, never asked for in chat.
6. **Never regress.** Every existing test stays green; a failure that predates
   the change is named, not ignored.
7. **Parallel agents, never idle.** "Use all the agents and focus on solus"
   (2026-12-13 12:29), "Dont stay idle" (2026-12-06 23:35).
8. **Report decisions, blockers and test results only.** No filler.

Decisions that outlive one session, and where each instruction came from, so
the next person sees how one sentence produced a piece of code.

## Annotations get their own field, never a share of a value

An annotation that shares a field with a value will eventually be read as part
of that value, by a renderer or by a person. The only durable fix is to give it
its own field.

Source: the owner, relayed by main, 2026-12-10 4:48 AM - "the note belongs
beside the value, not inside it". Built as `_label_outside`, which put
"(outside the hour asked for)" inside the departure cell's own string, so the
renderer wrapped the value and the note together and 6E6671 arrived as "6E667"
and "1" (REG-130). The note was in the right cell and written the wrong way.
Main approved the fix on 2026-12-10 with four conditions: the note column
appears only when a row has a note, the header names the check with yes/no
cells rather than repeating the sentence, the column is chosen by the departure
value the row carries and never by a pattern match, and this file records that
the instruction was main's.

## A sentence must not be emitted by the thing it denies

`_read_back` set the note "Every figure below is one the table states" when it
dropped a line quoting a figure the table did not carry, and when it removed a
schedule span. Its reason for existing was the thing it asserted. It also said
"below" while the caller printed it at the foot, and said "the table" in
documents that had none (REG-125).

The note is now built from the read-back's own record: it names what went and
how many, states no position so it is true wherever it lands, never
generalises to "every", and prints nothing when nothing was removed. This
narrows REG-81, which forbade a note describing what a guard did: a count of
what was removed is a fact about the document the reader is holding, while the
guard's reasoning about it is not. Main's order of 2026-12-10 6:22 AM is the
authority for the count.

## A prose document shows its words as words

Chosen outcome for REG-132: the prose path keeps the body's lines as written rather than refusing the call. The table layout is reserved for a table document, whose rows were sent as data and checked against the pages they came from; a prose body has no such rows, so drawing its pipes as columns would dress unchecked words as a checked table. Nothing of the worker's is deleted - the pipes and separators stay in the text, which is the test's second accepted outcome.

## Run-level facts belong to the run, not to the tool call

A tool context is created per worker turn. Anything a later turn needs and that is stored on it dies with the turn. This produced REG-122 (the url -> page-text map, so honest rows were refused as unattributable) and REG-138 (the search and fetch counts, so a document was refused for having searched nothing when the run had searched ten times). One cause, two symptoms, two commits. REG-126 was a separate gap on the same route: the browser never stored its page at all. Still on the context and not yet moved: seen_urls (the citation filter reads it, so a citation can be dropped in a later turn), avail_pages, search_marks and ledger.

## A table is opt-in

`build_pdf` defaults to prose. A document renders as prose unless the caller says it is a table, so every place a table is drawn is a place where the caller asserted rows exist. Call sites: the pdf tool passes the kind the worker declared; `write_file` given a .pdf name and `doc_from_answer` render prose, which is the only honest outcome for text a worker wrote; two tests that assert a laid-out table pass kind="table" explicitly (tests/test_fixes.py, the leading-pipes and unbalanced-emphasis cases). No second default exists anywhere.

## Register ids come from the register

Two commits (the clock instant, the computed zone conversion) carried ids I allocated myself and both collided with rows already in docs/parity-register. The register is the only place an id comes from: read its highest id before naming a finding and take the next free one. If it cannot be read, use B-<n> in the commit and say here that the register must assign the real id. The two fixes stand; only their labels were wrong.

## Run-level facts live in one object

A tool context is per worker turn. Facts a later turn must see go in `solus/runstate.py`, keyed by task, which the context references. Stage 1 holds only the page-text map and the search and fetch counts. The turn's own configuration and one call's working set stay on the context. A name added because it is convenient is not run state.

## A late answer is marked, never dropped

A front reply whose message a later answer has overtaken opens with one sentence naming the earlier message it answers (REG-153, main's order of 2026-12-10: mark it, always). The record of which message was last answered is kept at the one place a final reply leaves, not at each send site, so a new send site cannot bypass it. Do not add a judgement that compares the two answers to decide whether the late one is redundant.

## The register is not in this repo

docs/parity-register is not a branch or a file in s0mth1n/solus, so an id cannot be read from it here. Ids handed over by main are used as given; anything I name myself uses B-<n> until the register assigns it.

## no sentence asserts more than the cells support
A delivered document may not say a stronger thing about itself than its own cells say. "Everything above is checked against the pages it cites" cannot close a table whose fare cell reads "(unattributed)". Derive the closing sentence from the same facts the table shows, and when part of the table is unchecked, name the part that is not. Same class as the stored result that named a flight the page had dropped and the page that printed a mark the row denied: one fact, one owner, and every sentence about it derived from that owner.

## the run object has to be per-app when there is no task id
Moving the run-level facts (search_lines, avail_pages, ledger) onto one run object failed twice in the same way. The first attempt: an accessor that preferred the run object silently dropped evidence seeded on the context, and a grounded answer was replaced by "Looking into ..." - two owners, and the reader picked one and lost the other. The second attempt, with the context exposing the facts as views onto the run object, failed for the reason that matters: a tool context is made per turn, and a front turn has no task id to key on, so the tool that produced the evidence and the guard that read it held two different run objects. The evidence existed and the reader was looking at a different store.

The next attempt starts from this: `for_ctx` must return one run object per app (or, failing an app, per store) while there is no task id, and per task id once there is one. Seed through the same door, and move the tests that seed the attributes in the same commit, so a seed that no longer lands fails loudly at the seed rather than quietly seeding nothing. Prove both cases: evidence seeded before the run object exists is still seen, and evidence accumulated across turns is visible from any turn.

## the baseline predates the honest fetch
The register's counts were measured on runs made before the fetch stopped counting a bot wall or an empty shell as a page the run saw (REG-165). This head therefore reaches fewer usable pages than the runs the register was built on, and some of the recorded failures may now be unreachable for a reason that is not a defect. No number is changed for it; a reader of the score needs to know the baseline predates the stricter fetch.

## variance is its own line of work
Same ask, byte-identical row code, five rows kept on one run and none on the next, because the two runs reached different pages. A fixed question is not a fixed test, and the score moves with the evidence. Two open questions in the register, neither fixed yet: for each lane, what decided which pages it reached, so the page set can be called deterministic or not for a given ask; and how many of the recorded fails and untested would change verdict if a run had reached the baseline's pages. The second is the measure of how much of the register measures the model and how much measures luck.

## a refusal is about the call, never about what the task already holds
A build that refuses to replace a better document must leave that document exactly as it was. The rows are accepted (and the task's row state written) before the monotonic check can say whether this build may replace the last one, so the check snapshots `doc_rows`, `doc_cite`, `rows_rejected` and `rows_contract` first and puts them back when it refuses. Anything that mutates state before deciding whether to refuse has to snapshot and restore.

The test for a refusal asserts the state after it, not the sentence of it. Item 2 was gated green with this defect inside because the test read the refusal's words and never looked at what the refusal left behind.

One mutation can produce two records that look unrelated: the stored result describing six morning flights with aircraft types over a four-row page with no table was not the result composer lying. The row state had been cleared by a refusal that then declined to happen, so the composer read an empty document and fell back to the worker's words.

## a snippet is a pointer, not evidence, so a row is not refused for citing one
A row whose fields are all found in the page's stored text was read from that page, whatever led the model to open it. The snippet was the pointer; the page is the evidence. Refusing a row for how its page was found would be the word-list mistake in another form - deciding by provenance-of-discovery instead of by what the row says. What is worth having is the record: how a page was reached is a fact to trace, not a ground to refuse a row. Do not reopen this.

## AR33 sweep: "record written, value still there" (main 12-10, queued next)

The shape that bit us: `_strip["flight"]` was written and the row was built
with the value anyway, so every test that read the record passed while the row
was wrong. The record existing is not the control; the value being absent is.

Survey seeds to check, in this order:

1. `rows.py` ~651: `_strip[_f] = _why` from `_wrong_kind`. Only `flight` is
   honoured at the `Row(...)` call; check every field `_wrong_kind` can hold
   and whether the Row is built without it.
2. `rows.py` ~723: the generic field strip (NOT_STATED / CARRIED_NO_BASIS).
   `Row(...)` honours it for `airline` and `flight` only. A stripped `fare`,
   `stops` or `duration` is still passed from `raw` — check each.
3. `rows.py` ~1112 `_strip_note` / ~1269 `checked_close`: the sentences are
   built from the record. Check the record can never name a field that is
   still printed, and never omit one that is not.
4. `tools.py` ~4018 `field_stripped` and ~4072 `rows_prose_table`: does the
   document reflect what the trace says?
5. Doc-level records: `doc_cover:<tid>`, `page_meta:<sha>`, `doc_audit:<tid>`
   — each is written by the builder; check the document's own sentences are
   derived from them rather than composed beside them.

Method for each: revert the application (not the record) and confirm a test
fails. If no test fails, the test is part of the fix.

When a fix changes wording, grep the suite for the old wording before
gating: a test that asserts the old sentence passes forever and defends
the defect. The REG-266 fix found one such assertion pinning the exact
hedge the row was about.

On the 12-10 merge of the routing head into combined, one routing-side
change was dropped and must not come back: the composed "That one produced
no document and no answer. <reason>" sentence for the no-document reply.
Combined's rule won instead - a report with substance goes as written, the
record's own sentence replaces it only when the record found something the
report contradicts, and a stop line is said beside the report rather than
instead of it. Replacing a substantive report with a template loses what
the run actually found, and a composed reason asserts something nothing
established, which is the fault the rest of that night was spent removing.

## REG-632: the memory step split (LANDED 12-11)

The live trace settled why facts vanish: the memory step routinely exceeds
its 8s cap, so the reply goes out before the write, and the next message
arrives while that turn is still settling, gets parked, and is answered by
`_safe_handle` without the front turn - and therefore without the memory
step at all. Slow store -> next message parked -> parked turn skips memory.
The split fixes the parking route and the late-write class together.

The shape, decided rather than open:

1. The local half is deterministic and fast: the correction swap, the
   forget, and the deterministic fallbacks (`_event_sentences`,
   `_self_fact_sentence`). The turn waits for this half with a tight cap of
   a second or two. If that cap is hit something is broken: the reply must
   not claim the change and the trace must say so loudly. That path should
   be unreachable in normal operation.
2. Extraction (the provider call and the line processing) runs after, not
   awaited, carrying the turn's sequence. REG-624's turn-ordered writes
   make that safe: a late extraction can no longer retire a later turn's
   row.
3. No second message, ever. He gets one reply per turn; a "still saving"
   follow-up and a confirmation is three bubbles for one thought.
4. The reply speaks only for the local half, and `_claim_guard` reads the
   store's live rows rather than any path's return value (REG-630).

Pins that must be rewritten with the split, not before it: REG-614's pins
assert the write has landed before the turn ends. Under the split the
promise is narrower - the local half has landed, and the extraction is
ordered rather than awaited - so those pins assert the local half plus the
ordering, and the row text says which promise it holds.

The trace line for the parking route goes on the decision that parks the
message: the turn was answered without the front turn, and `_safe_handle`
is the site. `answered_without_front_turn` already fires from the send
funnel; the parking line must name why the turn was parked rather than
leave it to be inferred.

### What landed

- The local half (`_memory_prestep`: the swap, the forget) is awaited
  before the reply with a 1.5s cap. Hitting it is loud and the reply is told
  the store did not change, so nothing claims a write that did not land.
- The extraction is bounded at 1.5s and then left running
  (`memory_extract_left_running`). The reply has already gone out and the
  local half has landed, so the wait only decides how long the turn keeps
  the front, and a turn that keeps the front is what parks the next message.
- A late write is safe because `Store.begin_turn` stamps every row with the
  turn sequence and `supersede` orders on it, never on a message id.
- No second message: the extraction never speaks.
- The reply speaks only for the local half, and `_claim_guard` reads the
  store (REG-630).
- The superseded branch of the schedule path returns something the reply
  must speak to unless the newer message genuinely re-asks: silence is
  reserved for a restatement, and a superseded reminder that was not
  re-asked says plainly that it was not set.

Pins: `test_a_slow_extraction_does_not_hold_the_turn`,
`test_a_superseded_reminder_that_is_not_reasked_is_not_silent`,
`test_a_correction_retires_the_row_on_live_message_ids`,
`test_turn_order_decides_a_supersede_not_the_id`.

## A gate may not report clean on a suite it did not observe (REG-666)

The gate was the instrument every other number depended on, and it could not
fail. `run_suite` read only stdout, never the return code, parsed only lines
beginning `FAILED `, and treated an empty failure list as clean. With xdist
absent, pytest exits 2 on `-n 4 --dist load`, prints nothing parseable, and
the gate reported "gate clean: no new failures vs the accepted head" in 0.2
seconds on a head holding 34 real reds.

A run now ends in exactly one of three states - passed, failed, or could not
observe - and silence is not one of them. It must show that pytest ran to
completion (exit 0/1 only), that the collection count matches the selection,
that passed + failed + skipped + errors reconciles against that count, that
`ERROR ` rows are failures, that stderr carries no error, and that a run was
not too fast for the number of tests it claims (floor = collected/60).

Two things the gate found while it was being fixed, both worth keeping:

- Counts were read from the whole of stdout, so a nine-test run whose own
  output contained the string "2951 passed" reconciled against 2952. Counts
  come from pytest's summary line only. Any future parser in the gate reads a
  summary line or a structured field, never raw stdout for a number.
- `--shard i/n` round-robins over a sorted file list, so adding one test file
  moved six files between shards: shard 2/8 held 228 tests before and 316
  after, and both counts were right. A shard label means nothing across
  commits; `--files` takes an explicit list and is what a time-capped runner
  should use.

Pins: `backend/tests/test_regress_gate.py` (nine cases, all red on the old
script: the 0.2s exit-2 shape, zero collected, an unreconciled summary,
ERROR rows, a run too fast to be real, a timed-out budget).

A hang is not the same failure: `--timeout` (GATE_TIMEOUT, default 180s,
signal method) turns one into a named failure, and `GATE_BUDGET` bounds the
whole invocation so a gate that hangs still returns a verdict. The thread
timeout method cannot interrupt a deadlock and must not be used.

REG-667 was withdrawn: the node thought to hang
(`test_real_cadence_fragments_stitch_one_turn[7]`) legitimately sleeps about
45 seconds, and the faulthandler stack showed the main thread idle in
`selectors.select` inside `asyncio.sleep` with no app frame on any thread.
The instrument was too small, not the evidence ambiguous.

## Gate process rules (12-11, learned the hard way)

- ONE GATE AT A TIME. Two concurrent runs share the box and neither result
  means anything. Check before launching: `ps -eo pid,comm,args | awk
  '$2=="python3" && /-m pytest/ {print $1}'` must print nothing.
- NEVER kill -9 a gate. A killed run leaves the box in a state that costs
  more than waiting: on 12-11 two killed runs left 304 zombies and the next
  full run reported 17 failures, almost all bwrap-dependent, which is not a
  result at all.
- A run that starts above 250 zombies, or that reports bwrap errors, is NOT A
  RESULT. Say "not run", never "passed" and never "failed" on the strength of
  one.
- Report pytest's own summary line with the command, the head, the collected
  count and the exit code. A run cut before that line printed was not run.
- Do not push a head whose gate has not been seen pass in full, twice, at
  that head.

## Zombies are a box property, not a tree property (12-11, measured)

A full-suite run leaves ONE zombie on a box whose PID 1 reaps (systemd). On a
box whose PID 1 does not reap (Modal's `runch-agent`), each sandboxed-shell
child orphaned to PID 1 stays a zombie permanently - 441 observed, every one
of them parented to PID 1 - so a second consecutive full run there starts
near the 250 threshold and can spoil on a single fork failure. That is a box
property, not a tree property: the suite does not leak. The gate's 250-zombie
rule stays as it is; where the box cannot reap, two clean passes need a
restart between them, and a box that does reap can supply the second pass.

## Make the thing carry its own evidence (12-11, five instances in one day)

Every time one of us was wrong today, it was because a signal was read as more
than it could carry: the gate printed a worker count it did not use; an eval
pin read a schedule row between the write and the turn's end marker and called
it a missing turn; REG-670 described an ordering window the synchronous write
makes impossible; a worker result saying "no file was produced" was attributed
to a fork failure; and main read the absence of fork text as proof there was
no fork, when the result dict carries no exit code and no stderr at all.

The fix that keeps working is the same one every time: make the thing carry
its own evidence, then assert on the evidence rather than on a proxy for it.
A result that cannot say why it failed will be explained wrongly, by whoever
reads it next, including its author.

## The box rule (12-11, measured)

A gate is run from a restarted box, and the box-end line is part of the verdict.
At 572 zombies three sandboxed-shell tests failed on every one of SIX
consecutive runs with "bwrap: Creating new namespace failed: Resource
temporarily unavailable"; at 1 zombie the same head is clean. At ~221 zombies
it is one run in some number we have not measured. The gate now REFUSES to run
above 250 zombies (exit 2, "NOT A RESULT") rather than spending the suite on a
result that cannot count: neither a clean nor a red run from such a box is a
counter-example to a head.

And the detector's blind spot, stated where the count is printed: the fork-text
scan reads PYTEST OUTPUT. A sandbox that cannot start can surface instead
inside an app result ("no file was produced"), where pytest never sees it -
that is how the acceptance pair's run 16 was misread as a tree defect. The
worker result now carries the sandbox's own stderr, so the shell path names
itself; any other app-level fault of that kind would still be invisible there.

## The third ambient-state carrier (12-11)

Two carriers were closed earlier today: ContextVars (per xdist worker) and
os.environ (per process). The third is a PLAIN ATTRIBUTE MUTATION ON A SHARED
OBJECT. tests/search_fake.py::install_fake_search registered its provider with
monkeypatch.setitem - restored - but set `cfg.web_search_chain = [name]` with a
bare assignment, which monkeypatch does not restore. Every test that installed
a fake left the chain pointing at it for the rest of that worker's life, and a
later test in the same worker inherited a search it never asked for: alone it
failed, with the file it passed.

The rule: ambient state a test does not state is ambient state a test inherits,
whatever carries it. When a helper changes a shared object, it goes through
monkeypatch.setattr so the change ends with the test that made it.

The fourth carrier, closed the same day, is the one that looks least like
state: a MODULE-LEVEL ACCUMULATOR KEYED BY AN ADDRESS. `rollup._mem` kept
per-store pending counts under `id(store)`, and an address is not an identity -
a store is freed and the next one is built at the same address, so a fresh store
inherited the previous test's counts. Alone the test failed; with its file it
passed.

The four together, and the shape main named: STATE THAT OUTLIVES THE THING IT
DESCRIBES, KEYED BY SOMETHING THAT IS NOT THE THING.

- a ContextVar outlives the turn that set it, keyed by the worker process
- os.environ outlives the test that set it, keyed by the process
- a plain attribute on a shared object outlives the test that set it, keyed by
  the object every test shares
- a module dict keyed by `id(obj)` outlives the object, keyed by its address

So the question is never "which test is flaky". It is "what does this state
outlive, and what is it keyed by" - and when the key is not the thing, the
state belongs to whatever is built there next.

## A FIXTURE CAN ANSWER A QUESTION THE TEST DID NOT ASK

Three instances in one day, all the same shape: the harness supplied a value the
test never chose, and the assertion passed on something nobody meant to measure.

1. A single scripted 500 for a provider that retries once: the retry fell through
   to the harness's default reply ("?"), the call "succeeded", and the test that
   was supposed to prove a vision failure passed a lie. It scripts four 500s now.
2. Every run of the publish-script test used a fresh worktree path, so the test
   never ran the script twice in the same place - and the second real publish
   refused with "missing but already registered worktree". The test now runs it
   twice in one directory, and the second run is the one that would have failed.
3. A pin that only proved one side of a two-sided rule: the milestone's duplicate
   line was suppressed, and nothing asserted that two different tasks saying the
   same words both reach him. A fix that suppressed watch fires passed it.

The rule: when a pin goes red, read the RED run as carefully as the green one. A
fixture that answers for you is indistinguishable from a fix that works, and the
only thing that separates them is what the failing run actually printed.

## Confinement: what a command may touch (2026-12-12, REG-689, REG-690)

A path is judged where it really lands, not by the string that names it.
Every token containing a slash anywhere is resolved (normalising `..`,
following symlinks) and checked before any command is built; a `$` that does
not expand is refused rather than guessed.

His folder is reachable when it is ready, the fixed `/workspace` mount only
while bwrap really bound it, and the worker's own scratch. The read-only
system roots are deny-by-default: they are readable only through a short list
of pure readers (`cat`, `head`, `tail`, `less`, `more`, `grep`, `rg`, `ls`,
`stat`, `file`, `wc`, `du`, `df`, `which`, `type`, `cmp`, `diff`, `md5sum`,
`sha256sum`, `find` without `-exec`/`-delete`) and only when every segment of
the command is a reader with no redirect. Everything else is write-mode for
those roots and refused.

The trade this makes, in plain words: reading outside his folder is allowed
only through the listed readers, and everything else is refused even when it
would only read. `git -C /usr/...` and `python3 -c 'print(open("/etc/hostname").read())'`
are refused on purpose. Forgetting to add a command to that list makes the
rule stricter, never looser, which is the failure mode we want.

### The scanner is a guardrail; the sandbox is the boundary

Stated plainly, because it is the truth and not a claim of containment: the
path scan catches the ordinary shapes - a traversal in a token, a symlink, a
path built from a variable, a write command naming a system root - and it
cannot confine an arbitrary interpreter. `python3 -c
"print(open(chr(47)+chr(101)).read())"` builds a path with no token at all and
passes the scan; nothing that reads command text can judge it.

So the boundary is the sandbox, not the scan. The cloud profile must run with
`SOLUS_REQUIRE_SANDBOX=1` (the app refuses to start unsandboxed), and the
no-sandbox mode is a development mode only. With bwrap absent, the guardrail
still refuses the shapes in this document, and it does not make an
unsandboxed instance safe.

## Suite runs on a box at its process ceiling (2026-12-12)

Three tests in `tests/test_core.py` do not run on a box whose pids cgroup is
full: `test_chat_stays_free_while_worker_runs`, `test_tool_output_redacted`
and the stop test beside them. They spawn processes, and a full pids cgroup
makes every clone return EAGAIN - the sandbox then reports
`bwrap: Creating new namespace failed: Resource temporarily unavailable`.

Measured on this box: 571 unreaped zombie processes, almost all `<defunct>`
bwrap reparented to a pid 1 that does not reap, with `pids.current` at the
`pids.max` ceiling. `max_user_namespaces` was 3854 with 221 user namespaces in
use, so namespaces were not the limit; PIDs were. `bwrap --ro-bind / / true`
succeeded on its own, which is why only the process-spawning tests failed.
`/sys/fs/cgroup/pids.max` was not writable from this user, so the box could
not clear itself.

Those three are NOT RUN on such a box - not skipped, not passed. The state is
recorded here and in the publish note for the commit that carries this
paragraph, and the fix is a fresh box rather than a test change.

### The box degrades over a night, and the not-run list grows with it

Measured across one evening on the same machine, same code path:

- first measurement: 571 zombie processes, pids.current at the pids.max
  ceiling, three tests in `tests/test_core.py` not run;
- forty minutes later: 853 zombies, and ten tests not run across three files -
  the three in `test_core.py`, five in `test_worker_process.py`, two in
  `test_phone.py` - every one carrying the same sentence,
  `bwrap: Creating new namespace failed: Resource temporarily unavailable`.

The count only rises because every killed run leaves bwrap children that are
reparented to a pid 1 which does not reap them, and nothing on the box can
clear them (`/sys/fs/cgroup/pids.max` is not writable from this user).

So a growing not-run list on a long-lived box is the box, not the code. Before
reading a cluster of these failures as a regression, measure the zombie count
and try `bwrap --ro-bind / / true` on its own: when that succeeds and the
spawning tests still fail, the ceiling is the cause. The cure is a fresh box
or a suite run on the verifier's sandbox, not a test change.

## Any component that composes a sentence about his request must read his words

A gate that speaks about the owner's ask has to hold the ask itself. Where it
cannot, it must stay silent, never substitute our own composed brief: the brief
carries our instructions, so our instruction becomes his subject.

The offtopic gate learned this once (REG-239): the brief's own words became
"there is nothing about Open" 364 times in the live archive. It was fixed by
storing the owner's request text (`origin_text`) when a task is made and
reading that field. What that fix missed is the paths that never call
`delegate_task`: the rec-ask router and a clear-work message make a task
straight from `handle()`, so no field was written, and the gate fell back to
stripping the brief. On 2026-12-12 dogfood that fallback read our own rule
"The pick must be something he can call from code" as a place named "code",
and replaced a correct answer with "I couldn't find anything about Code."
(REG-695).

The durable rule, and the reason the fix is at the choke point rather than in
that one gate: his words are recorded in `delegate()`, where every delegation
passes, and the fallback may never hand a gate a composed brief - it reads the
ask after the `His question:` marker, and otherwise leaves the gate with
nothing to fire on.

The same shape, still open and not yet measured: `_subject_ok` and
`_named_hits` judge whether an incoming message belongs to a running task
against `title + _original_brief(brief)`, and a rec-ask brief carries our
instruction block in that haystack, so a message naming a word of ours can be
routed to a task of his that it is not about.

Two related instances from the same dogfood run, both the same class of
asserting something untrue rather than saying nothing: a progress line about
work that produced nothing, and a missing file described as a permission
denial ("that path is inside the app's own data folder") for a file that never
existed (REG-696, fixed by reporting the task's own folder when nothing is at
either path).

## A done mark means delivered, and a progress line dies with its run

Main's ruling, 2026-12-12, on a run that ended "I couldn't find a reliable
answer": no done reaction on a run that produced no answer. The reaction set
is the owner's own vocabulary, and this is not a redefinition of it - a done
mark means the thing was delivered. He reads reactions before he reads text,
so 💯 on a run that answered nothing tells him something false with a symbol.
Where the run genuinely completed, the done mark stays exactly as it is.

The same message pair, from the same run: a progress line that says
"researching" must not outlive the run that was researching. Whatever ends the
run overwrites it, and a run that ends with no answer leaves the line in that
same state (REG-699). The milestone name is the owner's ask, clipped at a
clause boundary he wrote, not our synthesized title cut mid-phrase - the live
line read "Check the free tier rate limits for three LLM provider,
researching" about an ask that said "providers" (REG-700). Main's words: if a
synthesized title cannot be shown whole, show the ask's own words rather than
a fragment of ours.

## The gate lesson: pin the feed, not the entry count

A test that counted `app.tg.sent` entries pinned the wrong thing. When the
progress line began being closed out by an edit, the count went from four to
five and the test failed - but an edit of a message he already has is not a
new bubble in his feed, so the number moved for a reason that never reaches
him. Bumping 4 to 5 would have pinned the wrong thing, and it would keep
moving.

The shape that holds: at most four NEW messages, counted as entries that are
not edits, plus the close-out asserted as its own edit ending in the state the
run reached. And prove the pin by mutation, because the first shape of that
assertion - "an edit exists" - passed with the close-out removed: the PDF
milestone edit alone satisfied it. Main's verifier repeated the mutation in a
separate worktree (early return as the first statement of `_milestone_close`)
and it went red on exactly the close-out assertion, then green again once
reverted.

## The class rule, earned

Any sentence or signal he sees about his request must be grounded in his
words and in what the run actually did. Where it cannot be, it stays silent:
it does not compose something plausible out of our own brief, and it does not
report an outcome the run did not reach. Silence is a worse experience than a
good answer and a much better one than a confident wrong one (main, 12-12).

Both halves are in tonight's seven. Six are a signal that did not read his
words: a gate that called a correct answer off-topic because it read our own
rule as his subject (REG-695); subject matching that counted a product name
out of our instruction block as his (REG-697); a missing file described as a
permission denial (REG-696); a progress line that outlived its run (REG-699);
a synthesized title cut mid-phrase standing where his ask belongs (REG-700);
an ack promising a result we cannot guarantee (REG-701). The seventh is a
signal that was not true about what the run did: a done mark on a run that
answered nothing (REG-698), which reads his words nowhere because it is a
reaction and not a sentence - the rule has to cover it anyway, since he sees
it before he reads anything.

## One reaction per message, and it is the meaning of what he said

Main's ruling, 2026-12-12. A message gets one reaction, chosen for the human
meaning of what he said, and it doubles as the receipt that we picked it up.
When the run attached to that message later fails, the failure goes in words
and adds no reaction: a second emoji on the same message reads as us changing
our mind about the first one.

"the tap is fixed, tell my landlord" is good news with a request attached, so
the celebration is right and it is also the receipt for the request. Before
the rule, three landed on that one message - the win, a 👀 for the work, then
a 😢 for the blocked run (REG-705). A work marker no longer stacks on a
reaction already there, and a failure never adds one. This also settles the
done mark on a run that answered nothing (REG-698): a done mark is a reaction,
there is only ever one, so it cannot contradict itself - a run that found
nothing leaves the meaning reaction standing and says the rest in words.

## No test may depend on the wall-clock time of day or the calendar date

A test that reads the clock asserts the hour it ran at, not the rule it names.
`test_nightly_due_rules_via_jobs_table` passed `time.time()` into a due check
whose grace is 20 hours: between 23:00 and 03:00 the gap since the last 03:00
slot is more than that, the job correctly reads as NOT due, and the assertion
that it IS due failed. Red for four hours every night, on every head including
main, and red on a gate run for that reason alone (REG-706, found by the
verifier, which also proved the baseline by running the published head in the
same minute).

A red a quarter of the time is worse than a flake: it trains a reader to call
that file's failures known and move on, and then it hides a real one.

The rule: any test about a schedule, a grace, a due date, a window, a cutoff
or a weekday passes its time in - `datetime(2026, 5, 12, 12, 0)` for a local
noon, an injected date for a weekday - and never lets the code under test read
the clock or the calendar. It is the same family as an environment leak: a
test that passes on one box and fails on another, except these pass in the
morning and fail at night, or pass on a Tuesday and fail on a Sunday.

The gate for any change that touches a clock or a calendar is
`tests/test_dates.py`, `tests/test_approval_turn.py`,
`tests/test_reminders_memory.py`, `tests/test_fixes.py -k 'check_back or
checkback or promise'` and `tests/test_dg3_fixes.py` (added 12-16: its parked
turn and its retry note both run against a mocked wait, and a clock change is
what moves those numbers).

Both faces arrived within one hour on 2026-12-12/13. The clock face was four
hours a night (REG-706). The calendar face was four tests in
`tests/test_delegate_dedupe.py`: on Sunday 13 December, "the shoot is on
sunday" correctly resolves to the 20th, so an expectation written as
"13 Dec 2026" failed for the whole of Sunday on every head including main
(REG-707). Both were fixed the same way, by injecting the time and computing
the expectation from it rather than writing the date as a literal, and both
fixes are checked away from the day they were written: across time zones for
the clock, and at a Tuesday, a Saturday and a month boundary for the
calendar.

## A job longer than one run is launched detached and polled, never run in the foreground

Anything whose runtime can exceed the run that started it - a full suite, a
release build, a long crawl - is started detached with its output going to a
file, and the agent polls that file. The reason is not that the job fails
otherwise: it is that the POLLING RUN is the thing that can hit its own wall
clock, and a run that dies mid-poll must not be read as the job having died.

Tonight shows the shape, and it is systematic rather than a one-off: four
long jobs, each launched detached (setsid, output to a file, polled each
turn), each with exactly ONE polling run stopped by the wall clock while the
job carried on and finished.

  20:23:15-21:03:45  pathmsg suite     stop at 20:59:25
  21:12:17-21:52:40  hermesiso suite   stop at 21:47:22
  22:24:07-23:04:45  hiswords suite    stop at 22:59:36
  23:24:33-00:08:06  f78b3da suite     stop at 23:59:03, four phases

(A fifth suite in between was stopped by hand when a new candidate arrived,
not by the clock, so it does not belong in the count.) Nothing about any of
those jobs was ever in doubt; only the runs watching them were.

So the instruction is: launch detached, poll the file, and when a run ends
early, the next one reads the same output and the same exit status instead of
restarting the work. Never run a job this long in the foreground, and never
conclude from a dead run that the job failed. The QA's release build is the
same pattern.

## A correction phrased with a noun keeps both rows, on purpose

The write path retires an older row when a new fact changes its value. The
guard that decides "this word is a value, not an identifier" reads the word
before the number: `invoice 7`, `flight 521`, `ticket 12A`, `seat 14C`,
`ref 88`, `serial 4`, and also `day 3`, `page 12`, `version 2`. That list is
deliberately wide, and it is a chosen trade, not an oversight.

The trade: a real correction that keeps the old row live is recoverable - the
new value ranks first in recall and the stale row sits below it, where he can
see both and say which one is right. A numbered series being destroyed on
write is not recoverable, because those rows never exist. Storing "project
alpha milestone N ships on day N" for N in 0..24 kept exactly one row before
REG-708; it now keeps 25, and `recall('milestone 3')` returns its own row.

So `test_the_wide_id_noun_list_is_a_deliberate_trade` asserts that "the api
version is 2" then "the api version is 3" leaves BOTH rows live with 3 ranked
first. It pins current behaviour on purpose. Narrowing the list to a handful
of nouns turns it red, which is the point: the day and page cases are the
ones that cost him a fact, and they are in the list for that reason.

## A task announces itself only once silence would read as a stall

Three asks sent in quick succession ran in parallel while one of them showed a
progress line: he saw a single line and then silence for work that was running
fine (REG-709, parity gap 2). The start line was conditional on the ask
looking like research, and it is not any more.

The first fix for that was wrong, and the gate caught it: the line was sent at
the start of every task, so a task that answered in five seconds cost TWO
messages - a receipt, then the answer - and a receipt is the thing he has told
me plainly not to show him. 9ca5e55 also edited the line to "<name> - done."
when the answer landed, which is a state word rather than the outcome and was
a third change to one task's message.

The rule is two-sided and both sides are tested:

  fast task   no receipt at all, one message (the answer).
  slow task   a receipt when the task outlives the threshold, and the answer
              may still arrive as its own message - two messages, both
              earned, because the first said the work was still alive.

The threshold is `_PROGRESS_RECEIPT_S`, 30 seconds: long enough that silence
would read as a stall, short enough that a real research task is not left
unannounced, and wide enough that the band where a receipt is followed
straight away by its answer stays narrow. The answer is never folded into an
edit of the receipt: an edit may not notify him at all, so an answer that
exists only as a change to a message he has already read is an answer he can
miss, and notifying him matters more than the message count. It is lowered in tests rather than the work slowed, so no test
depends on how long anything really takes. A run that delivers an answer does
not close the receipt, because the answer is what resolves it; a run that
leaves no answer still does, so "researching" never outlives the work
(REG-699).

## A rephrased correction is a measured limit, not a solved problem

"mom's flight lands at 6pm" then "mom's flight now gets in at 9pm" leaves both
rows live, and recall answers with the older one, because the older row
carries the words of the question and the newer says "now gets in" (main
12-13). Three ways it could be closed, none of them taken tonight:

1. A tie-break in recall that prefers the fresher row when two candidates are
   one subject with two values. Built, measured and withdrawn: the rule needs
   a keyword list of referent words to know that "the old apartment" and "the
   new apartment" are two different things, and a list cannot catch the next
   sentence. It also traded one wrong answer for another.
2. Feeding bm25 magnitude into the relevance term. Measured against seven
   cases: it fixes the "exact answer 20 days old" case and cannot fix this
   one, because here the older row genuinely matches better and the newer
   must still win. Two cases pulling in opposite directions.
3. The store's own supersede check, which asks a model whether the new row
   replaces an older one. This is the right lane, and it is unmeasured: the
   question, the candidates offered and the parse are all known and recorded,
   but no provider key exists on the box, so what the model actually answers
   is not known. The parse was a defect in its own right - a word answer
   retired nothing - and is fixed.
