# Solus directives from the owner, 2026-12-08
- status: current
- last verified: 2026-12-08
- date: 2026-12-08
- purpose: Record the owner's product direction and standing engineering rules for Solus, based on his WhatsApp messages this morning.
- source: Owner's WhatsApp conversation with Instinct, 2026-12-08 09:36–10:18 IST; message IDs listed below. This note records the directives, not a claim that each capability is already implemented or tested.

## Product bar: build, run, test, improve

Solus should become as capable and useful as Instinct. The target is capability parity across chat and memory, background workers, research, reminders, notes and files, history import, and steering work already in progress. Treat this as the north star, not a claim that the current implementation already matches it.

For backend work, run Solus in the development sandbox and test the real behavior there rather than stopping at research or code inspection. Keep iterating: test each change, probe edge cases, and cover everything specified in `solus/DESIGN.md`, including long-chat memory over hundreds of messages. Research, edge-test, and improve until no better change is apparent, then implement the best-supported outcome. Continue making decisions and saving them to Notes as they land.

The user specifically shifted work away from phone control and toward other Solus features, including long-chat optimization and memory; phone control is paused unless he resumes it.

## Conversation handling and live steering

Use the user's real work conversations with Instinct as the reference for his actual interaction pattern. He often sends one thought as several short messages; switches between projects; adds important facts mid-thread; returns to facts days later; and corrects himself or the direction partway through a message chain.

Solus should combine fragments that belong to one thought into a single understood fact or instruction, answer the whole thought coherently, and keep project context distinct despite interleaving. When a user correction or new steering changes active work, pass the latest direction to running workers and redirect them, rather than letting them continue against a stale interpretation. The current conversation is a concrete example of these fragmented, interleaved instructions.

For reference, the user explicitly permitted using the whole WhatsApp conversation with Instinct from its beginning as behavioral reference (10:18 IST). This directive concerns using it as reference; it does not itself specify importing or disclosing that transcript to another service.

## WhatsApp history import

Solus should be able to ingest a complete WhatsApp chat-history export into its memory, so a user can bring an existing conversation archive into the agent. Treat the export as a source archive for memory and retrieval, with enough structure to preserve who said what and when. The user compared this with Instinct being able to pull the whole conversation history. Design and test this as a first-class history-import capability, separate from the live-conversation behavior above.

## Configuration and capacity rules

Everything should be configurable. Do not impose arbitrary default caps on worker concurrency or other tunable capacity. Do not assume a provider or API key has a particular requests-per-minute allowance; determine and handle the actual provider constraints rather than inventing a generic RPM. Limits that a provider or device truly enforces still need to be handled, but must not be presented as guessed defaults. The user restated this as a standing rule today; related worker-cap and learned-provider-pacing changes had already landed earlier in the day's work and should be retained as context, not treated as new implementation from this note.

## Source messages

WhatsApp, 2026-12-08, IST, owner handle REDACTED:

- 09:36–09:40: `wamid.HBgMREDACTEDFQIAEhgWM0VCMDI2M0EzOEMyMDgxNEMxNUJCMwA=` (“save this in notes”); `wamid.HBgMREDACTEDFQIAEhgWM0VCMDU2M0FBODgwMEI0QzlFQjc4QgA=` (save how Solus will be); `wamid.HBgMREDACTEDFQIAEhgWM0VCMDY2NzlDMDQ5NTcxRkY1ODdEMQA=` (fully from research); `wamid.HBgMREDACTEDFQIAEhgWM0VCMDQ4RDY4QzFGRUJDMzM1QjBFRQA=` (save from the start, whole backend); `wamid.HBgMREDACTEDFQIAEhgWM0VCMEVGREYwOEZBNUFDMjE3MjJCOQA=` (how it behaves); `wamid.HBgMREDACTEDFQIAEhgWM0VCMEM4QjQyMjZCNTI2QkNGMDMwOAA=` (what it has); `wamid.HBgMREDACTEDFQIAEhgWM0VCMEQ4QzYzNDIzNTgyMTMwRkRBQQA=` (how it works); `wamid.HBgMREDACTEDFQIAEhgWM0VCMDM5MkNDNEEzQjdDNTFEMEY2NAA=` (organize it properly); `wamid.HBgMREDACTEDFQIAEhgWM0VCMDMzN0ZCMjFBNUUwRERGMDQwRAA=` (keep researching and improving); `wamid.HBgMREDACTEDFQIAEhgWM0VCMDFEM0YwQUJCRTlBNzQ1OUU0MgA=` (edge-test everything); `wamid.HBgMREDACTEDFQIAEhgWM0VCMDFBRTE4REM0NEM1Rjg4NkQzNwA=` (continue until it cannot be better); `wamid.HBgMREDACTEDFQIAEhgWM0VCMEY2QkZCQjk0MUM5Rjc2QjJCOQA=` (then implement).
- 09:47–09:48: `wamid.HBgMREDACTEDFQIAEhgWM0VCMEY2QzZBNEFGM0NCRkU5MDMxQQA=` (don't cap by default); `wamid.HBgMREDACTEDFQIAEhgWM0VCMEQ4QTBCMjkyNkQxNTkxNjUzMAA=` (make everything configurable); `wamid.HBgMREDACTEDFQIAEhgWM0VCMEI3RkRGRTQyRTMyREE4NTJBNQA=` (don't assume provider RPM).
- 10:13–10:16: `wamid.HBgMREDACTEDFQIAEhgWM0VCMEZGOEIzQUVFRTYyOTEzRDFBRQA=` (run the backend in the sandbox); `wamid.HBgMREDACTEDFQIAEhgWM0VCMEYwMjczNjM0MDZFRjVBNzAwMQA=` (build and test, not only research); `wamid.HBgMREDACTEDFQIAEhgWM0VCMEE2M0JGNzgwN0ZBMzRDMjU0QgA=` (sandbox only); `wamid.HBgMREDACTEDFQIAEhgWM0VCMEQzMzk0NTcxMUVFMkM4NDU4QgA=` (test each thing); `wamid.HBgMREDACTEDFQIAEhgWM0VCMEI4REUxQUQwNUEyRDkwOTIyRQA=` (test long-chat memory and whatever is in the design); `wamid.HBgMREDACTEDFQIAEhgWM0VCMDhGQjNCQkRBQTcwRDREQjg5OQA=` (in the design); `wamid.HBgMREDACTEDFQIAEhgWM0VCMEE5RURDNjQ2NEY4RDQ4QzZDMQA=` (keep working in a loop); `wamid.HBgMREDACTEDFQIAEhgWM0VCMEJBMkQ4OTEyQUZDODk0NzhBQgA=` (edge test and make it the best possible).
- 10:17–10:18: `wamid.HBgMREDACTEDFQIAEhgWM0VCMEI1RTA2RkNCN0YyODU0MkNGNQA=` (use work conversations as reference); `wamid.HBgMREDACTEDFQIAEhgWM0VCMDI5N0U5QjY5ODU2NzAzM0U5NAA=` (he sends short messages); `wamid.HBgMREDACTEDFQIAEhgWM0VCMEQ3NDlEQTg0QTFBMkYyRDdEMwA=` (combine/address them); `wamid.HBgMREDACTEDFQIAEhgWM0VCMEFBODM2QzMwRjIzMUVBOTc3MwA=` (redirect agents); `wamid.HBgMREDACTEDFQIAEhgWM0VCMEEzMjEyQTQ3RDMxMEY3MTRDMgA=` (to latest); `wamid.HBgMREDACTEDFQIAEhgWM0VCMDJEMEQ3ODlCRDJERUY0OTIzRQA=` (what he is doing right now); `wamid.HBgMREDACTEDFQIAEhgWM0VCMDhFOUQwMDdEQUIyNEZFODQyQgA=` (whole conversation from the start); `wamid.HBgMREDACTEDFQIAEhgWM0VCMEZDRDA2NjY3ODgyRkM4NzlGRQA=` (for reference).

## Context from today's work

The underlying repo changes for these rules were reported earlier today as commits `cc71b12` and `8f37018`; this note preserves the owner's ongoing constraint, not independent verification.
