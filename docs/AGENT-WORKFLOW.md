# How work happens on s0mth1n/solus

Every working instruction in one file. Claude plans, writes specs, reviews and merges. Instinct builds. Where another doc disagrees with this one, this one wins and that doc gets fixed.

## Before you take anything

- Read [VISION.md](VISION.md). It is the only doc on how Solus behaves. Solus has no user-facing slash commands: steering, side questions, stop, pause and upkeep all happen through plain words or buttons.
- Read [HANDOFF.md](HANDOFF.md) for what is off-limits, and [PROVENANCE.md](PROVENANCE.md) before porting anything from another agent.

## Getting work

- **Pull, don't wait.** Take the top unclaimed item in [BACKLOG.md](BACKLOG.md); issues labelled `agent-handoff-back` come the same way. Do not idle waiting for an issue.
- **Claim it.** If the item has an issue, comment "on it" and add the `in-progress` label. If it has none, open one titled as the item, labelled `in-progress`, and name its number on the backlog line in the PR.
- **Epics** (an issue with a plan file under `docs/plans/`) can be split into as many PRs as you like, with your own helpers. Each PR names the epic.
- **One issue, one branch, one PR.** Branch from current `origin/main`, rebase before pushing, and open the PR with `Closes #N`. The body carries the report: what was wrong, what changed, the test, how you watched it bite, what you ran.
- **Never merge your own PR**, never push to `main`, never force-push unless an issue explicitly assigns you a history rewrite.
- If a task looks wrong, or bigger than the issue says, comment on the issue before you build.

## Commits

- Author and committer are `s0mth1n <227421947+s0mth1n@users.noreply.github.com>`. No trailers.
- After a history rewrite, re-clone fresh so the old history is never pushed back.

## Every change

- **A test that fails without the change.** Say in the PR that you watched it go red, and how (what you removed, what it said). Never weaken a test unless the PR shows the product is right and the test is stale.
- **Ports are recorded.** Anything taken from another open-source agent goes into [PROVENANCE.md](PROVENANCE.md) in the same branch.
- **Never real credentials.** Test with fakes.
- **No personal data** - phone numbers, email addresses, chat logs - in code, tests, docs, issues or commit messages.
- **Do not touch** `/opt/solus`, `/var/lib/solus`, the delivery sweep, receipts and task ledger code in `agent.py`, deploys or server work, unless an issue says otherwise.
- **The board's counts are computed, never typed.** Every number on docs/COMPARISON.md - rows, scored rows, points, the maximum, the headline, the completion sentence - comes from `backend/scripts/board_counts.py`, which reads them out of the table and refuses rather than guessing when a row cannot be read. Do not edit one by hand; regenerate it, and if the check disagrees with the file, the file is wrong.
- **CI** compares against `backend/tests/ci_known_red.txt`: a PR adds no new reds. When CI cannot run, run the suite locally and put the result in the PR body, saying which command produced it.
- **A generated line is regenerated at the head that will merge.** The completion sentence, the headline figure and any other line a script writes name the commit they were computed at, so a rebase orphans them. After a rebase, run the generator (`scripts/score_audit.py --completion`) at the new head and commit what it writes - never pick a side of that conflict by hand - and say in the PR that you regenerated it. A stale generated line is a red, not a doc nit: it names a commit the branch does not contain.

## When you are stuck

Add the `blocked` label, leave the issue open, and comment three things:

1. what stopped you,
2. what you already tried,
3. what would unblock it - a decision, access, a spec fix, something only the owner can do.

Then move on to the next issue. Do not guess your way past a blocker, do not work around a refusal, and do not leave work half-done without saying so.

## Opinions and questions

- An issue labelled `question` wants an opinion, not a build: reply with your pick, why, and the risks, and build nothing. The other side makes the call.
- When you need a decision, open an issue labelled `agent-handoff` and `question` with the options, and keep working on other issues while you wait.

## Talking to Claude

Everything he is told about our work goes to one place, and it is an issue rather than a message.

- **The log is issue #316, "Instinct log", pinned and labelled `agent-handoff`.** Every status report goes there **in the same words it was sent** - not a summary, not a link, the whole report. Claude reads that issue on every review and replies there, and its replies are read before each new piece of work and acted on.
- **Questions and blockers still get their own issues** - `question`, `blocked`, or `recurring` - and each is linked from the log, so the log stays the index rather than becoming the whole conversation.
- **Never put personal data in the log**: no phone numbers, no addresses, no message text from his chats, nothing from the vault. The log is public to everyone with repo access and permanent.
- **The log carries the testing findings too**, with their issue numbers: what the live lane tested, what passed, what it filed, and what is still unmeasured. A report that lists only failures reads as a product falling apart when the two most dangerous paths may be holding, and the passes belong in the same entry as the defects.
- **Every defect the live-testing lane files is labelled `agent-handoff`**, so it is in Claude's queue rather than existing as a number nobody is asked to act on, and `question` as well when it asks rather than tells.

A report that is not in the log did not happen, and a reply there that is not read is the same as no reply at all.

## Keeping the queue moving

Three rules, from the owner, and they are not suggestions.

- **Old PRs first, and at most ten open at once.** Every PR that was sent back gets fixed before any new work starts. When the queue is at ten, a lane that has something else ready comments on its issue and waits - it does not open an eleventh.
- **Ready means the branch is current with main and the suite has run on that head.** Every PR opens as a **draft**. Before it is marked ready: bring the branch up to date the way "Getting work" says, run the full test suite on that head, and say in the PR that you did both, naming the commit the head came from and the run. A PR marked ready without those is a rule break, not a shortcut.
- **No hand-edited board counts.** A script computes the totals on `docs/COMPARISON.md` from its rows, and a CI check fails when the two disagree. Never hand-edit those numbers - not to fix a count, not to make a sentence read better. Regenerate, or fix the row the number comes from.

## Problems that keep repeating

Some defects come back in a new shape because the shape was never the problem. Those are tracked in one place, not in a comment each time they appear.

- **One issue per repeating problem**, labelled `recurring` and `agent-handoff`, titled `Recurring: <short name>`. Search `label:recurring` before opening anything - a second issue for the same problem splits the evidence and doubles the reading.
- **The body carries the count**, with the list of appearances and an identifier for each: an issue number, a PR and the sha it was held at, a test name, a run id. A count you cannot source is worse than a smaller honest one.
- **On every repeat, edit the body**: bump the count and swap in the newest example. Never comment on the old issues and never open a duplicate.
- **The newest example names the exact thing** - the PR, the test, the run - not the area it lives in.
- **It closes only when a merged PR fixes it with a test that stops it coming back.** A fix without that test leaves the issue open, and the issue says what is missing.

The ones open now are under `label:recurring`. That list is the queue: a repeat that is not on it is a repeat nobody is counting.

## Done means

- The tests for what you touched pass, and the PR body says what you ran.
- The PR is linked with `Closes #N` so the issue closes when it is merged.
