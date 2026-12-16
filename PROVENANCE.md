| Cross-session archive + one-line session summary on /new | NousResearch/hermes-agent | MIT | idea | FTS session search + LLM summaries; reimplemented in store.py/agent.py |
| Audit trail of every tool call, /audit command | zeroclaw-labs/zeroclaw | Apache-2.0 | idea | tool receipts; reimplemented in store.py/agent.py |
| Secret redaction on tool output and logs | sipeed/picoclaw | MIT | idea | sensitive-data filtering; original implementation in solus/redact.py |
| Same-provider transient retry with jitter before cooldown | NousResearch/hermes-agent | MIT | idea | client reliability; reimplemented in solus/llm.py |
| Watch-triggered actions: on fire, delegate the attached task | zeroclaw-labs/zeroclaw | Apache-2.0 | idea | event-triggered SOPs; reimplemented in agent.py/store.py/tools.py |
| Accessibility-tree page state, click/type by node id, occlusion checks, event-based settle | browser-use/browser-use | MIT | code | browser_use/ax.py ported to Solus's own asyncio CDP client as solus/browser_ax.py: page probes, the state walk and the action lines are the source's; Playwright and the browser-harness daemon are not taken |
| Hidden-tab screenshot fallback (short first try, then activate the tab) | browser-use/browser-use | MIT | code | browser_use/repl/capture.py, in browser_ax.AxPage.screenshot |
