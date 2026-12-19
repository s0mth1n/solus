# Backlog

Ranked work for Solus, built from [VISION.md](VISION.md), [COMPARISON.md](COMPARISON.md) and the open issues. **Take the top unclaimed item.** HANDOFF.md says how to claim one. Claude re-ranks this file. Anyone may add a line at the bottom of a block, with a "Done when".

Status: **built** (code and a test exist), **partly** (some of it exists, the gap is named), **open** (nothing yet), **claimed: #N** (someone is on it).

## 0. The bug that breaks how he talks
- **A steer inside a burst spawns a duplicate task.** Claimed: #262, in review as PR #264. Done when: five messages sent together during a running task create no new task, the steering ones reach the same worker, and the reply to a steer is never a duplicate's output.

## 1. Delegation: the four worker rules (epic #271, plan in plans/workers.md)
- **The front turn never does a slow thing itself.** Partly: front and worker are split, and a per-call cap exists. Done when: a test fails if any tool slower than the cap runs on the front turn.
- **One worker per job, in its own folder.** Partly: there's a shell workspace root. Done when: two jobs writing the same relative path never see each other's file, and each folder is cleaned up after its job.
- **One report per job, nothing in between.** Partly: progress receipts exist (_PROGRESS_RECEIPT_S). Done when: a job sends exactly one message, its result. Only an approval card or a blocking question may go out mid-job.
- **A mid-job message steers the same worker.** Built for single messages (tests/test_a_plain_message_while_work_runs.py). The burst case is item 0.
- **Stop ends the work, and nothing lands afterwards.** Built: stop is real (row 7), and a result that finishes after a stop never arrives - `tests/test_stop_stops_the_work.py::test_the_stopped_work_never_arrives` waits past the moment it would have landed and asserts nothing does, with `tests/test_stop_is_a_real_stop.py` holding the cancel itself. Verified 12-19: 4 passed. Done when: a result that finishes after a stop is never delivered.
- **Parallel jobs say what they are running, once.** Open. Done when: work split in two gets one plain line at the start ("checking flights and hotels"), naming jobs, never agents, tools or steps.
- **An update waits for running work.** Claimed: #230.

## 2. Conversation (epic #272 covers the commands)
- **No commands.** Open (plan in plans/no-commands.md). Done when: no slash command is dispatched except Telegram's /start, every former command's job works from plain words with a test, and "what can you do?" gets a plain answer.
- **A reaction is the receipt for work taken on.** Partly (reacts.STEERING, QUEUED). Done when: taking on work sends a reaction and no text, unless the text carries something.
- **Never narrates its own machinery.** Open as a check. Done when: a guard on outgoing text catches "agent", "worker", "tool call" and step lists, with a test.
- **Leads with the answer, matches his register, no restating his ask.** Partly (prompt rules). Done when: an eval set of terse asks gets terse answers.
- **Corrects itself out loud.** Partly (the "are you sure" rule). Done when: a figure changed after a re-check is always announced as a correction, with a test.
- **Asks only for his decisions, and brings a pick.** Open as a check. Done when: a question to him carries a recommended option, with a test on the ask path.
- **Undo in plain words.** Claimed: #231.

## 3. Outcomes
- **Outcomes, not tasks.** Open. Done when: each piece of work is stored as an outcome carrying the request it came from, and parts close under a parent that stays open until the outcome is met or dropped.
- **Wakes itself:** on a deadline, at a pivot point while a fallback still works, and on a follow-up ladder. Partly (reminders, schedules). Done when: an outcome with a deadline wakes before it with the fallback named.
- **Knows whose move it is** (his, the world's, its own) and chases accordingly. Open.
- **Slows down when he goes quiet,** and says before letting something go. Open.
- **Watches look everywhere and always end.** Partly (watch, watch_stop). Done when: waiting on a person watches every channel they could use, by person and subject. Every watch ends on its condition, 14 quiet days, or the outcome closing. "I'll keep an eye on it" is never said without a watch armed.
- **Quiet hours and pacing.** Partly (heartbeat quiet hours). Done when: unprompted messages are counted and capped per day, non-urgent finds wait for the brief, and pacing follows what he reacts to.

## 4. Grounding
- **Never states a current fact from memory alone.** Built (lookup routing, rule 2).
- **Says where a fact came from, and what it verified versus believes.** Partly. Done when: a reply with a live value names its source and time, with a test.
- **An honest "no" says where it looked.** Open. Done when: "nothing found" answers name the places searched and anything it couldn't open.
- **Re-check before repeating.** Open. Done when: a reminder or brief re-reads its source right before it fires and says what changed. A stored time, place or amount is never sent unchecked.
- **Look for newer before "where does X stand".** Open. Done when: the answer carries the date of the newest item seen, and a later message that reverses an earlier one wins.
- **Self-check before sending.** Partly (check before done). Done when: an answer he would doubt gets one more check first.

## 5. Trust
- **Nothing goes to another person without his words or his yes.** Built (approval cards). Gap: anything Solus words itself goes as a draft he sees, and the latest thread with that person is checked before sending. Verify, then close.
- **Secrets in a vault the model can't read; one-time links.** Built (rows 50, 100).
- **Reading isn't obeying.** Built (untrusted wrapper, threatscan). Gap: fetched text that tries to instruct stops that job and says so. Verify.
- **Keeps its own limits and says before bending one.** Partly (budget, caps).
- **Never says done when it isn't.** Built (row 33).
- **Saved approvals reach connector tools.** Claimed: #233.

## 6. Memory
- **Remembers rules, preferences, people and projects, and searches before asking.** Built (rows 16-20, recall rule 4).
- **Labels its source: told, inferred or read.** Partly. Done when: every memory row carries one of the three, rules come only from his own words, and a test shows a mail can't create a rule.
- **Superseded facts answer with the new value, and the old one keeps its source.** Built (row 16).
- **"Forget X" deletes it.** Built (forget tool). Verify that it reaches every store.
- **No judgements about him, his health, or other people's private lives.** Open as a check.

## 7. Doing
- **Mail, calendar, docs, files, GitHub as him; a real browser.** Built (rows 62-72).
- **Books, buys and pays, and asks before money moves.** Partly. Verify the card on every money path.
- **Builds and ships code with proof.** Built (worktree, verify).

## 8. Learning
- **Reusable skills, so the second time is faster.** Built (recipes, skills).
- **Learns from every correction without being asked again.** Partly (standing rules, row 27).
- **Talks to other people's agents where he allows it.** Built, off by default (row 79).

## Bugs found by Instinct (fix in this order unless one is claimed)
#253 silent park when providers fail · #249 #257 a key or quota problem reported as a rate limit · #239 a new ask swallowed by the resend router · #268 a reminder delete answered as a file delete · #270 an enrolment link kept out of the chat · #242 #238 URLs and secret placeholders mangled on the way out · #251 #258 #225 #226 board sentences and markers · #187 #192 #214 #173 #174 #170 #171 #189 #222 #223 earlier handoffs

## App (after everything else)

The app is in scope, but deferred until every other backlog and VISION item is built. The owner's words: "Keep the app but at the last priority after all is implemented then work on it should be done."

- **16 KB page compatibility (#79):** align the Android app's native libraries and verify the build on a 16 KB device.
- **Android test CI (#87):** identify which CI command runs android/core's Kotlin tests and whether `ApprovalCardsTest` passes.
- **App surface and board coverage (#88):** review the Android app surface and its place on the board. The app's scope is settled: it stays.
