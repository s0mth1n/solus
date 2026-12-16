# Tests that cannot pass in a sandbox, and why

These fail on a machine that cannot create user namespaces or run the full
installer. They are **not** defects of main: each is red on its own branch as
well as on main, and each passes on the deploy box, which is what proves the
path. Listed here so a sweep does not count them as regressions every time.

## tests/test_shell_network_gate.py::test_the_network_is_never_granted_by_the_first_word

The sandbox cannot start at all where user namespaces are unavailable.
Standalone check:

    bwrap --dev-bind / / --unshare-net true
    bwrap: Creating new namespace failed: No space left on device

The message is misleading: it is not disk (/dev/shm empty, hundreds of GB
free), it is the namespace limit of the host. The test's own failure text
says it: `exit 0 (no sandbox: the sandbox could not start (bwrap: ...))`.

## tests/test_rollback_rehearsal.py::test_a_rollback_keeps_his_data_and_still_answers

`solus.rehearsal.run_rollback_rehearsal` builds a virtualenv from the source
tree and refuses the tree it is given here, reporting `source: <path>` and
`ok: false`. It also needs yaml and httpx and up to 300s, so it is a
rehearsal rather than a unit test. Run it on a box, not in CI-in-a-sandbox.

## tests/test_mcp_oauth.py (and the MCP SDK path)

The official `mcp` SDK is optional at runtime: a box with no MCP server
configured installs nothing for it. On a checkout where it is not installed,
the tests that need it now `pytest.importorskip("mcp")` and report
`9 skipped` with the reason `could not import 'mcp'` instead of failing on
`ModuleNotFoundError: No module named 'mcp'`. `backend/requirements-dev.txt`
declares `mcp>=2.3` so a test environment installs it and the whole file runs
(14 passed).

This is env, not code: the five failures that appeared on the merged tree at
da707189 all carried the same `ModuleNotFoundError` line. Do not hand-install
the SDK on a box to make them pass; install the dev requirements instead.
