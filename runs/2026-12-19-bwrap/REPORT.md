# The classes Claude's box cannot run, run on a non-root box with bubblewrap

2026-12-19, issue #85. Tree: `origin/main` `72e472dc67f38c30d447ec21c0972bdca8ef6f88`,
nothing in the repo changed for the run.

## The box

Debian container, **uid 1000 (non-root), 1 core, 1 GB RAM**, Python 3.10.12,
`bubblewrap 0.6.1` at /usr/bin/bwrap, user namespaces available
(`unshare -Urn true` succeeds), working DNS and outbound network, `TZ=Asia/Calcutta`.
Dependencies installed from `backend/requirements-dev.txt`, which pulls in
`requirements.txt` (pytest 9.2.0).

## What this run is, and what it is not

`runs/2026-12-19/` is Claude's run: as root, no bubblewrap, most outbound hosts
refused. It recorded **190 failed, 10875 passed, 87 skipped** in 22m02s on four
cores, then re-ran the 190 failures as a non-root user: 96 passed, and 94 still
failed - 20 needing bubblewrap, 7 needing network, and 67 with no environment
cause visible.

That is the part only a box like this one can answer, so this run takes it: the
classes the issue names as suspects, run here where the sandbox starts, the
network answers and nothing runs as root.

**The full suite did not run here, and could not in this window.** 12,427 tests
collect on this tree; Claude's 11,152-test run took 22 minutes on four cores, and
this box has one core and 1 GB of RAM. A full run needs a box with more cores;
recording a partial one as the whole suite would be the kind of claim this issue
exists to stop. What remains for the full run is written at the bottom.

## Results - every suspect class, none of them reproduced

| Group | Result |
| --- | --- |
| `test_code_exec.py`, `test_landlock.py`, `test_landlock_network.py`, `test_landlock_wall.py`, `test_sandbox_*.py` (5 files), `test_shell_identity*.py`, `test_shell_isolation.py`, `test_shell_network_gate.py`, `test_shell_network_config_switch.py`, `test_shell_approval_binding.py` | **165 passed, 1 skipped, 0 failed** in 11.23s |
| `test_phone.py`, `test_phone_regress.py` | **71 passed, 0 failed** in 37.63s |
| `test_shell_network_gate.py`, `test_search_chain.py`, `test_netpolicy_secrets.py`, `test_egress.py`, `test_egress_destination_kinds.py`, `test_mcp_egress.py`, `test_tool_egress.py`, `test_a_destination_is_not_a_secret.py` | **74 passed, 0 failed** in 25.94s |

**310 passed, 1 skipped, 0 failed.**

The one skip is `tests/test_shell_identity.py:211` - "this process is in no
secondary group to share with". It is a property of this container's group
list, not of the code.

The outputs are beside this file: `sandbox-and-phone-output.txt` and
`network-and-egress-output.txt`.

## What that means

The failures this issue lists as suspects - the 16 in `test_code_exec.py`,
`test_landlock::test_git_works_inside_the_wall`, `test_shell_identity*`, the
`test_phone.py` shell tests and the `test_phone_regress` file_done/worker tests -
are **the box Claude ran on, not the code**. Each passes as a non-root user with
bubblewrap and working network, which is what docs/TEST-ENV-REDS.md says a real
red needs to be checked against.

So there is no fix to make from this issue's suspect list: nothing reproduced.
`docs/TEST-ENV-REDS.md` gets a line saying so, with the command, so the next
sweep does not re-derive it.

## What remains

1. **The full suite on a multi-core non-root box with bubblewrap**, so the 67
   failures Claude's run could not attribute to the environment get a fair
   hearing. That is the remaining half of this issue and it needs a bigger box,
   not a bigger window.
2. If that run turns up failures that reproduce, each gets its own fix PR with a
   red-first test, per the issue's own rules.
