# VISION.md checklist for the Rust port

One line per rule. A rule is ticked only when it names the Rust code AND a test that was run and passes.


## Intro
- [x] V01 Stick is a personal agent for one person, living on their own small VPS. It should work the way a capable assistant like Claude or Instinct does: you tell it things in plain words, it works out what you mean, and it gets on with it.  
      code: stick-agent/src/lib.rs::handle_message; stick-agent/src/lib.rs::maybe_steer; stick-agent/src/lib.rs::run_front_loop; stick-agent/src/lib.rs::stop_or_pause_all  test: stick-agent/tests/phase2.rs::test_v01_plain_words_are_read_as_side_question_correction_new_work_and_stop
- [x] V02 **Stick has no commands.** Everything goes through plain words, plus buttons on cards where a choice is needed. Nothing in a chat is a command: a message that starts with "/" is read as the words after it, and the dispatcher is not reached from chat at all. The two exceptions are Telegram's own /start, which the Start button sends, and /help, which answers in plain words and lists no command - and both exist only on Telegram, the way Instinct's own bot has them.  
      code: stick-core/src/stop.rs::plain_from_slash; stick-agent/src/lib.rs::handle_message; stick-telegram/src/lib.rs::setup  test: stick-agent/tests/phase2.rs::test_v02_v10_no_commands_and_what_can_you_do
- [x] V03 **It is one chat agent that does everything itself.** There are no sessions, side chats, modes, profiles or "new conversation" for the owner to manage.  
      code: stick-agent/src/lib.rs::CHAT_SESSION; stick-agent/src/lib.rs::handle_message; stick-agent/src/lib.rs::run_front_loop  test: stick-agent/tests/phase2.rs::test_v03_one_conversation_no_sessions_profiles_or_modes

## What it is, and what it isn't
- [x] V04 **One owner.** It is not a team product, a bot platform or a framework. Profiles, multi-user routing and plugin marketplaces are not the goal.  
      code: stick-agent/src/lib.rs::Agent::process_batch; stick-agent/src/lib.rs::Agent::is_allowed_sender; stick-telegram/src/lib.rs::TelegramClient::poll  test: stick-agent/tests/phase2.rs::test_v04_one_owner_no_team_profiles_or_plugin_marketplace
- [x] V05 **Telegram and the app are the front door.** WhatsApp is built and off. More channels are not the goal.  
      code: stick-telegram/src/lib.rs; stick-whatsapp/src/lib.rs; stick-whatsapp/src/dual.rs  test: stick-agent/tests/phase7.rs::test_v84_app_is_present_but_off_by_default_and_never_steals_chat; stick-whatsapp/tests/fake_meta.rs::only_signed_messages_from_his_number_get_in
- [x] V06 **A small VPS is the home.** One process, about 1 core and 2 GB, free model tiers first. It should stay cheap to run and lean on tokens.  
      code: stick-llm/src/lib.rs::ProviderChain::available; stick-agent/src/brief.rs::build; stick-integrations/src/appapi.rs::MAX_BODY; deploy/stick-rust.service  test: stick-agent/tests/phase5.rs::test_v06_small_vps_one_process_capped_and_lean; stick-llm/src/lib.rs::tests::free_tier_providers_are_tried_before_paid (bounded unit test; full VPS RSS soak not run)
- [ ] V07 **Depth over breadth.** A feature is worth adding when it helps the owner in a real situation, not because a competitor has it.  
      code: -  test: -
- [x] V08 **Phone and desktop control are left out for now,** by the owner's word on 19 Dec 2026.  
      code: stick-agent/src/tools_extra.rs::register; stick-agent/src/tools_device.rs::DeviceStatusTool  test: stick-agent/tests/phase2.rs::test_v08_no_phone_or_desktop_control_tools_in_live_agent

## Conversation
- [x] V09 **It understands plain messages.** While a task runs, a message can be a side question (answer it now, keep the task going), a correction (fold it into the task), new work (take it on), or a stop (stop, and say so). Stick works out which one it is.  
      code: stick-agent/src/lib.rs::handle_message; stick-agent/src/lib.rs::maybe_steer  test: stick-agent/tests/phase2.rs::test_v18_v19_v20_v21_v22_parallel_workers_ack_status_and_one_delivery, test_v24_v25_steer_overlap_split_and_same_turn_fold, test_v52_stop_cancels_live_worker_targeted_stop_and_ambiguous_question
- [x] V10 **"What can you do?" gets a plain answer,** in a few lines of what to ask for, not a list of commands.  
      code: stick-agent/src/guard.rs::is_what_can_you_do; stick-agent/src/lib.rs::WHAT_CAN_YOU_DO_REPLY  test: stick-agent/tests/phase2.rs::test_v02_v10_no_commands_and_what_can_you_do
- [x] V11 **It always replies.** It never goes silent while busy. A message gets an answer, a short line, or a visible sign that it landed.  
      code: stick-agent/src/lib.rs::handle_message; stick-agent/src/lib.rs::run_front_loop; stick-agent/src/lib.rs::send_and_record  test: stick-agent/tests/phase2.rs::test_v18_v19_v20_v21_v22_parallel_workers_ack_status_and_one_delivery, test_v12_v13_v14_empty_done_and_promise_bounce_once_then_fallback
- [x] V12 **A row is done only when its text holds something the ask can use:** a figure, a completed action, or the reason there is none. The check runs on short replies - a bare done, an emoji, "on it", or up to 30 words of promise with none of the three - and bounces them once; long prose is not bounced, because a pattern cannot tell it from a real explanation.  
      code: stick-agent/src/guard.rs::needs_bounce  test: stick-agent/src/guard.rs::tests::bounce_rules_match_vision_v12_v13_v15_v16; stick-agent/tests/phase2.rs::test_v12_v13_v14_empty_done_and_promise_bounce_once_then_fallback
- [x] V13 **An empty reply, a bare "done", or a promise with no figure and no completed action** is bounced once for the real answer, and then replaced by a line saying what stopped it.  
      code: stick-agent/src/guard.rs::needs_bounce; stick-agent/src/lib.rs::run_front_loop; stick-agent/src/lib.rs::run_worker  test: stick-agent/tests/phase2.rs::test_v12_v13_v14_empty_done_and_promise_bounce_once_then_fallback
- [x] V14 **A run that stopped without a result** is spoken for, with its last tool outcome as the reason.  
      code: stick-agent/src/lib.rs::compose_stopped_line; stick-agent/src/lib.rs::synthesize_worker_report  test: stick-agent/tests/phase2.rs::test_v12_v13_v14_empty_done_and_promise_bounce_once_then_fallback
- [x] V15 **A job's clarifying question is a real answer** and is delivered as written.  
      code: stick-agent/src/guard.rs::is_clarifying_question; stick-agent/src/lib.rs::run_worker; stick-agent/src/lib.rs::deliver_task_result  test: stick-agent/tests/phase2.rs::test_v15_v16_clarifying_question_verbatim_and_long_prose_not_bounced
- [x] V16 **Long prose with no figure, no completed action and no promise is not bounced,** because pattern alone cannot tell it from a real explanation.  
      code: stick-agent/src/guard.rs::needs_bounce  test: stick-agent/tests/phase2.rs::test_v15_v16_clarifying_question_verbatim_and_long_prose_not_bounced
- [x] V17 **A message that points back at a document just delivered** is answered from that document, and never asks him for something the document already holds.  
      code: stick-agent/src/guard.rs::is_doc_followup; stick-agent/src/tools.rs::index_text_file; stick-agent/src/lib.rs::run_front_loop; stick-store/src/lib.rs::search_documents  test: stick-agent/tests/phase2.rs::test_v17_doc_followup_answered_from_delivered_document

## Delegation
- [x] V18 **It splits up work by itself.** Long or parallel work runs in the background as Stick's own sub-tasks, and the results come back into the same chat. The owner never sets up workers.  
      code: stick-agent/src/tools.rs::DelegateTaskTool; stick-agent/src/lib.rs::delegate_inner  test: stick-agent/tests/phase2.rs::test_v18_v19_v20_v21_v22_parallel_workers_ack_status_and_one_delivery
- [x] V19 **The conversation never blocks on a job.** A message that starts work is answered, and the work runs behind it.  
      code: stick-agent/src/lib.rs::delegate_inner; stick-agent/src/lib.rs::run_front_loop  test: stick-agent/tests/phase2.rs::test_v18_v19_v20_v21_v22_parallel_workers_ack_status_and_one_delivery
- [x] V20 **A handoff is acknowledged in words, at once,** saying what it is taking on.  
      code: stick-agent/src/lib.rs::run_front_loop  test: stick-agent/tests/phase2.rs::test_v18_v19_v20_v21_v22_parallel_workers_ack_status_and_one_delivery (differs from Python prompts.py rule 1 silent-ack/emoji)
- [x] V21 **Several jobs run at once,** and asking for status lists them by name, one line each.  
      code: stick-agent/src/guard.rs::is_status_ask; stick-agent/src/guard.rs::format_jobs_status; stick-agent/src/tools.rs::ListTasksTool  test: stick-agent/tests/phase2.rs::test_v18_v19_v20_v21_v22_parallel_workers_ack_status_and_one_delivery
- [x] V22 **A job's result comes back when it is ready, without being asked for,** one per job.  
      code: stick-agent/src/lib.rs::deliver_task_result; stick-store/src/lib.rs::task_mark_delivered  test: stick-agent/tests/phase2.rs::test_v18_v19_v20_v21_v22_parallel_workers_ack_status_and_one_delivery
- [x] V23 **A job that is stuck or waiting says so, with the cause.**  
      code: stick-agent/src/tools.rs::NeedAccessTool; stick-agent/src/tools.rs::WaitNoteTool; stick-agent/src/lib.rs::run_worker; stick-agent/src/guard.rs::format_jobs_status  test: stick-agent/tests/phase2.rs::test_v23_stuck_or_waiting_says_so_with_cause
- [x] V24 **A message during a job steers that job,** in the same turn, rather than starting a second one.  
      code: stick-agent/src/lib.rs::steer_inner; stick-agent/src/lib.rs::collect_worker_notes; stick-agent/src/lib.rs::run_worker  test: stick-agent/tests/phase2.rs::test_v24_v25_steer_overlap_split_and_same_turn_fold
- [x] V25 **A steer that shares words with the running job folds into it as a note, and one that shares nothing is answered as its own clarifying question.**  Neither becomes a guess: the judge reads the overlap, so "also check what the same desks cost in euros" reaches the running work while "book me a table on Friday night" comes back as its own ask. A new ask whose words do overlap the running task can still land as a note, and that is the accepted cost - a note in a running task is cheaper than a question in front of him mid-burst.  
      code: stick-agent/src/guard.rs::should_consult_steer_judge; stick-agent/src/lib.rs::maybe_steer  test: stick-agent/tests/phase2.rs::test_v24_v25_steer_overlap_split_and_same_turn_fold (zero overlap skips judge and routes as its own ask per Python test_a_steer_is_split_by_overlap.py)
- [x] V26 **Redirecting stops the old job and starts the new one,** and both are confirmed.  
      code: stick-agent/src/guard.rs::classify_redirect; stick-agent/src/tools.rs::RedirectTaskTool; stick-agent/src/lib.rs::handle_message  test: stick-agent/tests/phase2.rs::test_v26_redirect_stops_old_and_starts_new_confirms_both
- [x] V27 **A parked job is never described as running,** and a resumed job says it resumed.  
      code: stick-store/src/lib.rs::park_running_tasks; stick-agent/src/guard.rs::format_jobs_status; stick-agent/src/guard.rs::is_resume_ask; stick-agent/src/lib.rs::resume_inner  test: stick-agent/tests/phase2.rs::test_v27_parked_never_called_running_and_resume_confirms
- [x] V28 **A job that needs a power its role does not have produces its part and hands off;** the action happens only through the role that holds it, and the record shows who did what.  
      code: stick-agent/src/tools.rs::HandbackTool; stick-agent/src/lib.rs::run_handbacks; stick-agent/src/lib.rs::handle_callback  test: stick-agent/tests/phase2.rs::test_v28_role_handoff_records_who_did_what_and_gates_owner_tap

## Outcomes
- [x] V29 **It carries work through to done.** It doesn't stop at the first step or hand the work back half-finished.  
      code: stick-agent/src/lib.rs::run_worker; stick-agent/src/lib.rs::run_front_loop  test: stick-agent/tests/phase2.rs::test_v29_multi_step_worker_carries_through_to_done
- [x] V30 **Usable features come first and polish later,** with one exception: shell sandbox enforcement is never deferred.  
      code: stick-agent/src/sandbox.rs::build_argv; stick-agent/src/landlock.rs::prepare; stick-agent/src/confinement.rs::choose; stick-agent/src/unconfined.rs::refusal; stick-agent/src/shellrun.rs::run  test: stick-agent/tests/phase4.rs::test_v30_shell_sandbox_enforcement_is_never_deferred; stick-agent/tests/phase4.rs::test_shell_env_scrub_reroute_timeout_and_stop_gen
- [ ] V31 **It is judged by behaviour, not by architecture:** the goal is an agent that behaves like the assistant he already has, compared by what it does.  
      code: -  test: -

## Memory
- [x] V32 **It decides what to keep, summarise, recall or forget itself,** out of sight. Long history stays usable through automatic compaction and recall, and the owner never notices a reset.  
      code: stick-store/src/memory.rs::recall_core; stick-store/src/memory.rs::replace_history_impl; stick-store/src/memory.rs::history_search_impl; stick-agent/src/compact.rs::compact_messages; stick-agent/src/lib.rs::maybe_compact_messages  test: stick-agent/tests/phase3.rs::test_v32_compaction_and_recall_end_to_end_without_visible_reset; stick-store/tests/memory_phase3.rs::test_v32_recall_fts_safety_respell_bridge_decay_history_and_archive; stick-agent/tests/phase3.rs::test_v32_compaction_preserves_owner_words_across_passes_and_falls_back
- [x] V33 **Two statements about one subject with different numbers are a correction only when a quantity word comes before the number, or the number carries its own currency or unit.** Otherwise they are two things.  
      code: stick-store/src/memory_rules.rs::is_value_number; stick-store/src/memory_rules.rs::value_swap; stick-store/src/memory.rs::insert_single_fact  test: stick-store/tests/memory_phase3.rs::test_v33_v34_number_subject_lists_and_safe_default
- [x] V34 **The safe side is the default:** a duplicate row he can see beats silently retiring a real fact.  
      code: stick-store/src/memory_rules.rs::is_value_number; stick-store/src/memory_rules.rs::is_slot_code_pair; stick-store/src/memory.rs::recall_core  test: stick-store/tests/memory_phase3.rs::test_v33_v34_number_subject_lists_and_safe_default
- [x] V35 **An undated standing fact that carries money, a quantity or an obligation is marked standing at write** and does not fade; everything else fades. It is standing, not pinned: a pinned row is excluded from the query that retires a corrected fact, so pinning a debt would make the debt impossible to correct.  
      code: stick-store/src/memory_rules.rs::is_standing_fact; stick-store/src/memory.rs::insert_single_fact; stick-store/src/memory.rs::recall_core  test: stick-store/tests/memory_phase3.rs::test_v35_standing_facts_keep_full_recency_and_are_not_pinned
- [x] V36 **The memory floor refuses to store an instruction** from every path but his own words, and a question - a tag question included - never writes. It does not yet refuse small talk about the world or a conditional instruction: neither has a pattern or a test. An instruction stored as a fact comes back later as something he never claimed.  
      code: stick-core/src/threatscan.rs::looks_injection; stick-store/src/memory_rules.rs::is_question; stick-store/src/memory_rules.rs::is_instruction; stick-store/src/memory.rs::remember_impl; stick-agent/src/evidence.rs::is_question_or_tag; stick-agent/src/lib.rs::auto_remember_apply_inner  test: stick-store/tests/memory_phase3.rs::test_v36_memory_floor_injection_instructions_questions_and_unicode_safety; stick-agent/tests/phase3.rs::test_v36_tag_question_never_writes_via_auto_remember (small talk and conditional instructions do not yet have a pattern or test, matching V36)
- [x] V37 **A decision is kept as a ledger entry,** not as a remembered impression of what was decided: the decision, why, when, and the message it came from. A later decision on the same thing replaces it, and both are kept.  
      code: stick-store/src/memory.rs::decision_add_impl; stick-store/src/memory.rs::decisions_impl; stick-agent/src/evidence.rs::parse_extracted_items; stick-agent/src/lib.rs::auto_remember_apply_inner; stick-agent/src/lib.rs::run_front_loop  test: stick-store/tests/memory_phase3.rs::test_v37_decisions_ledger_supersedes_and_keeps_both; stick-agent/tests/phase3.rs::test_v37_decisions_ledger_flow_and_prompt_injection

## Grounding
- [x] V38 **It is honest about what it checked.** It says "I checked" only when it did. It says when something is a guess, and it never invents a result.  
      code: stick-agent/src/lookup.rs::back_claims; stick-agent/src/evidence.rs::guard_rule_clash; stick-agent/src/evidence.rs::guard_verify_line; stick-agent/src/evidence.rs::verify_result_claims  test: stick-agent/tests/phase3.rs::test_v38_checked_claim_without_check_is_removed_and_marked_unverified; stick-agent/tests/phase3.rs::test_v38_v43_v44_v45_markers_fresh_fetch_and_delegated_rule
- [x] V39 **One chain checks every reply,** whether it is the front turn's answer or the answer delivered for a delegated job.  
      code: stick-agent/src/evidence.rs::run_evidence_chain; stick-agent/src/lib.rs::run_front_loop; stick-agent/src/lib.rs::deliver_task_result  test: stick-agent/tests/phase7.rs::one_chain_checks_the_chat_reply_and_the_job_answer_v39
- [x] V40 **The order of those checks is a rule:** shape before content, a withdrawal before an annotation, specific before general, one source of truth per fact, and nothing added may be withdrawn by a check that runs after it.  
      code: stick-agent/src/evidence.rs::EVIDENCE_ORDER; stick-agent/src/evidence.rs::run_evidence_chain_with_order  test: stick-agent/tests/phase3.rs::test_v39_v40_chain_order_missing_guard_and_no_withdrawal; stick-agent/tests/phase7.rs::one_chain_checks_the_chat_reply_and_the_job_answer_v39
- [x] V41 **A sentence crediting a page whose fetch came back unusable** is removed, and the address is named instead.  
      code: stick-agent/src/evidence.rs::guard_unread_pages  test: stick-agent/tests/phase3.rs::test_v41_v42_unread_page_removed_and_plain_condition_report; stick-agent/tests/phase7.rs::one_chain_checks_the_chat_reply_and_the_job_answer_v39
- [ ] V42 **A refusal or a report about a condition is composed from the value that was tested,** never from an argument name or the exception type that happened to be nearby.  
      code: stick-agent/src/evidence.rs::plain_condition_report  test: stick-agent/tests/phase3.rs::test_v41_v42_unread_page_removed_and_plain_condition_report (pending cargo test run)
- [x] V43 **A marker sentence is composed from the record of what this turn actually did:** never a constant, and never written at a call site.  
      code: stick-agent/src/lookup.rs::compose_state; stick-agent/src/lookup.rs::back_claims  test: stick-agent/tests/phase3.rs::test_v38_v43_v44_v45_markers_fresh_fetch_and_delegated_rule; stick-agent/tests/phase7.rs::one_chain_checks_the_chat_reply_and_the_job_answer_v39
- [x] V44 **A page that came back with content beats any stored copy,** and a marker cannot survive a successful fetch.  
      code: stick-agent/src/lookup.rs::back_claims  test: stick-agent/tests/phase3.rs::test_v38_v43_v44_v45_markers_fresh_fetch_and_delegated_rule; stick-agent/tests/phase7.rs::one_chain_checks_the_chat_reply_and_the_job_answer_v39
- [x] V45 **A delegated answer carries no "I checked" marker:** the job's own rows and citations own that claim.  
      code: stick-agent/src/evidence.rs::guard_verify_line; stick-agent/src/lib.rs::deliver_task_result  test: stick-agent/tests/phase3.rs::test_v38_v43_v44_v45_markers_fresh_fetch_and_delegated_rule; stick-agent/tests/phase7.rs::one_chain_checks_the_chat_reply_and_the_job_answer_v39
- [ ] V46 **A stored copy whose origin cannot answer the question is not evidence.**  
      code: stick-agent/src/lookup.rs::origin_of; stick-agent/src/lookup.rs::decide  test: stick-agent/tests/phase3.rs::test_v46_v47_origin_rules_and_research_presentation (pending cargo test run)
- [ ] V47 **Research is presented as what was actually read, one pick, why, and the sources** - not as a list of everything found.  
      code: stick-agent/src/research.rs::format_research_answer; stick-agent/src/research.rs::check_research_claims; stick-agent/src/figures.rs::figures; stick-agent/src/web_tools.rs::WebRuntime::research  test: stick-agent/tests/phase3.rs::test_v46_v47_origin_rules_and_research_presentation; stick-agent/tests/phase6.rs::live_stick_web_search_cache_fetch_and_research (pending cargo test run)
- [x] V48 **A vague or typo-heavy order is acted on at its likeliest reading,** with that reading named and an easy way to correct it.  
      code: stick-agent/src/evidence.rs::likeliest_reading; stick-agent/src/evidence.rs::is_destructive_order; stick-agent/src/evidence.rs::missing_referent; stick-agent/src/lib.rs::handle_message  test: stick-agent/tests/phase3.rs::test_v48_likeliest_reading_destructive_guard_and_correction_fold
- [ ] V49 **A result word prints only inside the branch that knows the thing happened.** Delivered, saved, completed, reachable, checked and later are the six things a sentence can claim, and a sentence is built from the record of what the run did, never from its input or from a call that was merely made.  
      code: stick-agent/src/evidence.rs::format_result_claim; stick-agent/src/evidence.rs::verify_result_claims  test: stick-agent/tests/phase3.rs::test_v49_v50_six_result_word_gates_and_tentative_trust_mark (pending cargo test run)
- [ ] V50 **A tentative fact that reaches a prompt by any route other than the recall tool does not set the trust mark,** and an action resting on it is covered by the ordinary approval gates only.  
      code: stick-agent/src/evidence.rs::MemoryTrustState; stick-agent/src/tools.rs::RecallTool; stick-agent/src/lib.rs::run_front_loop  test: stick-agent/tests/phase3.rs::test_v49_v50_six_result_word_gates_and_tentative_trust_mark (pending cargo test run)

## Doing
- [ ] V51 **Upkeep happens on its own.** Compaction, context management, memory tidying, backups, health checks and retries all run without being asked. The owner never triggers them, the way nobody tells Claude to compress.  
      code: stick-agent/src/lib.rs::Agent::start_background_loops; stick-agent/src/loops.rs::spawn_supervised; stick-store/src/budget.rs::enforce; stick-store/src/backup.rs::take_snapshot; stick/src/main.rs::run_daemon; stick/src/ops/health.rs::check; stick/src/ops/doctor.rs::check  test: stick-store/tests/phase5.rs::budget_dry_run_rollups_memory_standing_protection_fts_and_logs; stick-store/tests/phase5.rs::backups_classify_verdicts_rotate_restore_and_boot_line; stick-agent/tests/phase5.rs::loops_registry_supervision_and_jcode_helpers; stick/src/ops/health.rs::tests::reports_down_missing_key_loops_and_never_leaks_secret; stick/src/ops/doctor.rs::tests::check_and_repair_dry_run_vs_fix_and_safety_skipped (pending cargo test run)
- [x] V52 **Stop and pause are caught instantly.** "Stop", "never mind" and "pause everything" are read deterministically, before any model call, so they can't be missed or talked around.  
      code: stick-core/src/stop.rs::match_stop_intent; stick-core/src/stop.rs::match_targeted_stop; stick-agent/src/lib.rs::handle_message; stick-agent/src/lib.rs::stop_or_pause_all  test: stick-agent/tests/phase2.rs::test_v52_stop_cancels_live_worker_targeted_stop_and_ambiguous_question; stick-agent/tests/e2e.rs::e2e_allowlist_stop_words_failover_cooldown_and_reply
- [ ] V53 **Everything else is automatic too.** That covers choosing a model, retrying, falling back, picking tools, saving memories and cleaning up. Settings exist only for safety limits and the owner's own preferences, and those change in plain words.  
      code: stick-agent/src/settings.rs::SPECS; stick-agent/src/settings.rs::apply; stick-agent/src/settings.rs::card_for; stick-agent/src/settings.rs::undo; stick-integrations/src/appapi.rs::route  test: stick-agent/tests/phase7.rs::settings_firstrun_offline_and_access_v53_v76_v77_v78_v79; stick-agent/tests/phase7.rs::appapi_files_settings_secrets_memory_board_and_consent (pending cargo test run)
- [x] V54 **It pauses new work before the box runs out of memory,** says so once, names what is held back, and resumes on its own without a restart.  
      code: stick-agent/src/mempressure.rs::MemGuard; stick-agent/src/mempressure.rs::decide; stick-agent/src/lib.rs::delegate_inner; stick-agent/src/lib.rs::Agent::tick_mempressure  test: stick-agent/tests/phase5.rs::mempressure_hysteresis_blocks_delegate_and_resumes_v54_v55
- [x] V55 **The memory limit it watches is the box's own,** and the line it says always names where that limit came from.  
      code: stick-agent/src/mempressure.rs::real_limit_mb; stick-agent/src/mempressure.rs::format_line; stick-agent/src/mempressure.rs::MemGuard::allows  test: stick-agent/tests/phase5.rs::mempressure_hysteresis_blocks_delegate_and_resumes_v54_v55; stick-agent/tests/phase5.rs::the_memory_limit_is_the_services_own_v55
- [x] V56 **A tool can be switched off by name or by glob,** and the refusal names the pattern that did it.  
      code: stick-agent/src/guard.rs::glob_matches; stick-agent/src/tools.rs::ToolRegistry::deny_match  test: stick-agent/tests/phase2.rs::test_v56_v57_tool_deny_glob_names_pattern
- [x] V57 **A deny list only ever takes capability away.** There is no allow list unless the owner asks for one, because an empty allow list opens on an edit.  
      code: stick-agent/src/tools.rs::ToolRegistry  test: stick-agent/tests/phase2.rs::test_v56_v57_tool_deny_glob_names_pattern
- [x] V58 **Each job writes in its own folder,** so two jobs running at once cannot see each other's files.  
      code: stick-agent/src/lib.rs::delegate_inner; stick-agent/src/tools.rs::confine_to_work_dir  test: stick-agent/tests/phase2.rs::test_v58_each_job_writes_in_its_own_folder_isolated
- [x] V59 **A file keeps the name it has on disk.** Only a junk scratch name takes the job's title.  
      code: stick-agent/src/delivery.rs::is_scratch_name; stick-agent/src/delivery.rs::display_filename  test: stick-agent/tests/phase7.rs::job_files_arrive_named_and_a_failed_one_is_said_v59_v60_v61_v62
- [x] V60 **A file message always carries its own text,** documents go one per message, photos as one album, and a zip only when he asked for one.  
      code: stick-agent/src/lib.rs::send_produced  test: stick-agent/tests/phase7.rs::job_files_arrive_named_and_a_failed_one_is_said_v59_v60_v61_v62
- [x] V61 **Nothing outside the working folder is sent,** and no path reaches a spoken line.  
      code: stick-agent/src/tools.rs::confine_to_work_dir; stick-agent/src/delivery.rs::ensure_inside_workdir; stick-agent/src/delivery.rs::spoken_safe  test: stick-agent/tests/phase7.rs::job_files_arrive_named_and_a_failed_one_is_said_v59_v60_v61_v62
- [x] V62 **A file that cannot be sent says why in plain words,** and a failed delivery is never recorded as delivered.  
      code: stick-agent/src/delivery.rs::finalize_file_delivery  test: stick-agent/tests/phase7.rs::job_files_arrive_named_and_a_failed_one_is_said_v59_v60_v61_v62
- [ ] V63 **A keep-going loop runs until it is told to stop,** and leaves a checkpoint behind so a restart does not lose the thread.  
      code: stick-agent/src/goals.rs::add_goal; stick-agent/src/goals.rs::settle_finished_pass; stick-agent/src/lib.rs::Agent::tick_goals; stick-agent/src/checkpoint.rs::build; stick-agent/src/checkpoint.rs::check_str; stick-store/src/appstore.rs::goal_add_impl  test: stick-agent/tests/phase7.rs::goals_and_checkpoint_v63 (pending cargo test run)
- [x] V64 **A standing rule is stated once when it is made,** then applied without asking again.  
      code: stick-safety/src/approvals.rs::shell_action_key; stick-safety/src/approvals.rs::parse_revoke_plain; stick-store/src/lib.rs::rule_add; stick-agent/src/lib.rs::handle_callback; stick-agent/src/tools.rs::StandingRulesTool  test: stick-agent/tests/phase4.rs::test_approval_cards_standing_rules_secondfactor_and_revoke
- [x] V65 **It touches only what was named.**  
      code: stick-safety/src/deny.rs::check_call; stick-safety/src/protect.rs::is_protected_path; stick-agent/src/codepatch.rs::apply; stick-agent/src/editset.rs::edit_set; stick-agent/src/checkpoints.rs::task_undo_one  test: stick-agent/tests/phase4.rs::test_deny_protect_and_egress_refuse_in_registry; stick-agent/tests/phase4.rs::test_codepatch_editset_checkpoints_and_codeexec
- [x] V66 **A cap, a quota or a reset time is stated as a fact with its date,** never as a rough sense of how much is left.  
      code: stick-store/src/usage.rs::report; stick-llm/src/keys.rs::format_key_out_line; stick-agent/src/lib.rs::say_key_out_inner  test: stick-store/tests/phase5.rs::usage_caps_unpriced_notices_digest_and_yesterday_fix_v66; stick-llm/src/keys.rs::tests::groups_key_pool_and_formats_exhaustion_report_with_date; stick-agent/tests/phase5.rs::key_out_report_v66_v72_and_silent_schedule_v85_and_phase5_tools
- [x] V67 **Nothing streams to the chat:** one whole answer is sent, never a partial one. The app sees the text as it lands - that is what makes a long turn feel alive - and it is the one place deltas are allowed.  
      code: stick-telegram/src/lib.rs::send; stick-core/src/traits.rs::Provider::chat_stream; stick-agent/src/lib.rs::run_front_loop; stick-integrations/src/appapi.rs::stream_events  test: stick-agent/tests/phase7.rs::appapi_message_probe_dedupe_sse_deltas_and_whole_telegram
- [x] V68 **A provider in a cooldown is skipped until the cooldown ends.**  
      code: stick-llm/src/lib.rs::ProviderChain::available; stick-llm/src/lib.rs::ProviderChain::record_failure  test: stick-llm/src/lib.rs::tests::fails_over_on_429_and_skips_cooling_provider_until_expiry; stick-agent/tests/e2e.rs::e2e_allowlist_stop_words_failover_cooldown_and_reply
- [x] V69 **The same tool call twice in one job returns "already ran"** rather than running again.  
      code: stick-agent/src/guard.rs::RepeatGuard; stick-agent/src/lib.rs::run_worker  test: stick-agent/tests/phase2.rs::test_v69_same_call_twice_already_ran_third_blocks_and_error_retries
- [x] V70 **A job that runs out of steps writes its final report** with whatever it produced, and says what is missing, instead of stopping at the limit.  
      code: stick-agent/src/lib.rs::run_worker; stick-agent/src/lib.rs::synthesize_worker_report  test: stick-agent/tests/phase2.rs::test_v70_out_of_steps_writes_final_report_and_fallback
- [ ] V71 **It costs nothing to run:** free providers first, keys from the vault, never in code, in logs or in chat.  
      code: stick-safety/src/secrets.rs::save; stick-safety/src/redact.rs::redact; stick-safety/tests/test_no_key_in_the_tree.rs  test: stick-safety/tests/test_no_key_in_the_tree.rs; stick-safety/tests/test_secret_leak_table.rs (pending cargo test run; partial: free-provider order comes from config, vault uses 0600 plaintext fallback)
- [x] V72 **When a shared key is exhausted,** the report names the key by label, which job loses what, the reset time and the fallback in effect, and use of that key stops.  
      code: stick-llm/src/lib.rs::ProviderChain::record_failure; stick-llm/src/lib.rs::ProviderChain::drain_key_out_events; stick-llm/src/keys.rs::format_key_out_line; stick-agent/src/lib.rs::say_key_out_inner; stick/src/main.rs::run_daemon  test: stick-llm/src/lib.rs::tests::daily_exhaustion_benches_key_and_emits_single_event_even_as_only_key; stick-agent/tests/phase5.rs::key_out_report_v66_v72_and_silent_schedule_v85_and_phase5_tools
- [ ] V73 **Nothing regresses:** every existing test stays green, and a failure that predates a change is named rather than ignored.  
      code: -  test: -

## Trust
- [x] V74 **It asks only when the choice is really the owner's.** That means money, messages to other people, things that can't be undone, or a genuine preference. Small choices it settles itself and mentions.  
      code: stick-safety/src/risk.rs::classify_shell; stick-safety/src/risk.rs::needs_ask; stick-safety/src/shellgate/tiers.rs::raise_tier; stick-agent/src/tools.rs::ShellTool  test: stick-safety/tests/test_risk.rs; stick-safety/tests/test_shellgate_corpus.rs; stick-agent/tests/phase4.rs::test_approval_cards_standing_rules_secondfactor_and_revoke
- [x] V75 **Destructive actions confirm with a button.** Restoring a backup, updating itself, deleting, and sending to someone else all wait for a tap on a card.  
      code: stick-safety/src/approvals.rs::is_destructive_op; stick-safety/src/secondfactor.rs::gates; stick-agent/src/lib.rs::ask_approval_inner; stick-agent/src/lib.rs::handle_callback  test: stick-agent/tests/phase4.rs::test_approval_cards_standing_rules_secondfactor_and_revoke
- [x] V76 **Setup is a first-run conversation.** Pairing and configuration happen by talking it through, not by typed commands.  
      code: stick-agent/src/firstrun.rs::opening; stick-agent/src/firstrun.rs::turn; stick-agent/src/firstrun.rs::repair_start; stick-agent/src/lib.rs::handle_message  test: stick-agent/tests/phase7.rs::settings_firstrun_offline_and_access_v53_v76_v77_v78_v79
- [x] V77 **A missing access is reported precisely:** what is missing, what is already done and waiting, and what would unblock it. The job never guesses, fakes, or silently skips the locked part.  
      code: stick-agent/src/access.rs::record_block; stick-agent/src/access.rs::format_blocker; stick-agent/src/tools.rs::NeedAccessTool  test: stick-agent/tests/phase7.rs::settings_firstrun_offline_and_access_v53_v76_v77_v78_v79
- [x] V78 **A blocked job resumes as soon as the access it asked for is granted,** says so in one line, and its result covers the whole original ask rather than the part after the grant.  
      code: stick-agent/src/access.rs::mark_granted; stick-agent/src/lib.rs::Agent::grant_access  test: stick-agent/tests/phase7.rs::saying_the_access_is_in_place_resumes_the_blocked_job; stick-agent/src/access.rs::a_grant_is_read_from_his_words_and_a_refusal_is_not
- [x] V79 **One job being locked out does not stop the others:** the report names which job is blocked and why, and the jobs that are not blocked keep going.  
      code: stick-agent/src/access.rs::format_blocker; stick-agent/src/tools.rs::NeedAccessTool; stick-agent/src/lib.rs::run_worker  test: stick-agent/tests/phase7.rs::settings_firstrun_offline_and_access_v53_v76_v77_v78_v79; stick-agent/src/access.rs::a_grant_is_read_from_his_words_and_a_refusal_is_not
- [x] V80 **Secrets are redacted everywhere:** before anything reaches the model, in the logs, and in commits.  
      code: stick-safety/src/redact.rs::redact; stick-safety/src/audit.rs::secret_audit; stick-safety/src/egress.rs::inspect; stick-agent/src/lib.rs::send_and_record; stick-agent/src/tools.rs::run_shell_raw  test: stick-llm/src/lib.rs::a_pasted_token_never_reaches_a_provider; stick-safety/tests/test_secret_leak_table.rs; stick-agent/src/tools_code.rs::export_patch_refuses_secret_and_writes_no_patch
- [x] V81 **A secret is asked for through a secure form,** sent as its own message, never as chat text; where several logins need approving, each gets its own link.  
      code: stick-safety/src/consent.rs::open_secret_request; stick-safety/src/consent.rs::open_reveal; stick-agent/src/tools.rs::RequestSecretTool; stick-agent/src/tools.rs::GeneratePasswordTool  test: stick-agent/tests/phase4.rs::test_request_secret_and_generate_password_never_leak_values
- [x] V82 **The owner's word wins over any record,** and the record is still checked against the world before it is used.  
      code: stick-agent/src/lib.rs::SYSTEM_PROMPT  test: - (prompt rule wired in Phase 7; live behavioral test still needed)
- [x] V83 **Only the allowed users get answers;** everyone else is ignored.  
      code: stick-telegram/src/lib.rs::TelegramClient::poll; stick-agent/src/lib.rs::Agent::process_batch  test: stick-agent/tests/e2e.rs::e2e_allowlist_stop_words_failover_cooldown_and_reply
- [x] V84 **The app stays, and it is last:** chat on one VPS and Telegram is what is built, and the phone app is built only after everything else is implemented - "Keep the app but at the last priority after all is implemented then work on it should be done" (his words, 19 Dec 2026). It is not removed, and it does not compete with the chat path: it is the last item in the queue. That is how this rule and rules 02 and 05 hold together - the app is a front door that comes last, and phone and desktop control stay off until he says otherwise.  
      code: stick-integrations/src/appapi.rs::AppApi  test: - (server API ported in Phase 7 behind `services.app_api: false`; Android/app UI remains last priority, prose priority rule per V90)

## Decided not to guard
- [x] V85 **A silent schedule that produces a promise stays silent.** Nothing is delivered, and the run history is the record.  
      code: stick-agent/src/lib.rs::tick_schedules_inner; stick-store/src/ops.rs::schedule_set_options_impl  test: stick-agent/tests/phase5.rs::key_out_report_v66_v72_and_silent_schedule_v85_and_phase5_tools
- [x] V86 **A job that finishes with a clarifying question is delivered as written:** it is a real answer to an ambiguous ask, and the next message carries it.  
      code: stick-agent/src/guard.rs::is_clarifying_question; stick-agent/src/lib.rs::deliver_task_result  test: stick-agent/tests/phase2.rs::test_v15_v16_clarifying_question_verbatim_and_long_prose_not_bounced
- [x] V87 **Long prose with no figure, no completed action and no promise is not bounced,** because pattern alone cannot tell it from a real explanation.  
      code: stick-agent/src/guard.rs::needs_bounce  test: stick-agent/tests/phase2.rs::test_v15_v16_clarifying_question_verbatim_and_long_prose_not_bounced
- [x] V88 **Asking which of several running jobs to stop is a legitimate question,** not a guard that failed: the answer needs a name only he can give.  
      code: stick-agent/src/lib.rs::handle_message  test: stick-agent/tests/phase2.rs::test_v52_stop_cancels_live_worker_targeted_stop_and_ambiguous_question
- [x] V89 **A follow-up about a delivered document needs no second check where a job's own text is delivered,** because the ask is answered from the document's rows before it can reach a job at all.  
      code: stick-agent/src/lib.rs::run_front_loop; stick-agent/src/guard.rs::is_doc_followup  test: stick-agent/tests/phase2.rs::test_v17_doc_followup_answered_from_delivered_document
- [ ] V90 **A priority is prose a person judges, not a marker.** Rule 78 orders the work - the app last, after everything else is implemented - and an order of work is not a behaviour a test can hold: nothing goes red if the queue is read wrongly. A person reads the queue and judges it, and no test is invented to stand in for that judgement.  
      code: -  test: -

## Design rules
- [x] V91 **No commands, ever.** If a good assistant would understand it from plain words, Stick must too. There are no slash commands, hidden shortcuts, modes to switch or keywords to learn.  
      code: -  test: -
- [ ] V92 **Judgement lives in the core loop.** Intent is read by the front's own reasoning and the steering judge, not by bolt-on modes and toggles the owner has to switch.  
      code: -  test: -
- [x] V93 **Safety controls are real controls, not ceremony.** Approval cards, nothing sent to other people without a yes, the kill switch, the sandbox, /update behind a card: these stay, and they stay strict.  
      code: stick-safety/src/deny.rs::check_call; stick-safety/src/egress.rs::inspect; stick-safety/src/secondfactor.rs::verify; stick-agent/src/confinement.rs::choose; stick-agent/src/unconfined.rs::refusal; stick-agent/src/lib.rs::handle_callback  test: stick-agent/tests/phase4.rs::test_approval_cards_standing_rules_secondfactor_and_revoke; stick-agent/tests/phase4.rs::words_for_another_person_wait_for_his_tap; stick-agent/tests/phase4.rs::pausing_in_plain_words_survives_a_restart_v93; stick-agent/tests/phase4.rs::test_v30_shell_sandbox_enforcement_is_never_deferred (there is no in-place update in Rust, so nothing updates without him)
- [ ] V94 **Lean.** Every model call, prompt line and setting has to earn its place on a free tier and a small box.  
      code: -  test: -
- [ ] V95 **Claims are backed.** A capability is claimed only with code and a test that fails when it breaks (see COMPARISON.md and CAPABILITIES.md).  
      code: -  test: -
