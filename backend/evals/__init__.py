"""Gate regression suite for Stick: end-to-end scenarios that pin the
safety gates (approvals, risk tiers, import checks, pairing). It is not a
model eval and gives no quality number.

Run everything with one command from the repo root:

    python3 -m evals              # table of PASS / FAIL / SKIP, exit 1 on any FAIL
    python3 -m evals --only chat  # scenarios whose name contains "chat"
    python3 -m evals --json out.json
    python3 -m evals --strict     # a SKIP also fails (CI)

Each scenario drives the real app (agent loop, tools, store, HTTP app API)
against a scripted fake model provider and a fake phone. Nothing leaves the
machine. A scenario that needs a module this branch does not have is SKIP,
with the reason, never a silent pass."""
