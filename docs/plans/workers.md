# Plan: the four worker rules (epic #271)

From the owner's design (VISION.md, Delegation). This is a plan, not a spec: split it into PRs as you see fit, one rule per PR at most.

1. **The front turn answers and delegates, and never does a slow thing itself.** Find every tool the front can call (tools.py toolset groups, `_front_tool` in agent.py) and its worst-case time. Anything that can exceed the front cap moves to the worker, or runs on the front with a hard cap and a hand-off. Test: a fake slow tool on the front lane makes the test fail.
2. **One worker per job, in its own folder.** Give each task a workspace folder under the work root (shellrun.workspace_root), named by task id. The worker's shell, file writes and downloads resolve there. Remove the folder when the job's result has been delivered, keeping deliverables. Test: two concurrent jobs write `out/report.txt`, and each reads back its own.
3. **The worker reports back once, when it is done, and the chat says nothing in between.** Remove or silence mid-job progress lines (the progress receipt, elapsed-time lines). Keep only approval cards and blocking questions (the owner agreed to that exception on 19 Dec). Test: a job that runs past every progress tick sends exactly one message.
4. **A message that arrives mid-job redirects the worker instead of starting a second one.** Single messages already work. The burst path is #262. After that lands, add the case of two running jobs: the steer goes to the matching one, or one question asks which.

**Stop:** a result that lands after a stop is dropped, never delivered (test with a worker that finishes just after stop_all).

**Parallel:** one line at the start naming the jobs in plain words, then silence until each reports.

**Off-limits:** if any of this needs a change inside the delivery sweep, receipts or task ledger in agent.py, stop and comment on the epic. The owner's yes is needed there.
