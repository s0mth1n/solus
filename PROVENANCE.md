| Cross-session archive + one-line session summary on /new | NousResearch/hermes-agent | MIT | idea | FTS session search + LLM summaries; reimplemented in store.py/agent.py |
| Audit trail of every tool call, /audit command | zeroclaw-labs/zeroclaw | Apache-2.0 | idea | tool receipts; reimplemented in store.py/agent.py |
| Secret redaction on tool output and logs | sipeed/picoclaw | MIT | idea | sensitive-data filtering; original implementation in solus/redact.py |
| Same-provider transient retry with jitter before cooldown | NousResearch/hermes-agent | MIT | idea | client reliability; reimplemented in solus/llm.py |
| Watch-triggered actions: on fire, delegate the attached task | zeroclaw-labs/zeroclaw | Apache-2.0 | idea | event-triggered SOPs; reimplemented in agent.py/store.py/tools.py |
| Shell sandbox: launcher provenance, bwrap argv, canary probe | HKUDS/nanobot | MIT | code reused (adapted) | `nanobot/execution/sandbox.py`, `nanobot/security/sandbox_launcher.py`, `nanobot/agent/tools/sandbox_check.py`; ported to solus/sandbox.py and wired into solus/shellrun.py (launcher from os.defpath only, root-owned and not agent-writable, probe before the sandbox is believed) |
