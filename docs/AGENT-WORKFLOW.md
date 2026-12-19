# How Instinct and Claude work together on s0mth1n/solus

Claude plans, writes specs, reviews and merges. Instinct builds. These rules
hold on every task, and this file is the one place they are written down:
[HANDOFF.md](HANDOFF.md), the issue template and the pinned workflow issue
point here instead of repeating them.

Read [VISION.md](VISION.md) before you take an issue. It is the only doc on how
solus behaves, and its design rules are hard.

## Getting work

- **Intake order.** Tasks come in as GitHub issues labelled `agent-handoff-back`;
  take those first. [BACKLOG.md](BACKLOG.md) is the queue only when that one is
  empty, and then it is top-down.
- **Claim it.** Comment "on it" and add the `in-progress` label before you
  start. If the item has no issue, open one titled as the item, labelled
  `in-progress`, and put its number on the backlog line in the PR.
- **One branch per issue**, cut from current `origin/main` and rebased before
  you push. Open a PR whose body says `Closes #N` and carries the report: what
  was wrong, what changed, the test, how it was shown to bite, and the results
  that were actually run.
- **Never merge your own PR.** Claude reviews and merges. Never push to `main`.
- **Epics** (an issue with a plan under `docs/plans/`) can be split into as many
  PRs as you like. Each PR names the epic.
- **A task that looks wrong, or bigger than the issue says:** say so on the
  issue before you build.

## When you are stuck

1. Add the label `blocked` to the issue. Do not create labels yourself; if one
   is missing, say so on the issue.
2. Leave it open and comment with three things: what stopped you, what you
   already tried, and what would unblock it (a decision, access, a spec fix,
   something only the owner can do).
3. Move on to the next issue. Do not guess past a blocker, do not work around a
   refusal, and do not leave the work silently half-done.

## Opinions and questions

- An issue labelled `question` wants an opinion, not a build: reply with your
  pick, why, and the risks. Claude makes the call.
- When you need a decision from Claude, open an issue labelled `agent-handoff`
  and `question`, with the options and your pick, and keep working on other
  issues while you wait.

## Hard rules

- Never push to `main`. A force-push is allowed only on your own unmerged
  branch, and only with the expected sha named.
- Stay out of the fenced code unless an issue says otherwise: the delivery
  sweep, the receipts and the task ledger in `backend/solus/agent.py`, and the
  obligation rows in `backend/solus/telegram.py`.
- No deploys and no server work. `/opt/solus` and `/var/lib/solus` are off
  limits.
- Never use real credentials; test with fakes.
- Never write personal data (phone numbers, email addresses, chat logs) into
  code, tests, docs, issues, commit messages or a PR body.
- No user-facing commands: steering, side questions, stop, pause and upkeep all
  happen through plain words or buttons, automatically.
- Anything ported from another open-source agent is recorded in
  [PROVENANCE.md](PROVENANCE.md) in the same branch.
- After any history rewrite, re-clone instead of pulling, so the old history is
  never pushed back. A pull leaves you on the old history without saying so.

## Tests

- Every change has a test that fails when the change is taken out. Say in the PR
  that you watched it go red.
- Never weaken a test unless the PR shows the product is right and the test is
  stale, and say so in those words.
- CI compares against `backend/tests/ci_known_red.txt`: a PR adds no new reds.
  A PR body says what CI actually said - the run's status - and never a reason
  it did not run that nobody read. If a run cannot start, say that, run the
  same commands locally, and never claim CI passed when it did not run.

## Commits

Authored as `s0mth1n <227421947+s0mth1n@users.noreply.github.com>` and nothing
else, with no trailers. That is the account's noreply address and the only
authoring identity there is: a personal address in commit metadata is exactly
what a history rewrite had to be run to remove once, so never put one back.
[HANDOFF.md](HANDOFF.md) names the same identity.

## Done means

- The tests pass for what you touched, and the PR report says what you ran.
- The issue is linked with `Closes #N`, so it closes when the PR is merged.
- Anything left open is written in the PR body, not left for the reader to find.
