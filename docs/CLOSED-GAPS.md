# Closed and declined gaps

Rows that are not open work, and why, so a list cannot send someone to build
them again. A row here is either done (with the branch or the commit that did
it) or declined (with the reason, and who decided).

The open rows stay in `docs/GAP-LIST.md`. Nothing here is a gap: if a row moves
back to the gap list, it comes with the reason this entry was wrong.

## Closed

| Row | Lane | Closed by | What closed it |
|---|---|---|---|
| 8 Slash commands | D | `stick/compress-command` (bbfcbbc, ff2350b) | `/compress` compresses the chat's history on demand, archiving the originals first; `/goal` is the chat front door to the goals subsystem (set, list, stop). |

## Declined

| Row | Lane | Declined by | Why |
|---|---|---|---|
| Archived messages are not searchable | C | main, 12-16 | `store.archive_session` copies a compressed chat into `history_archive`, and nothing indexes that table, so a message that leaves the live chat is deliberately not findable. The archive exists to restore a conversation, not to search it. If search ever needs to reach archived messages, that is a new feature with its own row, not a bug in the one that moved the index. |
| 8 Slash commands - `/branch` | D | main, 12-16 | The word is not settled: a fork of the chat, a new topic that keeps the old one reachable, or a branch of the work in git. Each is a different model of how his conversations work, and picking one without him is a silent change to something he lives inside. Not to be built until he says which he means. |

## Known limits

Not gaps and not work. Behavior we chose, with the reason, so a later reader
does not re-open it as a bug. main decided both on 12-16.

| Row | Lane | Where | The limit, and why it stays | Proved by |
|---|---|---|---|---|
| A hedge and its confirmation in one message | day-fact (C5, `stick/day-fact-hedge` 441a1439) | `_day_fact`: `_hedged = bool(_HEDGE.search(q))` reads the whole message | "maybe the shoot is on friday, actually the shoot is on friday" in ONE message is stored tentative, because the hedge is read from the message and not from the clause it sits in. Saying it again in a later message without the hedge confirms the row, which is the ordinary path. Reading the hedge per clause means changing `_split_two_facts`, the splitter the correction path also depends on; main declined that change on a day when the splitter is load-bearing. | `tests/test_documented_day_claims.py::test_a_hedge_and_its_confirmation_in_one_message_stays_tentative`, `tests/test_documented_day_claims.py::test_saying_it_again_without_the_hedge_confirms_the_row` |
| "not sure but ..." is stored tentative, not refused | day-fact (C5) | `Stick._HEDGE` then `Stick._SUBJECT_NO` | **Corrected 12-16, measured:** this row used to say the sentence stores nothing. It stores a tentative row - "not sure but the shoot is on friday" lands "the shoot is on Friday 18 Dec 2026" as tentative - because the hedge branch strips the cue before the subject guard reads the word "not". What is refused is the bare form: "not sure the shoot is on friday" stores nothing, which follows main's ruling that it is an absence of information rather than a maybe, and "the shoot is not on friday" stores nothing because the negation survives into the subject. The row was wrong for as long as no test stood behind it. | `tests/test_documented_day_claims.py::test_not_sure_but_is_stored_tentative_not_refused`, `tests/test_documented_day_claims.py::test_a_bare_not_sure_stores_nothing`, `tests/test_documented_day_claims.py::test_a_negated_day_statement_stores_nothing` |

What the day path does with these sentences, as run (the block below is
executed by `tests/test_documented_day_claims.py`, so a row here is a claim
the code has to keep making):

<!-- day-claims
"maybe the shoot is on friday, actually the shoot is on friday" -> tentative
"maybe the dinner is on friday" -> tentative
"not sure but the shoot is on friday" -> tentative
"not sure the shoot is on friday" -> none
"the shoot is not on friday" -> none
"the flight from pune is at 6pm" -> confirmed
-->
