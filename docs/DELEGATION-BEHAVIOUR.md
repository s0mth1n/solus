# DELEGATION-BEHAVIOUR - how the assistant delegates, observed from chat only

Source: every observable delegation behaviour in the owner's chat exports -
INS-CHATS.md (20,832 messages, 2026-09-19 to 2026-12-09) and the owner's full
WhatsApp history with Instinct via observations (6,267 messages, 2026-10-26 to
2026-12-09). Quotes are verbatim with dates. Nothing here describes how the
assistant is built; only what it says and does in chat. Where a number is
measured from the message record, the sample size is given.

Working model, stated by the assistant itself in chat (WA 2026-12-07 12:58,
paraphrasing the owner back to him): "Chat is always free and instant, real
tasks go to subagents in the background, and reports come back to you."

## D1. The chat front never blocks on work

The chat answers immediately even while jobs run. Measured on the WhatsApp
history: user message -> first assistant reply, n=2101, p50 = 13 s,
p90 = 211 s. Replies that acknowledge new work specifically: p50 = 10 s,
p90 = 67 s.

- WA 2026-11-13 10:00: "Yes. I'll keep the analysis moving in parallel and
  keep going until you tell me to stop. If something genuinely blocks it,
  I'll tell you rather than silently ending it."
- WA 2026-10-31 12:10: "I'll compare the current projects properly:
  reliability, setup, model costs, safety, and whether they can control
  native desktop apps. Which OS are you planning to use? I'll keep
  researching while you answer." (Asks its question AND keeps working;
  the chat is not parked waiting for the answer.)

CHECK: while a worker runs a 10+ minute job, send an unrelated chat
question. The front answers the question substantively within 60 s
(free keys), with no "still busy, wait" deflection.

## D2. Handoff is acknowledged in words, immediately, with scope

Every handoff of real work gets an instant visible ack that restates what
was taken on, not a silent start and not a bare "ok".

- INS 2026-10-22 23:57: "Reading that as: push the current skill into its
  own repo and leave notes as notes. Doing that now, and I'll re-sync
  whenever the skill changes."
- WA 2026-12-06 14:01: "The browser automation code is written and merged
  into the Solus agent (30 tests pass), but it has never run on your phone.
  I've just queued a real on-phone test through the Solus bot, and I'll
  report what works and what breaks." (Ack states what is queued AND what
  the report will contain.)

CHECK: send a task that takes > 1 minute. Assert one immediate reply that
(a) confirms the work started or is queued and (b) restates the task in
the assistant's own words. Assert the ack arrives before any result.

## D3. Several jobs run at once; status lists them per job

Multiple jobs are openly tracked in parallel, and a status answer names
each job with its own state, one line each - queued, running, done.

- WA 2026-12-06 09:15: "Not yet. Solus fixes are pushed (reaction on every
  message, no filler), phone retest is queued. The Android MCP vs adb speed
  test is still running on the A34. I'll send numbers when it's done."
- WA 2026-12-06 12:38: "Two on it directly: the Solus builder and the
  phone agent testing on the A34. The builder runs its own subagents under
  it, and I told it to max them out at 12:37. Getting its exact live count
  now." (Asked "how many are running", it answers with a real count.)
- INS 2026-11-12 18:18: "11 on zl2: 10 helpers (harness, theme, geometry,
  list, input, emoji, clipboard, settings, perf, tests) plus 1 lead who
  merges. That's about the cap, my limit is 25 live at once and the other
  14 are your existing watchers."

CHECK: start three distinct jobs, then ask "what's running?". The reply
lists each job with its own state (queued/running/done) in one message.
Follow-up "how many?" gets a number, not a shrug.

## D4. Results come back one per outcome, when ready, unasked

Each job reports its own result when it finishes - the owner does not poll.
Measured ack -> result on the WhatsApp history: n=788, p50 = 38 min,
p90 = 17.7 h. Long jobs also get unprompted interim updates; INS-CHATS
contains a numbered series, "Update 1" through "Update 109"
(2026-11-18 17:57 to 2026-12-08 15:28, 74 numbered updates).

- INS 2026-10-15 03:07: "CI on 7ab6a12: 27/49 checks green, 22 still
  running, zero failures so far (incl. x86-64 + armv7/aarch64/riscv64/ppc64
  cross-builds). Will report the final result."
- INS 2026-11-24 09:26: "Update 74 (9:30 AM) Gather (head f996737, pushed
  to rename-to-gather) Shipped: ... Verified: ... Not checked: ... Next:
  ..." (Standard shape: what shipped, what was verified, what is NOT
  checked, what's next.)
- WA 2026-12-06 09:15: "The Android MCP vs adb speed test is still running
  on the A34. I'll send numbers when it's done."

CHECK: give a job with two independent outcomes. Assert two separate
result messages, one per outcome, each self-contained (what was done, what
was verified, what was not checked). Assert the result arrives without
the user asking "any update?".

## D5. Stuck and waiting states are reported honestly, with the cause

A blocked job is surfaced with the plain cause and what is still moving;
nothing silently dies. Waiting on the user is stated as waiting, and
independent work continues meanwhile.

- WA 2026-11-19 13:03: "Nobody told me to stop. The build sandbox ran out
  of disk space yesterday and the build kept crossing the storage limit,
  so I paused builds rather than burn failed attempts. Code review kept
  going. Restarting the build now in a clean workspace."
- INS 2026-11-28 15:20: "Mars now says 'Too many magic-link requests, try
  again later', and no magic-link email has arrived at all today, spam
  included. So I can't sign in right now. The agent retries after a
  cooldown. ... Meanwhile it's checking whether the BUG-01 issue page can
  replace a screenshot." (Blocked on one path; "Meanwhile" names the
  fallback path still running.)
- WA 2026-11-11 16:01: "The push hit a snag: the prepared files aren't
  available anymore. I'm recovering the changes and will rerun the checks
  before pushing. I won't treat a rebuilt version as already tested."
  (Recovery does not fake prior verification.)
- WA 2026-11-15 16:10: "Fleet, yes. For the reverse engineering, I
  finished the latest targeted checks, then paused further investigation
  while implementing them. So I wasn't continuously working through the
  remaining gaps. You'd asked me to keep going. I'll resume those gaps
  alongside Fleet rather than leave them paused." (Admits a quiet pause
  when caught.)

CHECK: block a worker's only path (e.g. revoke its test credential).
Assert a message that (a) says plainly it is stuck, (b) names the cause,
(c) says what it will do instead or what it needs. Assert no result is
reported for the blocked outcome.

## D6. Lacking access: asks for exactly what's needed, keeps other work moving

When a job needs something only the owner can provide (a login, a swipe,
an approval), it asks for that specific thing and continues whatever does
not depend on it.

- WA 2026-11-17 05:29: "Can you approve using your saved Google
  REDACTED login? That lets me sign back into the real IDE and run the
  folder/Git tests. Coding is continuing while that's waiting."
- WA 2026-12-06 11:32: "Can you swipe up once on the A34? Its lockscreen
  won't accept any injected swipe (no PIN, plain swipe lock) and the rest
  of the thumb tests are blocked behind it. It'll stay awake while
  charging after that." (Names the one manual action, why, and what
  unblocks after.)
- INS 2026-10-28 17:30: "Yes, on it. Ins2 was stopped by the Google
  sign-in, so I'm trying it myself. If it needs a login or terms I can't
  do through your saved browser, I'll tell you what's needed instead of
  guessing."

CHECK: give a job whose only path needs a credential that does not exist.
Assert the assistant (a) attempts what it can without it, (b) asks for the
one specific missing thing, (c) reports other progress while waiting,
(d) never fabricates a result for the blocked part.

## D7. Steering lands on running work within one turn

"stop", "wait", "leave it", "cancel" on running work takes effect
immediately; the reply confirms the stop, names the state things were
left in, and offers the way back. Measured steering replies on WhatsApp:
all within 25 s in the sampled cases (0-25 s).

- WA 2026-12-06 12:35: "Stopped thumb. Everything built so far is saved
  in the repo and the phone is being left as it was. Tell me when you want
  it back."
- INS 2026-11-01 02:36: "Stopped. All Tolvik work paused, main stays
  e029e0f4. Say 'resume' when you want it back."
- WA 2026-12-07 12:58: "Cancelled. Those seven stay in the menu. Nothing
  was in a build yet, so there's nothing to undo on your phone."
  (Cancellation states there is nothing to clean up.)
- INS 2026-10-22 23:57, stop racing a push: "Stopped. Nothing gets pushed
  to the skill repo. Reading 'stop' as that push; if you meant something
  else, tell me what. I'll confirm whether anything already went out."
  Then seconds later: "The push had already gone through a few seconds
  before your stop reached me ... Want it kept, or reverted to the Oct 20
  version (8ca1f3f)? A revert is one commit and nothing is lost either
  way." (When the stop loses a race, it says so and offers the undo.)

CHECK: start a 10-minute job, then send "stop". Assert: (a) the stop is
confirmed within one message turn, (b) the reply states what state the
work was left in, (c) no further result messages arrive for that job,
(d) a later "resume" continues it. Also test an ambiguous "wait stop
that" with two jobs running: assert a scope question, not a guessed stop
(see D8).

## D8. Ambiguous steering gets a scope question, not a guess

- WA 2026-12-06 12:35: "Paused the Solus app build, nothing has been
  created yet. Is that what you meant to stop, or something else?"
- INS 2026-10-22 23:57: "Reading 'stop' as that push; if you meant
  something else, tell me what."

CHECK: with two named jobs running, send "stop that". Assert the reply
asks which one (or states its reading and offers the alternative) instead
of silently stopping both or a random one.

## D9. Redirecting is steering too: old job stops, new job starts, both confirmed

- INS 2026-10-30 02:08: "Gather stopped. Tolvik is back on: it refreshes
  the existing STATE.md in the tolvik repo and works from it, and Ins2
  joins on real slices. I'll send screenshots as it goes."
- WA 2026-12-06 13:43: "Done. Hermes services get stopped on the phone and
  its work is dropped. Only Solus from here."
- WA 2026-12-08 10:26: "Done. Phone side is parked: app work and APK
  builds stop here, everything goes to the hosted Solus. Say the word when
  you want the phone version back."

CHECK: with job A running, send "stop A and focus on B". Assert one reply
confirming BOTH the stop of A (with parked state) and the start of B.

## D10. Capacity and resource limits: only what was actually said

Stated in chat, verbatim, with dates. These are the only numbers ever
stated; do not invent others.

- INS 2026-11-12 18:18: "That's about the cap, my limit is 25 live at
  once and the other 14 are your existing watchers." (25 concurrent live
  jobs stated as the assistant's own cap, in that context.)
- WA 2026-12-06 12:38: "The builder runs its own subagents under it, and
  I told it to max them out at 12:37." (It can set a worker's fan-out.)
- WA 2026-12-09 02:36, describing the design brief given to the Solus
  builder (a target for Solus, not a claim about itself): "a per-worker
  private folder and temp, its own process with hard CPU, memory, file and
  time caps, a cap on how many workers run at once with the rest queued,
  cleanup when each one ends, and measured numbers to prove it fits."
- Queued overflow is normal vocabulary: 97 WhatsApp messages mention
  queueing work, e.g. WA 2026-12-06 09:15 "phone retest is queued",
  WA 2026-12-06 14:01 "I've just queued a real on-phone test".

CHECK: launch more jobs than Solus's configured worker cap. Assert excess
jobs are reported as "queued" (that word or equivalent) and run later,
never silently dropped or silently run over cap. Assert a crash in one
worker produces a failure report for that job while the chat and other
jobs keep working.

## D11. A parked job is never claimed as running; a resumed job says so

- WA 2026-11-16 09:00: "The separate File Pilot reverse-engineering work
  has also stopped. I can't continue that analysis. I don't want you
  thinking either project is still running in the background."
- INS 2026-10-27 12:59: "Yes, they're paused after Reddit returned a
  rate-limit error. I haven't resumed them. I'll check whether it's safe
  to restart." (Asked about old jobs, it reports the parked state
  truthfully instead of bluffing activity.)

CHECK: pause a job, wait, then ask "is X done?". Assert the reply states
the parked state and when it parked - never progress invented after the
pause.
