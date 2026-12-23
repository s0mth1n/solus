# When the disk fills up

`stick/diskguard.py` measures the data directory by category and says what is
growing, what can be reclaimed, and what cannot. It never deletes anything.

The budget rules ([BUDGET.md](BUDGET.md)) keep each store bounded, so the data
dir should not grow without limit. This is the guard for when it does anyway:
a database that outgrew its rule, a pile of backups, an archive, a log that
escaped rotation.

## The threshold is his

`disk_warn_percent` in the config, default 85: the percent of the filesystem
in use before the box says anything. It must be between 50 and 99.

## The line

```
disk: 1.9% used, 506051 MB free, data dir 51 MB (database 20 MB, backups 18 MB, logs 7 MB, out 6 MB) - can go: old backups (18 MB); job output files (6 MB); rotated logs (7 MB); cannot: the database. Warn threshold 85%.
```

That is one line: the filesystem figure, the data dir total, every category
with its size, what can go with its size, what cannot, and the threshold in
force.

The categories are measured from real `stat` calls, in this order:

| part | what it is |
| --- | --- |
| database | `solus.db` plus its `-wal` and `-shm` |
| backups | everything under `data/backups` |
| archive | everything under `data/archive`, if an export exists |
| logs | `log.jsonl` and `log.jsonl.1` |
| out | job output under `data/out` |
| other | everything else in the data dir |

## What can go, and what cannot

| part | can it go | how |
| --- | --- | --- |
| old backups | yes | keep the newest two; a backup older than the last good restore is not worth the space |
| job output | yes | `data/out` is aged out by the budget at 14 days |
| rotated logs | yes | `log.jsonl.1` can go; the journal rotates itself |
| an exported archive | only he can say | it is an export, not live state |
| the database | no | it is his memory; the budget rules already prune it and nothing else may |

The guard never acts on any of this. It reports; he decides.

## When it speaks

- **Once when it crosses the threshold**, through the self-monitor's own
  machinery: a change has to hold for two reads, and the same warning is not
  repeated inside six hours
- **Once at boot** if the box is already over: `diskguard.boot_line()` runs
  during start, sends one line, and does not repeat it on the next restart
  while it is still over (it has to have been under in between)
- **Nothing at all** when there is room: the same measurement, no message
- **A check that cannot measure says so**: `disk: cannot measure the data dir
  (PermissionError: ...), so this is not a healthy reading`, and it is never
  treated as "over" (a false alarm) nor as healthy

## Tests

`backend/tests/test_diskguard.py`: the breakdown measured from real files of
known size, the line naming every part and what can go, nothing deleted by any
call, the threshold being his (the same box over 1% and under 99%), the
cannot-measure case, the safe/unsafe split, the boot line said once and not on
the next restart, silence when there is room, and the self-monitor's disk
signal carrying the breakdown and the settable threshold.
