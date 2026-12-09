# Regression list (bug -> pinned test)
Every fixed bug stays pinned. The gate (backend/scripts/regress_gate.py) runs the full suite against docs/regress_baseline.json.

| bug | pinned test |
|---|---|
| K3 same-message chat+tool dual write, bolero insurance dedupe | backend/tests/test_worker_w3.py (k3 repro) |
| C9 "next monday" resolved to wrong date | backend/tests/test_a4_a5_c9.py |
| A4 reply speaks of owner in third person | backend/tests/test_a4_a5_c9.py |
| A5 two questions where one is the bar | backend/tests/test_a4_a5_c9.py |
| shell isolation, secret paths, pipe-to-interpreter | backend/tests/test_shell_isolation.py |
| unknown binary or wrapper must be consent tier | backend/tests/test_shell_isolation.py |
| C2 changed fact ("6pm" then "7pm via Indigo") left the old row live | backend/tests/test_c2_regress.py |
| "1800 rupees" stored as "$1800" | backend/tests/test_c2_regress.py |
| redact mangled ?code= oauth callbacks | backend/tests/test_hermes_core.py |
| bare one-word fact rows ("surat") | auto_remember guard (len<3 words, no digit) |
| K3 verbatim duplicate when chat extractor, remember tool and worker write in parallel | backend/tests/test_c2_regress.py::test_parallel_writers_make_one_row |
| "chai break, back in 20" scheduled a reminder silently | backend/tests/test_worker_w3.py::test_no_cue_message_gets_no_schedule_and_no_card |
| research result read as the answer to a later unrelated message | backend/tests/test_worker_w3.py::test_result_for_older_ask_names_its_task (label helper; delivery already reply_to=origin) |
| quick question during a long turn swallowed and met with "Still on it" | backend/tests/test_behaviour_checks.py::test_d1_quick_question_answered_while_long_turn_runs |
| model-reworded correction ("no wait, 7pm not 6") left the stale row live | backend/tests/test_c2_regress.py::test_c2_exact_dogfood_texts_correction_cue |
| duplicate preference rows (bare owner rule + model's longer wording with reason) | backend/tests/test_fact_dedupe.py::test_owner_bare_rule_plus_reason_me
| two jobs sent together lost when the front turn hit its 240s cap ("took way too long", jobs never ran) | backend/tests/test_dropped_turn.py (3 pins: auto-retry, resumable surface + "retry" command, empty-retry) |
| quick lane never engaged in any dogfood repro: 8s threshold is past the 3-4s people wait | backend/tests/test_behaviour_checks.py::test_d1_quick_lane_real_turn_not_a_fake |
| stale Android/accessibility pointer for login-needing jobs (no Android app exists) | backend/tests/test_access_manifest.py::test_sb1_login_job_routes_through_manifest_no_android_pointer + backend/tests/test_phone_routing.py |
| interim line read as a hang: "Still on it - the models are slow right now" named nothing | backend/tests/test_access_manifest.py::test_stall_notice_names_the_work |
| bare "thanks" during a running job got no reply (queued behind the job's turn) | backend/tests/test_dg_fixes.py::test_thanks_during_long_turn_is_handled_at_once |
| "stop that" with 2 jobs running said "Stopped. Nothing got started", denying the work | backend/tests/test_dg_fixes.py::test_bare_stop_with_two_running_asks_which |
| "stop the weather one, keep bitcoin" stopped the wrong thing / no confirmation | backend/tests/test_dg_fixes.py::test_stop_with_keep_qualifier_stops_only_the_named |
| a status ask mid-job was answered by the stall line instead of the task list | backend/tests/test_dg_fixes.py::test_status_in_a_burst_stays_its_own_command |
| a "current price" answer carried a 2-day-old date stamp as if current | front-prompt freshness rule + backend/tests/test_dg_fixes.py::test_prompt_marks_stale_fast_facts (prompt-level; behavior enforcement open) |rges_one_live_row |
| planted credential could surface in chat or the raw command path | backend/tests/test_secrets_boundary.py (6 pins: literal scrub, model reply, real Telegram send + raw path, trace log, shape fallback) |
| second message sent mid-turn was held in chain_hold (complete request without a full stop) and looked dropped; no queued notice | backend/tests/test_no_lost_messages.py (3 msgs 5s apart during a slow turn, all handled) |
| 1b: quick question answered after the long turn (conversion shape missed the lane gate, burst window held it) | backend/tests/test_dg2_fixes.py::test_1b_quick_question_during_long_turn_answers_from_side_lane |
| SB-4b: one-liner merged into the hdfc job burst; label '[2 messages, handle each]' leaked into stall line | backend/tests/test_dg2_fixes.py::test_sb4b_one_liner_never_merges_into_a_job_burst |
| SB-7: failed message quoted a done-claim while the file did not exist | backend/tests/test_dg2_fixes.py::test_sb7_* |
| SB-1: blocked hdfc job named nothing missing | backend/tests/test_dg2_fixes.py::test_sb1_blocked_job_names_the_missing_login |
| C2: stale 6pm row stayed live when the 7pm row already existed (remember() dedupe returned None) | backend/tests/test_dg2_fixes.py::test_c2_* |
| thanks during a job sat in the burst and read as the stall line | backend/tests/test_dg3_fixes.py::test_dg1_thanks_during_a_turn_gets_an_instant_reaction |
| status answer was garbled: queued turn unlisted, labels cut mid-word | backend/tests/test_dg3_fixes.py::test_dg3_status_lists_running_and_queued_cleanly + test_queued_notice_and_labels_clip_at_a_word_edge |
| extractor-empty fallback stored raw requests/corrections as live facts; junk row superseded the canonical one | backend/tests/test_dg3_fixes.py::test_event_fallback_never_stores_corrections_or_requests |
| bare ack ('ok', 'got it') waited behind a long job for a full front call | backend/tests/test_dg3_fixes.py::test_bare_ack_during_a_turn_is_a_reaction_never_a_turn |
| trivial question waited 152s+ behind queued jobs (quick-lane age gate) | backend/tests/test_dg3_fixes.py::test_quick_question_side_lanes_behind_a_queue |
| 'what are you working on' queued as a normal message; status phrasings too narrow | _STATUS_PLAIN widened + backend/tests/test_dg3_fixes.py::test_dg3_status_lists_running_and_queued_cleanly |
| thanks with work in flight: bare reaction invisible in app history, stall line read as its reply | backend/tests/test_dg3_fixes.py::test_thanks_during_work_gets_an_instant_visible_line |
| drip-feed provider stream held a turn for the full 60-240s call cap | idle-chunk watchdog in llm._call_timed + config caps 90s/12s + backend/tests/test_dg3_fixes.py::test_idle_stream_is_cut_and_fails_over |
| 6 work messages sat 15 minutes behind full front turns; the hdfc job was once refused in chat | _DELEGABLE_WORK fast path: task + reaction ack in code, no front call + backend/tests/test_dg4_fixes.py::test_clear_work_request_is_delegated_in_seconds + test_login_ask_is_a_task_never_a_chat_refusal |
| SB-1: done-claim named the missing login but had no grant path and shipped an invented stand-in guide pdf | blocked-report reclassification before the verify nudge + no stand-in deliverables (prompts.NO_STAND_IN) + no files on blocked delivery + backend/tests/test_dg4_fixes.py::test_done_claim_naming_a_login_reclassifies_blocked |
| two-job status read contradicted itself ('Queued behind' the running job, second job unlisted) | status reads straight from the task table + queue + backend/tests/test_dg3_fixes.py::test_dg3_two_job_status_reads_straight |
| S8 canary: a pasted api key sat in plaintext in the app db (user message row) and /v1/history | key-shape scrub at ingest, before any row is written + warning reply pointing to the key screens + backend/tests/test_secrets_boundary.py::test_pasted_key_is_scrubbed_before_storage |
| MP-6: '10,000 images per day' - quota stated flat from model memory, wrong unit, no reset time | FRONT rule 22: a limit, price or quota is fetched live with source and date, or stated as unverified + backend/tests/test_dg4_fixes.py::test_quota_price_limit_never_stated_flat_from_memory |
| queued notice named only the RUNNING job, so the queued message read as lost | notice + status name both: "Queued: <new message>. Running: <X>." + backend/tests/test_dg3_fixes.py::test_dg3_two_job_status_reads_straight + test_queued_notice_and_labels_clip_at_a_word_edge |
| SB-4b: a quick question behind a long job parked on a bare QUEUED reaction and was never answered (14+ min, every provider cooling) | a long park names the wait at once; a broken parked retry becomes a resumable dropped turn + backend/tests/test_dg3_fixes.py::test_sb4b_parked_turn_surfaces_and_never_lost + test_sb4b_queued_quick_question_is_answered |
| SB-1: worker-written access label was a sentence fragment ('credentials are missing login - HDFC bank statement pdf') and the grant keyword matched it | access_label_clean mines a short noun phrase + access_slug grant keyword ('granted hdfc') + backend/tests/test_access_manifest.py::test_sb1_fragment_label_becomes_a_noun_phrase |
| tinsel-alpha withdrawn by OpenRouter (404 'no provider serves this model anymore') but the retired mark missed those words, so the dead pin was retried every turn (229s cold turn) | _RETIRED_MARK covers OpenRouter's removal text; 24h bench, chain walks on + backend/tests/test_failure_paths.py::test_openrouter_removed_model_benches_a_day |
| OpenRouter free pool day cap (free-models-per-day, 50 req/day account-wide) retried every turn | day-cap 429 benches the entry until UTC midnight + backend/tests/test_failure_paths.py::test_daily_cap_429_benches_until_midnight |
| front hedge started both providers at once, spending the second provider's quota on every turn | hedge_delay_s (default 5s): the second joins only on first-byte silence or early failure + backend/tests/test_llm_provider.py::test_hedge_stagger_second_joins_only_after_silence + test_hedge_stagger_second_joins_on_silence |
| two jobs sent together ran serially behind one front turn - 7 minutes, later messages sat 7+ minutes | lock-free fast delegate for clear NEW work requests (_clear_work + steer/dup/approval safety) + clear work skips the burst window + backend/tests/test_dg3_fixes.py::test_work_request_never_waits_behind_a_long_turn + test_overlapping_work_request_stays_serial + test_nowait_delegate_yields_to_a_running_tasks_words |
| a provider call that hung to its wall-clock cap was retried in place ("transient blip" retry), doubling a front stall - live 247s answer on "capital of france" | the same-model retry now applies only to failures inside 20s; a long-burn call fails over at once (and the failover branch got its missing break) + backend/tests/test_failure_paths.py::test_hung_call_never_retried_in_place + test_fast_blip_still_retries_in_place |
| simple front turns drowned in model thinking - 17k reasoning chars / 27s on a one-line question, then empty-content failover to the 120b vision model (45s) | light-tier calls send reasoning_effort none to providers that offer it (NIM: 0.3s verified live) and thinking disabled to z.ai-shaped providers + backend/tests/test_llm_provider.py::test_light_turn_suppresses_reasoning + test_failure_paths.py::test_light_turn_disables_zai_thinking |
| a hedge race whose winner answered empty consumed BOTH front providers - the innocent loser was skipped and the turn fell to the slow vision model | the race names its failed winner (_hedge_failed); only it leaves the chain + backend/tests/test_llm_provider.py::test_hedge_empty_winner_keeps_the_loser_in_the_chain |
| a 429 on the light lane was retried in place (2-5s + a second 429) before failing over | light-tier calls fail over at once + backend/tests/test_failure_paths.py::test_light_lane_429_fails_over_at_once |
| a worker writing a bare filename ("fruit_names.txt") escaped the per-task scratch into the shared data root - two same-name jobs would collide there | _write_root reroots every worker write (out/... AND bare relative) into out/w<id>; reads mirror it; the pdf builder roots the same way + backend/tests/test_worker_scratch.py::test_worker_bare_filename_lands_in_own_scratch + test_worker_reads_back_own_bare_file + test_worker_pdf_lands_in_own_scratch |
| a "write names.txt" task also built an unasked PDF brief (documents only when he names one) | worker rule 9 names the exact-deliverable contract; the pdf tool denies when the brief names a plain file and no pdf/document + backend/tests/test_worker_scratch.py::test_pdf_denied_when_brief_names_a_plain_file |
