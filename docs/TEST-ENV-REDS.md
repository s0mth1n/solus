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

## tests/test_rollback_rehearsal.py and tests/test_upgrade_rehearsal.py

Both install the older revision `stick.rehearsal.OLD_REV_REF` first - the tag
`rehearsal-old`, resolved to a commit by `rehearsal.old_rev()`, with
`OLD_REV_FALLBACK` only for a checkout that has the commit and no tag (a bare
sha was orphaned by a rewrite on 12-21 and both tests skipped for two days,
#490). That revision is frozen history with needs of its own: it has to be in
the checkout (a shallow clone does not have it; `git fetch --unshallow` or
`git fetch origin tag rehearsal-old`), and its preflight refuses to start
without bubblewrap (the landlock fallback came later). Where either is missing
the tests now skip and the reason names it,
from `rehearsal.old_rev_needs()`; the rehearsals themselves stop at a FAIL that
says the same. Before 12-19 a shallow clone surfaced as "Remote branch
rehearsal-old not found" from the install, and the upgrade rehearsal then
crashed with FileNotFoundError on the prefix that install never made. They
also need yaml and httpx and up to 300s, so they are rehearsals rather than
unit tests.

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
## A box built from requirements.txt alone is not the box the suite has been running on

The product's own declarations were right and the test box was wrong. On
12-16 a full sweep found `backend/requirements.txt` already declaring
indic-transliteration, croniter, sherpa-onnx and trafilatura, and
`backend/requirements-dev.txt` already declaring mcp - while the venv the
suite ran on had exactly one of them installed (trafilatura). Every green that
night came from a box that is not the box a user gets, which is the same shape
as a gate that never reads the return code: the check and the thing it checks
were never the same thing.

The reds that came from it, each with the package it needs:

- tests/test_dates.py - the Hinglish half (19 skipped here) needs
  indic-transliteration; the Latin half runs without it, so the guard is a
  marker on the Hinglish tests and not a skip at module scope.
- tests/test_voice_in.py::test_a_devanagari_transcript_reaches_the_turn_as_latin
  - the same package, and the same shape of guard: one test skipped, the other
  seven run.
- tests/test_cron_glue.py - croniter, already guarded with importorskip.
- tests/test_mcp_oauth.py - the mcp SDK (and pydantic, which its AnyUrl needs),
  already guarded.

The fix is one command, not a hand-install:

    pip install -r backend/requirements.txt -r backend/requirements-dev.txt

`tests/test_gate_env.py::test_every_third_party_import_is_declared` is the
check: it walks every import in stick/, tests/ and scripts/, and fails naming
the file and the package when one is undeclared. It went green on 12-16 by
declaring the two genuinely missing test-only packages (uvicorn, pydantic) and
teaching it the two spellings that were already declared - PIL for Pillow, and
indic_transliteration for indic-transliteration - plus the repo-level scripts/
directory, where `release` lives and which is a module in the tree, not a
package to install.

## Checked on a non-root box with bubblewrap, 2026-12-19 (issue #85)

The suspects this file's first section covers were run on a box where the
sandbox actually starts: uid 1000, `bubblewrap 0.6.1`, user namespaces
available, working network. All of them passed:

    python3 -m pytest -q -rfE tests/test_code_exec.py tests/test_landlock*.py \
        tests/test_sandbox_*.py tests/test_shell_identity*.py \
        tests/test_shell_isolation.py tests/test_shell_network*.py \
        tests/test_shell_approval_binding.py
    # 165 passed, 1 skipped, 0 failed

    python3 -m pytest -q -rfE tests/test_phone.py tests/test_phone_regress.py
    # 71 passed

The one skip is `test_shell_identity.py:211` ("this process is in no secondary
group to share with"), which is the container's group list.

So a red in those files is a red on that box only: they are not defects of main,
and a sweep on a box with no sandbox should treat them as this file already says
rather than as regressions. The full output and the box are written up in
`runs/2026-12-19-bwrap/REPORT.md`. The full 12,427-test suite was not run there -
one core - so the 67 failures `runs/2026-12-19/REPORT.md` could not attribute to
the environment still need a multi-core box.
