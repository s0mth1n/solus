# Gate method

How to read a branch and say MERGE or HOLD without being wrong in the way the
author will not notice. Every rule below comes from a verdict on this repo that
was wrong, or nearly wrong, on 2026-12-16. The worked examples name the test or
the commit so the next gate can check the claim instead of trusting it.

## 1. A test is a proof only if removing the thing it names makes it red

Before calling a test evidence, delete or break the mechanism its name claims and
check that the test notices. If it stays green, it is pinning something next to
that mechanism.

Three cases from one night:

- `tests/test_core.py::test_new_is_a_boundary_marker_not_a_reset`
  (`solus/command-reply-rows`, 9d2d8284 then 50f04ea5). It asserted
  `len(app.store.history("chat", 10)) == 2`; the row for the line `/new` sends
  made that stale. The first re-cut replaced it with
  `any("same chat" in c for c in contents)`, which a `/new` writing five extra
  rows still passed - the store dedupes an identical assistant line within five
  seconds (`store.py`, "ONE LINE, ONE ROW"), so five identical writes became one
  row, and one row mentioning "same chat" satisfied the search. The bound that
  works is `contents[2:] == ["New topic. It is the same chat, ..."]`.

- `tests/test_document_index.py::test_a_store_that_opens_with_a_broken_index_rebuilds_it`
  (`solus/document-index`, 559e39c1 then e771ca5d). Its store had an empty
  `vault_fts`, so boot ran `rebuild_vault_fts` for its own emptiness reason, and
  that call runs `rebuild_document_fts`. Deleting the new
  `or not self.document_fts_intact()` clause left all 21 tests green and the
  index still repaired. Putting one message in the store first - a non-empty
  vault index, which is every real box - made the clause load-bearing.

- `tests/test_memory_across_chats.py::test_an_existing_store_gains_the_chat_columns`
  (`solus/memory-chat-provenance`, cf0c8dfa, in main). Cutting
  `Migration(4, "memory.chat_id")` out of `MIGRATIONS` leaves the test passing:
  `store.py` calls `migrations.add_missing_columns(self.db, SCHEMA)` on every
  open ("A COLUMN CAN ARRIVE WITHOUT A VERSION MOVING"), so the columns arrive
  without the migration and the version stays 3. The migration moves the
  version; the adoption adds the columns. The test proved the second and was
  described as proving the first.

The same shape appears when a test stubs the value it is meant to exercise. A
preflight test that handed in a `kind` string stayed green through four cuts
while the real `sandbox_kind()` returned `""` for a healthy box and `"ran"` for a
measured leak (`solus/check-never-fatal`, fixed at 510324ba by driving
`sandbox_state()` and letting the real mapping underneath). Drive the real
mapping, not a stand-in for it.

## 2. Get the control right before you measure anything

A control is the tree as it is, untouched. Not the branch's test file dropped
into main, not a tree where the defect never existed, and not a run inside a
merge window. Three of one night's wrong verdicts came from a control that was
not the control:

- **The branch's file on main is not a control for behaviour.** Copying
  `test_probe_classification.py` from `solus/probe-inside-path` onto main gives
  `TypeError: _probe_script() takes from 1 to 2 positional arguments` - a red
  for the shape of the signature, not for the defect. The behavioural control
  was running the old script from a foreign cwd and watching it write
  `/tmp/inside` while `ws/inside` stayed absent.
- **A control that already contains a failure is not a control.** Removing the
  126 guard in `shellrun.run` took `test_egress.py` from "13 passed, 1 failed"
  to "12 passed, 2 failed" on a7fbfcf1, and I reported "reds two tests". One of
  those was the pre-existing failure; the guard was pinned by exactly one test.
  On main, with the guard disabled, `test_egress` 13, `test_shell_network_gate`
  6 and `test_sandbox_requirement` 2 were all green - the guard was unpinned
  until `stick/egress-order-2` d1d2695f added the approved-on-an-unprovable-box
  case. Count the delta against the baseline, never the total.
- **A tree in a merge window is a tree, not main.** At 61fdc5ca `migrations.py`
  had `CURRENT = 4` and no `_begin`: `memory-chat-provenance` merged at 20:34:43
  and `migrations-begin-nested` at 20:34:58, and main's own
  `test_migrations.py::test_the_last_migration_can_be_undone_and_no_further`
  failed with "cannot start a transaction within a transaction". True of that
  tree, false about main fifteen seconds later. `git fetch` and re-read the file
  at `origin/main` before saying main is broken.

- **A mutation the product neutralises proves nothing.** Writing five identical
  rows from `/new` proved nothing because the store deduped them into one. Use a
  mutation the code cannot absorb: two different rows, two different chats, a
  second call.

## 3. A red for the wrong reason is not a red

`AttributeError` on a missing symbol proves the symbol is absent, not that the
behaviour was broken. `TypeError` on a new argument proves the signature
changed. Name it in one line and do not count it as the behavioural evidence;
the mutation is that evidence.

## 4. A guard that reports success for a crashed check cannot fail

`solus/check-never-fatal`: `--check` swallowed an exception into `problems`,
printed "ok" and exited 0, so a crashed sandbox check and a healthy sandbox had
the same output (fixed at 9ed3e607). Any `except ...: pass` around a block whose
job is to measure something needs a line in the log, or it is a silent pass.

## 5. Look for the other door

The fix lands where the author was looking. Check the other door:

- `solus/workspace-root`: the env file was made to name the workspace, but
  `install -d` stayed inside the `SHELL_OK` branch, so on the box that mattered
  the named folder was never created.
- `solus/workspace-root`: the network card was refused at `_shell`, but the two
  card sites in `agent.py` still built a card first, and an approved card sets
  `ctx.network_ok`, which skips the refusal. Fixed at dfafd59d.
- `solus/document-index`: the document index got FTS5's `integrity-check` while
  `vault_fts` kept the emptiness-only check, which was the same hole one table
  over (closed at e771ca5d).

## 6. Ask what a check costs and what it cannot see

- `vault_fts_intact()` as a per-row `NOT EXISTS` with `CAST(f.ref AS INTEGER)`
  took 7.95 s at 8,000 messages on the boot path, quadratic, because proving
  nothing is missing visits everything and the CAST defeats the index. The count
  form is 0.0026 s at 8,000 and 0.0066 s at 20,000 (`solus/document-index`
  5a6d07f0), and it cannot tell a swap of two from a clean index - stated in the
  commit rather than hidden.
- A phrase list that omits the phrase two lines below the ones it just fixed
  reports "no module promises a wait it cannot keep" while two do
  (`solus/false-lines-by-ast`: `tools.py` "Ask again in a minute", `asr.py`
  "Try again in a minute").
- A bound that only checks the lower end lets a command write any number of
  rows: `any("same chat" in c)` versus `contents[2:] == [the line]`.

## 7. Report shape

Per verdict: branch and full head, MERGE or HOLD, the red-on-main evidence with
counts, the tests run with counts, and what was not run. A HOLD names one
required change, not a menu. Correct your own earlier claim in the same message,
plainly, rather than letting a wrong number stand.

A short SHA is not a head. Resolve it against the remote, and say when the head
moved under you.

## 8. A merge that is text-clean and broken

Twice on 12-17 a merge came back with no conflict and a tree that called a
function existing in neither parent: `tools.front_door_names` after the door
was replaced by `front_call_allowed`, and the same class in the tool-offered
work before it. Conflict markers are git's problem. A call to a name nothing
defines is ours, and `compileall` does not see it, because the call sits in a
branch no test reaches.

`python3 scripts/dangling_names.py backend/stick` is the check. It resolves
`mod.attr` for this package's own modules, per file, and exits non-zero when
the attribute is a module-level name of neither that module nor the tree. On
the head that carried tonight's break it names the line and the missing
function; on five clean heads it names nothing.

WHAT IT DOES NOT CATCH, so nobody trusts it further than it goes: a name
reached through `getattr` or built at runtime, a keyword argument no signature
accepts, a call with the wrong arity, and the `self.attr` arm - which is
printed as an advisory and never fails the build, because the seven findings
it makes on every tree are attributes set on a base class in another module,
and resolving those is inheritance resolution, not a merge gate.
