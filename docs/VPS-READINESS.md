# Is the VPS ready?

Solus is meant to run always-on on a small headless Linux VPS (1 core / 2 GB,
Debian or Ubuntu) as a normal service user, installed by `deploy/install.sh`.
This page is the checklist: what the box needs, what to look at after the
install, and how to run the tests and the deploy rehearsal there without
mistaking the box for the code. How to install is in [DEPLOY.md](../DEPLOY.md)
and [DEPLOY-VPS.md](DEPLOY-VPS.md); where those and the installer disagree with
this page, the installer wins.

Written 2026-12-19 against main at b707d2b.

## What the box needs

| need | what the installer does about it |
| --- | --- |
| root, once | it refuses to run without it (`run as root`); the agent itself runs as the `solus` user, never root |
| packages | on apt: `python3 python3-venv python3-pip git bubblewrap util-linux ca-certificates ffmpeg apparmor sudo` (dnf and apk get the same list minus venv/apparmor) |
| Python | the distro's `python3` and a venv built from `backend/requirements.txt`. The repo declares no minimum version; the 12-19 full suite ran on 3.13 |
| bubblewrap | required, see below |
| swap | a 1 GB `/swapfile` (plus its fstab line) only when the box has **under 1500 MB RAM and no active swap**. A 2 GB box gets none from the installer. A host that refuses a swapfile (ZFS root) is told so and the install carries on |
| disk | no check in the installer. Every store is bounded (README: a year does not fill a 20 GB disk); `disk_warn_percent` (default 85) is when the box starts saying so ([DISK.md](DISK.md)) |

**Why bubblewrap.** Every shell command and background job the model writes
runs inside `bwrap`: a read-only host, no network, his folder
(`/var/lib/solus-work`) bound read-write, and a separate `solus-shell` user
that holds none of the keys. The installer writes `SOLUS_REQUIRE_SANDBOX=1`, so
without a working bwrap the shell and jobs are **refused**, not run unconfined,
and the install ends `FAILED the sandbox proof` with a non-zero exit. On Ubuntu
24.04 unprivileged user namespaces are restricted, so the installer loads
`deploy/bwrap.apparmor`, which grants them to `/usr/bin/bwrap` alone and leaves
the host-wide restriction on.

## What to check after the install

The install itself ends with `install: done, and a channel can reach it.` when
everything is right. Then, on the box:

```sh
sudo solus-ctl health
```

Healthy is exit 0 and a last line `status:    ok`, with `process:   up (pid N)`,
`store:     opens`, a `channel:` line saying reachable, and at least one
provider with a key. Anything wrong is one `problem:` line each and exit 1.

```sh
sudo solus-ctl check      # the preflight systemd runs before each start: "ok", exit 0
sudo solus-ctl report     # the whole box on one screen: health, disk, memory, backup, budget
sudo solus-ctl budget     # each store against its bound, and what the process is using
sudo solus-ctl smoke      # fake token, stub Telegram, mocked model: one reply, stranger ignored
systemctl status solus    # active (running)
```

A second read a minute later should show the same pid. If `health` shows a new
pid each time, the unit is restarting: `journalctl -u solus -n 100 --no-pager`.

## Running the test suite on the box

Run it as a **normal user**, from your own checkout, in a venv with the dev
requirements (they pull in the runtime ones):

```sh
python3 -m venv ~/solus-test-venv && . ~/solus-test-venv/bin/activate
pip install -r backend/requirements.txt -r backend/requirements-dev.txt
cd backend && python3 -m pytest -n 4 -q
```

Not `/opt/solus/venv`: that has `requirements.txt` only, so the dev packages
(pytest, mcp, ...) are missing and tests skip or fail for it
([TEST-ENV-REDS.md](TEST-ENV-REDS.md)).

**Known environment reds.** A run as root, or on a box without bubblewrap or
network, reds for reasons that are the box, not main. Compare against clean
main on the same box before calling anything a regression. The 12-19 full run
(PR #23: 190 failed as root; 96 of them passed again as a normal user) found
these classes:

- **root.** Solus refuses to run code as root by design ("I don't run code as
  root"), so the `code_exec` tests red, and tests that need a file to be unreadable
  skip, because root can read anything.
- **sandbox.** No bubblewrap, or no user namespaces: the shell and code tests
  that need a proven sandbox red (20 in that run).
  `bwrap --dev-bind / / --unshare-net true` is the one-line check.
- **DNS / search.** Blocked outbound network or no resolver. PR #34 and #60
  made the search, fetch and watch tests stub their network; any that still
  reach out red here.
- **a root-owned folder.** A folder a root run created, such as
  `/var/lib/solus-work` (owned by root after that run), is then unwritable for a later run
  as a normal user, and for the shell user.
- **process-sensing tests.** Tests that read process or host state:
  `test_alive_age_is_this_process.py` depended on the xdist worker's age (fix in
  PR #113, open). The install and rehearsal tests reded on a shallow clone or
  a box with a `systemd-run` binary but no running systemd. PR #48 (merged)
  makes the upgrade and rollback rehearsal tests skip naming what the box lacks
  (the old revision, bubblewrap) and shims `systemd-run` in the step-9 tests.
- **UTC clock vs Asia/Kolkata.** The config's zone defaults to Asia/Calcutta.
  Six tests that read times back on the box's clock reded on a UTC box and are
  fixed (PR #41). Any other time-of-day test that reds only on a UTC box should
  be compared with `TZ=Asia/Kolkata` before it is called a regression.

### The live-folder hazard

On a deployed box `/var/lib/solus-work` is the **live** shell workspace. Since
0d60aa0 (12-19) `tests/conftest.py` pins `SOLUS_WORKSPACE_ROOT` for the whole
session to a path that cannot be created, so most tests cannot reach it. Two
holes are still open on current main:

- conftest keeps a `SOLUS_WORKSPACE_ROOT` that is already set. A shell that
  sourced `/etc/solus/solus.env` exports `/var/lib/solus-work`, and the suite
  then uses the live folder.
- `tests/test_shell_identity_claims.py::test_a_missing_workspace_folder_is_said_in_the_box_line`
  clears the variable and calls `boxreport.collect`, whose sandbox check calls
  `shellrun.ensure_workspace()`, which creates `/var/lib/solus-work` when the
  user may (root). PR #83 (open) fixes that test and adds a guard that refuses
  any test write under `/var/lib/solus-work`, `/var/lib/solus`, `/opt/solus`
  and `/etc/solus`.

So: run the suite on a box where `/var/lib/solus-work` is not the live one (a
spare VPS or a laptop), never as root, and with `SOLUS_WORKSPACE_ROOT` unset.

## Running the deploy rehearsal

The rehearsal runs this same installer into a fresh temp root
(`solus-rehearsal-*` in the system temp folder), with loopback stubs for
Telegram and the model, and needs no root, no systemd and no network beyond
loopback ([REHEARSAL.md](REHEARSAL.md)). From `backend/`:

```sh
python3 -c 'from solus import rehearsal; raise SystemExit(rehearsal.main(fast_venv=True, soak=20))'
```

or the same as `python3 -m solus --rehearse --fast-venv --soak 20`. The module
is `solus.rehearsal`; `from tests import rehearsal` is an ImportError.

- Healthy is a last line `rehearsal passed: N/M checks` and exit 0. The count
  is printed, not fixed (32 on 12-19): compare a run with its own last line.
- `fast_venv` builds no venv and runs no pip: the installed agent runs on the
  interpreter that runs the rehearsal (its `venv:` line names it, since PR #48).
  So run it with the test venv above active, which has `requirements.txt`. On
  12-19, before #48, a run whose interpreter lacked them failed 23 of 32 on
  `No module named 'httpx'`. Without `fast_venv` the run builds its own venv
  (and needs PyPI).
- It rehearses the committed tree: commit first.
