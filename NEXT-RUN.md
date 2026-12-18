# Next run: the permissive-default sweep (solus)

Branch: solus/no-config-is-not-a-wider-turn, tip 83dcad5 (three commits, pushed).
Clone: /workspace/solus2 (fresh, healthy). Venv: /workspace/venv (requirements-dev).
Token: tools vault write-file --key password --name "GitHub token (classic PAT, all access)"
  -> GIT_ASKPASS script that cats that path; delete the file in the same run as the push.

## Method (main's instruction, per flag, one commit each)
1. Flip the default closed in solus/tools.py.
2. Run the eleven files that mention the flag AT BASE and WITH the flip.
   Shell set: test_approval_fields test_code_exec test_phone_regress test_prompt_registry
   test_risk_tiers test_sandbox_requirement test_shell_network_gate test_shell_usability
   test_telegram_rich test_the_door_matches_the_offer test_tool_policy_deny (+ test_fixes if time)
3. Diff failure NAMES and report three lists: red only with the flip (relies on the
   permissive default - a decision each), red both ways (pre-existing), green with the flip.

## Order and lines
- shell: tools.py:1871  `getattr(cfg, "shell_enabled", True)` -> False. Commit message must
  carry: a context built with cfg=None has the shell ON because the default is True, and the
  default is True because nobody asked what absence should mean.
- no_screen: tools.py:1867 / 1888 (SCREEN_OFF)
- read_only_task: tools.py:1869 / 1885 (READ_ONLY_OFF)
- scheduled_reduced: tools.py:1203 / 2334 (REDUCED_BLOCKED)

## Known
- _front_ctx carries no cfg anywhere, so these defaults hit front-shaped contexts; shell is
  not in FRONT_TOOLS and the dispatcher ToolContext does carry cfg, so the front turn itself
  is not the exposure.
- Pre-existing reds: test_worker_w3 ceiling (SCHEMA_LINE 12500 vs 14467; another lane raised
  it to 15000), 7 in test_phone_regress (identical at base).
