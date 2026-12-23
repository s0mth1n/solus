# Resource budget

The box is cheap and stays cheap. `stick/budget.py` holds every store that
grows to one stated rule, and `enforce()` runs on a timer
(`budget_minutes`, default 360, 0 turns it off) off the turn path.

The numbers are on request, one short line each:

```sh
python -m stick --budget /etc/solus/config.yaml     # or --json
sudo solus-ctl budget
```

```
messages: 5000 rows, oldest 29d (rule: 30 days, and never more than 5000 rows; what goes is counted per day first)
audit: 18000 rows (rule: 90 days, and never more than 20000 rows; counts per action per day are kept)
usage: 800 rows (rule: 400 days of per-day rows; older months are summed into one kv row each)
schedule_runs: 1800 rows (rule: 30 days, and never more than 5000 rows; counts by status per day are kept)
app_outbox: 500 rows (rule: the last 500 events: it is a replay buffer, not a log)
memory: 1815 rows (rule: 2000 facts and 4 MB of text; the oldest are compacted into a monthly digest row, not dropped)
out: 30 files, 5 MB (rule: files older than 14 days, and 200 MB in total)
log: 0 KB (rule: 4 MB per file, 3 files kept (the deployed box also has the logrotate rule))
process: 0.33s cpu, 49.1 MB rss, 7 fds, data 26.56 MB, 506422 MB free on disk
```

## The rules

| store | bound | what a rollup keeps |
| --- | --- | --- |
| messages | 30 days and 5000 rows | how many messages each day, in `budget:rolled:messages` |
| audit | 90 days and 20000 rows | counts per action per day |
| usage | 400 days of per-day rows | the monthly sums (calls, prompt, completion, cost) |
| schedule_runs | 30 days and 5000 rows | counts by status per day |
| app_outbox | the last 500 events | a count of what went |
| memory | 2000 facts and 4 MB of text | a monthly digest of the oldest facts: their ids and first line |
| out/ | 14 days and 200 MB | how many files and how many bytes went |
| log.jsonl | 4 MB per file, 3 kept | how many bytes were rotated |
| crash.log | 4 MB per file, 3 kept (the same sweep as `log.jsonl`) | how many bytes were rotated, and which of the two files rolled, in `budget:rolled:log_files` |
| checkpoints/ (file copies) | 200 MB in all, 50 versions per file; task checkpoints: the newest 20 tasks, 8 MB per copied file, 32 MB and 300 changed files per task | a copy given back to stay under 200 MB stays named in its task's manifest with why, so the list says it cannot be put back; the newest task's copies are never given back |

Nothing is deleted without a record of it. The record lives in kv under
`budget:rolled:<store>`, so "what did the box drop and when" is answerable
after the fact.

The two rules that touch his own content are the careful ones:

- **messages**: the 30-day/5000-row cut is what the agent keeps for reading
  back a conversation. What it learned is in memory and the daily notes,
  which have their own rule. The counts per day stay.
- **memory**: facts are never dropped. Over the bound, the oldest are
  compacted into a monthly digest row (id plus the first line of each) and
  removed from the live table, so the fact list stays usable and the record
  of it survives.

A rule that fires also runs `VACUUM` when a real number of rows went and the
freelist is over 10% of the file. Without it a pruned database file stays as
big as its worst day.

A store whose table this build never created (app_outbox before the app api
starts) is skipped rather than reported as an error.

## Measured idle cost

Taken from `/proc` over a real idle period, not estimated: the agent running
against a temp data dir for 45 seconds with nothing to do.

```
t_s  cpu_s  rss_mb  fds
  5   0.01   103.4   13
 10   0.01   103.4   13
 15   0.01   103.4   13
 20   0.02   103.4   13
 25   0.02   103.4   13
 30   0.02   103.4   13
 35   0.02   103.4   13
 40   0.03   103.4   13
 45   0.03   103.4   13
db KB: 4
```

0.03 s of CPU over 45 s, 103 MB resident, 13 open fds, and none of the three
moving. The idle budget check adds nothing measurable: it counts rows and
returns.

## Tests

`backend/tests/test_budget.py` simulates four months of ordinary use (200
turns a day, plus 500 days of usage rows, job output files and a log past
its rotation point), runs the real `enforce()`, and asserts every store is
under its bound, that what went is recorded, that a second pass has nothing
to do, and that a fresh box does nothing. The idle measurement is behind
`STICK_IDLE_TEST=1` because it sleeps a real minute.
