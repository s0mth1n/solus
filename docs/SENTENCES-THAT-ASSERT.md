**The rule this records is in [VISION.md](VISION.md) under Grounding.** What stays here is the sweep: the six classes of sentence, the defects found under each, and the owner's rulings on them.

# Sentences that assert

Read at main a719b10e on 2026-12-19, after four sentences Stick said to him in
one evening turned out to be false or unmeasured, each found by accident:

1. `status: degraded (...; no channel can reach it)` printed under
   `channel: reachable (telegram getMe answered)` - the degraded branch's
   default asserted a cause it had not measured.
2. A job that died in six seconds was reported as "completed after its 300
   seconds, or the box restarted", with the bwrap permission line that said why
   sitting in the same sentence.
3. An install check passed in 3.4s because a delegated worker answered it, not
   the box.
4. A sweep said it would not say a line again when only the mark had been lost.

Each of those is already owned by its own branch (row 138's closing line, the
cause-leads-the-possibility-goes hedge in `bgjob`/`procs`, the install probe,
the delivery sweep). This file is the rest of the family, found by asking one
question of every sentence Stick can say to him:

> **What did the product measure before saying this, and can this sentence be
> true when the thing it asserts did not happen?**

## The six classes, in the order being wrong costs him

| Class | The sentence claims | Where it is said |
|---|---|---|
| delivered | a message or a file reached him or someone else | `_deliver_files`, `send_person`, `mail_send`, `whatsapp`, the delivery ledger |
| saved / remembered | a fact, a correction, a note, a setting was written | `remember`, `memory_refresh`, `refresh.take`, `constraint`, settings |
| completed | a job, a task, an update finished | `bgjob.render`, `procs.notice`, `verify.worker_result`, `update.summary` |
| reachable | a channel, a provider, the process is up | `health`, `watch`, `doctor`, `device_status` |
| checked | something was read, verified, confirmed, compared | `verify`, `doctor`, `codecheck`, `backupcheck`, `envcheck` |
| later | it will remind, tell, follow up, use this from now on | `_ack_line`, `_track_piece`, `set_reminder`, `refresh.text` |

The test per sentence is the one `docs/CHECKS-THAT-CANNOT-FAIL.md` already
applies to tests, applied to what he reads: **a result word may print only
inside the branch that knows the thing happened.** The four defects below are
all one shape - the sentence was built from an input, or from a call that was
made, rather than from the record of what it did.

## Found and fixed here

### 1. A replacement that did not land, said as if it had

`stick/refresh.py` `take()` (line 97) and `text()` (line 194).

The sentence: `kept: <new value> - that replaces the old value, and I will use
this one from now on`.

What it measured: nothing after the write. The new row was stored, then a bare
`UPDATE memory SET superseded_by=? WHERE id=?` ran inside `try/except: pass`,
and the reply was the same whatever happened to it. Two live states make the
sentence false, and both are rules the store already enforces in
`Store.supersede()` that the bare UPDATE walked past:

- **a pinned fact** is never retired this way, and pinned rows are read into
  every prompt - so after the "replacement" both values were live and the old
  one was still being used;
- **a dated fact given a value with no day** is kept, with the store asking
  which day he means (the 12-11 live failure), instead of losing the day.

The bare UPDATE also skipped the vault index entry and the audit row that
`supersede()` writes.

The fix: the correction goes through `store.supersede()`, the answer reads the
record back with `store.retired_into()`, and the reason it did not land is read
off the same row (`_why_not_retired`). `text()` says one of three things: it
replaced it; it did not, and why, with both values on file; or nothing was
stored and the old value was left alone. `take()` also refuses to supersede
anything when the store did not store the new value at all (it returns 0 in a
group turn and drops a restatement of the row it already holds).

Proof: `tests/test_a_replacement_that_did_not_land_is_not_said.py`, 4 tests.
Reverted, all 4 fail; restored, all pass.

### 2. "Updated" from an exit code

`stick/update.py` `summary()` (line 191), `run()` (line 154).

The sentence: `Updated. Now on <revision> (<n>s)`, or `Updated. Now on the new
revision` when the revision could not be read.

What it measured: the installer's exit code, and then HEAD - read only after
the run. An installer that exits 0 with the checkout where it was (nothing new
to fetch, an upgrade that stopped after its preflight, a prefix this process
cannot see) produced the same sentence as a real update, and the `or "the new
revision"` fallback named a version nobody had seen.

The fix: `run()` records HEAD before and after; `summary()` compares them. A
moved revision is named with the one it replaced; an unmoved one says the
revision did not move; an unreadable one says it cannot say which version is
installed.

Proof: `tests/test_the_update_says_what_it_saw.py`, 3 tests. Reverted, all 3
fail. Two existing tests (`test_update.py`, `test_update_card.py`) were
re-baselined: each runs an installer that changes nothing and asserted
"Updated.", which is the sentence this change removes.

### 3. A lock that could not be taken, read as a live agent

`stick/health.py` `lock_state()` (line 24).

The claim: `process: up`, because `up = lock == "held" or _alive(pid)`.

What it measured: any `OSError` from `flock()` was read as "another process
holds it". `flock` fails for its own reasons too (no locks on this filesystem,
a bad descriptor, an interrupt), so a call that never answered reported a live
agent. Only `EACCES`/`EAGAIN`/`EWOULDBLOCK` mean "someone holds it" now;
anything else is `unknown`, which every caller already treats as not evidence
of up.

Proof: `tests/test_the_lock_state_is_measured_not_assumed.py`, 3 tests; the
ENOLCK one fails when reverted, the other two pin the honest half that already
worked.

### 4. A secret file's mode reported private when it could not be read

`stick/doctor.py` `_mode_ok()` (line 866) and its two call sites.

The claim: an `ok`/silent verdict on `app_token`, `.env`, `secrets.json` and
the rest.

What it measured: `os.stat`, with `except OSError: return True` on the
reasoning that a missing file is not a permissions problem. Missing is the
caller's own case (it tests `os.path.exists` first); every other `OSError` -
a parent directory the app cannot search, a loop, a delete between the two
calls - also returned True, so a secrets file whose mode was never read was
reported as fine.

The fix: `_mode_ok` returns `True`/`False`/`None`, `None` meaning it could not
look; the doctor adds a warning saying so, and `doctor --fix` reports it
rather than silently changing nothing.

Proof: `tests/test_a_mode_that_could_not_be_read_is_not_private.py`, 2 tests,
both fail when reverted.

## Ruled on by the owner, and fixed

These five were listed as "not mine to decide". The owner ruled on each on
12-19 and they are fixed here.

- **`mail_send` led with "sent to" before its own verdict.** The line now
  leads with what is known - `Gmail accepted the request for <to> ("<subject>",
  message id <id>), but I cannot confirm it went.` - and `sent to ...` prints
  only in the branch where Sent has the message. The draft path still leads
  with "draft saved" and appends what the read-back found; it is the same
  shape and the same decision, left for the next pass because this one named
  the send.
- **`backupcheck.line` said "restores cleanly"** for a snapshot opened
  read-only that passed `PRAGMA integrity_check`. It says `opens and passes
  its own integrity check` now. A real restore proof is separate work.
- **A promise may not outlive the process that made it.** The hand-back line
  is now `That piece is still running: I will tell you how it went, and if I
  restart before it finishes I will tell you that instead.` The boot line that
  keeps that promise had a second defect of the same family: it said "waiting
  for your tap" for every orphan, including a slow search that never showed
  him a card. `_orphan_line` reads the card flag the record carries: a card
  piece keeps "I can't tell whether it went through" (the tap may have
  landed), a piece with no card says the last it saw was still running and
  there is no result, and a mixed set says both.
- **`manage_schedule` said "deleted <name>"** without reading the row count;
  it says the job was already gone when nothing was deleted, and the same for
  "marked done".
- **A group note said "Noted for this group only"** when `groups.remember`
  returned 0; the tool reports that nothing was kept and says so plainly.

Proofs, each by reverting the source hunk alone: gmail 2 tests red,
backupcheck 2, agent.py 3, tools.py 2; restored, all pass. The tests that
pinned the old sentences were re-baselined rather than worked around:
`test_backupcheck.py` (twice), `test_gmail_tools.py`'s read-back case, and
`test_a_refused_line_writes_no_row.py`'s orphan stub (a 4-tuple, because the
card is part of the record now).

## Re-running the proofs

    cd backend
    python3 -m pytest -q tests/test_a_replacement_that_did_not_land_is_not_said.py \
        tests/test_the_update_says_what_it_saw.py \
        tests/test_the_lock_state_is_measured_not_assumed.py \
        tests/test_a_mode_that_could_not_be_read_is_not_private.py \
        tests/test_handback.py tests/test_handback_boot.py \
        tests/test_gmail_tools.py tests/test_backupcheck.py \
        tests/test_cron_manage.py tests/test_groups.py

For each fix: revert the source hunk alone (`git checkout -- backend/stick/<module>.py`)
and the named file goes red; restore it and the file passes. That is the same
test `scripts/canfail.py` applies to the registry, run by hand here because
four parallel lanes are appending to that registry tonight.

## What this sweep did not cover

- The model's own sentences. Most of what he reads is generated from tool
  results, so the tool result is the sentence that matters; this file reads the
  product's own renderers and the results they hand the model, not the prompt.
- The three mechanical passes behind the four findings - success words inside
  `except` blocks (53 hits, 4 worth reading), a claim word in a sentence whose
  evidence comes from an `or "default"` (11 hits, 2 real), a predicate
  returning a truthy constant on an exception (0) - are not a linter. Two of
  the four findings came from reading the renderers by class, which no scan
  reaches.

## The owner's rulings, 12-19 (second pass)

**The ack promises attention, not a result.** `_ack_line` and `_retry_line`
used to end every branch with "I'll send you the result when it's done" - a
promise made before anything was tried, so any turn that ended in a refusal
had broken it in the same breath. The promise of a result now belongs to the
branch that has one: the result. The generic line is the owner's wording,
`Looking at that now.`; the verb-named lines stay (`Comparing that now.`)
because naming the work was his earlier rule (12-16: never a bare "on it"),
and naming what it is looking at is true when it says it. A retry says
`Picking that back up (comparing it again).`

Tests re-baselined for it, each because it pinned the promise: test_core.py,
test_never_silent.py (four), test_one_ask_one_reply.py,
test_one_message_per_ask.py, test_receipt_order.py, test_retry_ack.py,
test_run10.py, test_the_guard_judges_our_own_words.py. test_receipt_order and
test_run10 now also assert the negative - no line promises a result.

**The app's own credentials: a decision, not an error.** A tool naming
`stick.env`, the token file or a key file beside them now gets `I will not
read that file. It holds the app's own credentials, and reading them is not
something I do.` - true whether or not a call was made, and short enough to
read as a decision. Consequence, said plainly: the sentence no longer names
the path, so the old assertion that the file he asked about is read back to
him is gone (test_deny_keys.py, test_deny_paths.py re-baselined).

**The refusal and recall prompt rules: shipped, paid for by two cuts.**

The owner's rule, in his words, now sits inside rule 3, which already owned
"name a failure cause only when the tool result shows it":

    A refusal names the call and what came back, and never promises a result
    it has not got: one with no call behind it is a guess.

And the recall rule sits inside rule 4, which already owned "a question is
never a note":

    A question is never a statement: with no record back, say there is none,
    never that he told you and you lost it.

They are folded into the rules that already own the subject rather than added
as two new numbered rules: a new rule is 350 characters of prompt paid on
every turn, and the same instruction twice is what rule 19's own history
(12-17) already removed once.

The prompt was at its ceiling to the character (17968 against 17968), so both
sentences are paid for by cutting text that is duplicated by a description
sent in the same call:

- rule 16's "Price or threshold intent is mode 'condition' with the condition
  in plain words." - the `watch` tool's own description says "mode 'condition'
  takes a condition in plain words in 'pattern'". Cut.
- rule 19's ", which REPLACES the set, so name every group you want on" - the
  `use_toolsets` description says "'enable' REPLACES the enabled set: pass
  every group you want on". Reduced to "which replaces the set".
- rule 11's "Never show filesystem paths or byte counts; refer to a file by
  its name only." is now "Never show byte counts." - rule 3 already carries
  the path half, in more detail ("never a host filesystem path like
  /home/... , never just the bare name alone").

Measured after: the common-path prompt is 17834 characters against its 17968
ceiling, so this is 134 characters *under* where it started rather than over,
with both rules in it. `tests/test_prompt_registry.py` is green (13 passed);
the only red in that file's neighbourhood is the pre-existing, time-dependent
`test_prompt_clock.py::test_a_time_in_another_zone_is_computed_not_recalled`.

Nothing safety-related, no identity line, and nothing that was not either
duplicated by a tool description or duplicated by another rule was cut.

**The recall sentence, for the owner to decide.** The second line in the
dinner case - "I have no record of what you had for dinner on 14 March 2024.
Say it again and I'll keep it." - is the model's reading of recall's honest
"nothing remembered about that". The rule I would add, in my words:

    A question is not a statement. When a question gets no record back, the
    answer is "no record of that" - never "you told me and I lost it", never
    "say it again and I will keep it". He asked; he did not tell you anything.
    The offer to keep something belongs only to a sentence where he stated a
    fact, and the recall tool's own line already says which of the two it is.

That one is a prompt change too, so it waits on the same ceiling.

## Known reds on this branch

- CLOSED 12-19. `test_a_lost_value_is_said_out_loud` asserted the count line
  while the code has printed the named-phrase line since 12-18, and it was red
  on b2e4b180. Left alone here on the owner's instruction, because two lanes
  editing one assertion is how a test stops pinning anything. The instrument
  lane re-baselined it on its branch and renamed it
  `test_a_lost_value_is_named_not_counted`, which is the node the registry
  names and which passes at this head; the old name no longer exists in the
  tree, so anything still quoting it is quoting a test that is not there.
- `tests/test_prompt_clock.py::test_a_time_in_another_zone_is_computed_not_recalled`
  is red at 02:00 local and unrelated to this work.

## A guard that is only as good as a number nobody declared (12-19)

The system message is fitted to the model's window by dropping whole named
blocks (`sysprompt.assemble`), and when even the floor does not fit the turn is
refused with a sentence rather than sent truncated. All three paths are real -
and all three need `Provider.context`. With `context: 0` (the default)
`_context_info()` returns None, the budget is None, and nothing is fitted,
dropped, refused or traced: a provider with no declared window looks exactly
like a provider with plenty of room.

Every active provider in `backend/config.example.yaml` declares `context:
131072`, so the deployed shape has about 19x headroom (351,747 characters of
budget against a ~20,700-character message, with the front tool block measured
at 15,257). The guard is real there. On a box that leaves it out it is absent
and silent, which is the shell-gate failure mode again.

The fact is now said where the other facts about the box are: `doctor` reports
`window: ok` when every enabled provider declares one, and `window: warn`
naming the provider when one does not; `health`'s providers line names the
providers with no declared window. No refusal, no behaviour change - the fact
only.

Two stale tests came out of the same question, both red on main:

- `tests/test_sysprompt.py::test_a_real_front_turn_is_fitted_to_its_window`
  typed `12000` as the window, chosen to sit just inside the floor. The front
  schema grew (people, watch, recipes, world, tool_search) and the floor
  crossed the line: at 12000 tokens with a 15,257-character tool block the room
  is 18,343 characters and the message is a few over. It derives the window now
  (`min_window(len(whole), tools)` minus one step) and asserts what holds at
  any window short of the whole: a named drop happened and was recorded, and
  his standing rules survived it.
- `...::test_every_lane_that_builds_a_system_message_fits_it` counted
  `self._system_parts(` occurrences and expected 3. There are 4: the front, the
  side chat, the quick lane, and the boot-time window measurement, which is not
  a lane. It names them now, and says which one is the measurement.
