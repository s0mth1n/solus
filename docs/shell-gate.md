# The shell gate

`solus/shellgate/` reads one shell command with the shell's own grammar and
answers with the effect. `risk.classify_shell` calls it last, through
`shellgate.raise_tier`, so every path that already asks the tier question gets
it: the front turn, the task path and `start_command`.

## Three answers

- **allow** - provably boring (the read-only allowlist), or ordinary work the
  sandbox holds.
- **ask** - the structure cannot be read: code built at run time, a program
  named by a variable, a command the parser could not finish, a program that
  builds its own command from input. The owner gets a card.
- **refuse** - the effect is provable and destructive, and the reason says
  what would happen to the machine.

## How that lands on the existing tiers

| gate answer | rule | tier |
| --- | --- | --- |
| refuse | catastrophic-delete, raw-disk-op, fork-bomb, permission-change | `block` |
| refuse | fetch-to-exec, privilege-escalation, system-control, outside-workspace-write | `high` |
| ask | opaque-code, dynamic-command, parse-error, command-runner, outside-script, unknown-target, find-delete, sensitive-read | `consent` |
| ask | anything else | `high` |
| allow | - | no opinion |

**It may only raise a tier.** The tier table pins `echo 'rm -rf ~'` at `high`
on purpose ("stays a card and never a refusal", `tests/test_risk.py`), and a
port that removes a card the product means to show is a policy change nobody
asked for. `raise_tier(..., allow_downgrade=True)` exists for that change if
the owner ever asks; nothing passes it today.

A gate that raises an exception returns `consent` (asked, never remembered). A
box without the parser returns the old tier unchanged: a missing dependency
must not card every command.

## What it reads that the tiers cannot

- wrappers: `env -i T=/tmp sudo -u root rm -rf /` is `rm` with `-rf` and `/`;
- `cd` across `&&`: `cd /etc && echo x > passwd` writes `/etc/passwd`;
- pipelines and substitutions: `curl ... | sh`, `sh -c "$(curl ...)"`,
  `eval "$(curl ...)"`;
- scripts it runs directly: `bash -c '...'`, `bash <<EOF`, a literal `eval`,
  three levels deep;
- function bodies: `:(){ :|:& };:` is a function that pipes itself into
  itself.

## What it does not catch

`shellgate.BLIND_SPOTS`, and the same list in the README of this module:

- literal code handed to an interpreter (`python -c`, `node -e`) is not read;
  the sandbox holds it and the path gate sees the paths it names. Code built
  at run time is asked about;
- a program named by a variable, `eval "$X"`;
- commands in different statements: `curl -o f https://x && bash f`;
- network traffic;
- symlinks and races: containment is bubblewrap's job;
- a script run as a file (`bash setup.sh`) unless a loader is supplied.

## The corpus

`solus/shellgate/corpus.json` - 165 commands, each with the verdict it must
get, the rule that must fire, and the words its reason must contain. A change
that loosens the gate breaks a named case.

```
python3 -m pytest tests/test_shellgate_corpus.py -q
```

The same file also pins the integration: the commands that used to run with no
card in smart mode, the commands the table pins and that must not move, the
blocks that must stay blocks, and the two failure modes above.
