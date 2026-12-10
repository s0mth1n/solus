# The answer rule

**A row may be marked done only when the text it carries holds something the
ask can use: a figure, a completed action, or the reason there is none.**

A promise to do the work, an offer to retry, an acknowledgement, a description
of a page the run could not read, and an empty line are none of those. Each is
either bounced once for the real answer or replaced by a line that says what
stopped it, and an ask that stopped without a result is spoken for by the app,
never left to a worker to finish.

This exists because the silence and non-answer defects of 12-10 (REG-177,
REG-178) were the same fault found one path at a time: a row marked done while
its text carried nothing the ask could use, or a row that never reached the
reply path at all. The rule is the bound; the list below is where it is
enforced and where it is not.

## Where a done row is written

There is exactly one writer of `status='done'` on a task row:
`store.task_finish`, inside `_worker_run`. Every done path
funnels through it - front delegation, schedules (`_delegate_fresh`), nested
delegation, bounces and re-runs, and the worker child process (`workerd.py`
runs the same `_worker_run`).

Two other writers of the word "done" are not task rows: `goals.py` sets a
goal's status when its budget is spent and sends its own line, and
`waimport.py` marks an imported history item.

## Where a done row is delivered

Delivery is one place: `_deliver` -> `_deliver_inner`. What holds, in order:

| shape the text arrives in | what happens | where |
|---|---|---|
| empty, a generic ack, or a bare "done" | bounced once, then "came back with no answer and no file" plus the run's last tool outcome | `_deliver_inner`, `_is_generic_ack` |
| a promise of 30 words or fewer with no figure and no completed action | same bounce, then "came back with a promise to look and not with the answer" | `_is_ack_only` |
| a delegation ack to a subagent or worker | same bounce; the subagent's own result is the answer and arrives separately | `_ACK_PROMISE` |
| the retry-shaped non-answer ("I don't know what the usual refers to") | the question that asks for the referent, whatever the row's status | `_referent_shrug` / `_referent_ask` |
| a sentence crediting a page whose fetch returned nothing usable | the sentence goes; one line names the address and what came back | `_back_unread_pages` in `_evidence_chain`, so on every path |
| files with no text, or a bare "done" over a file on a facts ask | bounced once for the text | `files_text_bounce` |
| a run that stopped with no result | the app speaks for it, with the run's last tool outcome as the reason | `_silence_sweep` |
| a delivery that raised after the row was written | swept after the same 180s grace as a stale running row, and speaks the stored result | `tasks_silent`, `_silence_sweep` |
| a row a restart cut off | announced once, per task id | `tasks_lost_at_boot` |

## Not covered, by decision

These are known shapes with an owner's decision written against them. They are
not to be closed quietly by a later guard.

1. **A silent schedule that produces a promise.** Silent means silent: nothing
   is delivered, and the run history is the record. Do not make it speak.
2. **A worker that finishes with a clarifying question** ("Do you want a PDF or
   just the numbers?"). Delivered as written. It is a legitimate answer to an
   ambiguous ask and the next turn carries it. Recorded as a known shape; do
   not guard it.
3. **Long prose with no figure, no completed action and no promise.** No guard.
   Pattern alone cannot separate it from a real explanatory answer, and a guard
   that guesses would start bouncing correct replies.

## Tests

`backend/tests/test_ask_always_answers.py` pins the covered shapes: the reply
guarantee for interrupted, parked and undelivered rows, the empty and
interrupted lines carrying their reason, the promise bounce, the delegation
ack, the referent question, and the done-with-no-delivery sweep.
`backend/tests/test_fixes.py` pins the unread-page rule, which now runs inside
`_evidence_chain` and so applies to a delivered answer as well as a front
turn's reply.
