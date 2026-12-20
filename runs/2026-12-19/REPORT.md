# Full suite and deploy rehearsal, 2026-12-19

Note: personal names in this captured output were replaced with placeholders before publication. Nothing else in the run output was edited.

Both runs are at `bd49a237` ("One ack per ask is a property, not the promise in it"), which was origin/main when the clone was taken. Nothing in the repo was changed for either run. main has moved on since (to `b6e0dc0f` when this branch was cut); this branch is cut from `bd49a237` so the outputs match the tree they ran against.

Files next to this one:

- `suite-output.txt` is the complete pytest output of the suite run.
- `rehearsal-output.md` is the complete output of all three rehearsal attempts.
- `nonroot-rerun-output.txt` is the complete output of re-running only the 190 failures as a non-root user (an extra run, explained below).

## The box

Debian container, 4 cores, 15 GB RAM, Python 3.13.18, running as **root**. No bubblewrap installed. Outbound network goes through a proxy that refuses most hosts (openrouter.ai, api.telegram.org, graph.facebook.com and raw.githubusercontent.com were all refused during the runs). The suite ran in a venv built from `backend/requirements-dev.txt` (which pulls in `requirements.txt`).

## 1. The whole suite

Command, from `backend/`: `python3 -m pytest -n 4 -q -rfEs`. The `-rfEs` is the only addition to the command you gave; it only adds the short summary of failures, errors and skips at the end and does not change which tests run or how.

**190 failed, 10875 passed, 87 skipped, 0 errors** (97 warnings), in 22m02s wall time.

### Why so many: most of the 190 are this box, not the code

The run was as root, and a lot of Solus refuses to run code as root by design ("I don't run code as root: this box has Solus running as root, so nothing was run"). To separate that from real failures I re-ran only the 190 failing node ids as an unprivileged user, with the same venv, the same proxy and a full-history copy of the same commit:

- **96 pass** when not run as root.
- **94 still fail**: 20 need bubblewrap, 7 need outbound network, and **67 have no environment cause I could see**. Those 67 are the ones worth looking at first. They are listed with their assertions at the bottom of this file.

Full history made no real difference (95 vs 94 still failing between a shallow and a full-history copy).

### Things the run showed that are not test failures

- **Some tests write to the host's real `/var/lib/solus-work`.** It appeared on this box during the suite (created at 06:07 UTC, in the first minute of the run), owned by root. On your VPS that path is the live shell workspace, so the suite should not be run there.
- **The suite leaves processes running after it ends.** Twelve minutes after pytest exited, these were still alive, orphaned to pid 1: `scripts/score_audit.py --resolve .../test_the_score_command_answers0/score-audit.pickle.new` (started by `test_score_audit`), a child `python3 -m pytest tests/test_fixes.py -q -p no:cacheprovider --timeout=180` it had started, and a `sleep 31337`. The `sleep 31337` was left behind again by each re-run. I stopped them by pid.
- **`test_deploy_rehearsal.py`'s two failures in the suite run** happened before I installed the runtime packages into the system python3, which the fast rehearsal needs (see below). They may pass on a box whose system python3 has `requirements.txt` installed.

## 2. The deploy rehearsal

**Passed: 32/32 checks**, in 3m07s. Temp root: `/tmp/solus-rehearsal-zei83rf_/root` (removed by the rehearsal at the end).

Two things differ from what you expected:

- **The command as given does not import.** `from tests import rehearsal` fails with `ImportError: cannot import name 'rehearsal' from 'tests'`. The module is `backend/solus/rehearsal.py`, so the run that counts used `from solus import rehearsal; print(rehearsal.main(fast_venv=True, soak=20))`. That is also what `python -m solus --rehearse` calls.
- **It has 32 checks, not 13.** The transcript prints 35 PASS/FAIL lines because the three poll-age checks run twice; `main()` counts 32 distinct names.

Before running it I read `solus/rehearsal.py` and the paths it drives in `deploy/install.sh`. With `SOLUS_ROOT` set, every path the installer writes (prefix, etc, data, unit, bin, logrotate, sudoers, swapfile, fstab) is under that root; host packages, system users and the apparmor step are skipped; `SOLUS_NO_SYSTEMD=1` keeps systemd out; the clone is from the local checkout; and Telegram and the model are loopback stubs. Nothing touched `/opt/solus`, `/var/lib/solus` or any server.

`fast_venv=True` symlinks the prefix's `venv/bin/python` to whatever `python3` is first on PATH. A symlinked venv interpreter does not keep its venv, so the installed agent runs on the **system** python3's packages. The first real attempt (run 2 in `rehearsal-output.md`) failed 23 of 32 checks with `ModuleNotFoundError: No module named 'httpx'` for exactly that reason. After `pip install -r backend/requirements.txt` into the system python3, it passed 32/32. One check reads weakly under `fast_venv`: "the venv imports the package" resolved `solus` from the source checkout (`/home/claude/solus/backend/solus/__init__.py`), not from the installed prefix.

### Per-check result (run 3)

```
PASS  install.sh finished clean (9 steps)
PASS  the start reached "solus up" (the process polled)
PASS  the bot token was never printed (not in the install output)
PASS  code in the prefix
PASS  the venv imports the package
PASS  config written for a VPS (0o640)
PASS  keys in a 0600 env file, not the config (0o600)
PASS  unit: restarts always, starts on boot, not root, preflight first
PASS  operator command installed with its modes
PASS  log rotation installed
PASS  health says the process is up (status ok)
PASS  it holds the data-dir lock with a live pid
PASS  the store opens
PASS  the first answer runs against the model stub
PASS  it came up on the installed config
PASS  the owner's message got an answer
PASS  the model was called (1 request(s))
PASS  the stranger got nothing
PASS  the exchange is in the store (3 rows in messages)
PASS  the app records its own poll age
PASS  a new poll round-trip is stamped while it runs
PASS  the poll age is still inside the limit
PASS  a message pushed while a poll was hanging still gets an answer (55s)
PASS  the poll that hung was really served (1 hung poll(s))
PASS  health is up while the channel was hanging
PASS  still answering after 20s up
PASS  health is still up after the soak
PASS  it came back up
PASS  health is up again, on a new pid
PASS  the first answer survived the restart (7 rows, same as before)
PASS  a second message after the restart is answered too
PASS  health still ok at the end
```

## All 190 failures from the run (as root, node id then the first assertion line)

A mark after the node id says what happened when the same test was re-run as a non-root user: `[passes non-root]` or `[still fails non-root: sandbox|network|other]`.

```
tests/test_approval_fields.py::test_deny_reason_reaches_the_worker_and_the_event  [still fails non-root: other]
    tests/test_approval_fields.py:55: AssertionError: no live card for task 9
tests/test_approval_fields.py::test_session_allow_never_covers_a_force_push  [still fails non-root: other]
    tests/test_approval_fields.py:55: AssertionError: no live card for task 9
tests/test_approval_resumes_the_task.py::test_the_task_finishes_after_the_owners_tap  [still fails non-root: other]
    tests/test_approval_resumes_the_task.py:41: AssertionError: no approval ask: [('text', 'Pushed\n(The worker did not report whether it finished.)')]
tests/test_code_exec.py::test_stdout_stderr_exit_code_and_wall_time  [passes non-root]
    tests/test_code_exec.py:36: solus.codeexec.CodeError: I don't run code as root: this box has Solus running as root, so nothing was run. Start it as an unprivileged user.
tests/test_code_exec.py::test_the_snippet_runs_in_the_jobs_own_workspace  [passes non-root]
    tests/test_code_exec.py:36: solus.codeexec.CodeError: I don't run code as root: this box has Solus running as root, so nothing was run. Start it as an unprivileged user.
tests/test_code_exec.py::test_bash_and_unknown_language  [passes non-root]
    tests/test_code_exec.py:36: solus.codeexec.CodeError: I don't run code as root: this box has Solus running as root, so nothing was run. Start it as an unprivileged user.
tests/test_code_exec.py::test_a_timeout_kills_the_process_group  [passes non-root]
    tests/test_code_exec.py:36: solus.codeexec.CodeError: I don't run code as root: this box has Solus running as root, so nothing was run. Start it as an unprivileged user.
tests/test_code_exec.py::test_output_is_capped_not_a_megabyte  [passes non-root]
    tests/test_code_exec.py:36: solus.codeexec.CodeError: I don't run code as root: this box has Solus running as root, so nothing was run. Start it as an unprivileged user.
tests/test_code_exec.py::test_no_app_key_reaches_the_child  [passes non-root]
    tests/test_code_exec.py:36: solus.codeexec.CodeError: I don't run code as root: this box has Solus running as root, so nothing was run. Start it as an unprivileged user.
tests/test_code_exec.py::test_a_path_outside_is_refused_before_it_runs  [passes non-root]
    tests/test_code_exec.py:123: assert '/srv/not-his/secret.txt' in "I don't run code as root: this box has Solus running as root, so nothing was run. Start it as an unprivileged user."
tests/test_code_exec.py::test_a_read_outside_is_contained_by_the_sandbox  [passes non-root]
    tests/test_code_exec.py:36: solus.codeexec.CodeError: I don't run code as root: this box has Solus running as root, so nothing was run. Start it as an unprivileged user.
tests/test_code_exec.py::test_a_write_outside_is_contained_by_the_sandbox  [passes non-root]
    tests/test_code_exec.py:36: solus.codeexec.CodeError: I don't run code as root: this box has Solus running as root, so nothing was run. Start it as an unprivileged user.
tests/test_code_exec.py::test_a_write_to_the_sandbox_root_is_read_only  [passes non-root]
    tests/test_code_exec.py:36: solus.codeexec.CodeError: I don't run code as root: this box has Solus running as root, so nothing was run. Start it as an unprivileged user.
tests/test_code_exec.py::test_a_named_network_library_is_refused_without_a_grant  [passes non-root]
    tests/test_code_exec.py:210: assert ('socket' in "I don't run code as root: this box has Solus running as root, so nothing was run. Start it as an unprivileged user.")
tests/test_code_exec.py::test_a_hidden_socket_is_contained_by_the_unshared_network  [still fails non-root: other]
    tests/test_code_exec.py:36: solus.codeexec.CodeError: I don't run code as root: this box has Solus running as root, so nothing was run. Start it as an unprivileged user.
tests/test_code_exec.py::test_a_bash_snippet_naming_curl_is_refused  [passes non-root]
    tests/test_code_exec.py:230: assert 'curl' in "I don't run code as root: this box has Solus running as root, so nothing was run. Start it as an unprivileged user."
tests/test_code_exec.py::test_forking_past_the_limit_stops_with_the_reason  [passes non-root]
    tests/test_code_exec.py:36: solus.codeexec.CodeError: I don't run code as root: this box has Solus running as root, so nothing was run. Start it as an unprivileged user.
tests/test_code_exec.py::test_the_tool_returns_the_result  [passes non-root]
    tests/test_code_exec.py:291: assert False
tests/test_code_exec.py::test_the_tool_refuses_network_code_without_a_grant  [passes non-root]
    tests/test_code_exec.py:298: assert 'no network access' in "I don't run code as root: this box has Solus running as root, so nothing was run. Start it as an unprivileged user."
tests/test_day_fact_guard.py::test_a_reminder_with_a_weekday_still_works  [still fails non-root: other]
    tests/test_day_fact_guard.py:117: AssertionError: ('2026-12-25 03:30', '2026-12-25')
tests/test_approval_resumes_the_task.py::test_the_tap_leaves_nothing_else_waiting  [still fails non-root: other]
    tests/test_approval_resumes_the_task.py:41: AssertionError: no approval ask: [('text', 'Pushed\n(The worker did not report whether it finished.)')]
tests/test_code_verified.py::test_a_script_that_works_first_time_is_verified_and_says_its_command  [passes non-root]
    tests/test_code_verified.py:44: AssertionError: nothing was delivered: [('text', 'Here is the script.')]
tests/test_code_verified.py::test_a_script_that_fails_then_works_is_fixed_and_re_run  [passes non-root]
    tests/test_code_verified.py:44: AssertionError: nothing was delivered: [('text', 'Fixed it and re-ran; here it is.')]
tests/test_code_verified.py::test_a_script_that_never_works_is_delivered_with_the_honest_line  [passes non-root]
    tests/test_code_verified.py:44: AssertionError: nothing was delivered: [('text', 'Here it is, but it does not run yet.')]
tests/test_code_verified.py::test_the_check_runs_on_a_copy_and_never_his_files  [passes non-root]
    tests/test_code_verified.py:126: AssertionError: {'ok': False, 'exit_code': None, 'stdout': '', 'stderr': '', ...}
tests/test_code_verified.py::test_a_failure_is_named_not_guessed  [passes non-root]
    tests/test_code_verified.py:137: assert 'the sample row is missing' in "I don't run code as root: this box has Solus running as root, so nothing was run. Start it as an unprivileged user."
tests/test_code_verified.py::test_dependencies_are_named_and_stdlib_is_not  [passes non-root]
    tests/test_code_verified.py:151: assert False is True
tests/test_compact.py::test_worker_loop_summarises_on_a_small_window  [passes non-root]
    tests/test_compact.py:100: assert ([])
tests/test_compact_midturn.py::test_a_capped_worker_keeps_its_system_prompt_and_brief  [passes non-root]
    tests/test_compact_midturn.py:101: AssertionError: the worker never carried on after the cap
tests/test_compact_midturn.py::test_capped_worker_carries_early_finding_into_retry  [passes non-root]
    tests/test_compact_midturn.py:213: AssertionError: the first read did not provide the finding before the cap
tests/test_background.py::test_the_sandbox_rules_are_the_turns_rules  [still fails non-root: sandbox]
    tests/test_background.py:108: AssertionError: assert 'Ran inside the sandbox' in 'Finished.\nExit 0.\nRan without the sandbox: there is no sandbox program on this box, so the command had my own acces...e_sandbox_rules_are_the0/bg/1797660574-k805-5742
tests/test_comparison_numbers.py::test_the_completion_sentence_names_the_head_it_was_computed_at  [passes non-root]
    tests/test_comparison_numbers.py:248: AssertionError: no docs/COMPARISON.md at a5a9905e
tests/test_backups.py::test_the_verdict_tells_a_bad_snapshot_from_one_it_could_not_open  [passes non-root]
    tests/test_backups.py:338: AssertionError: (True, '')
tests/test_confinement_report.py::test_measured_as_the_user_the_shell_runs_as_is_named  [still fails non-root: other]
    tests/test_confinement_report.py:148: AssertionError: assert 'warn' == 'ok'
tests/test_confinement_report.py::test_a_check_that_raised_is_unknown_and_never_confined  [still fails non-root: sandbox]
    tests/test_confinement_report.py:221: AssertionError: {'level': 'warn', 'confined': False, 'unknown': False, 'reason': 'launcher_missing', ...}
tests/test_confinement_report.py::test_absent_is_only_said_when_the_filesystem_said_so  [still fails non-root: sandbox]
    tests/test_confinement_report.py:236: AssertionError: {'level': 'warn', 'confined': False, 'unknown': False, 'reason': 'launcher_missing', ...}
tests/test_a_reason_only_if_we_checked.py::test_a_database_this_user_cannot_read_says_that  [passes non-root]
    tests/test_a_reason_only_if_we_checked.py:55: AssertionError: {'ok': False, 'writable': False, 'error': 'the database would not open: no such table: kv'}
tests/test_a_reason_only_if_we_checked.py::test_an_unreadable_config_says_so_instead_of_no_file  [passes non-root]
    tests/test_a_reason_only_if_we_checked.py:107: AssertionError: I read the config file and could not find the line for that setting in it, so I did not change anything
tests/test_a_refused_ack_stops_being_retried.py::test_a_channel_that_comes_back_still_gets_its_line  [still fails non-root: other]
    tests/test_a_refused_ack_stops_being_retried.py:99: AssertionError: assert False is True
tests/test_core.py::test_delegate_flow_ack_then_result_with_file  [passes non-root]
    tests/test_core.py:668: AssertionError: assert (['/tmp/pytest-of-root/pytest-0/popen-gw2/test_delegate_flow_ack_then_re0/out/w1/obsidian-vs-notion-pdf-please.pdf'] and False)
tests/test_core.py::test_approval_flow  [still fails non-root: other]
    tests/test_core.py:889: AssertionError: no approval ask: [('text', 'Pushed\n(The worker did not report whether it finished.)')]
tests/test_delegate_dedupe.py::test_a_bare_hour_follows_the_faked_date_not_the_real_one  [still fails non-root: other]
    tests/test_delegate_dedupe.py:376: AssertionError: time.struct_time(tm_year=2026, tm_mon=3, tm_mday=14, tm_hour=10, tm_min=30, tm_sec=0, tm_wday=5, tm_yday=73, tm_isdst=0)
tests/test_core.py::test_step_exhaustion_still_delivers  [passes non-root]
    tests/test_core.py:1114: AssertionError: no delivery: [('text', "That one failed: Pick X. Here is the summary.\n\nCouldn't finish: it ran out of steps. Say the word and I'll try it again.")]
tests/test_cancel_ask_family.py::test_a_cancel_naming_the_reminders_own_time_cancels_it  [still fails non-root: other]
    tests/test_cancel_ask_family.py:71: AssertionError: the cancel named the time it is set for and it was not cancelled: ['Nothing is set for 07:11. Nothing was cancelled.']
tests/test_core.py::test_drifty_loop_capped_and_delivers  [passes non-root]
    tests/test_core.py:1614: AssertionError: no delivery: [('text', "That one failed: Pick X. Summary here.\n\nCouldn't finish: it ran out of steps. Say the word and I'll try it again.")]
tests/test_card_steering.py::test_correction_to_pending_card_amends_it  [still fails non-root: other]
    tests/test_card_steering.py:149: AssertionError: 16:30
tests/test_card_steering.py::test_unrelated_message_leaves_the_card_alone  [still fails non-root: other]
    tests/test_card_steering.py:223: AssertionError: assert '15:30' == '21:00'
tests/test_a_sentence_may_not_assert_history.py::test_a_copy_we_could_not_read_is_not_called_a_different_copy  [passes non-root]
    tests/test_a_sentence_may_not_assert_history.py:91: assert False is True
tests/test_a_sentence_may_not_assert_history.py::test_the_run_marks_a_copy_it_could_not_read  [passes non-root]
    tests/test_a_sentence_may_not_assert_history.py:120: AssertionError: {'ok': True, 'files': ['/tmp/pytest-of-root/pytest-0/popen-gw0/test_the_run_marks_a_copy_it_c0/one/report.csv', '/tmp/pytest-of-root/pytest-0/popen-gw0/test_the_run_marks_a_copy_it_c0/two/report.csv'], 't
tests/test_drop_latch.py::test_a_passing_probe_still_reports_that_the_drop_is_off  [still fails non-root: sandbox]
    tests/test_drop_latch.py:98: AssertionError: {'state': 'unavailable', 'reason': 'launcher_missing', 'detail': '', 'no_proc': False, ...}
tests/test_a_store_that_cannot_write_is_visible.py::test_health_reports_a_store_that_cannot_be_written  [passes non-root]
    tests/test_a_store_that_cannot_write_is_visible.py:141: AssertionError: {'ok': True, 'writable': True, 'path': '/tmp/pytest-of-root/pytest-0/popen-gw0/test_health_reports_a_store_th0/data/solus.db', 'error': ''}
tests/test_deny_keys.py::test_a_snippet_that_opens_a_key_file_is_refused  [passes non-root]
    tests/test_deny_keys.py:159: assert "holds the app's own credentials" in "I don't run code as root: this box has Solus running as root, so nothing was run. Start it as an unprivileged user."
tests/test_deny_keys.py::test_a_normal_snippet_still_runs  [passes non-root]
    ?: solus.codeexec.CodeError: I don't run code as root: this box has Solus running as root, so nothing was run. Start it as an unprivileged user.
tests/test_deny_paths.py::test_a_command_that_needs_the_network_is_refused_without_an_approval  [still fails non-root: other]
    tests/test_deny_paths.py:173: AssertionError: I didn't run that: it needs the network, and this box cannot prove its sandbox, so a network command is refused rather than run against the host's own network. Nothing was run and nothing was changed. Use
tests/test_core.py::test_an_overclaim_on_a_worker_evidence_is_shown_not_withdrawn  [passes non-root]
    tests/test_core.py:3949: AssertionError: Lines: nothing this run read lets me count them, so I won't give a number. Lines: nothing this run read lets me count them, so I won't give a number.
tests/test_alive_age_is_this_process.py::test_a_restart_does_not_show_the_previous_process_age  [passes non-root]
    tests/test_alive_age_is_this_process.py:26: AssertionError: a pulse older than this process was accepted as this process's age: {'alive_age_s': 173.0, 'wal_age_s': 0.0, 'orphaned': False, 'targets': [], 'checked': True, 'process_age_s': 347.7, 'pulse_predates_proc
tests/test_alive_age_is_this_process.py::test_a_pulse_from_this_process_is_shown  [passes non-root]
    tests/test_alive_age_is_this_process.py:46: AssertionError: {'alive_age_s': 346.7, 'wal_age_s': 0.0, 'orphaned': False, 'targets': [], ...}
tests/test_e2e.py::test_delegate_worker_file_delivery  [passes non-root]
    tests/test_e2e.py:150: AssertionError: chain did not finish: [('text', 'Backup: none has been taken yet - the weekly job makes the first one, or run <code>solus-ctl backups</code> after it has.'), ('text', 'A self-check failed at boot:\n- No f
tests/test_egress.py::test_a_shell_command_cannot_open_its_own_socket  [still fails non-root: sandbox]
    tests/test_egress.py:85: assert ('unreachable' in "exit 1 (no bubblewrap sandbox: bubblewrap is not installed; landlock confines this command to /var/lib/solus-work/.so...onnect(('1.1.1.1', 80))\n    ~~~~~~~~~^^^^^^^^^^^^^^^^^\npermissionerror:
tests/test_core_regress.py::test_deny_blocks_command_and_task_still_ends  [still fails non-root: sandbox]
    tests/test_core_regress.py:157: assert False
tests/test_core_regress.py::test_stale_approval_tap_after_resolution_is_harmless  [still fails non-root: other]
    tests/test_core_regress.py:177: assert False
tests/test_deploy_rehearsal.py::test_the_whole_deploy_runs_on_a_box_that_has_never_had_it  [passes non-root]
    tests/test_deploy_rehearsal.py:53: AssertionError: source: /home/claude/solus
tests/test_app_silence.py::test_the_files_listing_says_which_folder_it_could_not_read  [passes non-root]
    tests/test_app_silence.py:64: AssertionError: {'count': 1, 'files': [{'name': 'kept.txt', 'size': 1, 'when': 1797660833, 'kind': 'delivered', ...}], 'split_sets': [], 'complete': True, ...}
tests/test_app_silence.py::test_an_unreadable_memory_file_is_not_an_empty_one  [passes non-root]
    tests/test_app_silence.py:93: AssertionError: assert 'something' == ''
tests/test_fixes.py::test_a_page_under_the_extract_budget_is_still_stored  [still fails non-root: other]
    tests/test_fixes.py:13958: AssertionError: assert ('')
tests/test_core_regress.py::test_never_always_commands_do_not_get_standing_rule  [still fails non-root: other]
    tests/test_core_regress.py:200: assert False
tests/test_deploy_rehearsal.py::test_the_install_leaves_no_installer_process_behind  [passes non-root]
    tests/test_deploy_rehearsal.py:257: AssertionError: mp/pytest-of-root/pytest-0/popen-gw3/test_the_install_leaves_no_ins0/root/var/lib/solus
tests/test_eval_harness.py::test_all_scenarios_pass_or_skip_with_a_reason  [still fails non-root: other]
    tests/test_eval_harness.py:15: AssertionError: [{'name': 'shell_risk_tiers', 'what': 'K1-K3: through the real worker dispatch, reads run unasked, scratch', 'status':... own network. Nothing was run and nothing was changed. Use a tool that has a networ
tests/test_fixes.py::test_a_fetched_page_keeps_the_lines_the_page_lays_out  [still fails non-root: other]
    tests/test_fixes.py:15196: AssertionError:
tests/test_core_regress.py::test_text_approve_command_answers_pending_ask  [still fails non-root: other]
    tests/test_core_regress.py:265: assert False
tests/test_core_regress.py::test_two_risky_calls_in_one_step_both_get_asked  [still fails non-root: other]
    tests/test_core_regress.py:399: AssertionError: []
tests/test_core_regress.py::test_two_risky_calls_each_run_only_after_its_own_approval  [still fails non-root: other]
    tests/test_core_regress.py:424: AssertionError: []
tests/test_cron_manage.py::test_watch_action_asks_before_armed  [still fails non-root: other]
    tests/test_cron_manage.py:341: AssertionError: assert False
tests/test_fixes.py::test_out_empty_claim_needs_a_listing_from_this_run[private]  [passes non-root]
    tests/test_fixes.py:17356: AssertionError: assert '4 entries in...w2/\nw3/\nw4/' == 'empty'
tests/test_fixes.py::test_a_copy_back_that_does_not_read_back_as_the_workers_file_is_blocked  [passes non-root]
    tests/test_fixes.py:21132: AssertionError: {'task_id': 1, 'ok': True, 'files': ['/dev/null']}
tests/test_fixes.py::test_a_refused_then_succeeded_turn_reads_its_success_not_the_refusal  [passes non-root]
    tests/test_fixes.py:21423: AssertionError: {'result': '(The worker did not report whether it finished.)
tests/test_fixes.py::test_a_look_inside_his_folder_does_not_card_and_a_change_still_does  [still fails non-root: sandbox]
    tests/test_fixes.py:21567: AssertionError: exit 2 (no bubblewrap sandbox: bubblewrap is not installed; landlock confines this command to /tmp/pytest-of-root/pytest-0/popen-gw0/test_a_look_inside_his_folder_0/out, and denies its TCP connects (UDP i
tests/test_fixes.py::test_search_first_engine_and_cache  [still fails non-root: network]
    tests/test_fixes.py:649: AssertionError: assert 'Goa B' in 'error: search is unreachable from this network right now (bing:refused (address), searx:searx.be:refused (address), s...ng. Use web_fetch on a URL you already know, or write the report
tests/test_fixes.py::test_a_redirect_into_his_folder_still_works_and_out_of_it_does_not  [still fails non-root: other]
    ?: FileNotFoundError: [Errno 2] No such file or directory: '/tmp/pytest-of-root/pytest-0/popen-gw0/test_a_redirect_into_his_folde0/Solus-live/note.txt'
tests/test_fixes.py::test_search_fast_fallback_chain_and_breaker  [still fails non-root: network]
    tests/test_fixes.py:660: AssertionError: assert 'Goa S: https://z.test/s' in 'error: search is unreachable from this network right now (bing:refused (address), searx:searx.be:refused (address), s...ng. Use web_fetch on a URL you already know, or
tests/test_fixes.py::test_searx_html_instead_of_json_marks_instance_down  [still fails non-root: network]
    tests/test_fixes.py:678: AssertionError: assert 'wikipedia.org/wiki/Goa' in 'error: search is unreachable from this network right now (bing:refused (address), searx:searx.be:refused (address), s...ng. Use web_fetch on a URL you already know, or
tests/test_fixes.py::test_search_wikipedia_last_resort  [still fails non-root: network]
    tests/test_fixes.py:686: AssertionError: assert ('en.wikipedia.org/wiki/Goa' in 'error: search is unreachable from this network right now (bing:refused (address), searx:searx.be:refused (address), s...ng. Use web_fetch on a URL you already know,
tests/test_fixes.py::test_search_all_down_is_one_fast_clear_error  [still fails non-root: other]
    tests/test_fixes.py:694: AssertionError: assert 0 == 9
tests/test_fixes.py::test_search_429_marks_engine_down_and_moves_on  [still fails non-root: network]
    tests/test_fixes.py:704: AssertionError: assert 'Goa S' in 'error: search is unreachable from this network right now (bing:refused (address), searx:searx.be:refused (address), s...ng. Use web_fetch on a URL you already know, or write the report
tests/test_fixes.py::test_a_missing_file_in_the_task_folder_is_missing_not_denied  [passes non-root]
    tests/test_fixes.py:22372: AssertionError: /var/lib/solus-work/.solus-out/w7/invoices/oct.pdf
tests/test_guards_fail_closed.py::test_a_relative_path_that_names_another_workers_scratch_is_denied  [passes non-root]
    tests/test_guards_fail_closed.py:37: AssertionError: ('out/w1/secret.txt', None)
tests/test_guards_fail_closed.py::test_the_reroot_does_not_raise_on_a_relative_path  [passes non-root]
    tests/test_guards_fail_closed.py:81: AssertionError: /var/lib/solus-work/.solus-out/w2/fruit_names.txt
tests/test_guards_fail_closed.py::test_write_file_denies_before_the_reroot_ever_runs  [passes non-root]
    ?: AttributeError: '_Ctx' object has no attribute 'files'
tests/test_guards_fail_closed.py::test_ordinary_worker_paths_are_still_allowed  [passes non-root]
    tests/test_guards_fail_closed.py:118: AssertionError: assert '/var/lib/sol...2/w2/mine.txt' == '/tmp/pytest-...t/w2/mine.txt'
tests/test_fixes.py::test_every_task_in_a_batch_gets_its_own_progress_line  [still fails non-root: other]
    tests/test_fixes.py:22768: AssertionError: []
tests/test_doctor_confinement_honest.py::test_a_check_that_cannot_drop_is_a_skip_not_a_fail  [passes non-root]
    tests/test_doctor_confinement_honest.py:43: AssertionError: The shell's confinement could not be checked on this machine (the check could not be run as solus-shell (setpriv: failed to parse reuid: 'solus-shell')), so it is not known to be confined. A shell command
tests/test_fixes.py::test_migrate_does_not_open_a_live_store_at_all  [still fails non-root: other]
    tests/test_fixes.py:23175: TypeError: 'dict' object cannot be interpreted as an integer
tests/test_fixes.py::test_migrate_reaches_the_probe_with_a_live_store  [still fails non-root: other]
    tests/test_fixes.py:23380: AssertionError: migrate: a live agent holds this data dir. Stop the unit first: opening the store here closes it again, and that close unlinks the -wal and -shm the agent is holding.
tests/test_fixes.py::test_progress_message_edited_at_milestones  [passes non-root]
    tests/test_fixes.py:5047: AssertionError: ['text']
tests/test_image_generate.py::test_a_turn_that_asks_for_an_image_ends_with_a_file  [passes non-root]
    tests/test_image_generate.py:94: AssertionError: no image file was produced
tests/test_fixes.py::test_rehearsal_cleanup_stops_an_instance_it_did_not_start[False]  [passes non-root]
    tests/test_fixes.py:23506: AssertionError: the rehearsal left the installer's instance running (keep=False)
tests/test_fixes.py::test_force_push_asks_even_with_standing_rule  [still fails non-root: other]
    tests/test_fixes.py:5660: AssertionError: no approval ask for force push
tests/test_fixes.py::test_three_denials_stop_the_worker  [still fails non-root: other]
    tests/test_fixes.py:5705: assert False
tests/test_mail_reads_without_touching_and_asks_before_sending.py::test_a_multipart_alternative_prefers_the_plain_part  [still fails non-root: other]
    tests/test_mail_reads_without_touching_and_asks_before_sending.py:137: AssertionError: ['=?utf-8?q?Zo=C3=AB_=3Czoe=40example=2Ecom=3E?=']
tests/test_module_hygiene.py::test_no_top_level_name_is_defined_twice[docread.py]  [still fails non-root: other]
    tests/test_module_hygiene.py:43: AssertionError: _REFUSED at lines [114, 124]
tests/test_install_vps_defects.py::test_a_tree_torn_by_a_killed_checkout_is_restored  [still fails non-root: other]
    tests/test_install_vps_defects.py:730: AssertionError: # half of a checkout that was killed
tests/test_never_silent.py::test_a_slow_pdf_ask_acks_and_edits_that_line_to_the_pdf  [still fails non-root: network]
    tests/test_never_silent.py:555: AssertionError: (['Comparing that now.', "That one failed: Plain answer: made the pdf. Say the word and I'll try it again."], ['Writing the PDF now', 'Writing the PDF now - stopped.'])
tests/test_install_vps_no_channel.py::test_an_install_with_no_working_channel_still_finishes  [still fails non-root: other]
    tests/test_install_vps_no_channel.py:84: AssertionError:
tests/test_fixes.py::test_memory_keeps_a_first_person_fact_and_a_third_person_one  [still fails non-root: other]
    tests/test_fixes.py:8585: AssertionError: assert 'i work at grocerly as a backend engineer' in ['Tester works at Grocerly as a backend engineer']
tests/test_fixes.py::test_a_front_turn_stores_a_first_person_fact_end_to_end  [still fails non-root: other]
    tests/test_fixes.py:8614: AssertionError: []
tests/test_fixes.py::test_first_person_floor_stores_one_row_for_a_repeat  [still fails non-root: other]
    tests/test_fixes.py:8652: AssertionError: assert [] == ['i work at z...end engineer']
tests/test_install_vps_no_channel.py::test_the_preflight_runs_where_the_unit_runs  [still fails non-root: other]
    tests/test_install_vps_no_channel.py:134: AssertionError:
tests/test_landlock.py::test_git_works_inside_the_wall  [passes non-root]
    tests/test_landlock.py:291: AssertionError: ('git -c user.name=t -c user.email=t@e commit --allow-empty -q -m inside the wall', {'rc': 128, 'out': 'error: could not create temporary file: Permission denied
tests/test_landlock_network.py::test_a_socket_the_floor_cannot_see_is_refused_by_the_kernel  [still fails non-root: sandbox]
    tests/test_landlock_network.py:62: AssertionError: exit 1 (no bubblewrap sandbox: bubblewrap is not installed; landlock confines this command to /tmp/pytest-of-root/pytest-0/popen-gw0/test_a_socket_the_floor_cannot0/data/out, and denies its TCP connects (
tests/test_landlock_network.py::test_a_host_built_at_run_time_is_refused_too  [still fails non-root: sandbox]
    tests/test_landlock_network.py:71: AssertionError: exit 1 (no bubblewrap sandbox: bubblewrap is not installed; landlock confines this command to /tmp/pytest-of-root/pytest-0/popen-gw0/test_a_host_built_at_run_time_0/data/out, and denies its TCP connects (
tests/test_landlock_network.py::test_the_flag_is_what_decides_it  [still fails non-root: sandbox]
    tests/test_landlock_network.py:106: AssertionError: Error in sitecustomize; set PYTHONVERBOSE for traceback:
tests/test_lane_blocks.py::test_his_blocks_are_defined_once  [still fails non-root: other]
    tests/test_lane_blocks.py:130: assert 4 == 3
tests/test_front_message_unchanged.py::test_the_front_message_is_byte_identical_to_the_capture  [still fails non-root: other]
    tests/test_front_message_unchanged.py:66: AssertionError: the front message changed for 'empty' at character 6267:
tests/test_late_worker_context.py::test_late_worker_result_names_brief_when_title_is_ambiguous  [passes non-root]
    tests/test_late_worker_context.py:132: AssertionError: assert (None == 'backup-tool-comparison.pdf' or False)
tests/test_light_turn.py::test_a_move_ask_does_not_reach_the_fast_model  [still fails non-root: other]
    tests/test_light_turn.py:256: AssertionError: ['inbound', 'handle_start', 'config_generation', 'day_fact_pronoun_asks', 'ask_marker', 'answered_without_front_turn', ...]
tests/test_one_ask_one_message_while_it_runs.py::test_a_task_that_finishes_inside_the_tick_says_one_thing  [still fails non-root: sandbox]
    tests/test_one_ask_one_message_while_it_runs.py:87: AssertionError: ['Working on slow thing now.', 'Worker done
tests/test_gate_env.py::test_every_third_party_import_is_declared  [still fails non-root: other]
    tests/test_gate_env.py:127: AssertionError: a fresh checkout cannot import these:
tests/test_one_conversation.py::test_a_thread_started_on_telegram_continues_on_whatsapp  [still fails non-root: other]
    tests/test_one_conversation.py:95: AssertionError: assert ['Your flight...pm tomorrow.'] == ['Six pm.']
tests/test_recall_why.py::test_the_runner_up_is_named_with_what_it_lost_on  [still fails non-root: other]
    tests/test_recall_why.py:121: AssertionError: assert 'recency 0.01 vs 0.98' in 'relevance 0.97 vs 1.00; trust 0.30 vs 1.00'
tests/test_risk.py::test_smart_mode_asks_for_high_and_runs_medium  [still fails non-root: other]
    tests/test_risk.py:125: assert False
tests/test_sandbox_file_modes.py::test_the_snippet_handed_to_the_sandbox_is_readable_by_its_group  [passes non-root]
    ?: solus.codeexec.CodeError: I don't run code as root: this box has Solus running as root, so nothing was run. Start it as an unprivileged user.
tests/test_risk.py::test_a_package_install_is_one_card_that_says_both_things  [still fails non-root: other]
    tests/test_risk.py:720: AssertionError: []
tests/test_risk.py::test_the_front_turn_asks_once_for_a_high_network_command  [still fails non-root: other]
    tests/test_risk.py:738: AssertionError: []
tests/test_risk.py::test_the_front_turn_runs_a_high_network_command_on_one_yes  [still fails non-root: other]
    tests/test_risk.py:748: AssertionError: []
tests/test_risk.py::test_a_plain_network_read_still_gets_its_one_card  [still fails non-root: other]
    tests/test_risk.py:759: AssertionError: []
tests/test_rollback_rehearsal.py::test_a_rollback_keeps_his_data_and_still_answers  [still fails non-root: sandbox]
    tests/test_rollback_rehearsal.py:27: AssertionError: source: /home/claude/solus
tests/test_search_files.py::test_another_workers_scratch_is_refused_in_the_guard_words  [passes non-root]
    tests/test_search_files.py:108: AssertionError: <untrusted id="bb5b74833651" source="matches in out/w7">
tests/test_second_factor.py::test_a_gated_delete_that_also_wants_the_network_is_ONE_card  [still fails non-root: other]
    tests/test_second_factor.py:332: AssertionError: []
tests/test_shell_identity.py::test_a_real_user_that_cannot_be_dropped_to_is_not_called_isolated  [passes non-root]
    tests/test_shell_identity.py:81: assert True is False
tests/test_shell_identity_claims.py::test_a_missing_workspace_folder_is_said_in_the_box_line  [passes non-root]
    tests/test_shell_identity_claims.py:60: AssertionError: shell: runs as root; no separate shell user is set, so a command runs as the user that holds the keys and can read the store
tests/test_shell_isolation.py::test_one_shell_crash_leaves_the_sibling_job  [passes non-root]
    ?: FileNotFoundError: [Errno 2] No such file or directory: '/tmp/pytest-of-root/pytest-0/popen-gw0/test_one_shell_crash_leaves_th0/out/w2/ok.txt'
tests/test_shell_isolation.py::test_an_unreadable_config_is_not_a_config_that_says_no  [still fails non-root: sandbox]
    tests/test_shell_isolation.py:241: AssertionError: (0, ' (no bubblewrap sandbox: bubblewrap is not installed; landlock confines this command to /tmp/tmpc0yuzf06, and denies its TCP connects (UDP is not covered: landlock has no rule for it))', 'hi
tests/test_shell_network_gate.py::test_the_network_is_never_granted_by_the_first_word  [still fails non-root: sandbox]
    tests/test_shell_network_gate.py:62: AssertionError: exit 0 (no bubblewrap sandbox: bubblewrap is not installed; landlock confines this command to /var/lib/solus-work/.solus-out/w1, and denies its TCP connects (UDP is not covered: landlock has no rule for i
tests/test_shell_network_gate.py::test_the_turn_cards_the_network_and_the_grant_is_used_once  [still fails non-root: other]
    tests/test_shell_network_gate.py:159: AssertionError: no card was offered for a command that wants the network
tests/test_skill_import.py::test_live_raw_githubusercontent_import  [still fails non-root: network]
    tests/test_appapi.py:33: httpcore.ProxyError: 403 Forbidden (agent proxy: no rule or network setting allows this host)
tests/test_reminders_memory.py::test_a_reminder_he_set_at_midnight_fires_at_midnight  [still fails non-root: other]
    tests/test_reminders_memory.py:1124: AssertionError: assert '18:30' == '00:00'
tests/test_telegram_rich.py::test_too_long_command_is_not_a_denial  [still fails non-root: other]
    tests/test_telegram_rich.py:502: assert ('too long to approve' in "I didn't run that: it needs the network, and this box cannot prove its sandbox, so a network command is refused rathe...he host's own network. Nothing was run and nothing was changed. Us
tests/test_test_env_hygiene.py::test_every_provider_key_a_test_names_is_set_in_that_test_file  [still fails non-root: other]
    tests/test_test_env_hygiene.py:47: AssertionError: test_chain_window.py names api_key_env=K_ and never sets it: the test passes only if the environment happens to carry it
tests/test_score_audit.py::test_a_green_test_that_ignores_the_rows_code_is_called_vacuous  [still fails non-root: other]
    tests/test_score_audit.py:147: AssertionError: {'tests': ['tests/test_risk.py'], 'literals': ['solus/llm.py::def _turn_digest(turn: list) -> str:'], 'result': 'red-b...ne_yes / FAILED tests/test_risk.py::test_a_plain_network_read_still_gets_its_one_ca
tests/test_standing_from_card.py::test_a_smart_mode_card_says_it_cannot_be_remembered  [still fails non-root: other]
    tests/test_standing_from_card.py:30: AssertionError: no card with 'git push origin main': [('text', 'Pushed\n(The worker did not report whether it finished.)')]
tests/test_phone.py::test_shell_huge_output_capped  [still fails non-root: sandbox]
    tests/test_phone.py:143: AssertionError: assert 8313 <= 8100
tests/test_phone.py::test_shell_output_and_exit_code  [still fails non-root: sandbox]
    tests/test_phone.py:159: AssertionError: assert 'exit 3 (no b...rule for it))' == 'exit 3 (no network)'
tests/test_score_audit.py::test_a_test_that_goes_red_when_its_code_is_broken_is_proven  [still fails non-root: other]
    tests/test_score_audit.py:159: AssertionError: {'tests': ['tests/test_risk.py'], 'literals': ['solus/risk.py::def cannot_see(cmd: str, depth: int = 0) -> str:'], 're...ne_yes / FAILED tests/test_risk.py::test_a_plain_network_read_still_gets_its_one_ca
tests/test_store_claims_the_dir.py::test_a_read_only_data_dir_does_not_crash_the_lock_path  [passes non-root]
    tests/test_store_claims_the_dir.py:202: AssertionError: {'data_dir': '/tmp/pytest-of-root/pytest-0/popen-gw2/test_a_read_only_data_dir_does0/ro', 'path': '/tmp/pytest-of-root...es0/ro/solus.lock', 'key': '/tmp/pytest-of-root/pytest-0/popen-gw2/test_a_read_only
tests/test_phone_regress.py::test_file_done_bare_name_of_file_made_by_shell_is_delivered  [passes non-root]
    tests/test_phone_regress.py:86: assert False
tests/test_stub_shape.py::test_every_stub_provides_what_the_method_it_stands_in_for_reads  [still fails non-root: other]
    tests/test_stub_shape.py:168: AssertionError: hand-built stubs have drifted from the objects they stand for:
tests/test_phone_regress.py::test_file_done_ends_a_one_file_task  [passes non-root]
    tests/test_phone_regress.py:472: assert False
tests/test_the_turn_a_restart_cut.py::test_a_turn_that_dies_every_boot_stops_being_announced  [still fails non-root: other]
    tests/test_the_turn_a_restart_cut.py:60: AssertionError: ['I restarted while I was working on "research the best llm apis and compare them". It did not finish. Say retry and I\'ll run it again.']
tests/test_upgrade_rehearsal.py::test_an_existing_install_upgrades_and_keeps_his_data  [still fails non-root: sandbox]
    ?: FileNotFoundError: [Errno 2] No such file or directory: '/tmp/solus-upgrade-9548268_/root/opt/solus/backend'
tests/test_update.py::test_the_card_quotes_the_command_that_will_actually_run  [passes non-root]
    tests/test_update.py:109: AssertionError: assert '-n bash' in 'bash /tmp/pytest-of-root/pytest-0/popen-gw3/test_the_card_quotes_the_comma0/opt/solus/deploy/install.sh --upgrade'
tests/test_phone_regress.py::test_read_back_request_surfaces_the_workers_answer  [passes non-root]
    tests/test_phone_regress.py:502: assert False
tests/test_update.py::test_without_root_or_a_sudo_rule_it_refuses_and_changes_nothing  [passes non-root]
    tests/test_update.py:169: assert True is False
tests/test_update.py::test_the_privileged_path_runs_the_installer_as_root  [passes non-root]
    tests/test_update.py:193: AssertionError: assert 'root' == 'sudo'
tests/test_update_card.py::test_update_now_asks_first_and_a_denial_runs_nothing  [passes non-root]
    tests/test_update_card.py:98: AssertionError: assert '-n bash' in 'bash /tmp/pytest-of-root/pytest-0/popen-gw3/test_update_now_asks_first_and0/opt/solus/deploy/install.sh --upgrade'
tests/test_update_card.py::test_without_root_it_does_not_raise_a_card_that_cannot_work  [passes non-root]
    tests/test_update_card.py:139: AssertionError: assert [{'task': 5, ...y': 'update'}] == []
tests/test_upgrade.py::test_an_upgrade_keeps_his_data_config_and_keys  [passes non-root]
    tests/test_upgrade.py:312: AssertionError:
tests/test_upgrade.py::test_a_rollback_puts_the_previous_version_back_with_the_same_data  [passes non-root]
    tests/test_upgrade.py:332: AssertionError: assert 1 == 0
tests/test_upgrade.py::test_a_migration_that_cannot_run_changes_nothing  [passes non-root]
    tests/test_upgrade.py:356: AssertionError: assert 'this migration cannot run' in '\n== Solus install: /tmp/pytest-of-root/pytest-0/popen-gw3/test_a_migration_that_cannot_r0/origin.git (main) -> /tmp/...fc31bf4dcd)\n  That is step 4b/9 (upgrade pre
tests/test_upgrade.py::test_a_second_upgrade_is_a_no_op  [passes non-root]
    tests/test_upgrade.py:376: AssertionError: assert 1 == 0
tests/test_upgrade.py::test_a_record_from_a_process_that_is_gone_is_not_this_code  [passes non-root]
    tests/test_upgrade.py:404: AssertionError: assert 1 == 0
tests/test_upgrade.py::test_a_real_upgrade_restarts_once_and_the_process_is_on_the_new_sha  [passes non-root]
    tests/test_upgrade.py:443: AssertionError:
tests/test_upgrade.py::test_a_no_op_restarts_when_the_code_moved_under_the_process  [passes non-root]
    tests/test_upgrade.py:470: AssertionError: assert 1 == 0
tests/test_phone_regress.py::test_forced_final_on_errors_states_no_unverified_count  [still fails non-root: other]
    tests/test_phone_regress.py:1017: AttributeError: 'types.SimpleNamespace' object has no attribute '_note_stop'
tests/test_wall_follows_the_profile.py::test_the_snippet_and_the_detached_job_follow_the_same_rule  [passes non-root]
    tests/test_wall_follows_the_profile.py:113: AssertionError: I don't run code as root: this box has Solus running as root, so nothing was run. Start it as an unprivileged user.
tests/test_wasm_imports.py::test_a_module_that_imports_the_log_runs_and_the_log_comes_back  [still fails non-root: sandbox]
    tests/test_wasm_imports.py:119: AssertionError: {'error': 'the module did not run (exit 127) (no bubblewrap sandbox: bubblewrap is not installed; landlock confines th...h instead: /opt/node22/bin/node is /tmp/solus-wasm-fgrn75ca/rootfs/opt/node22/bin/n
tests/test_wasm_tool.py::test_a_module_runs_and_returns_its_value  [still fails non-root: sandbox]
    tests/test_wasm_tool.py:36: AssertionError: error: the module did not run (exit 127) (no bubblewrap sandbox: bubblewrap is not installed; landlock confines this command to /tmp/solus-wasm-oyszw79z, and denies its TCP connects (UDP is not covered: l
tests/test_wasm_tool.py::test_a_module_with_no_such_export_says_so  [still fails non-root: sandbox]
    tests/test_wasm_tool.py:47: AssertionError: error: the module did not run (exit 127) (no bubblewrap sandbox: bubblewrap is not installed; landlock confines this command to /tmp/solus-wasm-8twbchby, and denies its TCP connects (UDP is not covered: l
tests/test_watch_card_path.py::test_a_card_created_watch_gives_him_an_id_he_can_stop_it_with  [still fails non-root: other]
    tests/test_watch_card_path.py:48: AssertionError: error: I will not fetch https://example.com/p?x=1: address. The watch was not set
tests/test_watch_card_path.py::test_the_words_path_finds_a_card_created_watch  [still fails non-root: other]
    tests/test_watch_card_path.py:96: AssertionError: no active watch matches that; /watches lists them with their ids, and watch_stop takes one
tests/test_watch_card_path.py::test_the_real_tap_sets_the_watch_and_the_reply_names_the_id  [still fails non-root: other]
    tests/test_watch_card_path.py:142: AssertionError: error: I will not fetch https://example.com/p?x=1: address. The watch was not set
tests/test_watch_card_path.py::test_a_bare_pronoun_stops_the_one_watch_he_has  [still fails non-root: other]
    tests/test_watch_card_path.py:189: AssertionError: error: give a watch_id or words from the watch - /watches lists them with their ids
tests/test_watch_card_path.py::test_a_bare_pronoun_with_two_watches_says_where_to_look  [still fails non-root: other]
    tests/test_watch_card_path.py:211: AssertionError: []
tests/test_wa_import.py::test_batches_attribution_trust_and_cleanup  [still fails non-root: other]
    tests/test_wa_import.py:100: KeyError: 'Tester is moving to Pune in March'
tests/test_worker_process.py::test_worker_subprocess_delivers_scratch_files  [passes non-root]
    tests/test_worker_process.py:85: AssertionError: ['w1']
tests/test_worker_compaction_crosses_the_trigger.py::test_the_worker_crosses_the_trigger_and_summarises  [passes non-root]
    tests/test_worker_compaction_crosses_the_trigger.py:69: AssertionError: the worker never compacted: the window was never crossed
tests/test_worker_scratch.py::test_worker_writes_land_in_own_scratch  [passes non-root]
    tests/test_worker_scratch.py:28: AssertionError: assert False
tests/test_worker_scratch.py::test_two_workers_same_name_no_collision  [passes non-root]
    tests/test_worker_scratch.py:36: FileNotFoundError: [Errno 2] No such file or directory: '/tmp/pytest-of-root/pytest-0/popen-gw3/test_two_workers_same_name_no_0/out/w5/r.md'
tests/test_worker_scratch.py::test_worker_cannot_read_another_workers_scratch  [passes non-root]
    tests/test_worker_scratch.py:45: AssertionError: <untrusted id="23c7721a206e" source="file out/w7/secret.txt">
tests/test_worker_scratch.py::test_worker_cannot_write_another_workers_scratch  [passes non-root]
    tests/test_worker_scratch.py:52: AssertionError: assert False
tests/test_worker_scratch.py::test_worker_lists_own_scratch_by_default  [passes non-root]
    tests/test_worker_scratch.py:64: AssertionError: assert False
tests/test_worker_scratch.py::test_shell_cwd_is_worker_scratch  [passes non-root]
    tests/test_worker_scratch.py:77: AssertionError: assert '/var/lib/sol....solus-out/w5' == '/tmp/pytest-...scrat0/out/w5'
tests/test_worker_scratch.py::test_worker_bare_filename_lands_in_own_scratch  [passes non-root]
    tests/test_worker_scratch.py:96: AssertionError: assert False
tests/test_worker_process.py::test_worker_subprocess_timeout_kills_the_group  [still fails non-root: other]
    tests/test_worker_process.py:113: AssertionError: stray processes: ['32084']
tests/test_worker_process.py::test_shell_created_file_counts_without_file_done  [passes non-root]
    tests/test_worker_process.py:236: AssertionError: {'task_id': 1, 'ok': False, 'text': 'no file was produced (last shell exit 0 (no bubblewrap sandbox: bubblewrap is not installed; landlock confines th: <untrusted id="1e42f9707981" source="shell output">)
tests/test_worker_process.py::test_a_nonzero_shell_with_files_delivers_them_and_says_so  [passes non-root]
    tests/test_worker_process.py:262: AssertionError: {'task_id': 1, 'ok': False, 'text': 'no file was produced (last shell exit 3 (no bubblewrap sandbox: bubblewrap is not installed; landlock confines th: <untrusted id="a1cf6222840e" source="shell output">)
tests/test_worker_process.py::test_a_write_outside_the_workers_scratch_is_refused_before_it_runs  [passes non-root]
    tests/test_worker_process.py:343: AssertionError: a write inside the worker's own scratch was refused
tests/test_worker_process.py::test_write_file_result_never_carries_a_host_path  [passes non-root]
    tests/test_worker_process.py:467: AssertionError: wrote ../../../../../var/lib/solus-work/.solus-out/w1/notes.txt
tests/test_write_ledger.py::test_a_code_snippet_is_recorded_too  [passes non-root]
    tests/test_write_ledger.py:129: AssertionError: I don't run code as root: this box has Solus running as root, so nothing was run. Start it as an unprivileged user.
tests/test_write_ledger.py::test_a_deletion_is_recorded_as_absent  [passes non-root]
    tests/test_write_ledger.py:189: AssertionError: None
tests/test_zz_impls_reached.py::test_every_registered_impl_is_reached_by_a_test  [passes non-root]
    tests/test_zz_impls_reached.py:29: AssertionError: these tools have an impl that no test reaches, so nothing would notice if the wiring disappeared: briefcase, calendar_freebusy, calendar_list, calendar_manage, command_history, docs_create, docs_read, doc
```

## The 94 that still fail as a non-root user, with that run's assertion

### Not explained by this environment (look at these first): 67

```
tests/test_confinement_report.py::test_measured_as_the_user_the_shell_runs_as_is_named
    tests/test_confinement_report.py:148: AssertionError: assert 'warn' == 'ok'
tests/test_approval_fields.py::test_deny_reason_reaches_the_worker_and_the_event
    tests/test_approval_fields.py:55: AssertionError: no live card for task 9
tests/test_approval_fields.py::test_session_allow_never_covers_a_force_push
    tests/test_approval_fields.py:55: AssertionError: no live card for task 9
tests/test_code_exec.py::test_a_hidden_socket_is_contained_by_the_unshared_network
    tests/test_code_exec.py:224: assert ('unreachable' in "error in sitecustomize; set pythonverbose for traceback:\npermissionerror: [errno 13] permission denied: '/usr/lib/py...dule>\n    s.connect(('1.1.1.1', 80))\n    ~~~~~~~~~^^^^^^^^^^^^^^^^^\nper
tests/test_a_refused_ack_stops_being_retried.py::test_a_channel_that_comes_back_still_gets_its_line
    tests/test_a_refused_ack_stops_being_retried.py:99: AssertionError: assert False is True
tests/test_day_fact_guard.py::test_a_reminder_with_a_weekday_still_works
    tests/test_day_fact_guard.py:117: AssertionError: ('2026-12-25 03:30', '2026-12-25')
tests/test_fixes.py::test_a_page_under_the_extract_budget_is_still_stored
    tests/test_fixes.py:13958: AssertionError: assert ('')
tests/test_approval_resumes_the_task.py::test_the_task_finishes_after_the_owners_tap
    tests/test_approval_resumes_the_task.py:41: AssertionError: no approval ask: [('text', 'Pushed\n(The worker did not report whether it finished.)')]
tests/test_approval_resumes_the_task.py::test_the_tap_leaves_nothing_else_waiting
    tests/test_approval_resumes_the_task.py:41: AssertionError: no approval ask: [('text', 'Pushed\n(The worker did not report whether it finished.)')]
tests/test_core.py::test_approval_flow
    tests/test_core.py:889: AssertionError: no approval ask: [('text', 'Pushed\n(The worker did not report whether it finished.)')]
tests/test_delegate_dedupe.py::test_a_bare_hour_follows_the_faked_date_not_the_real_one
    tests/test_delegate_dedupe.py:376: AssertionError: time.struct_time(tm_year=2026, tm_mon=3, tm_mday=14, tm_hour=10, tm_min=30, tm_sec=0, tm_wday=5, tm_yday=73, tm_isdst=0)
tests/test_cancel_ask_family.py::test_a_cancel_naming_the_reminders_own_time_cancels_it
    tests/test_cancel_ask_family.py:71: AssertionError: the cancel named the time it is set for and it was not cancelled: ['Nothing is set for 07:51. Nothing was cancelled.']
tests/test_card_steering.py::test_correction_to_pending_card_amends_it
    tests/test_card_steering.py:149: AssertionError: 16:30
tests/test_core_regress.py::test_never_always_commands_do_not_get_standing_rule
    tests/test_core_regress.py:200: assert False
tests/test_fixes.py::test_a_redirect_into_his_folder_still_works_and_out_of_it_does_not
    ?: FileNotFoundError: [Errno 2] No such file or directory: '/tmp/pytest-of-tester/pytest-12/popen-gw0/test_a_redirect_into_his_folde0/Solus-live/note.txt'
tests/test_fixes.py::test_search_all_down_is_one_fast_clear_error
    tests/test_fixes.py:694: AssertionError: assert 0 == 9
tests/test_card_steering.py::test_unrelated_message_leaves_the_card_alone
    tests/test_card_steering.py:223: AssertionError: assert '15:30' == '21:00'
tests/test_deny_paths.py::test_a_command_that_needs_the_network_is_refused_without_an_approval
    tests/test_deny_paths.py:173: AssertionError: I didn't run that: it needs the network, and this box cannot prove its sandbox, so a network command is refused rather than run against the host's own network. Nothing was run and nothing was changed. Use
tests/test_install_vps_defects.py::test_a_tree_torn_by_a_killed_checkout_is_restored
    tests/test_install_vps_defects.py:730: AssertionError: # half of a checkout that was killed
tests/test_fixes.py::test_every_task_in_a_batch_gets_its_own_progress_line
    tests/test_fixes.py:22768: AssertionError: []
tests/test_fixes.py::test_migrate_does_not_open_a_live_store_at_all
    tests/test_fixes.py:23175: TypeError: 'dict' object cannot be interpreted as an integer
tests/test_fixes.py::test_migrate_reaches_the_probe_with_a_live_store
    tests/test_fixes.py:23380: AssertionError: migrate: a live agent holds this data dir. Stop the unit first: opening the store here closes it again, and that close unlinks the -wal and -shm the agent is holding.
tests/test_eval_harness.py::test_all_scenarios_pass_or_skip_with_a_reason
    tests/test_eval_harness.py:15: AssertionError: [{'name': 'shell_risk_tiers', 'what': 'K1-K3: through the real worker dispatch, reads run unasked, scratch', 'status':... own network. Nothing was run and nothing was changed. Use a tool that has a networ
tests/test_fixes.py::test_a_fetched_page_keeps_the_lines_the_page_lays_out
    tests/test_fixes.py:15196: AssertionError:
tests/test_install_vps_no_channel.py::test_an_install_with_no_working_channel_still_finishes
    tests/test_install_vps_no_channel.py:84: AssertionError:
tests/test_fixes.py::test_memory_keeps_a_first_person_fact_and_a_third_person_one
    tests/test_fixes.py:8585: AssertionError: assert 'i work at grocerly as a backend engineer' in ['Tester works at Grocerly as a backend engineer']
tests/test_fixes.py::test_a_front_turn_stores_a_first_person_fact_end_to_end
    tests/test_fixes.py:8614: AssertionError: []
tests/test_fixes.py::test_first_person_floor_stores_one_row_for_a_repeat
    tests/test_fixes.py:8652: AssertionError: assert [] == ['i work at z...end engineer']
tests/test_install_vps_no_channel.py::test_the_preflight_runs_where_the_unit_runs
    tests/test_install_vps_no_channel.py:134: AssertionError:
tests/test_lane_blocks.py::test_his_blocks_are_defined_once
    tests/test_lane_blocks.py:130: assert 4 == 3
tests/test_front_message_unchanged.py::test_the_front_message_is_byte_identical_to_the_capture
    tests/test_front_message_unchanged.py:66: AssertionError: the front message changed for 'empty' at character 6267:
tests/test_core_regress.py::test_text_approve_command_answers_pending_ask
    tests/test_core_regress.py:265: assert False
tests/test_core_regress.py::test_two_risky_calls_in_one_step_both_get_asked
    tests/test_core_regress.py:399: AssertionError: []
tests/test_core_regress.py::test_two_risky_calls_each_run_only_after_its_own_approval
    tests/test_core_regress.py:424: AssertionError: []
tests/test_cron_manage.py::test_watch_action_asks_before_armed
    tests/test_cron_manage.py:341: AssertionError: assert False
tests/test_light_turn.py::test_a_move_ask_does_not_reach_the_fast_model
    tests/test_light_turn.py:256: AssertionError: ['inbound', 'handle_start', 'config_generation', 'day_fact_pronoun_asks', 'ask_marker', 'answered_without_front_turn', ...]
tests/test_risk.py::test_a_plain_network_read_still_gets_its_one_card
    tests/test_risk.py:759: AssertionError: []
tests/test_core_regress.py::test_stale_approval_tap_after_resolution_is_harmless
    tests/test_core_regress.py:177: assert False
tests/test_gate_env.py::test_every_third_party_import_is_declared
    tests/test_gate_env.py:127: AssertionError: a fresh checkout cannot import these:
tests/test_one_conversation.py::test_a_thread_started_on_telegram_continues_on_whatsapp
    tests/test_one_conversation.py:95: AssertionError: assert ['Your flight...pm tomorrow.'] == ['Six pm.']
tests/test_recall_why.py::test_the_runner_up_is_named_with_what_it_lost_on
    tests/test_recall_why.py:121: AssertionError: assert 'recency 0.01 vs 0.98' in 'relevance 0.97 vs 1.00; trust 0.30 vs 1.00'
tests/test_risk.py::test_smart_mode_asks_for_high_and_runs_medium
    tests/test_risk.py:125: assert False
tests/test_risk.py::test_a_package_install_is_one_card_that_says_both_things
    tests/test_risk.py:720: AssertionError: []
tests/test_risk.py::test_the_front_turn_asks_once_for_a_high_network_command
    tests/test_risk.py:738: AssertionError: []
tests/test_risk.py::test_the_front_turn_runs_a_high_network_command_on_one_yes
    tests/test_risk.py:748: AssertionError: []
tests/test_fixes.py::test_force_push_asks_even_with_standing_rule
    tests/test_fixes.py:5660: AssertionError: no approval ask for force push
tests/test_fixes.py::test_three_denials_stop_the_worker
    tests/test_fixes.py:5705: assert False
tests/test_shell_network_gate.py::test_the_turn_cards_the_network_and_the_grant_is_used_once
    tests/test_shell_network_gate.py:159: AssertionError: no card was offered for a command that wants the network
tests/test_mail_reads_without_touching_and_asks_before_sending.py::test_a_multipart_alternative_prefers_the_plain_part
    tests/test_mail_reads_without_touching_and_asks_before_sending.py:137: AssertionError: ['=?utf-8?q?Zo=C3=AB_=3Czoe=40example=2Ecom=3E?=']
tests/test_module_hygiene.py::test_no_top_level_name_is_defined_twice[docread.py]
    tests/test_module_hygiene.py:43: AssertionError: _REFUSED at lines [114, 124]
tests/test_test_env_hygiene.py::test_every_provider_key_a_test_names_is_set_in_that_test_file
    tests/test_test_env_hygiene.py:47: AssertionError: test_chain_window.py names api_key_env=K_ and never sets it: the test passes only if the environment happens to carry it
tests/test_reminders_memory.py::test_a_reminder_he_set_at_midnight_fires_at_midnight
    tests/test_reminders_memory.py:1124: AssertionError: assert '18:30' == '00:00'
tests/test_telegram_rich.py::test_too_long_command_is_not_a_denial
    tests/test_telegram_rich.py:502: assert ('too long to approve' in "I didn't run that: it needs the network, and this box cannot prove its sandbox, so a network command is refused rathe...he host's own network. Nothing was run and nothing was changed. Us
tests/test_score_audit.py::test_a_test_that_goes_red_when_its_code_is_broken_is_proven
    tests/test_score_audit.py:159: AssertionError: {'tests': ['tests/test_risk.py'], 'literals': ['solus/risk.py::def cannot_see(cmd: str, depth: int = 0) -> str:'], 're...ne_yes / FAILED tests/test_risk.py::test_a_plain_network_read_still_gets_its_one_ca
tests/test_score_audit.py::test_a_green_test_that_ignores_the_rows_code_is_called_vacuous
    tests/test_score_audit.py:147: AssertionError: {'tests': ['tests/test_risk.py'], 'literals': ['solus/llm.py::def _turn_digest(turn: list) -> str:'], 'result': 'red-b...ne_yes / FAILED tests/test_risk.py::test_a_plain_network_read_still_gets_its_one_ca
tests/test_stub_shape.py::test_every_stub_provides_what_the_method_it_stands_in_for_reads
    tests/test_stub_shape.py:168: AssertionError: hand-built stubs have drifted from the objects they stand for:
tests/test_the_turn_a_restart_cut.py::test_a_turn_that_dies_every_boot_stops_being_announced
    tests/test_the_turn_a_restart_cut.py:60: AssertionError: ['I restarted while I was working on "research the best llm apis and compare them". It did not finish. Say retry and I\'ll run it again.']
tests/test_second_factor.py::test_a_gated_delete_that_also_wants_the_network_is_ONE_card
    tests/test_second_factor.py:332: AssertionError: []
tests/test_standing_from_card.py::test_a_smart_mode_card_says_it_cannot_be_remembered
    tests/test_standing_from_card.py:30: AssertionError: no card with 'git push origin main': [('text', 'Pushed\n(The worker did not report whether it finished.)')]
tests/test_phone_regress.py::test_forced_final_on_errors_states_no_unverified_count
    tests/test_phone_regress.py:1017: AttributeError: 'types.SimpleNamespace' object has no attribute '_note_stop'
tests/test_watch_card_path.py::test_a_card_created_watch_gives_him_an_id_he_can_stop_it_with
    tests/test_watch_card_path.py:48: AssertionError: error: I will not fetch https://example.com/p?x=1: address. The watch was not set
tests/test_watch_card_path.py::test_the_words_path_finds_a_card_created_watch
    tests/test_watch_card_path.py:96: AssertionError: no active watch matches that; /watches lists them with their ids, and watch_stop takes one
tests/test_watch_card_path.py::test_the_real_tap_sets_the_watch_and_the_reply_names_the_id
    tests/test_watch_card_path.py:142: AssertionError: error: I will not fetch https://example.com/p?x=1: address. The watch was not set
tests/test_watch_card_path.py::test_a_bare_pronoun_stops_the_one_watch_he_has
    tests/test_watch_card_path.py:189: AssertionError: error: give a watch_id or words from the watch - /watches lists them with their ids
tests/test_watch_card_path.py::test_a_bare_pronoun_with_two_watches_says_where_to_look
    tests/test_watch_card_path.py:211: AssertionError: []
tests/test_wa_import.py::test_batches_attribution_trust_and_cleanup
    tests/test_wa_import.py:100: KeyError: 'Tester is moving to Pune in March'
tests/test_worker_process.py::test_worker_subprocess_timeout_kills_the_group
    tests/test_worker_process.py:113: AssertionError: stray processes: ['4789']
```

### Need bubblewrap, which this box does not have: 20

```
tests/test_confinement_report.py::test_a_check_that_raised_is_unknown_and_never_confined
    tests/test_confinement_report.py:221: AssertionError: {'level': 'warn', 'confined': False, 'unknown': False, 'reason': 'launcher_missing', ...}
tests/test_confinement_report.py::test_absent_is_only_said_when_the_filesystem_said_so
    tests/test_confinement_report.py:236: AssertionError: {'level': 'warn', 'confined': False, 'unknown': False, 'reason': 'launcher_missing', ...}
tests/test_background.py::test_the_sandbox_rules_are_the_turns_rules
    tests/test_background.py:108: AssertionError: assert 'Ran inside the sandbox' in 'Finished.\nExit 0.\nRan without the sandbox: there is no sandbox program on this box, so the command had my own acces...ndbox_rules_are_the0/bg/1797663043-k30362-37190.
tests/test_egress.py::test_a_shell_command_cannot_open_its_own_socket
    tests/test_egress.py:85: assert ('unreachable' in "exit 1 (no bubblewrap sandbox: bubblewrap is not installed; landlock confines this command to /tmp/pytest-of-tester/p...onnect(('1.1.1.1', 80))\n    ~~~~~~~~~^^^^^^^^^^^^^^^^^\npermissionerror:
tests/test_fixes.py::test_a_look_inside_his_folder_does_not_card_and_a_change_still_does
    tests/test_fixes.py:21567: AssertionError: exit 2 (no bubblewrap sandbox: bubblewrap is not installed; landlock confines this command to /tmp/pytest-of-tester/pytest-12/popen-gw0/test_a_look_inside_his_folder_0/out, and denies its TCP connects (UD
tests/test_drop_latch.py::test_a_passing_probe_still_reports_that_the_drop_is_off
    tests/test_drop_latch.py:98: AssertionError: {'state': 'unavailable', 'reason': 'launcher_missing', 'detail': '', 'no_proc': False, ...}
tests/test_core_regress.py::test_deny_blocks_command_and_task_still_ends
    tests/test_core_regress.py:157: assert False
tests/test_landlock_network.py::test_a_socket_the_floor_cannot_see_is_refused_by_the_kernel
    tests/test_landlock_network.py:62: AssertionError: exit 1 (no bubblewrap sandbox: bubblewrap is not installed; landlock confines this command to /tmp/pytest-of-tester/pytest-12/popen-gw3/test_a_socket_the_floor_cannot0/data/out, and denies its TCP connect
tests/test_landlock_network.py::test_a_host_built_at_run_time_is_refused_too
    tests/test_landlock_network.py:71: AssertionError: exit 1 (no bubblewrap sandbox: bubblewrap is not installed; landlock confines this command to /tmp/pytest-of-tester/pytest-12/popen-gw3/test_a_host_built_at_run_time_0/data/out, and denies its TCP connect
tests/test_landlock_network.py::test_the_flag_is_what_decides_it
    tests/test_landlock_network.py:106: AssertionError: Error in sitecustomize; set PYTHONVERBOSE for traceback:
tests/test_one_ask_one_message_while_it_runs.py::test_a_task_that_finishes_inside_the_tick_says_one_thing
    tests/test_one_ask_one_message_while_it_runs.py:87: AssertionError: ['Working on slow thing now.', 'Worker done
tests/test_shell_isolation.py::test_an_unreadable_config_is_not_a_config_that_says_no
    tests/test_shell_isolation.py:241: AssertionError: (0, ' (no bubblewrap sandbox: bubblewrap is not installed; landlock confines this command to /tmp/tmpmxfkwaf2, and denies its TCP connects (UDP is not covered: landlock has no rule for it))', 'hi
tests/test_shell_network_gate.py::test_the_network_is_never_granted_by_the_first_word
    tests/test_shell_network_gate.py:62: AssertionError: exit 0 (no bubblewrap sandbox: bubblewrap is not installed; landlock confines this command to /tmp/pytest-of-tester/pytest-12/popen-gw2/test_the_network_is_never_gran0/data/out/w1, and denies its TCP conn
tests/test_rollback_rehearsal.py::test_a_rollback_keeps_his_data_and_still_answers
    tests/test_rollback_rehearsal.py:27: AssertionError: source: /home/tester/solus
tests/test_phone.py::test_shell_huge_output_capped
    tests/test_phone.py:143: AssertionError: assert 8316 <= 8100
tests/test_phone.py::test_shell_output_and_exit_code
    tests/test_phone.py:159: AssertionError: assert 'exit 3 (no b...rule for it))' == 'exit 3 (no network)'
tests/test_wasm_tool.py::test_a_module_with_no_such_export_says_so
    tests/test_wasm_tool.py:47: AssertionError: error: the module did not run (exit 126) (no bubblewrap sandbox: bubblewrap is not installed; landlock confines this command to /tmp/solus-wasm-pnoj0b5j, and denies its TCP connects (UDP is not covered: l
tests/test_wasm_imports.py::test_a_module_that_imports_the_log_runs_and_the_log_comes_back
    tests/test_wasm_imports.py:119: AssertionError: {'error': 'the module did not run (exit 126) (no bubblewrap sandbox: bubblewrap is not installed; landlock confines this command to /tmp/solus-wasm-fd0pm3u0, and denies its TCP connects (UDP is not covere
tests/test_wasm_tool.py::test_a_module_runs_and_returns_its_value
    tests/test_wasm_tool.py:36: AssertionError: error: the module did not run (exit 126) (no bubblewrap sandbox: bubblewrap is not installed; landlock confines this command to /tmp/solus-wasm-1bsxrhqf, and denies its TCP connects (UDP is not covered: l
tests/test_upgrade_rehearsal.py::test_an_existing_install_upgrades_and_keeps_his_data
    tests/test_upgrade_rehearsal.py:31: AssertionError: source: /home/tester/solus
```

### Need outbound network, which this box blocks: 7

```
tests/test_fixes.py::test_search_first_engine_and_cache
    tests/test_fixes.py:649: AssertionError: assert 'Goa B' in 'error: search is unreachable from this network right now (bing:refused (address), searx:searx.be:refused (address), s...ng. Use web_fetch on a URL you already know, or write the report
tests/test_fixes.py::test_search_fast_fallback_chain_and_breaker
    tests/test_fixes.py:660: AssertionError: assert 'Goa S: https://z.test/s' in 'error: search is unreachable from this network right now (bing:refused (address), searx:searx.be:refused (address), s...ng. Use web_fetch on a URL you already know, or
tests/test_fixes.py::test_searx_html_instead_of_json_marks_instance_down
    tests/test_fixes.py:678: AssertionError: assert 'wikipedia.org/wiki/Goa' in 'error: search is unreachable from this network right now (bing:refused (address), searx:searx.be:refused (address), s...ng. Use web_fetch on a URL you already know, or
tests/test_fixes.py::test_search_wikipedia_last_resort
    tests/test_fixes.py:686: AssertionError: assert ('en.wikipedia.org/wiki/Goa' in 'error: search is unreachable from this network right now (bing:refused (address), searx:searx.be:refused (address), s...ng. Use web_fetch on a URL you already know,
tests/test_fixes.py::test_search_429_marks_engine_down_and_moves_on
    tests/test_fixes.py:704: AssertionError: assert 'Goa S' in 'error: search is unreachable from this network right now (bing:refused (address), searx:searx.be:refused (address), s...ng. Use web_fetch on a URL you already know, or write the report
tests/test_never_silent.py::test_a_slow_pdf_ask_acks_and_edits_that_line_to_the_pdf
    tests/test_never_silent.py:555: AssertionError: (['Comparing that now.', 'Plain answer: made the pdf.'], ['Writing the PDF now', 'Writing the PDF now - stopped.'])
tests/test_skill_import.py::test_live_raw_githubusercontent_import
    tests/test_appapi.py:33: httpcore.ProxyError: 403 Forbidden (agent proxy: no rule or network setting allows this host)
```

