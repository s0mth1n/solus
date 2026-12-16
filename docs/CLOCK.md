# A wrong clock must not misfire a schedule

`backend/solus/clockskew.py` compares the wall clock against the monotonic
clock (which does not jump) and against the last reading kept in kv. The
scheduler asks `allows_run()` before it fires anything: a clock that is wrong
holds the schedule, says so once, and the schedule resumes when the clock
agrees again.

Two different failures, handled differently:

- **a jump.** The wall clock moved backwards by more than 120 s, or forwards
  by more than 6 hours, between two readings. Backwards means every "is it
  due" check sees a slot that has not arrived, so nothing runs; forwards means
  every slot looks missed, so things run early or all at once. Either way the
  schedule is held.
- **drift.** Over the whole run, the wall clock has run more than 300 s away
  from the monotonic clock. A clock being stepped slowly is as wrong as one
  that jumped, and is held the same way.

A small step (an ntp slew of a few minutes) is not a jump and does not hold
anything.

## The line

Once per episode, through the self-monitor's `clock` signal:

```
clock: it moved -3600s between two checks, which is not a clock drifting. Schedules are held so nothing runs early or twice; they resume when it settles.
clock: it is -3660s off the monotonic clock, so it looks wrong. Schedules are held until it settles.
```

## A real run

```
1. a normal check
   schedule: runs | the clock agrees
2. sixty seconds later
   schedule: runs | the clock agrees
3. the clock jumps back an hour
   schedule: held | the clock moved -3600s since the last check, so schedules are held until it settles
   the line: clock: it is -3660s off the monotonic clock, so it looks wrong. Schedules are held until it settles.
4. still an hour behind
   schedule: held | the clock has run -3660s against the monotonic clock, so it looks wrong and schedules are held
5. corrected (ntp): the clock agrees again
   schedule: runs | the clock agrees
```

Nothing runs early and nothing runs twice: the scheduler skips the fire with a
`job_held_clock` trace line, and the next poll after the correction fires it
once.

A check that cannot run (an exception in the comparison) does not stop the
schedule: it traces and lets the fire happen, because a monitor that breaks
the thing it watches is worse than a monitor that misses.

## Tests

`backend/tests/test_clockskew.py`: a normal clock allowing everything, a
backwards jump and a forward jump each holding the schedule, a small step not
being a jump, a clock running far ahead of the monotonic one being wrong, one
line per episode and none when the clock is fine, the correction resuming the
schedule, and the self-monitor carrying the state.
