**The rule this describes is in [VISION.md](VISION.md), under Doing.** What stays here is the operational detail: the thresholds, where the limit comes from, and a real run under an imposed cap.

# Memory pressure

This goes on a 512 MB box with no swap, where an out-of-memory kill is not a
slowdown: the agent disappears mid-turn. `stick/mempressure.py` watches the
process's own resident memory against the limit the box actually imposes and
holds new work back before that limit is reached.

## The limit is the box's

In this order, first one that applies:

1. `RLIMIT_AS`, when the process runs under an imposed address-space cap
2. cgroup v2 `memory.max`, when one is set for this process
3. `MemTotal` from `/proc/meminfo`

`MemAvailable` is read too, for the machine's own state. Nothing is guessed:
the line always says where the limit came from.

## The thresholds, with hysteresis

- **pause** at `mem_pause_percent` of the limit, default 85
- **resume** at `mem_resume_percent`, default 70

Both are his to change. Between them the state is `tight`: heavy jobs are
held off but nothing is paused. A reading that cannot be taken keeps the
state it had, because guessing either way is worse than not moving.

## What it does when it pauses

- **no new work starts.** The job gate asks `Guard.allows()` before a task
  begins; a refusal leaves the task queued and tells him why instead of
  starting it and dying.
- **one line**, naming what is held back:
  `memory: 60.0% of the 220 MB limit (132 MB resident, limit from address-space cap) - paused: new work. Nothing new starts until it drops under 45%, and it resumes on its own.`
- **nothing claims work is running while it is paused**: `Guard.state` is the
  single answer, and `doctor status` carries it under `memory`.
- **it resumes on its own**, without a restart, as soon as the reading drops
  under the resume mark.
- the self-monitor carries the same state as a `memory` signal, so the pause
  and the recovery each reach him once, through the machinery that already
  dedupes.

## A real run under an imposed cap

`ulimit`-style cap of 220 MB, thresholds at 60/45 so the small cap is
reachable, and a real allocation to create the pressure:

```
the limit the guard sees: (220, 'address-space cap') | resident now: 8 MB

1. with room: work is allowed
   allows: True | why: -

2. allocating until the cap is close (in 1 MB steps, real memory)
   paused at 132 MB of 220 MB
   the line he gets: memory: 60.0% of the 220 MB limit (132 MB resident, limit from address-space cap) - paused: new work. Nothing new starts until it drops under 45%, and it resumes on its own.
   new work: refused
   what he is told: memory is tight: 60.0% of the 220 MB limit in use, so I have not started a new job. It starts again on its own once it drops under 45%.

3. the pressure clears (freeing the allocation)
   resident now: 8 MB | state: ok
   the line he gets: memory: 3.6% of the 220 MB limit (8 MB resident, limit from address-space cap) - fine.
   new work: allowed | why: -
   still the same process, no restart: 1773
```

The process never died and never restarted: it paused, said so once, refused
work with the reason, and resumed.

## Tests

`backend/tests/test_mempressure.py`: the limit taken from the box (and from an
imposed cap, with `getrlimit` patched), pause at the high mark and resume only
below the low one, a reading that cannot be taken keeping the state, work
refused with the reason and the held list not growing duplicates, work allowed
with room, the line naming what is paused and the resume mark, the state
remembered across a restart, and the self-monitor carrying it.
