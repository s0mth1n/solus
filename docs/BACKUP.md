# Are the backups any good?

The weekly job takes a snapshot, integrity-checks it, keeps four, and
`store._restore_backup` can put one back. What nothing did was *restore* one.
A backup that has never been opened is a hope, not a backup.

```sh
sudo stick-ctl backups                       # or: python -m stick --backup-check <config>
```

It copies the newest snapshot into a temp directory, opens it with a real
sqlite connection, reads what is in it, and says so in one line:

```
backup: newest stick-20261216-130840.db, 0.0 days old, 0.25 MB, restores cleanly (schema 3, 40 messages, 1 facts, 1 memory files); 1 kept.
```

A damaged snapshot is caught and named:

```
backup: newest stick-20260101-000000.db, 0.0 days old, 0.12 MB, but it does not restore: it will not open: DatabaseError: database disk image is malformed. 2 kept.
```

Nothing touches the live data directory: the snapshot is copied out, opened
read-only there, and the temp directory is removed. The exit code is 0 when
the newest backup restores and 1 when it does not, so a script can use it.

## What it checks

- the snapshot opens at all, and its own `PRAGMA integrity_check` says ok
- the schema version inside it, the table count, the message count and the
  fact count, so "it opens" is not the same as "it has his data"
- the memory files that belong to that snapshot (the `MEMORY.md` set copied
  beside it) are present

## At boot

A backup that is missing, broken or older than eight days (the job is weekly,
so a week plus a day is late) gets one line at boot, once a day rather than on
every restart. A fresh one says nothing.

## Tests and the real run

`backend/tests/test_backupcheck.py`: a real snapshot restoring with its counts,
the live data untouched, a truncated snapshot caught, no backup at all, a late
one worth a line, the boot line once a day, and the memory files counted.

The run behind the numbers above, on this box: a real store (252 KB, 40
messages, one fact), a real snapshot taken with sqlite's backup API, the check
on it, the same check on a half-truncated copy, and a ten-day-old snapshot at
boot. All four in the transcript above.
