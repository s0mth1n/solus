# VISION.md checklist for the Rust port

One line per rule. A rule is ticked only when it names the Rust code AND a test that was run and passes.


## Intro
- [ ] V01 Stick is a personal agent for one person, living on their own small VPS. It should work the way a capable assistant like Claude or Instinct does: you tell it things in plain words, it works out what you mean, and it gets on with it.  
      code: -  test: -
- [ ] V02 **Stick has no commands.** Everything goes through plain words, plus buttons on cards where a choice is needed. Nothing in a chat is a command: a message that starts with "/" is read as the words after it, and the dispatcher is not reached from chat at all. The two exceptions are Telegram's own /start, which the Start button sends, and /help, which answers in plain words and lists no command - and both exist only on Telegram, the way Instinct's own bot has them.  
      code: -  test: -
- [ ] V03 **It is one chat agent that does everything itself.** There are no sessions, side chats, modes, profiles or "new conversation" for the owner to manage.  
      code: -  test: -

## What it is, and what it isn't
- [ ] V04 **One owner.** It is not a team product, a bot platform or a framework. Profiles, multi-user routing and plugin marketplaces are not the goal.  
      code: -  test: -
- [ ] V05 **Telegram and the app are the front door.** WhatsApp is built and off. More channels are not the goal.  
      code: -  test: -
- [ ] V06 **A small VPS is the home.** One process, about 1 core and 2 GB, free model tiers first. It should stay cheap to run and lean on tokens.  
      code: -  test: -
- [ ] V07 **Depth over breadth.** A feature is worth adding when it helps the owner in a real situation, not because a competitor has it.  
      code: -  test: -
- [ ] V08 **Phone and desktop control are left out for now,** by the owner's word on 19 Dec 2026.  
      code: -  test: -

## Conversation
- [ ] V09 **It understands plain messages.** While a task runs, a message can be a side question (answer it now, keep the task going), a correction (fold it into the task), new work (take it on), or a stop (stop, and say so). Stick works out which one it is.  
      code: -  test: -
- [ ] V10 **"What can you do?" gets a plain answer,** in a few lines of what to ask for, not a list of commands.  
      code: -  test: -
- [ ] V11 **It always replies.** It never goes silent while busy. A message gets an answer, a short line, or a visible sign that it landed.  
      code: -  test: -
- [ ] V12 **A row is done only when its text holds something the ask can use:** a figure, a completed action, or the reason there is none. The check runs on short replies - a bare done, an emoji, "on it", or up to 30 words of promise with none of the three - and bounces them once; long prose is not bounced, because a pattern cannot tell it from a real explanation.  
      code: -  test: -
- [ ] V13 **An empty reply, a bare "done", or a promise with no figure and no completed action** is bounced once for the real answer, and then replaced by a line saying what stopped it.  
      code: -  test: -
- [ ] V14 **A run that stopped without a result** is spoken for, with its last tool outcome as the reason.  
      code: -  test: -
- [ ] V15 **A job's clarifying question is a real answer** and is delivered as written.  
      code: -  test: -
- [ ] V16 **Long prose with no figure, no completed action and no promise is not bounced,** because pattern alone cannot tell it from a real explanation.  
      code: -  test: -
- [ ] V17 **A message that points back at a document just delivered** is answered from that document, and never asks him for something the document already holds.  
      code: -  test: -

## Delegation
- [ ] V18 **It splits up work by itself.** Long or parallel work runs in the background as Stick's own sub-tasks, and the results come back into the same chat. The owner never sets up workers.  
      code: -  test: -
- [ ] V19 **The conversation never blocks on a job.** A message that starts work is answered, and the work runs behind it.  
      code: -  test: -
- [ ] V20 **A handoff is acknowledged in words, at once,** saying what it is taking on.  
      code: -  test: -
- [ ] V21 **Several jobs run at once,** and asking for status lists them by name, one line each.  
      code: -  test: -
- [ ] V22 **A job's result comes back when it is ready, without being asked for,** one per job.  
      code: -  test: -
- [ ] V23 **A job that is stuck or waiting says so, with the cause.**  
      code: -  test: -
- [ ] V24 **A message during a job steers that job,** in the same turn, rather than starting a second one.  
      code: -  test: -
- [ ] V25 **A steer that shares words with the running job folds into it as a note, and one that shares nothing is answered as its own clarifying question.**  Neither becomes a guess: the judge reads the overlap, so "also check what the same desks cost in euros" reaches the running work while "book me a table on Friday night" comes back as its own ask. A new ask whose words do overlap the running task can still land as a note, and that is the accepted cost - a note in a running task is cheaper than a question in front of him mid-burst.  
      code: -  test: -
- [ ] V26 **Redirecting stops the old job and starts the new one,** and both are confirmed.  
      code: -  test: -
- [ ] V27 **A parked job is never described as running,** and a resumed job says it resumed.  
      code: -  test: -
- [ ] V28 **A job that needs a power its role does not have produces its part and hands off;** the action happens only through the role that holds it, and the record shows who did what.  
      code: -  test: -

## Outcomes
- [ ] V29 **It carries work through to done.** It doesn't stop at the first step or hand the work back half-finished.  
      code: -  test: -
- [ ] V30 **Usable features come first and polish later,** with one exception: shell sandbox enforcement is never deferred.  
      code: -  test: -
- [ ] V31 **It is judged by behaviour, not by architecture:** the goal is an agent that behaves like the assistant he already has, compared by what it does.  
      code: -  test: -

## Memory
- [ ] V32 **It decides what to keep, summarise, recall or forget itself,** out of sight. Long history stays usable through automatic compaction and recall, and the owner never notices a reset.  
      code: -  test: -
- [ ] V33 **Two statements about one subject with different numbers are a correction only when a quantity word comes before the number, or the number carries its own currency or unit.** Otherwise they are two things.  
      code: -  test: -
- [ ] V34 **The safe side is the default:** a duplicate row he can see beats silently retiring a real fact.  
      code: -  test: -
- [ ] V35 **An undated standing fact that carries money, a quantity or an obligation is marked standing at write** and does not fade; everything else fades. It is standing, not pinned: a pinned row is excluded from the query that retires a corrected fact, so pinning a debt would make the debt impossible to correct.  
      code: -  test: -
- [ ] V36 **The memory floor refuses to store an instruction** from every path but his own words, and a question - a tag question included - never writes. It does not yet refuse small talk about the world or a conditional instruction: neither has a pattern or a test. An instruction stored as a fact comes back later as something he never claimed.  
      code: -  test: -
- [ ] V37 **A decision is kept as a ledger entry,** not as a remembered impression of what was decided: the decision, why, when, and the message it came from. A later decision on the same thing replaces it, and both are kept.  
      code: -  test: -

## Grounding
- [ ] V38 **It is honest about what it checked.** It says "I checked" only when it did. It says when something is a guess, and it never invents a result.  
      code: -  test: -
- [ ] V39 **One chain checks every reply,** whether it is the front turn's answer or the answer delivered for a delegated job.  
      code: -  test: -
- [ ] V40 **The order of those checks is a rule:** shape before content, a withdrawal before an annotation, specific before general, one source of truth per fact, and nothing added may be withdrawn by a check that runs after it.  
      code: -  test: -
- [ ] V41 **A sentence crediting a page whose fetch came back unusable** is removed, and the address is named instead.  
      code: -  test: -
- [ ] V42 **A refusal or a report about a condition is composed from the value that was tested,** never from an argument name or the exception type that happened to be nearby.  
      code: -  test: -
- [ ] V43 **A marker sentence is composed from the record of what this turn actually did:** never a constant, and never written at a call site.  
      code: -  test: -
- [ ] V44 **A page that came back with content beats any stored copy,** and a marker cannot survive a successful fetch.  
      code: -  test: -
- [ ] V45 **A delegated answer carries no "I checked" marker:** the job's own rows and citations own that claim.  
      code: -  test: -
- [ ] V46 **A stored copy whose origin cannot answer the question is not evidence.**  
      code: -  test: -
- [ ] V47 **Research is presented as what was actually read, one pick, why, and the sources** - not as a list of everything found.  
      code: -  test: -
- [ ] V48 **A vague or typo-heavy order is acted on at its likeliest reading,** with that reading named and an easy way to correct it.  
      code: -  test: -
- [ ] V49 **A result word prints only inside the branch that knows the thing happened.** Delivered, saved, completed, reachable, checked and later are the six things a sentence can claim, and a sentence is built from the record of what the run did, never from its input or from a call that was merely made.  
      code: -  test: -
- [ ] V50 **A tentative fact that reaches a prompt by any route other than the recall tool does not set the trust mark,** and an action resting on it is covered by the ordinary approval gates only.  
      code: -  test: -

## Doing
- [ ] V51 **Upkeep happens on its own.** Compaction, context management, memory tidying, backups, health checks and retries all run without being asked. The owner never triggers them, the way nobody tells Claude to compress.  
      code: -  test: -
- [ ] V52 **Stop and pause are caught instantly.** "Stop", "never mind" and "pause everything" are read deterministically, before any model call, so they can't be missed or talked around.  
      code: -  test: -
- [ ] V53 **Everything else is automatic too.** That covers choosing a model, retrying, falling back, picking tools, saving memories and cleaning up. Settings exist only for safety limits and the owner's own preferences, and those change in plain words.  
      code: -  test: -
- [ ] V54 **It pauses new work before the box runs out of memory,** says so once, names what is held back, and resumes on its own without a restart.  
      code: -  test: -
- [ ] V55 **The memory limit it watches is the box's own,** and the line it says always names where that limit came from.  
      code: -  test: -
- [ ] V56 **A tool can be switched off by name or by glob,** and the refusal names the pattern that did it.  
      code: -  test: -
- [ ] V57 **A deny list only ever takes capability away.** There is no allow list unless the owner asks for one, because an empty allow list opens on an edit.  
      code: -  test: -
- [ ] V58 **Each job writes in its own folder,** so two jobs running at once cannot see each other's files.  
      code: -  test: -
- [ ] V59 **A file keeps the name it has on disk.** Only a junk scratch name takes the job's title.  
      code: -  test: -
- [ ] V60 **A file message always carries its own text,** documents go one per message, photos as one album, and a zip only when he asked for one.  
      code: -  test: -
- [ ] V61 **Nothing outside the working folder is sent,** and no path reaches a spoken line.  
      code: -  test: -
- [ ] V62 **A file that cannot be sent says why in plain words,** and a failed delivery is never recorded as delivered.  
      code: -  test: -
- [ ] V63 **A keep-going loop runs until it is told to stop,** and leaves a checkpoint behind so a restart does not lose the thread.  
      code: -  test: -
- [ ] V64 **A standing rule is stated once when it is made,** then applied without asking again.  
      code: -  test: -
- [ ] V65 **It touches only what was named.**  
      code: -  test: -
- [ ] V66 **A cap, a quota or a reset time is stated as a fact with its date,** never as a rough sense of how much is left.  
      code: -  test: -
- [ ] V67 **Nothing streams to the chat:** one whole answer is sent, never a partial one. The app sees the text as it lands - that is what makes a long turn feel alive - and it is the one place deltas are allowed.  
      code: -  test: -
- [ ] V68 **A provider in a cooldown is skipped until the cooldown ends.**  
      code: -  test: -
- [ ] V69 **The same tool call twice in one job returns "already ran"** rather than running again.  
      code: -  test: -
- [ ] V70 **A job that runs out of steps writes its final report** with whatever it produced, and says what is missing, instead of stopping at the limit.  
      code: -  test: -
- [ ] V71 **It costs nothing to run:** free providers first, keys from the vault, never in code, in logs or in chat.  
      code: -  test: -
- [ ] V72 **When a shared key is exhausted,** the report names the key by label, which job loses what, the reset time and the fallback in effect, and use of that key stops.  
      code: -  test: -
- [ ] V73 **Nothing regresses:** every existing test stays green, and a failure that predates a change is named rather than ignored.  
      code: -  test: -

## Trust
- [ ] V74 **It asks only when the choice is really the owner's.** That means money, messages to other people, things that can't be undone, or a genuine preference. Small choices it settles itself and mentions.  
      code: -  test: -
- [ ] V75 **Destructive actions confirm with a button.** Restoring a backup, updating itself, deleting, and sending to someone else all wait for a tap on a card.  
      code: -  test: -
- [ ] V76 **Setup is a first-run conversation.** Pairing and configuration happen by talking it through, not by typed commands.  
      code: -  test: -
- [ ] V77 **A missing access is reported precisely:** what is missing, what is already done and waiting, and what would unblock it. The job never guesses, fakes, or silently skips the locked part.  
      code: -  test: -
- [ ] V78 **A blocked job resumes as soon as the access it asked for is granted,** says so in one line, and its result covers the whole original ask rather than the part after the grant.  
      code: -  test: -
- [ ] V79 **One job being locked out does not stop the others:** the report names which job is blocked and why, and the jobs that are not blocked keep going.  
      code: -  test: -
- [ ] V80 **Secrets are redacted everywhere:** before anything reaches the model, in the logs, and in commits.  
      code: -  test: -
- [ ] V81 **A secret is asked for through a secure form,** sent as its own message, never as chat text; where several logins need approving, each gets its own link.  
      code: -  test: -
- [ ] V82 **The owner's word wins over any record,** and the record is still checked against the world before it is used.  
      code: -  test: -
- [ ] V83 **Only the allowed users get answers;** everyone else is ignored.  
      code: -  test: -
- [ ] V84 **The app stays, and it is last:** chat on one VPS and Telegram is what is built, and the phone app is built only after everything else is implemented - "Keep the app but at the last priority after all is implemented then work on it should be done" (his words, 19 Dec 2026). It is not removed, and it does not compete with the chat path: it is the last item in the queue. That is how this rule and rules 02 and 05 hold together - the app is a front door that comes last, and phone and desktop control stay off until he says otherwise.  
      code: -  test: -

## Decided not to guard
- [ ] V85 **A silent schedule that produces a promise stays silent.** Nothing is delivered, and the run history is the record.  
      code: -  test: -
- [ ] V86 **A job that finishes with a clarifying question is delivered as written:** it is a real answer to an ambiguous ask, and the next message carries it.  
      code: -  test: -
- [ ] V87 **Long prose with no figure, no completed action and no promise is not bounced,** because pattern alone cannot tell it from a real explanation.  
      code: -  test: -
- [ ] V88 **Asking which of several running jobs to stop is a legitimate question,** not a guard that failed: the answer needs a name only he can give.  
      code: -  test: -
- [ ] V89 **A follow-up about a delivered document needs no second check where a job's own text is delivered,** because the ask is answered from the document's rows before it can reach a job at all.  
      code: -  test: -
- [ ] V90 **A priority is prose a person judges, not a marker.** Rule 78 orders the work - the app last, after everything else is implemented - and an order of work is not a behaviour a test can hold: nothing goes red if the queue is read wrongly. A person reads the queue and judges it, and no test is invented to stand in for that judgement.  
      code: -  test: -

## Design rules
- [ ] V91 **No commands, ever.** If a good assistant would understand it from plain words, Stick must too. There are no slash commands, hidden shortcuts, modes to switch or keywords to learn.  
      code: -  test: -
- [ ] V92 **Judgement lives in the core loop.** Intent is read by the front's own reasoning and the steering judge, not by bolt-on modes and toggles the owner has to switch.  
      code: -  test: -
- [ ] V93 **Safety controls are real controls, not ceremony.** Approval cards, nothing sent to other people without a yes, the kill switch, the sandbox, /update behind a card: these stay, and they stay strict.  
      code: -  test: -
- [ ] V94 **Lean.** Every model call, prompt line and setting has to earn its place on a free tier and a small box.  
      code: -  test: -
- [ ] V95 **Claims are backed.** A capability is claimed only with code and a test that fails when it breaks (see COMPARISON.md and CAPABILITIES.md).  
      code: -  test: -
