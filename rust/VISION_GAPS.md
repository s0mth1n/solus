# VISION gaps after the stick-knowledge port

All 13 `stick-knowledge` modules are ported and the workspace tests pass.
The rules below remain unticked because they lack either full code coverage or a
focused passing test that would fail without the behavior. Ticked in this pass:
V65, V66, V67, V72, V74, V75, V76, V82, V84, V91.

| Rule | What it still lacks |
| --- | --- |
| V01 | No single test covers plain-word understanding across all intents; the per-intent tests are split across phases. |
| V03 | A test that the owner sees one conversation with no session/profile/mode switching (the `/new chat` plain-text test covers only the command slash). |
| V04 | No test forbids multi-user routing/profiles or plugin marketplaces. |
| V05 | A test that WhatsApp is present and off by default, plus a combined Telegram+app front-door test. |
| V06 | Full VPS RSS soak at the 1-core/2-GB target; the bounded unit test covers only the systemd file. |
| V07 | Judgement rule with no measurable behavior to test in code; needs owner review, not a unit test. |
| V08 | A test asserting no phone/desktop tools are registered or reachable in the live agent. |
| V30 | No test that shell sandbox enforcement is never deferred while polish is deferred. |
| V31 | Behavioral comparison corpus with the reference assistant; only unit/integration tests exist. |
| V32 | End-to-end compaction + recall test proving the owner never notices a reset. |
| V33 | Unit test for the quantity/currency correction vs "two things" rule is missing. |
| V34 | Test that an ambiguous duplicate is kept rather than silently retiring a real fact. |
| V35 | Test that undated money/quantity/obligation facts are marked standing at write and do not fade. |
| V36 | Test that an instruction is refused from every path except the owner's own words, plus small talk/conditional instructions. |
| V37 | Test that a later decision supersedes the prior ledger entry and keeps both. |
| V38 | Test that "I checked" is emitted only after a real check and guesses are labeled. |
| V39 | Integration test that the same evidence chain runs on front and delegated answers. |
| V40 | Test for the fixed check order (shape, withdrawal, specific, one source, no re-withdrawal). |
| V41 | Test that a sentence crediting an unusable fetch is removed and the address named. |
| V42 | Test that refusals/reports are built from the tested value, not arg names/exception types. |
| V43 | Test that marker sentences are built from the turn record, not constants or call sites. |
| V44 | Test that a successful fetch beats a stored copy and clears any marker. |
| V45 | Test that delegated answers carry no "I checked" marker. |
| V46 | Test that a stored copy whose origin cannot answer is not used as evidence. |
| V47 | Test that research output is one pick + why + sources, not a list of everything found. |
| V48 | Test that a vague/typo-heavy ask is acted on at the likeliest reading with the reading named. |
| V49 | Test that result words print only in the branch that knows the event happened. |
| V50 | Test that a tentative fact reaching a prompt by any route other than `recall` never sets the trust mark. |
| V51 | Test that compaction, memory tidying, backups and health checks run unprompted (knowledge loop currently only covers dream/consolidate/day fold). |
| V53 | Test that model choice/retry/fallback/memory saves are automatic and settings cover only safety/preferences. |
| V54 | Test that paused new work names what is held back and resumes without restart. |
| V55 | Test that the watched memory limit and its source are named in the line the user sees. |
| V59 | Test that an on-disk file keeps its own name and only junk scratch names get the task title. |
| V60 | Test that file messages carry their own text, documents go one per message, photos one album, zip only on ask. |
| V61 | Test that nothing outside the working folder is sent and no host path appears in a spoken line. |
| V62 | Test that an unsendable file names why in plain words and failed delivery is not recorded as delivered. |
| V63 | Test that the keep-going loop runs until stopped and leaves a checkpoint for restart. |
| V64 | Test that a standing rule is stated once when created and applied without asking again. |
| V71 | Keys-vault encryption is still the 0600 plaintext fallback in `stick-safety`; no test covers encrypted vault at rest. |
| V73 | No regression baseline command/record beyond the current workspace run. |
| V77 | Test that missing access reports what is missing, what is done/waiting, and what unblocks it. |
| V78 | Test that a blocked job resumes on grant, says so in one line, and covers the whole original ask. |
| V79 | Test that one locked job does not block other jobs and the report names the blocked job. |
| V80 | Test that secrets are redacted before every model call, in logs, and in commits (only redaction tables exist today). |
| V81 | Test that a secret is requested through a secure form as its own message, with separate links per login. |
| V85 | Test that a silent schedule producing a promise delivers nothing and leaves run history only. |
| V90 | Priority ordering (app last) is prose for human review; no test should pretend to judge it. |
| V92 | Test that intent is decided by the front model and steering judge, not bolt-on modes/toggles. |
| V93 | Test that approval cards, outbound-message yes, kill switch, sandbox and update card all stay strict. |
| V94 | Token/call budget measurement on a free tier; no lean-budget test. |
| V95 | Capability claim table still needs code+test links for each remaining unticked capability. |
