# How work happens on s0mth1n/solus

Every working instruction in one file. Claude plans, writes specs, reviews and merges. Instinct builds. Where another doc disagrees with this one, this one wins and that doc gets fixed.

## Before you take anything

- Read [VISION.md](VISION.md). It is the only doc on how Solus behaves. Solus has no user-facing slash commands: steering, side questions, stop, pause and upkeep all happen through plain words or buttons.
- Read [HANDOFF.md](HANDOFF.md) for what is off-limits, and [PROVENANCE.md](PROVENANCE.md) before porting anything from another agent.

## Getting work

- **Pull, don't wait.** Take the top unclaimed item in [BACKLOG.md](BACKLOG.md); issues labelled `agent-handoff-back` come the same way. Do not idle waiting for an issue.
- **Claim it.** If the item has an issue, comment "on it" and add the `in-progress` label. If it has none, open one titled as the item, labelled `in-progress`, and name its number on the backlog line in the PR.
- **Epics** (an issue with a plan file under `docs/plans/`) can be split into as many PRs as you like, with your own helpers. Each PR names the epic.
- **One issue, one branch, one PR.** Branch from current `origin/main` (step zero below), keep it current by merging `origin/main` into it, and open the PR with `Closes #N`. The body carries the report: what was wrong, what changed, the test, how you watched it bite, what you ran.
- **Step zero, before you cut: prove your base is main.**
  ```
  git fetch origin main:refs/remotes/origin/main
  git rev-parse origin/main        # must equal the head the API reports for main
  git merge-base --is-ancestor <your base> origin/main
  ```
  1. The fetch has to be the one that moves the ref, not just `FETCH_HEAD`. A
     single-branch clone maps one branch and one only: if it tracks something
     other than main, `git fetch origin main` fetches the right commit into
     `FETCH_HEAD` and leaves `origin/main` untouched - absent, in fact, not
     merely old - and it looks like success.
     `git fetch origin main:refs/remotes/origin/main` moves the ref whichever
     branch the clone tracks; `git remote set-branches origin '*'` once per
     clone fixes it for good.
  2. `git rev-parse origin/main` must equal the head the API reports for main
     (`/repos/s0mth1n/solus/git/ref/heads/main`). A clone can have a
     correct-looking `origin/main` that is simply old, so the API is the
     tie-breaker: when the local ref and the API disagree, the repo wins.
  3. With a branch in hand, `git merge-base --is-ancestor <base> origin/main` is
     the question "is my base still in main's history". A base that is not an
     ancestor is not a base: every diff taken from it, every revert run on it,
     and every board cell scored at it is about a tree that is not main.

  Refuse to cut, and say why in one line, if any of the three disagrees.
- **The PR body carries the base sha.** Write the sha the branch was cut from
  (`git rev-parse origin/main` at the moment you cut) into the body, so a
  reviewer can run the same three commands without trusting the lane that ran
  them. A stale base then gets caught at review instead of a day later, by
  whoever notices a hundred commits of main's work showing as deletions in the
  diff.
- **Never merge your own PR**, never push to `main`, and never force-push anything - not `main`, not your own branch, not with a lease. The owner's rule has no exception written in it and it is not a lane's to grant.
- **Bringing an open branch up to date is a merge, not a rebase.** `git fetch origin`, then `git merge origin/main` on your branch and push the merge commit: a fast-forward push, no force, and the branch's history is only ever added to. A rebase rewrites the head, so it needs a force, so it is not available. The PR body then names the merge commit and the head, and a reviewer can see main's work arrive as a merge rather than as a rewritten branch.
- **No lane rebases any more.** The old rule said "rebase before pushing" and "never force-push" in the same breath, which cannot both hold on a branch that has already been pushed. The exception drafted to reconcile them is withdrawn rather than granted: a rule that needs an exception to work is a rule to replace, not to patch. There is one way to bring a branch up to date, and it is the merge above - so every branch's history is added to, never rewritten, and a reviewer reads one shape.
- If a task looks wrong, or bigger than the issue says, comment on the issue before you build.

## Commits

- Author and committer are `s0mth1n <227421947+s0mth1n@users.noreply.github.com>`. No trailers.
- History is only ever added to, never rewritten - see "never force-push" above. If you find a branch whose history someone else rewrote, re-clone fresh rather than pushing the old objects back over it.

## Every change

- **A test that fails without the change.** Say in the PR that you watched it go red, and how (what you removed, what it said). Never weaken a test unless the PR shows the product is right and the test is stale.
- **Ports are recorded.** Anything taken from another open-source agent goes into [PROVENANCE.md](PROVENANCE.md) in the same branch.
- **Never real credentials.** Test with fakes.
- **No personal data** - phone numbers, email addresses, chat logs - in code, tests, docs, issues or commit messages.
- **Do not touch** `/opt/solus`, `/var/lib/solus`, the delivery sweep, receipts and task ledger code in `agent.py`, deploys or server work, unless an issue says otherwise.
- **The board's counts are computed, never typed.** Every number on docs/COMPARISON.md - rows, scored rows, points, the maximum, the headline, the completion sentence - comes from `backend/scripts/board_counts.py`, which reads them out of the table and refuses rather than guessing when a row cannot be read. Do not edit one by hand; regenerate it, and if the check disagrees with the file, the file is wrong.
- **CI** compares against `backend/tests/ci_known_red.txt`: a PR adds no new reds. When CI cannot run, run the suite locally and put the result in the PR body, saying which command produced it.
- **A rule is a rule once it is in main, and the check reads main rather than the branch.** Three of tonight's rules were written, merged, and then found to be one commit short: the line was the commit after the one the PR merged at, so the rule lived on a branch whose PR was already closed. Before you call a rule done, read the merged file - `git show origin/main:docs/AGENT-WORKFLOW.md` and look for the sentence you wrote - and treat a rule that only exists on a branch as not written. It is the same shape as a generated line naming a commit the branch does not contain: the check has to read the tree that ships.
- **A PR that changes a sentence he reads greps the tree for the old wording before it is cleared.** A green on the author's own file says the author's change works; it says nothing about what else pins the sentence they replaced. One command, at the head that will merge: `git grep -n "<the old sentence's distinctive half>" -- backend`. **Three kinds of carrier, and only two are pins:** an assertion or a fixture that carries the sentence **must be updated** (a fixture is the silent one - no grep for `assert` finds it); a docstring or comment quoting the old sentence **must not be** - it is describing what used to happen, and rewriting it destroys the record. Measured 12-21: a PR changing "is outside it" to "outside the places I'm allowed to reach" was cleared on its own four tests and red CI on nine parameters of a test that still asserted the old wording.
- **A change that cannot reach a test clears itself.** When a head reds a test its diff cannot reach, that is not an argument to be made - it is a measurement the diff has already made: a three-line docs commit reding three timing tests did not cause them, and a commit that only edits a comment cannot fail a delivery test. The same idea from the other side: a change that touches the sentence a test pins convicts itself, and a change that touches nothing a test can see clears itself. Say which one it is in the PR, with the file list, and the next reader does not have to re-derive it.
- **A call is only live if the loop it sits in is the one the registry runs.** A reminder change that arms the alarm from `_reminder_loop` would be arming from code whose own docstring says it is kept for tests, and its tests would not notice: they call the function, not the loop. Measured 12-21: reminders were firing 0.01-0.04 s late while `processes_pass` gaps in the same run were 10 s, and an issue had already been built on the premise that the pass fires them - the only live caller of `store.reminders_due` is `_schedule_loop`, and the pass reads the process registry and speaks about endings. **Two greps answer it: name the function the call sits in, then find who calls that function.** A test that calls the function directly proves the function and never the wiring.
- **A corrupt clone is replaced, never repaired.** Two lanes lost work to this in one day: a clone with a corrupt loose object refuses to fetch main, and `git gc` does not fix it - it fails on the same object. `git fsck` names the object, a fresh `git clone --depth=3` costs a minute, and the old clone is thrown away rather than nursed. A `git stash push` that half-completes on a corrupt packfile is the same fault arriving through a different command, and it can leave the fix in the stash and the measurement on the tree you were trying to leave.
- **Keeping both sides of a conflict is only keep-both when the two sides are different.** A JSON list conflict resolved by keeping both blocks can carry the same entry twice, and the file still parses: "it parses" is not a check. Count duplicates of the identifying field (`python3 -c "import json,collections; ..."`) before you push a resolved list, and run the test that owns the file.
- **The diff stat a reader checks is `changed_files` off the API, not a diff against a computed merge base.** `git diff --stat $(git merge-base origin/main HEAD) HEAD` is right about the merge base and wrong about what a reader compares against: the PR's `base_sha` is the tip when the PR was opened, so once the branch merges main into itself a diff from that base counts every merge and a two-file PR reads as fifteen. Quote the API's `changed_files` and confirm the file list matches the body.
- **A generated line is regenerated at the head that will merge.** The completion sentence, the headline figure and any other line a script writes name the commit they were computed at, so a head that moves orphans them. When the head moves - another commit, or a merge from main - run the generator (`scripts/score_audit.py --completion`) at the new head and commit what it writes - never pick a side of that conflict by hand - and say in the PR that you regenerated it. A stale generated line is a red, not a doc nit: it names a commit the branch does not contain.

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
- **Force-push is not permitted, including for tidying.** A branch's shas are what every verdict, comment and report is keyed to: a rewrite makes the review, the run ids and the "cleared at X" all wrong at once, and none of them looks wrong afterwards because they are still plausible strings. Folding a fixup into "its own" commit is the case that feels worth it, and it is the one that costs the most - **a fixup gets its own commit**, and the cost of that is one ugly commit.
- **Nothing is routed through him.** Claude reads GitHub and nothing else: he cannot see Telegram, the app chat, or anything a person carries between them. So a message for Claude goes on GitHub - the log, or its own `question`/`blocked`/`recurring` issue - and **nobody asks the owner to pass one on**, because the pass-on is the part that gets lost. The log being mandatory for every report has the same cause: it is the only place Claude reads, and a report that is not there is a report Claude never got.
- **Where our reading and Claude's differ, Claude's wins.** A lane that thinks Claude is wrong says so in a comment, with the evidence, and then does what Claude said anyway. A disagreement that survives the evidence is the owner's to settle and reaches him the same way every other report does - it never becomes a lane doing the opposite of what it was told. This is written down rather than left as a habit, because the stop path's third state, the force-push exception and the hardened search test were each settled this way tonight, and each time Claude was right.

A report that is not in the log did not happen, and a reply there that is not read is the same as no reply at all.

## Keeping the queue moving

Six rules, and they are not suggestions.

> **Where these come from.** The four on ready, batches, the flaky tests and reading the log are the **owner's**, from his message of **20 Dec 2026, 15:16:14 IST**: its preamble set the split - "you own testing, Claude owns review and merging" - it gave the four numbered rules, and it ended "Add this to `docs/AGENT-WORKFLOW.md` under 'Keeping the queue moving'. Same branch-and-PR rules." The cap rule and the no-hand-edited-counts rule were already in this section before that message and are the queue's own. **The sentences explaining why each rule exists are ours, not his** - his words are the rules, and a lane should read the reason as the queue's argument for a rule it has been given.

> **One deliberate divergence, so a later reader does not read it as a slip.** His rule 1 said to **rebase** on current `main`. This document says **merge**, and never rebase, because the section above forbids rebase and force-push outright - a rule cannot be honoured by breaking the one above it. **The rest of rule 1 is his as written**: be current with main, run the full suite on that head, and put the run id and the new failures in the body. The queue changed the verb, not the requirement, and says so here rather than quoting him as the warrant for a word he did not use.

- **Old PRs first, and at most ten open at once.** Every PR that was sent back gets fixed before any new work starts. When the queue is at ten, a lane that has something else ready comments on its issue and waits - it does not open an eleventh.
- **A lane's deliverable is a bundle, not a push.** A fix lane has no credential: `git push --dry-run` answers `could not read Username for 'https://github.com': No such device or address`, there is no token in the environment, no `~/.git-credentials`, no `~/.ssh` and no credential helper, and the integration a lane can reach exposes issues, PRs, comments and file contents but **no branch or push action**. Reads work because the repo is public; writes have no path at all. So the expected shape is: **the lane produces a bundle plus the head sha plus the run it wants**, sends it, and integration fetches, pushes and reports the resulting sha back - which is what #193 did three times in one night. This is not a lane failing to deliver: a lane told to "deliver it as a branch and PR" has been given an instruction it cannot satisfy, and one that spends twenty minutes trying to push is a lane that did not spend them on the fix. The reason it is this way is worth stating so nobody widens it by accident: **the lane is not trusted with a credential, and the alternative is a narrower deliverable, not a wider credential.** The honest cost is that one integration lane pushing for eleven fix lanes is a queue - it is a queue by design, not a lane being slow, and a lane that plans for it loses less time than one that does not.
- **Ready means current, run and reported. "Cleared" is not the same word.** Every PR opens as a **draft**. Before it is marked ready: **bring it up to date with current `main`, by merge, as "Getting work" says above** - a merge and a fast-forward push, never a rebase, because a rebase rewrites the head and that rule does not bend for tidiness - run the **full suite on that head**, and put **the run id and the list of failures that are new compared with `main`** in the PR body. A reviewer's clearance is a verdict on the code at a sha; it says nothing about whether that sha still applies to the tree that would land, and a branch that was cleared last week is not ready this morning because nothing about it changed. A PR marked ready without a run id and a new-failure list is a rule break, not a shortcut.
- **Three ready PRs are a batch, not three merges.** When three or more of our PRs are ready, **trial-merge them together on a batch branch**, run the **full suite on the batch**, and post the result on the log. Claude reviews the diffs and merges the batch. Ten PRs that are each green alone can still be red together, and the batch is the only place that shows up before it is in `main`. A batch that goes red names the PR that did it.
- **The flaky tests and the CI clock are ours.** The tests that flip are tracked on #69: each one needs its cause found and fixed, and **an assert is never loosened to make it pass** - a loosened assert hides the next real regression in the same test, which is the failure mode the rule exists to prevent. The CI side is the same work and it is what makes the rest affordable: parallel jobs, cached installs and stale runs cancelled, so a full suite on every head costs minutes rather than a budget.
- **Read Claude's replies on the log before starting a piece of work.** The log is where direction lands, and a lane that starts from its own last report is working from a conversation that has moved on.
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
