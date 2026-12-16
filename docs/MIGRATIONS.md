# Schema migrations

The store records its schema version in the database (`PRAGMA user_version`),
and every change to that schema is a numbered migration in
`backend/solus/migrations.py`. They run on open, in order, once, each inside
its own transaction.

```sh
python -m solus --migrations          # the list, in order, with what each does
```

## The list

| version | name | changes data | what it does |
| --- | --- | --- | --- |
| 1 | baseline | no | adds every column the current schema declares that a stored table lacks, and rebuilds the derived memory index. This is the blind "add what is missing" pass that used to run on every open, now named and numbered |
| 2 | tasks.delivered | yes | marks tasks already `done` as delivered, so the outbox does not re-send work he asked for days ago |
| 3 | tasks.ack_sent | yes | marks pre-upgrade tasks as acked, so a boot is not a burst of announcements. This is the last one, and the only one with a way down |

A new column added from here on is a new numbered migration, not another
branch of the baseline.

## The rules

- **One transaction per migration.** `BEGIN IMMEDIATE`, the change, the
  version stamp, `COMMIT`. A migration that fails rolls back, and the store
  stays at the version it had reached.
- **A failure says which and why**, in one line:
  `schema migration 4 (broken) failed: RuntimeError: boom. The store is still
  at version 3 and nothing in it was changed by that migration.`
- **A newer store refuses to open.** If the database records a version above
  this build's, opening it raises `TooNew` and the process prints one line
  and exits instead of being half-mangled:
  `this database is at schema version 5, and this build knows 3. Open it with
  the build that wrote it, or restore a backup; this build will not touch it.`
- **A data migration takes a backup first.** sqlite's own backup API into
  `data/backups/pre-migration-v<N>-<stamp>.db`, verified with
  `PRAGMA integrity_check` before the migration runs. If the backup cannot be
  made, the migration does not run. The path is in `store.migration["backup"]`
  and in the trace. A brand-new database has nothing to lose and is not
  copied.
- **Only the last migration has a way down**, and it is a downgrade of one
  step (`migrations.downgrade`). Anything further raises `NeedRestore` with a
  plain line naming the newest pre-migration backup:
  `there is no down path to schema version 1: only the last migration can be
  undone. Restore the database instead (the newest pre-migration backup is
  ...).`

## Downgrading the last one

`tasks.ack_sent` has a down: it sets `ack_sent` back to 0. That loses no
data; the cost is a burst of announcements at the next boot, which is why it
is the one that may be undone and the others are not.

## Tests

`backend/tests/test_migrations.py` builds a real pre-migration database by
hand (a `tasks` table with none of the newer columns, no version recorded,
rows in messages, tasks and memory), opens it with the real `Store`, and
asserts the version, every migration in order, every row still there, the
backfills applied, and the verified backup holding the shape from before. It
also covers a failing migration (store left at its version, plain line), a
store from a newer build (refused, untouched), the one-step downgrade and the
refusal past it.
