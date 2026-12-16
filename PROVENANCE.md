| Cross-session archive + one-line session summary on /new | NousResearch/hermes-agent | MIT | idea | FTS session search + LLM summaries; reimplemented in store.py/agent.py |
| Audit trail of every tool call, /audit command | zeroclaw-labs/zeroclaw | Apache-2.0 | idea | tool receipts; reimplemented in store.py/agent.py |
| Secret redaction on tool output and logs | sipeed/picoclaw | MIT | idea | sensitive-data filtering; original implementation in solus/redact.py |
| Same-provider transient retry with jitter before cooldown | NousResearch/hermes-agent | MIT | idea | client reliability; reimplemented in solus/llm.py |
| Watch-triggered actions: on fire, delegate the attached task | zeroclaw-labs/zeroclaw | Apache-2.0 | idea | event-triggered SOPs; reimplemented in agent.py/store.py/tools.py |
| Voice-note transcription: provider registry, retry policy, mime/format table, upload caps | HKUDS/nanobot | MIT | code reused (adapted) | `nanobot/audio/transcription.py`, `nanobot/audio/transcription_registry.py`, `nanobot/providers/transcription.py`; ported to solus/asr.py (Groq free whisper-large-v3 default, 3 retries on 408/429/5xx, 1/2/4s backoff) |
