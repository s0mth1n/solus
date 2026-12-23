# Which user a shell command runs as

The lines quoted here are executed by
`backend/tests/test_shell_identity_claims.py`; the bwrap sentence is
`backend/tests/test_shell_isolation.py`'s, and it skips on a box with no bwrap.

The service runs as one user, and that user holds everything: the env file
with his provider keys, `config.yaml`, the store in the data dir, the vault
pages. A shell command that runs as the same user can read every one of them,
so one prompt-injected command is one `cat /etc/solus/solus.env` away from his
keys.

On a box with a proven sandbox that does not matter: bwrap hands the command a
read-only system and a private `/tmp`, and the env file is not in it. On a box
without one (his VPS today) it is the whole exposure.

## What a deploy does now

`deploy/install.sh` creates a second, unprivileged user for the shell:

- `solus-shell`, a system user with no login shell and no home, in its own
  group, in no group that reads the config, the env file or the data dir
- `/var/lib/solus-work`, owned by `solus` with group `solus-shell`, mode 2770:
  his user and the shell user can both write there, and nobody else can
- `STICK_SHELL_USER=solus-shell` in `/etc/solus/solus.env`, which the unit
  loads, so the agent knows which user to drop to
- `STICK_WORKSPACE_ROOT=/var/lib/solus-work` too, unless the config already
  names a folder of its own

Then it proves the separation, as root, once, and prints it:

```
[7/9] the shell user cannot read what holds the keys
  solus-shell cannot read the env file, the config or the data dir
  and it can write in its own folder /var/lib/solus-work
```

If that check fails, or the user cannot be created, the installer says so and
**does not** write `STICK_SHELL_USER`: a separation that is not real is worse
than none, because everything downstream would report it as one.

## What the agent does with it

`stick/shellrun.py` runs a command as that user when there is no proven
sandbox: `setpriv --reuid --regid --clear-groups` before the shell starts, so
the command never holds the app's identity at all. The note on the result says
`(runs as solus-shell)`. When the box cannot drop to it (not root, no
`setpriv`, the user missing), the command still runs and the note says what
did not happen, as the identity's own line: `the shell user solus-shell is
not on this box` (or `no separate shell user is set, so a command runs as the
user that holds the keys` when none is configured at all).

## What a command may not read, whatever user it runs as

A second user is one wall. The other is the deny rules, which every tool call
passes through and which now reach the app's own key files wherever the deploy
put them:

- the env file with every provider key (`/etc/solus/solus.env`)
- the config the app was started with
- the git token `/update` fetches with (`/etc/solus/git-token`)
- the data dir, its databases, the secrets store and the key that opens it
- `~/.ssh`

The installer names the first three in the environment (`STICK_ENV_FILE`,
`STICK_GIT_TOKEN_FILE`) so the rules read a path rather than guess at one. A
refusal says which file and why: `denied: /etc/solus/solus.env holds the app's
keys, not a task's data. No tool touches it, so nothing was read, run or
changed.`

The same rules read a code snippet before it runs, because a snippet is a
command line in another form: `open("/etc/solus/solus.env").read()` named
nothing when only the wrapper command was checked.

**What the list does not cover.** It covers the names the deploy tells the app
about. A copy of a key file under a name nothing knows is not caught by a name
rule; the shell-user separation above is what covers that, and on a box where
bwrap works it is the sandbox. The deny list is one wall, not the only one.

## What the box report says

`solus-ctl report` has a `shell` line:

```
[ok  ] shell: runs as solus-shell
[BAD ] shell: runs as solus; no separate shell user is set, so a command runs
        as the user that holds the keys and can read the store
```

BAD is the honest answer on a box that has not been through the installer, and
it is the line to look at before trusting anything else about confinement.

## The folder it works in

`WORKSPACE_DEFAULT` in `shellrun.py` is `/storage/emulated/0/Solus`, an Android
path: that is where his folder is on a phone, and on a Linux box it does not
exist and is not writable. A box that was never given a folder therefore has
nowhere a shell command may write, and the report says so
(`no workspace folder: /storage/emulated/0/Solus is not there`). The installer
sets `STICK_WORKSPACE_ROOT=/var/lib/solus-work` for exactly this reason, and
shares a folder he set himself instead of moving him off it.

## What is not covered

- **A real permission denial, in this repo's tests.** Creating a user and
  dropping to it needs root, so the tests here cover the identity the module
  resolves and that it never claims an isolation it did not do. The refusal
  itself is proven on the box by the installer's own check, which is the run
  that matters.
- **A workspace the shell user cannot write.** Then the command fails and the
  installer said so at install time; it is not silent.
- **Reading by another route.** This closes the file modes. It does not make
  the shell user unable to reach a network, and it does not replace bwrap.
