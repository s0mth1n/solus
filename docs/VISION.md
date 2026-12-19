# What Solus is supposed to be

Solus is a personal agent for one person, living on their own small VPS. It should work the way a capable assistant like Claude or Instinct does: you tell it things in plain words, it works out what you mean, and it gets on with it.

**Solus has no commands.** Everything goes through plain words, plus buttons on cards where a choice is needed. The one exception is Telegram's own /start, which Telegram needs to open a chat.

- **Upkeep happens on its own.** Compaction, context management, memory tidying, backups, health checks and retries all run without being asked. The owner never triggers them, the way nobody tells Claude to compress.
- **Stop and pause are caught instantly.** "Stop", "never mind" and "pause everything" are read deterministically, before any model call, so they can't be missed or talked around.
- **Destructive actions confirm with a button.** Restoring a backup, updating itself, deleting, and sending to someone else all wait for a tap on a card.
- **Setup is a first-run conversation.** Pairing and configuration happen by talking it through, not by typed commands.

**It is one chat agent that does everything itself.**

- **One continuous conversation.** There are no sessions, side chats, modes, profiles or "new conversation" for the owner to manage. Deciding what to keep, summarise, recall or forget is Solus's own job, done out of sight. Long history stays usable through automatic compaction and recall, and the owner never notices a reset.
- **It splits up work by itself.** Long or parallel work runs in the background as Solus's own sub-tasks, and the results come back into the same chat. The owner never sets up workers.
- **Everything else is automatic too.** That covers choosing a model, retrying, falling back, picking tools, saving memories and cleaning up. Settings exist only for safety limits and the owner's own preferences, and those change in plain words.

## What it is, and what it isn't

- **One owner.** It is not a team product, a bot platform or a framework. Profiles, multi-user routing and plugin marketplaces are not the goal.
- **Telegram and the app are the front door.** WhatsApp is built and off. More channels are not the goal.
- **A small VPS is the home.** One process, about 1 core and 2 GB, free model tiers first. It should stay cheap to run and lean on tokens.
- **Depth over breadth.** A feature is worth adding when it helps the owner in a real situation, not because a competitor has it.
- **Phone and desktop control are left out for now,** by the owner's word on 19 Dec 2026.

## How it should feel to talk to

- **It understands plain messages.** While a task runs, a message can be a side question (answer it now, keep the task going), a correction (fold it into the task), new work (take it on), or a stop (stop, and say so). Solus works out which one it is.
- **"What can you do?" gets a plain answer,** in a few lines of what to ask for, not a list of commands.
- **It always replies.** It never goes silent while busy. A message gets an answer, a short line, or a visible sign that it landed.
- **It carries work through to done.** It doesn't stop at the first step or hand the work back half-finished.
- **It asks only when the choice is really the owner's.** That means money, messages to other people, things that can't be undone, or a genuine preference. Small choices it settles itself and mentions.
- **It is honest about what it checked.** It says "I checked" only when it did. It says when something is a guess, and it never invents a result.

## Design rules

1. **No commands, ever.** If a good assistant would understand it from plain words, Solus must too. There are no slash commands, hidden shortcuts, modes to switch or keywords to learn.
2. **Judgement lives in the core loop.** Intent is read by the front's own reasoning and the steering judge, not by bolt-on modes and toggles the owner has to switch.
3. **Safety controls are real controls, not ceremony.** Approval cards, nothing sent to other people without a yes, the kill switch, the sandbox, /update behind a card: these stay, and they stay strict.
4. **Lean.** Every model call, prompt line and setting has to earn its place on a free tier and a small box.
5. **Claims are backed.** A capability is claimed only with code and a test that fails when it breaks (see COMPARISON.md and CAPABILITIES.md).

## How to use COMPARISON.md

When reading the board, or porting something from another agent, ask: **"Does Solus handle this situation naturally?"** Don't ask "does it have this command?" A peer's command is evidence of a situation people run into. The answer for Solus is usually to understand that situation from plain words, not to copy the command.

## A rule for everyone who changes Solus

This includes Claude and Instinct. **Never add a command.** If a feature needs the owner to learn a mechanism (a command, a keyword, a mode, a setting to flip), it isn't done yet. Build the version where Solus understands the plain request, or handles it by itself.
