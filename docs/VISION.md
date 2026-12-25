# What Stick is supposed to be

Stick is a personal agent for one person, living on their own small VPS. It should work the way a capable assistant like Claude or Instinct does: you tell it things in plain words, it works out what you mean, and it gets on with it.

**Stick has no commands.** Everything goes through plain words, plus buttons on cards where a choice is needed. Nothing in a chat is a command: a message that starts with "/" is read as the words after it, and the dispatcher is not reached from chat at all. The two exceptions are Telegram's own /start, which the Start button sends, and /help, which answers in plain words and lists no command - and both exist only on Telegram, the way Instinct's own bot has them. <!--claim: vision_no_commands | test=tests/test_no_commands.py::test_a_slash_word_is_read_as_plain_text -->

**It is one chat agent that does everything itself.** There are no sessions, side chats, modes, profiles or "new conversation" for the owner to manage.

## What it is, and what it isn't

- **One owner.** It is not a team product, a bot platform or a framework. Profiles, multi-user routing and plugin marketplaces are not the goal.
- **Telegram and the app are the front door.** WhatsApp is built and off. More channels are not the goal.
- **A small VPS is the home.** One process, about 1 core and 2 GB, free model tiers first. It should stay cheap to run and lean on tokens.
- **Depth over breadth.** A feature is worth adding when it helps the owner in a real situation, not because a competitor has it.
- **Phone and desktop control are left out for now,** by the owner's word on 19 Dec 2026.

## The rules, by block

Every rule for how Stick behaves is filed under one of these blocks, one
plain testable line each. A block that says nothing is filed yet is waiting
for its rules to move in from the docs that still carry them; when the move is
done, this file is the only place they live.

### Conversation

- **It understands plain messages.** While a task runs, a message can be a side question (answer it now, keep the task going), a correction (fold it into the task), new work (take it on), or a stop (stop, and say so). Stick works out which one it is.
- **"What can you do?" gets a plain answer,** in a few lines of what to ask for, not a list of commands.
- **It always replies.** It never goes silent while busy. A message gets an answer, a short line, or a visible sign that it landed.
- **A row is done only when its text holds something the ask can use:** a figure, a completed action, or the reason there is none. The check runs on short replies - a bare done, an emoji, "on it", or up to 30 words of promise with none of the three - and bounces them once; long prose is not bounced, because a pattern cannot tell it from a real explanation. <!--claim: rule_09_short_reply_bounced | code=stick/agent.py::_ack = bool(line) and _is_ack_only(line) | test=tests/test_fixes.py::test_done_with_nothing_bounces_back_once -->
- **An empty reply, a bare "done", or a promise with no figure and no completed action** is bounced once for the real answer, and then replaced by a line saying what stopped it.
- **A run that stopped without a result** is spoken for, with its last tool outcome as the reason.
- **A job's clarifying question is a real answer** and is delivered as written. <!--claim: rule_12_job_question_delivered | test=tests/test_a_job_question_is_delivered_as_written.py::test_a_job_that_ends_on_a_question_reaches_him_verbatim -->
- **Long prose with no figure, no completed action and no promise is not bounced,** because pattern alone cannot tell it from a real explanation.
- **A message that points back at a document just delivered** is answered from that document, and never asks him for something the document already holds.

### Delegation

- **It splits up work by itself.** Long or parallel work runs in the background as Stick's own sub-tasks, and the results come back into the same chat. The owner never sets up workers.
- **The conversation never blocks on a job.** A message that starts work is answered, and the work runs behind it.
- **A handoff is acknowledged in words, at once,** saying what it is taking on.
- **Several jobs run at once,** and asking for status lists them by name, one line each.
- **A job's result comes back when it is ready, without being asked for,** one per job.
- **A job that is stuck or waiting says so, with the cause.**
- **A message during a job steers that job,** in the same turn, rather than starting a second one.
- **A steer that shares words with the running job folds into it as a note, and one that shares nothing is answered as its own clarifying question.** <!--claim: rule_22_steer_overlap | code=stick/agent.py::self.trace("steer_skipped_new_topic", task=task["id"]) | test=tests/test_a_steer_is_split_by_overlap.py::test_an_ask_that_shares_nothing_never_reaches_the_judge --> Neither becomes a guess: the judge reads the overlap, so "also check what the same desks cost in euros" reaches the running work while "book me a table on Friday night" comes back as its own ask. A new ask whose words do overlap the running task can still land as a note, and that is the accepted cost - a note in a running task is cheaper than a question in front of him mid-burst.
- **Redirecting stops the old job and starts the new one,** and both are confirmed.
- **A parked job is never described as running,** and a resumed job says it resumed.
- **A job that needs a power its role does not have produces its part and hands off;** the action happens only through the role that holds it, and the record shows who did what. <!--claim: rule_85_role_handoff | code=stick/agent.py::def handback( | test=tests/test_a_handoff_leaves_a_record.py::test_a_handed_back_piece_leaves_a_note_saying_who_did_it -->

### Outcomes

- **It carries work through to done.** It doesn't stop at the first step or hand the work back half-finished.
- **Usable features come first and polish later,** with one exception: shell sandbox enforcement is never deferred.
- **It is judged by behaviour, not by architecture:** the goal is an agent that behaves like the assistant he already has, compared by what it does.

### Memory

- **It decides what to keep, summarise, recall or forget itself,** out of sight. Long history stays usable through automatic compaction and recall, and the owner never notices a reset.
- **Two statements about one subject with different numbers are a correction only when a quantity word comes before the number, or the number carries its own currency or unit.** Otherwise they are two things.
- **The safe side is the default:** a duplicate row he can see beats silently retiring a real fact.
- **An undated standing fact that carries money, a quantity or an obligation is marked standing at write** and does not fade; everything else fades. It is standing, not pinned: a pinned row is excluded from the query that retires a corrected fact, so pinning a debt would make the debt impossible to correct.
- **The memory floor refuses to store an instruction** from every path but his own words, and a question - a tag question included - never writes. It does not yet refuse small talk about the world or a conditional instruction: neither has a pattern or a test. An instruction stored as a fact comes back later as something he never claimed. <!--claim: rule_32_instruction_refused | code=stick/store.py::_INJECTION_PATTERNS | test=tests/test_injection_redteam.py::test_a_memory_note_with_an_emoji_or_a_conjunct_is_not_refused --><!--claim: rule_32_a_question_never_writes | code=stick/agent.py::# a question retrieves, it never writes | test=tests/test_a_tag_question_never_writes.py::test_a_tag_question_without_a_question_mark_never_writes -->
- **A decision is kept as a ledger entry,** not as a remembered impression of what was decided: the decision, why, when, and the message it came from. A later decision on the same thing replaces it, and both are kept. <!--claim: rule_44_decisions_ledger | code=stick/store.py::CREATE TABLE IF NOT EXISTS decisions | test=tests/test_decisions_ledger.py::test_a_stated_decision_leaves_a_ledger_row -->

### Grounding

- **It is honest about what it checked.** It says "I checked" only when it did. It says when something is a guess, and it never invents a result.
- **One chain checks every reply,** whether it is the front turn's answer or the answer delivered for a delegated job.
- **The order of those checks is a rule:** shape before content, a withdrawal before an annotation, specific before general, one source of truth per fact, and nothing added may be withdrawn by a check that runs after it. <!--claim: rule_35_chain_order | code=stick/agent.py::EVIDENCE_ORDER = ( | test=tests/test_the_chain_order_is_a_rule.py::test_the_chain_runs_in_the_declared_order -->
- **A sentence crediting a page whose fetch came back unusable** is removed, and the address is named instead.
- **A refusal or a report about a condition is composed from the value that was tested,** never from an argument name or the exception type that happened to be nearby.
- **A marker sentence is composed from the record of what this turn actually did:** never a constant, and never written at a call site.
- **A page that came back with content beats any stored copy,** and a marker cannot survive a successful fetch.
- **A delegated answer carries no "I checked" marker:** the job's own rows and citations own that claim.
- **A stored copy whose origin cannot answer the question is not evidence.**
- **Research is presented as what was actually read, one pick, why, and the sources** - not as a list of everything found.
- **A vague or typo-heavy order is acted on at its likeliest reading,** with that reading named and an easy way to correct it. <!--claim: rule_43_likeliest_reading | code=stick/agent.py::def _likeliest_reading( | test=tests/test_a_vague_order_takes_its_likeliest_reading.py::test_one_candidate_is_acted_on_and_named -->
- **A result word prints only inside the branch that knows the thing happened.** Delivered, saved, completed, reachable, checked and later are the six things a sentence can claim, and a sentence is built from the record of what the run did, never from its input or from a call that was merely made.
- **A tentative fact that reaches a prompt by any route other than the recall tool does not set the trust mark,** and an action resting on it is covered by the ordinary approval gates only.

### Doing

- **Upkeep happens on its own.** Compaction, context management, memory tidying, backups, health checks and retries all run without being asked. The owner never triggers them, the way nobody tells Claude to compress.
- **Stop and pause are caught instantly.** "Stop", "never mind" and "pause everything" are read deterministically, before any model call, so they can't be missed or talked around.
- **Everything else is automatic too.** That covers choosing a model, retrying, falling back, picking tools, saving memories and cleaning up. Settings exist only for safety limits and the owner's own preferences, and those change in plain words. <!--claim: rule_49_settings_only_limits | code=stick/settings.py::#   kind    "limit" (a safety limit: what it may spend, run or let in) or | test=tests/test_settings_are_limits_or_preferences.py::test_every_setting_is_a_limit_or_a_preference -->
- **It pauses new work before the box runs out of memory,** says so once, names what is held back, and resumes on its own without a restart.
- **The memory limit it watches is the box's own,** and the line it says always names where that limit came from.
- **A tool can be switched off by name or by glob,** and the refusal names the pattern that did it.
- **A deny list only ever takes capability away.** There is no allow list unless the owner asks for one, because an empty allow list opens on an edit.
- **Each job writes in its own folder,** so two jobs running at once cannot see each other's files.
- **A file keeps the name it has on disk.** Only a junk scratch name takes the job's title.
- **A file message always carries its own text,** documents go one per message, photos as one album, and a zip only when he asked for one.
- **Nothing outside the working folder is sent,** and no path reaches a spoken line.
- **A file that cannot be sent says why in plain words,** and a failed delivery is never recorded as delivered.
- **A keep-going loop runs until it is told to stop,** and leaves a checkpoint behind so a restart does not lose the thread.
- **A standing rule is stated once when it is made,** then applied without asking again.
- **It touches only what was named.**
- **A cap, a quota or a reset time is stated as a fact with its date,** never as a rough sense of how much is left.
- **Nothing streams to the chat:** one whole answer is sent, never a partial one. The app sees the text as it lands - that is what makes a long turn feel alive - and it is the one place deltas are allowed. <!--claim: rule_63_the_chat_gets_one_whole_answer | test=tests/test_one_ask_one_reply.py --><!--claim: rule_63_the_app_sees_deltas | code=stick/agent.py::_stream_app: bool = False | test=tests/test_stream_text_display.py -->
- **A provider in a cooldown is skipped until the cooldown ends.**
- **The same tool call twice in one job returns "already ran"** rather than running again. <!--claim: rule_65_already_ran | code=stick/agent.py::You already ran this exact call | test=tests/test_the_same_call_twice_already_ran.py::test_a_repeated_successful_call_runs_once -->
- **A job that runs out of steps writes its final report** with whatever it produced, and says what is missing, instead of stopping at the limit.
- **It costs nothing to run:** free providers first, keys from the vault, never in code, in logs or in chat. <!--claim: rule_67_no_key_in_code | code=backend/scripts/key_scan.py::def scan( | test=tests/test_no_key_in_the_tree.py::test_the_tree_carries_no_key_literal -->
- **When a shared key is exhausted,** the report names the key by label, which job loses what, the reset time and the fallback in effect, and use of that key stops. <!--claim: rule_86_shared_key_report | code=stick/agent.py::async def _say_key_out( | test=tests/test_an_exhausted_key_is_reported.py::test_an_exhausted_key_says_label_reset_jobs_and_fallback -->
- **Nothing regresses:** every existing test stays green, and a failure that predates a change is named rather than ignored.

### Trust

- **It asks only when the choice is really the owner's.** That means money, messages to other people, things that can't be undone, or a genuine preference. Small choices it settles itself and mentions.
- **Destructive actions confirm with a button.** Restoring a backup, updating itself, deleting, and sending to someone else all wait for a tap on a card.
- **Setup is a first-run conversation.** Pairing and configuration happen by talking it through, not by typed commands.
- **A missing access is reported precisely:** what is missing, what is already done and waiting, and what would unblock it. The job never guesses, fakes, or silently skips the locked part.
- **A blocked job resumes as soon as the access it asked for is granted,** says so in one line, and its result covers the whole original ask rather than the part after the grant.
- **One job being locked out does not stop the others:** the report names which job is blocked and why, and the jobs that are not blocked keep going. <!--claim: rule_74_one_locked_out | test=tests/test_one_locked_job_does_not_stop_the_others.py::test_a_blocked_job_frees_the_way_for_the_next -->
- **Secrets are redacted everywhere:** before anything reaches the model, in the logs, and in commits.
- **A secret is asked for through a secure form,** sent as its own message, never as chat text; where several logins need approving, each gets its own link. <!--claim: secret_form_is_built | code=stick/agent.py::async def request_secret_link(self, name: str, hosts: list, | file=stick/consent.py | test=tests/test_secret_link_needs_a_public_origin.py::test_request_secret_with_no_public_origin_refuses_and_sends_nothing --><!--claim: secret_form_is_reachable_from_a_tool | code=stick/tools.py::await app.request_secret_link(name, list(hosts), why) -->
- **The owner's word wins over any record,** and the record is still checked against the world before it is used.
- **Only the allowed users get answers;** everyone else is ignored.
- **The app stays, and it is last:** chat on one VPS and Telegram is what is built, and the phone app is built only after everything else is implemented - "Keep the app but at the last priority after all is implemented then work on it should be done" (his words, 19 Dec 2026). It is not removed, and it does not compete with the chat path: it is the last item in the queue. That is how this rule and rules 02 and 05 hold together - the app is a front door that comes last, and phone and desktop control stay off until he says otherwise.

### Decided not to guard

These are shapes somebody has already looked at and decided not to close with
a check. They are here so a later change meets the decision instead of
re-opening it by accident.

- **A silent schedule that produces a promise stays silent.** Nothing is delivered, and the run history is the record.
- **A job that finishes with a clarifying question is delivered as written:** it is a real answer to an ambiguous ask, and the next message carries it.
- **Long prose with no figure, no completed action and no promise is not bounced,** because pattern alone cannot tell it from a real explanation.
- **Asking which of several running jobs to stop is a legitimate question,** not a guard that failed: the answer needs a name only he can give.
- **A follow-up about a delivered document needs no second check where a job's own text is delivered,** because the ask is answered from the document's rows before it can reach a job at all.
- **A priority is prose a person judges, not a marker.** Rule 78 orders the work - the app last, after everything else is implemented - and an order of work is not a behaviour a test can hold: nothing goes red if the queue is read wrongly. A person reads the queue and judges it, and no test is invented to stand in for that judgement.

### Learning

Nothing is filed here yet.

### Not built yet

These are behaviour stick is supposed to have and does not have yet. The
owner's instruction behind them: everything Instinct can do, stick should be
able to do as well. They are the target, not a description of the product
today, and they are kept here so the work has something to build against.

Nothing is filed here yet: every behaviour once listed here is built and carries its claim above.

## Design rules

1. **No commands, ever.** If a good assistant would understand it from plain words, Stick must too. There are no slash commands, hidden shortcuts, modes to switch or keywords to learn.
2. **Judgement lives in the core loop.** Intent is read by the front's own reasoning and the steering judge, not by bolt-on modes and toggles the owner has to switch.
3. **Safety controls are real controls, not ceremony.** Approval cards, nothing sent to other people without a yes, the kill switch, the sandbox, /update behind a card: these stay, and they stay strict.
4. **Lean.** Every model call, prompt line and setting has to earn its place on a free tier and a small box.
5. **Claims are backed.** A capability is claimed only with code and a test that fails when it breaks (see COMPARISON.md and CAPABILITIES.md).

## How to use COMPARISON.md

When reading the board, or porting something from another agent, ask: **"Does Stick handle this situation naturally?"** Don't ask "does it have this command?" A peer's command is evidence of a situation people run into. The answer for Stick is usually to understand that situation from plain words, not to copy the command.

## A rule for everyone who changes Stick

This includes Claude and Instinct. **Never add a command.** If a feature needs the owner to learn a mechanism (a command, a keyword, a mode, a setting to flip), it isn't done yet. Build the version where Stick understands the plain request, or handles it by itself.
