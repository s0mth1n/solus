# Self-monitor

`stick/watch.py` watches the box's own health and tells him when the answer
changes. Health (`solus --health`) answers when someone asks; nothing was
watching it. This runs every `selfmon_minutes` (default 10, 0 turns it off),
beside the heartbeat and off the turn path.

## What it watches

| signal | bad when | level |
| --- | --- | --- |
| process | the data-dir lock is not held | serve |
| store | `stick.db` will not open read-only, or `kv` will not read | serve |
| channel | the app api port is not listening (app_api on), or the bot has not polled in 5 minutes (telegram only) | serve |
| disk | under 50 MB free in the data folder | degraded |
| providers | every enabled provider unusable for 30 minutes or more | degraded |
| audit_chain | the hash chain breaks at a row, or the check cannot run | degraded |

Every check is local. There is no model call and no network beyond a loopback
connect to the app api port. The telegram case reads `tg_last_poll` from the
store instead of calling `getMe`, so a telegram-only box costs nothing either.

`serve` means the box cannot answer at all. `degraded` means it can, but
something is wrong.

A check that cannot run is not healthy: an exception becomes a bad signal
that says `the <name> check could not run (ExcName)`. The one exception is a
build that keeps no audit chain, which is a known fact rather than a fault
(`skip`), and the chain check is suppressed while the store will not open,
because it lives in that database and would be the same failure said twice.

## What it says

One line, with the one thing to do:

```
solus: the store will not open (DatabaseError: file is not a database) - run `stick-ctl doctor --fix`; if it stays broken, restore last week's backup from data/backups.
solus: the store opens. Nothing to do.
```

The fix per signal is the `FIX` table at the top of `watch.py`.

## When it speaks

- **only on a change of state.** A healthy tick says nothing, and so does a
  tick where the state is the same as last time.
- **a change has to hold.** It takes `CONFIRM` (2) consecutive reads before a
  change counts, so one bad read followed by a good one says nothing. A flap
  therefore produces no stream of messages.
- **one message per pass.** If several signals move together (the store breaks
  and the chain check goes with it), the worst leads and the rest fold into
  one clause.
- **quiet hours** (`quiet_start` / `quiet_end`) hold `degraded` lines until
  quiet hours end, and send them then, once. `serve` lines ignore quiet
  hours: if the box cannot serve, he hears it at 3am.
- **the same bad signal is not repeated inside 6 hours**, even if it comes
  back. A recovery is always worth its one line.
- **state is kept in kv** (`selfmon_state`, `selfmon_confirm`,
  `selfmon_pending`, `selfmon_last_sent`), so a restart does not re-say what
  it already said.

The first pass after a start is a `baseline`: it records where things stand
and says nothing, because there is nothing to compare against yet.

## Turning it off

`selfmon_minutes: 0` in the config. The loop is not started at all.

## Tests

`backend/tests/test_watch.py`: a failure said once and its recovery once, a
flap that says nothing, quiet hours holding a degraded line but never a serve
one, a check that cannot run counting as bad, providers down for a stretch,
a broken chain, a restart that does not repeat itself, and the four
`chain_state` cases.
