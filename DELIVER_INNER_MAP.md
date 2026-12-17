# What `_deliver_inner` writes, branch by branch

The function runs from `backend/solus/agent.py:9063` to `9932` on
`solus/deliver-inner-pass` (main 368700ea plus this pass). Every write in it, in
source order, with the branch that owns it, whether the write follows the send it
claims, and what was done about it.

This map exists because the same defect kept recurring here: a row, a mark or a
trace written as if a line landed, whether or not the send went. A refused send
then leaves a record saying he was told, and a task closed with nothing on the
wire - which also disarms the delivery sweep, because it only retries rows that
are still open.

| line | branch | what it writes | follows the send? |
| --- | --- | --- | --- |
| 9098-9106 | ambiguous artifact | send, then `add_message` (duplicate writer), then `task_mark_delivered` | FIXED on `solus/a-provider-string-in-our-sentence`, not on this branch: writer deleted, mark follows the send |
| 9152-9165 | schedule silent | `task_mark_delivered` with no line at all | DECIDED: the mark is right (the result is in /runs, the silence was asked for, and closing the row is what stops the sweep speaking for it). The trace said "delivery" for a branch that delivers nothing; it is now `schedule_silent_marked` with `said=False` |
| 9166-9183 | say_as_is | `add_message`, send, `task_mark_delivered`, trace | FIXED: row is the funnel's, mark follows the send, trace is `say_as_is_not_said` when nothing went |
| 9194-9212 | referent shrug, report kept | `add_message`, send, `task_mark_delivered` | FIXED, and the branch was unreachable before this pass (see "flattened" below) |
| 9213-9220 | referent shrug, ask | `add_message`, send, `task_mark_delivered` | FIXED |
| 9241-9252 | blocked files held | `add_message`, send, `task_mark_delivered` | FIXED: trace is `blocked_report_not_said` when nothing went |
| 9253-9267 | late failure suppressed | `task_mark_delivered` with no line at all | DECIDED: right as it stands - the ask was already answered, and closing the row stops the sweep speaking for it. `said=False` added to the trace |
| 9430-9441 | the delivery itself (failure path) | send, then `task_mark_delivered` with `sent_files` | FIXED on `solus/a-provider-string-in-our-sentence`, not on this branch |
| 9508-9521 | empty delivery | send, then told/not-told trace and `task_mark_delivered` | FIXED on `solus/a-provider-string-in-our-sentence`, not on this branch |
| 9778 | one `add_message` with no send of its own | `add_message` | FIXED: deleted. The funnel writes the row for a line that goes; the voice note's row is the one this path still writes, because a voice note never passes through `_say` |
| 9823-9831 | what "said" means | nothing | `_said = _spoke or bool(_mid)`, never `_mid` alone: a voice note returns no mid because it is not a text row |
| 9874-9882 | delivered name mismatch | `add_message`, send, trace | FIXED: the files did land (this is inside `if tid and sent_files`), so only the sentence was at stake. Row is the funnel's, trace carries `said=` |
| 9905-9931 | the final delivered mark, and the done reaction | `task_mark_delivered` with `sent_files`, `reacts.DONE`/`DONE_BIG` | FIXED: the seventh site, and the one every ordinary answer takes. The mark now needs `_said or sent_files` (a held line is closed as `marked_held` because the morning flush is its delivery), and the reaction is chosen from what went out, not from what the turn meant to send |

## The seventh site

The first version of this map filed 9778 and 9905 as "review". They are not
review: the final mark ran whatever the send did, so a refused text with no files
closed the task with nothing on the wire, and because the sweep only retries open
rows, closing it was also what stopped the answer being retried. The one thing he
never heard was that nothing arrived. That is the same defect as the failure
path's mark, on the path every ordinary answer takes, and it was the worst row in
the map.

## The two decisions

A silent schedule and a suppressed late failure both mark a task delivered with
no line at all, and both are right: he asked for the silence in the first case
and had already been answered in the second, and in both closing the row is what
keeps the delivery sweep from speaking for it later. Neither needs a send to
follow. Recorded so a later audit does not re-open them.

## Flattened: why the kept-report branch was dead

`_report_without_the_shrug` worked line by line, and `_back_out_claim` rejoins
the delivery's text as one line before the branch that reads it. On a flattened
text the shrug shares its line with the whole report, so the line rule threw the
report away and the live 946-character report was still replaced by "what do you
mean by ..." after the fix that was meant to keep it. The helper now falls back to
the same rule sentence by sentence. This is why the branch had to be fixed before
it could be tested.

## Testing a delivery path

Refusing only `tg.send` does **not** drive the delivery path: an answer with no
files is sent as a document built from the answer, so a refusal test must refuse
`send`, `send_document`, `send_photo`, `send_voice` and `send_album`. Refusing
only `send` leaves the test green on a path it never blocked.

And what "said" means on the ordinary path is `_spoke or bool(_mid)`, never
`_mid` alone: a voice note carries the reply and returns no mid, so a test
written against `_mid` calls a spoken answer nothing.

`backend/tests/test_deliver_inner_pass.py` holds the tests, each fix paired with
the test that must stay green.
