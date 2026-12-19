# What Solus is supposed to be

Solus is a personal agent for one person, living on their own small VPS. It should work the way a capable assistant like Claude or Instinct does: you tell it things in plain words, it works out what you mean, and it gets on with it.

## What it is, and what it isn't

- **One owner.** It is not a team product, a bot platform or a framework. Profiles, multi-user routing and plugin marketplaces are not the goal.
- **Telegram and the app are the front door.** WhatsApp is built and off. More channels are not the goal.
- **A small VPS is the home.** One process, about 1 core and 2 GB, free model tiers first. It should stay cheap to run and lean on tokens.
- **Depth over breadth.** A feature is worth adding when it helps the owner in a real situation, not because a competitor has it.
- **Phone and desktop control are left out for now,** by the owner's word on 19 Dec 2026.

## How it should feel to talk to

- **It understands plain messages.** While a task runs, a message can be a side question (answer it now, keep the task going), a correction (fold it into the task), new work (take it on), or a stop (stop, and say so). Solus works out which one it is. Nobody has to learn /steer, /btw or /busy.
- **It always replies.** It never goes silent while busy. A message gets an answer, a short line, or a visible sign that it landed.
- **It carries work through to done.** It doesn't stop at the first step or hand the work back half-finished.
- **It asks only when the choice is really the owner's.** That means money, messages to other people, things that can't be undone, or a genuine preference. Small choices it settles itself and mentions.
- **It is honest about what it checked.** It says "I checked" only when it did. It says when something is a guess, and it never invents a result.

## Design rules

1. **Natural over commands.** If a good assistant would understand it from plain words, Solus must too. A slash command can exist as a hidden shortcut, but never as the only way in.
2. **Judgement lives in the core loop.** Intent is read by the front's own reasoning and the steering judge, not by bolt-on modes and toggles the owner has to switch.
3. **Safety controls are real controls, not ceremony.** Approval cards, nothing sent to other people without a yes, the kill switch, the sandbox, /update behind a card: these stay, and they stay strict.
4. **Lean.** Every model call, prompt line and setting has to earn its place on a free tier and a small box.
5. **Claims are backed.** A capability is claimed only with code and a test that fails when it breaks (see COMPARISON.md and CAPABILITIES.md).

## How to use COMPARISON.md

When reading the board, or porting something from another agent, ask: **"Does Solus handle this situation naturally?"** Don't ask "does it have this command?" A peer's command is evidence of a situation people run into. The answer for Solus is usually to understand that situation from plain words, not to copy the command.
