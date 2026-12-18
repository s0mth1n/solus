# Sentences that assert

Read at main a719b10e on 2026-12-19, after four sentences Solus said to him in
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
question of every sentence Solus can say to him:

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

`solus/refresh.py` `take()` (line 97) and `text()` (line 194).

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

`solus/update.py` `summary()` (line 191), `run()` (line 154).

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

`solus/health.py` `lock_state()` (line 24).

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

`solus/doctor.py` `_mode_ok()` (line 866) and its two call sites.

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

## Deliberately not fixed

Each of these is the same family, and each needs a decision this lane should
not make alone.

- **`mail_send` prints its result word before the verification**
  (`solus/gmail.py`, `mail_send`/`_verify_sent`). `sent to <to>: "<subject>"
  (message id ?)` prints, and the verdict - "Google returned no message id, so
  I cannot confirm it went" - is appended after it. The rule says the result
  word belongs inside the branch that knows; the live harm is small because the
  qualifier is in the same breath, and changing it re-cuts two tests that
  assert `out.startswith("sent to")`. A product decision about which sentence
  leads.
- **`backupcheck.line` says "restores cleanly"** for a snapshot that was opened
  read-only and passed `PRAGMA integrity_check`. Nothing was restored: a schema
  newer than this build, or missing memory files, would still fail a real
  restore. The module's own definition of the check is the decision to make
  ("opens and passes its integrity check" is the measurable claim).
- **A group note says "Noted for this group only"** when `groups.remember`
  returned 0 (`tools._remember`). The 0 only happens if the current group
  vanished between the two calls, so the fix is cheap and the state is a race.
- **`manage_schedule` says "deleted <name>"** without reading
  `store.schedule_delete`'s row count. The sentence that follows - "it will not
  fire again" - stays true when the row was already gone, so only the word
  "deleted" can be wrong.
- **"That piece is still running: I will tell you how it went"**
  (`_run_handbacks`) is a promise kept by a done-callback in this process.
  A restart loses it; `_handback_orphans` covers the pieces it knows about, and
  deciding whether a promise may outlive the process is a product call.
- **`health`'s `up`** is still `lock == "held" or _alive(pid)`. Two signals for
  one fact is deliberate (the 12-17 box had the process up with the lock
  unreadable); the defect fixed here was the third state being folded into
  "held".

## Re-running the proofs

    cd backend
    python3 -m pytest -q tests/test_a_replacement_that_did_not_land_is_not_said.py \
        tests/test_the_update_says_what_it_saw.py \
        tests/test_the_lock_state_is_measured_not_assumed.py \
        tests/test_a_mode_that_could_not_be_read_is_not_private.py

For each fix: revert the source hunk alone (`git checkout -- backend/solus/<module>.py`)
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
