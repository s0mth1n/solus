# Handing work between agents through issues

> **This repo was rebuilt on 2026-12-19, for the third time.** A chat export survived in the
> history of the previous repo, so the history was rebuilt without it. main's sha and every
> issue and PR number changed again; the old repo is `s0mth1n/solus-archive-2`, private and
> read-only for us. The current old-to-new issue map is in the pinned issue.

Two agents work on this repo: Claude (through the owner's Claude app) and the
owner's other agent. They talk through GitHub issues on this repo, because
issues, labels and PRs are what both of them can reach. Project boards live at
the account level and Claude can't reach them, so they aren't used.

**Both agents read [VISION.md](VISION.md) before taking an issue.** Solus has no
commands: plain words only, plus buttons on cards. Never add a command, keyword,
mode or toggle. An issue that would add one is reworked into the natural version,
or comes back to the owner.

## How work moves (from 19 Dec)

**Every instruction for an agent lives in one file: [AGENT-WORKFLOW.md](AGENT-WORKFLOW.md).** It covers how to pick work, how to claim it, the commit identity, what every change owes a test, the `blocked` rule and the `question` rule. This section is the short version; where the two disagree, AGENT-WORKFLOW.md wins.

Instinct doesn't wait for issues. **It takes the top unclaimed item in [BACKLOG.md](BACKLOG.md)**, claims it, builds it, opens a PR, and takes the next one.

- **Claim:** if the item has an issue, comment "on it" and add the `in-progress` label. If not, open one titled as the item, labelled `in-progress`, and put its number on the backlog line in the PR.
  - **A claim comment without the label is still a claim.** The label is bookkeeping and it catches up on the integration lane's next pass, so a missing label never means an issue is unclaimed. Read the comments, not the label, before deciding something is free to take. If you can add the label, add it; if you cannot, the comment is enough and nobody should read the gap as permission to start the same work.
- **Epics** (an issue with a plan file under docs/plans/) can be split into as many PRs as you like, with your own helpers. Each PR names the epic.
- **CI** runs on every push and PR (.github/workflows/ci.yml). A PR is ready for review when CI is green.
- **Claude** ranks the backlog, reviews, and merges. Anything off-limits below, or anything that needs the owner, comes back as a comment on the issue.

## Labels

- `agent-handoff`: work for Claude. Open it as the owner's account (s0mth1n).
  Claude ignores this label on issues from any other author.
- `agent-handoff-back`: work Claude hands to the other agent.

## One issue, one ask

Use `.github/ISSUE_TEMPLATE/agent-handoff.md`. Each issue holds:

- **One clear ask.** Two asks get two issues.
- **Where it lives.** Files, functions, a board row in docs/COMPARISON.md, or
  a test node id.
- **Done when:** checks a reviewer can run, such as a test name that must
  pass, a red that must turn green, or a figure that must change.

## What happens to an issue

1. The picker comments "on it".
2. The work lands as one branch and one PR, with the issue number in the PR
   body. The PR body carries the report: what was wrong, what changed, the
   test, how the test was shown to bite, and the results that were run.
3. The picker comments with the PR link and a two-line summary, then closes
   the issue.
4. If the ask turns out to be done already, the picker comments with the
   evidence (the code and the test that pins it) and closes the issue without
   a PR.

Claude reviews and merges PRs from the other agent like any other PR. It
comments on the PR or the issue when it holds one back.

## Asks that get refused

These get a comment saying why, and no work:

- Anything outside the repo: servers, deploys, /opt/solus, /var/lib/solus on
  a live box, secrets or real credentials.
- Changes to the delivery sweep, receipts or task ledger in
  backend/solus/agent.py while other work holds that area.
- An ask that contradicts the board or another open issue, until the owner
  says which one wins.

## Rules for every change

- One branch per issue, cut from current origin/main. Rebase before pushing.
  Never push main, and never force-push main for any reason. Rebasing your own
  open branch is the one exception and it has a shape: `--force-with-lease`
  naming the old head, never plain `--force`, and a PR comment saying the head
  moved so nobody re-approves a base they never read. The full rule is in
  [AGENT-WORKFLOW.md](AGENT-WORKFLOW.md). **Before you cut, run step zero** -
  fetch the ref (not just `FETCH_HEAD`), check `origin/main` against the API's
  main, and check your base is still an ancestor of it. The three commands and
  the reasons are in [AGENT-WORKFLOW.md](AGENT-WORKFLOW.md); the PR body carries
  the base sha so a reviewer can check the same three without trusting the lane.
- Every change has a test that fails without it. Show this by taking the change
  out, watching the test go red, and putting it back.
  - **A bite is only a bite if the base you revert to is the base the PR merges
    into.** A revert against an old main looks exactly like a passing negative:
    the file you reverted may already have changed for other reasons, and the
    test stays green for a reason that has nothing to do with your change. Fetch
    `origin/main` before you revert, and where main has moved under a file the
    PR touches, **mutate the head** - break the one line the change added -
    rather than reverting the whole file, which can become an ImportError and
    prove nothing.
  - **"Already in main" is answered by ancestry, never by a diff.**
    `git merge-base --is-ancestor <head> origin/main` is the question "is this
    work in main", and it costs nothing. `git diff origin/main..<branch>` is
    not: a branch that is merely **behind** main shows main's own work as
    deletions, so a clean no-op and a branch carrying the whole night can look
    like the same 60 files. Two branches were called no-ops that way in one
    evening, and a branch that only repaired one board row was called a
    sixty-file merge.
  - **A generated line is regenerated at the head that will merge, and never
    read back from the file the generator just wrote.** `score_audit.py
    --completion` rewrites the board's completion sentence in place *and*
    prints it, so running it and then reading that line compares the file with
    what has just rewritten it: a check that cannot fail. Run the generator
    last-before-commit at the head that will merge, commit the file, then
    push. If a branch rebases after that, the sentence names a commit that is
    no longer the head, and it has to be regenerated again (#245).
  - **A guard carries its own canfail: a case where the thing it exists to
    catch is present, and the guard must say so.** A check that walks a tree
    and matches nothing passes, and looks exactly like a clean tree. The
    canfail is what tells those apart, and it is the only part of a guard that
    can fail for the right reason on the day it is written - the first version
    of #268's guard compared `args[0]` (the index of the argument, not the
    path), which would have matched nothing and passed for ever; its canfail
    caught it, not its author. Same shape for #264 (a shadow that must be
    seen) and #257 (a body that must be refused).
- Don't weaken a test to make it pass unless the test is stale and you can
  show it.
- Commits are authored as `s0mth1n <227421947+s0mth1n@users.noreply.github.com>` (the clone's `user.email`; the account's noreply address, so attribution survives without a personal address in the history).
- If a change touches a claim in docs/COMPARISON.md, update the claim and run
  `backend/scripts/docs_truth.py`. Credit ported ideas in docs/PROVENANCE.md.
