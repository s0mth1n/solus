# The deploy rehearsal

`deploy/install.sh` is the only path onto his VPS. Until this existed, its last
mile could only ever run there: the test root stopped before the preflight and
the smoke test built its own config by hand. The one path nobody could
rehearse was the one that had to work.

```sh
cd backend && python3 -m stick --rehearse            # the real thing
cd backend && python3 -m stick --rehearse --fast-venv # this python3, no pip
cd backend && python3 -m stick --rehearse --keep     # leave the root to look at
```

It needs no root, no systemd and no network beyond loopback. It prints one
line per step and one PASS or FAIL per check, and exits 0 only when every check
passes.

### Running it, exactly

- **The module is `stick.rehearsal`**, run from `backend/`. There is no
  `tests.rehearsal`: `from tests import rehearsal` fails with an ImportError.
  From Python, the same run as `--rehearse --fast-venv --soak 20` is:

  ```sh
  cd backend && python3 -c 'from stick import rehearsal; raise SystemExit(rehearsal.main(fast_venv=True, soak=20))'
  ```

  `main()` prints the transcript and returns the exit code (0 only when every
  check passed). `rehearsal.run_rehearsal(...)` takes the same arguments,
  prints the same lines as it goes, and returns `{"ok", "checks", "lines"}`,
  which is what `tests/test_deploy_rehearsal.py` reads.
- **How many checks there are is printed, not fixed.** The last line says
  `rehearsal passed: N/M checks` (or `FAILED: N/M`). Checks get added as the
  deploy learns things, and some are judged only when the install gets far
  enough to have something to say, so compare a run against its own last line,
  not against a number remembered from an older run.
- **What it writes:** a fresh temp root (`solus-rehearsal-*`, and
  `solus-upgrade-*` / `solus-rollback-*` for the other two, in the system temp
  folder) that the installer is pointed at with `SOLUS_ROOT`, plus the two
  stubs on loopback and the installer's own short-lived `mktemp` files.
  Nothing outside that root is installed or changed. The
  root is removed at the end unless `--keep` was given or a process was still
  running in it, and either way the transcript says `kept: <path>`.
- **`--fast-venv` builds no venv and runs no pip**, so the interpreter the
  install is pointed at must already have `backend/requirements.txt`
  installed; the transcript's `venv:` line names it. The full run builds the
  venv and installs the requirements itself.
- **`--soak N`** is how long the installed agent must still be answering
  (120 seconds by default, as a deploy waits); a shorter soak is fine for a
  quick look, and the check line names it (`still answering after 20s up`).

## What the first real install found

The rehearsal was written the day his VPS ran the installer for real, and the
real run found three things a test root had never reached. All three are fixed,
each with a test that fails without its fix
(`tests/test_install_vps_defects.py`; the step 9 preflight case lives in
`tests/test_install_vps_no_channel.py`, because it waits on a real service
coming up and cannot be sped up):

1. **Step 2 failed the whole install on a host that cannot take a swapfile.**
   A ZFS root refuses one ("appears to have holes"), and under `set -e` that
   exited 255. A swapfile is a nicety: the install now says what the host said,
   removes the half-made file, and carries on without swap.
2. **Step 9's preflight ran `python -m stick` from the installer's own working
   directory**, so it died "No module named solus" on a box where the unit
   starts fine, because the unit sets `WorkingDirectory=/opt/solus/backend`.
   The preflight and the health line now run from `$PREFIX/backend`.
3. **A broken pip download was fatal.** Every `pip install` now carries
   `--retries 10 --timeout 120`.

The first two tests run the real script: one fakes a 512 MB host and a swapon
that refuses, the other runs the whole of step 9 with a fake `runuser`,
`systemctl` and `journalctl` and a repo whose `solus` package can only be
imported from its backend directory.

## What it does

1. **Install from nothing.** `git clone` of this checkout into an empty root,
   then `deploy/install.sh` for real: code, venv, config, env file, unit,
   `solus-ctl`, logrotate. The root is a temp dir that did not exist before the
   run, so nothing of Solus is on it.
2. **What it put where.** The code in the prefix, the venv importing the
   package, the config at 0640 with his id in `allowed_users` and
   `paths.data` under the root, the keys in a 0600 env file and not in the
   config, the unit with `Restart=always` / `WantedBy=multi-user.target` /
   `User=solus` / the preflight as `ExecStartPre`, `solus-ctl` with its modes,
   and the logrotate rule.
3. **Preflight, start, health.** The three things systemd does, done the way
   systemd does them: `--check`, then `python -m stick <config>` from the
   backend dir with the env file, then wait for `solus up`, then `--health`.
   Health must say the process is up, holding the data-dir lock with a live
   pid, with the store opening.
4. **A message in, an answer out.** The owner's message gets the model's
   answer back out through the Telegram stub, and a stranger's message gets
   nothing.
5. **A reboot.** The process is killed and started again: it must come back up
   and health must show a new pid.
6. **Nothing lost.** The first answer is still in the store, the row count is
   the same, and a second message after the restart is answered too.

## The two stubs, and the one substitution

A Telegram Bot API stub and an OpenAI-compatible model stub, both on loopback,
both inside the rehearsal process. Telegram is pointed at its stub by
`SOLUS_TG_API`, which is the same switch the smoke test uses.

The model has no such switch, and a rehearsal box has no provider key, so the
first answer runs against `etc/solus/config.rehearsal.yaml`: a copy of the
config the installer wrote, with the first provider's `base_url` and
`api_key_env` pointed at the stub and the other providers dropped. Paths,
telegram, limits and the rest are carried across unchanged. The installer's own
config is what the preflight, the start and the health check use, so the copy
only ever decides where one model call goes.

## What it does not prove

- **A real provider.** No key, no network to one. The deploy can be perfect and
  the provider still refuse; that is what `solus-ctl smoke` and the first real
  message are for.
- **systemd.** A rehearsal box has none, so `SOLUS_NO_SYSTEMD=1` makes the
  installer skip `daemon-reload` and `enable`, and step 9 starts the process
  itself. That the installer *does* call `enable` and `restart` is covered by
  `tests/test_install.py` with a recording `systemctl`; that the unit comes
  back after a reboot is `Restart=always` plus `WantedBy=multi-user.target`,
  checked here as content, not by rebooting a machine.
- **The real host's packages, swap and system user.** Those steps are skipped
  in a test root by design and are the VPS's job.
- **A pip install, under `--fast-venv`.** That flag points the prefix's venv
  at the interpreter running the rehearsal instead of building one, which keeps
  the test suite quick, so `requirements.txt` has to be installed for that
  interpreter already; the run prints which one as its `venv:` line. (It used
  to take whatever `python3` was first on PATH, which from a venv was the
  system one, so the install ran on packages the run had never checked.) The
  full run without it builds the venv and installs `requirements.txt`.
- **The committed tree only.** A clone carries commits, so uncommitted changes
  are not rehearsed. The transcript prints the head it is rehearsing and says
  when the working tree is dirty.

## The upgrade rehearsal

```sh
cd backend && python3 -m stick --rehearse-upgrade
```

Same idea, for the other path onto his box. It makes a bare origin carrying
two real revisions, installs the older one, uses it (a message in, an answer
out, and a pairing made through the pairing code rather than written by hand),
then runs the same install command with the newer revision. It checks that the
installer fetched rather than recloned, ran the migration preflight on a copy,
recorded what it replaced, and that afterwards the config is byte-identical,
the pairing file is byte-identical and he is still paired, every message and
every memory row is still there, the schema did not go backwards, `--whats-new`
names the new version and says what changed, and it still answers.

The new side carries one release commit (VERSION `1.1.0` and its changelog
entry), because what an upgrade has to say is what a release says, and the repo
carries one release so far. The code on both sides is real.

## The rollback rehearsal

```sh
cd backend && python3 -m stick --rehearse-rollback
```

The upgrade rehearsal proved `.previous-version` is written; this runs the
rollback itself. Install the old revision, use it, upgrade to the new one, then
`--rollback`: the old build has to be installed again, his messages still have
to be there, the store has to open on the older build, and it has to answer
again. That is the one command that puts an older build in front of data a
newer one has already migrated.

It needed one installer change to be runnable at all: the rollback called
`systemctl` unconditionally, so it could only ever run on the VPS. With
`SOLUS_NO_SYSTEMD=1` it stops the running instance and starts the old code
itself, the same way step 9 does.

## In the suite

`tests/test_deploy_rehearsal.py` runs the whole rehearsal with `--fast-venv`,
and a planted failure: with no bot token the preflight must refuse and nothing
may start, which is what `ExecStartPre` does on the VPS.
`tests/test_upgrade_rehearsal.py` runs the upgrade rehearsal, and checks that
the old side really is an older revision, because an upgrade from the new
revision to itself would prove nothing.
`tests/test_rollback_rehearsal.py` runs the rollback rehearsal, and asserts the
rollback path stays runnable without systemd, which is what makes it testable.
