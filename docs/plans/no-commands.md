# Plan: remove the commands

From VISION.md: Solus has no commands. Plain words only, plus buttons on cards. Telegram's /start is the one exception. The audit is issue #248, and the epic is #272. Stop, pause and resume are already plain and read before the model (tests/test_plain_pause_resume_stop.py).

1. **Give every control a plain path.** For each entry in agent.py COMMANDS, make sure a plain message reaches the same code. That's either the front model through a tool (tools.py) or a deterministic matcher in `_plain_command_inner`, for controls that must never be missed. Destructive ones (restore, update, unschedule) raise a card with a button. Pairing and setup become the first-run conversation (firstrun.py). Each one gets a test that drives app.handle with the plain words.
2. **Remove the duplicates:** /wyd, /history, /board, /ctx, /compress, /score, /style. Compression and context are automatic. /score and /prune-report move to the CLI.
3. **Turn off dispatch.** `_command` stops being reachable from chat. A message starting with "/" is read as plain text, so "/tasks" still gets the task list as words, except /start. Clear the Telegram command menu (setMyCommands with an empty list). /help becomes the plain answer to "what can you do?".
4. **Migrate the tests.** Tests that send "/x" through app.handle move to the plain words. Tests that call `_command` directly test internal handlers and may stay.
5. **Docs.** Update CAPABILITIES.md, the README, and any COMPARISON.md row that names a command.

Order: 1, then 2, then 3 and 4 together, then 5. Each PR keeps the suite at least as green as main.
