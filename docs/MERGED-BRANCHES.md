# Branches on main, and what is still waiting

Read this before starting a row. A branch that is accepted but not merged is
not on main, and a lane that works from the branch list alone will build the
same row twice.

Every line here is a branch that was gated (tests at its tip, plus the docs
checker on the merged tree) and then landed on `main`. The head named is the
branch head that went in; the merge commit is on `main`.

## Landed

| Branch | Head | What it closed |
| --- | --- | --- |
| stick/lift-voice, lift-shell, lift-browser, lift-secrets, lift-mail | merged in the behaviour set | the five "lift" rows: voice, shell, browser, secrets, mail |
| stick/gateway | be45c53 | provider gateway and key pool, optional and off by default |
| stick/provider-breadth | bc44c82 | free provider breadth |
| stick/memory-recall, deploy-ready, burst-redirect, web-research | merged in the behaviour set | recall, deploy, burst redirect, web research |
| stick/ask-first | 2a43353 | the ask-first referent |
| stick/gate-audit | 3971dca | the gate audit |
| stick/drive-docs | 2301067 | drive and docs wiring, Google error mapping |
| stick/voice-replies, file-delivery, ops, vision, security-breadth | merged in the behaviour set | voice replies, file delivery, ops, vision, security breadth |
| stick/true-claims | 5ba1cd0 | the claims that were not true |
| stick/never-silent | d405333 | the never-silent contract |
| stick/code-exec, burst-opener, front-budget, behaviour-suite | merged in the behaviour set | code exec, burst opener, the front budget, the behaviour suite |
| stick/docs-truth | e55fbac | the docs checker and its markers |
| stick/gate-hang | 7d4afa1 | the empty-reply test no longer sits through four provider backoffs |
| stick/gap-branches | ef6e536 | docs/GAP-LIST.md, the score audit, the scoreline tool, the code exchange, the Google consent path |
| stick/docs-gate | 19b1967 | the escaped-pipe marker bug: 54 claims backed, 0 failed |
| stick/code-chain-1 | 16ec882 | the shell lane on main |
| stick/code-chain-2 | e55e2cd | editing a file; the missing-runner case is faked, not assumed |
| stick/code-chain-3 | 5d5b612 | reviewing a change and the repo's hygiene |
| stick/code-chain-4 | a057c2e | the repo's own rules checked against its code |
| stick/test-approval-label | beb2da5 | the approval card names what the action does, not the risk table's word |
| stick/test-order | 13d464d | the order dependence in test_command_history |
| stick/code-chain-6 | 3ab3d07 | the docs gate cannot be missing from main |
| stick/review-qualified-claims | 507fb42 | a review claim says how qualified it is |
| stick/sheet-create | 44407e8 | create a Sheet and upload to Drive (stubbed against Google) |
| stick/sheets-read-update | 0cf7b33 | read a range and update cells (stubbed against Google) |
| stick/front-trim | 915a1c6 | the front block back under the pin at 4887 bytes |
| stick/day-fact-determiner | d6cd4a2 | a day fact keeps the determiner he used |
| stick/day-fact-real-path | 5a9b5a1 | the guard and the repair on the path a real message takes |
| stick/back-online | ec855d0 | the boot notice the VPS was running without |
| stick/day-fact-secret | a4a7ace | a card number in a day statement is never stored (also brings corr-tail and time-only) |

## Gated, waiting on one thing

| Branch | Head | Waiting on |
| --- | --- | --- |
| stick/ctl-update | eee522f | docs/COMPARISON.md row_101 still says `/update` is missing; the claims lane is re-scoring it. Installer rows and the upgrade rehearsal are already proven. |
| stick/expense-report, stick/receipt-again | 0ad0faf, e521d26 | the vision lane's live sheet off the gated head |

## Accepted, not gated yet

| Branch | Head |
| --- | --- |
| stick/chat-id-per-allowed-id (patch) | /downloads/chat-id-per-allowed-id-cf0d0da0.patch |
| stick/gap-dogfood-rows | 91564fd |
| stick/gap-premanifest | 7932886 |
| stick/gap-closed | 9406a26 |
| stick/release-gaps | 01776c0 |
| stick/answered-run-no-state-word | a3ded37 |
| stick/retry-command | 43a434b |
| stick/compress-command | ff2350b |
| stick/parity-runner | ee88ba4 |
| stick/people-due | a059dc1 |
| stick/operator-token | 9fb7736 |
| stick/reach-target | 81aafb7 |
| stick/setup-code-hygiene | b1b847e |
| stick/prompt-cache | 51dd743 |
| stick/kanban-board | 0103ab4 |
| stick/test-wait-flake | 70a716c |
| stick/security chain | guard-model 49f5840, guard-tiers bddf173, guard-doc 2ad7c8d, redaction-formats 75b38e1, shell-parse-policy 7f46551, 70a7ac4, egress-identifiers 01dfb95 |
| stick/code-chain-7, -8 | 2e01d3e, 136d18d |

## Dropped, do not re-gate

- stick/goal-command (faf1e3e): `/goal` is already queued as stick/compress-command ff2350b.
- stick/never-silent-fixes (fab1b20): superseded; it re-adds a synthesized "researching" line.
- stick/failure-true (370b0bf): not test-only, and it drops the receipt close on success.
- stick/ack-once (e7d8047): held until the wedging test in test_dg3_fixes.py is fixed.
