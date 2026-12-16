# When a write cannot complete

The disk guard warns before the disk is full. This is the other half: what
happens at the moment a write fails anyway. Three rules in
`backend/solus/diskfull.py`.

**1. Nothing is half-written.** sqlite's own transaction does this for the
database: a failed INSERT rolls back and the row count does not move. A file
write goes to a temp name, is fsynced, and is renamed, so a failure leaves the
old file rather than half of a new one.

**2. The fact is kept, not lost.** What could not be written goes into a
bounded spill in kv (the database is usually still readable when it cannot
grow) and is written back, oldest first, when there is room. The spill holds
200 items and drops the oldest past that, so it cannot become the thing that
fills the disk.

**3. He is told once.** One line per episode:

```
disk: writes are failing for space, so 1 message is held and will be written when there is room. Nothing was lost; the disk guard says how much is free.
```

Said once per episode, not per failed write, and a restart inside the same
episode does not repeat it. The self-monitor's disk signal carries it too, so
it also arrives as a state change.

## What it recognises

`ENOSPC`, `EDQUOT`, sqlite's "database or disk is full" and "disk I/O error",
and `EFBIG` (a file-size cap). A write that cannot complete is a write that
cannot complete; the reason only changes what he is told about the disk.

## A real run

A real store, a real `sqlite3.OperationalError("database or disk is full")` at
the write, then room coming back, then a real file write under a kernel
file-size cap:

```
messages before: 1

1. a write that cannot complete
   the turn continued, no exception raised
   messages now: 1 (nothing half written)
   held: [('message', 'said while the disk was full')]
   the line: disk: writes are failing for space, so 1 message is held and will be written when there is room. Nothing was lost; the disk guard says how much is free.
   said again in the same episode: ''

2. room comes back: the held writes go in
   drain: {'written': 1, 'left': 0, 'failed': ''}
   messages: ['before the disk filled', 'said while the disk was full']

3. a real file write under a kernel file-size cap
   first write: True
   write past the cap: False | the file still says: b'first' | no .part left: True
```

Honest note: a genuinely full filesystem cannot be produced without root on
this box, so the sqlite failure is injected with the exact exception a full
disk raises, and the file path is a real kernel failure (the file-size cap).
The code path is the same one ENOSPC takes.

## Tests

`backend/tests/test_diskfull.py`: the failures recognised (and a normal error
not treated as one), a message held and the row count unmoved, the held writes
going back in order, one line per episode, the spill bounded, a file write all
or nothing under a real cap, and the self-monitor reporting failing writes.
