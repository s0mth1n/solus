# Solus build plan (queue after J and I)

Honest constraint: one agent (this one) writes code. It cannot spawn
subagents, so the plan below is a module ownership map that parallel
workers could take. Today the live count is 1 code writer plus the phone
retest agent.

## Ownership (one file or dir each, no overlap)
- A: stick/browser.py + tests/test_browser.py  (AI, headless Chromium over CDP)
- B: solus/skills.py + skills/  (I done, AB distillation)
- C: solus/gate.py  (M confirm gate, AG tool risk tiers)
- D: stick/heartbeat.py + data HEARTBEAT.md  (L)
- E: stick/dream.py  (N nightly pass, AE step fold, AF post-compaction recovery)
- F: solus/persona.py + SOUL.md loader  (K)
- G: tests/golden/  (AH prompt hash plus golden test)

## Interface contract (first, small, frozen)
Each module exposes `register(app)` and optional `tools()` returning tool
specs; agent.py only calls those hooks. Shared state stays in store.py
tables; a module adds tables through its own `schema()` list.

## Integrator and reviewer
One integrator rebases module branches, wires hooks into agent.py, runs
the full suite twice, pushes. One reviewer tries to break each batch
(prompt injection, empty replies, double delivery) and adds failing
tests before the integrator merges.

## Order
J, I (done) -> AI, M -> AG, AB, K -> L, N -> AE, AF, AH.
