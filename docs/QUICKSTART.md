# Quickstart, proven and timed

The README's path, executed for real and timed:

```sh
python3 scripts/quickstart.py
```

It installs into a temp root with the real `deploy/install.sh`, runs the
health check on the config that install wrote, gets one answer out of a real
process, and then reproduces the five failures a fresh box actually hits.
Steps that need a host are marked as not executed, with the reason.

## The run

Measured on this box, 2026-12-16:

```
[ok           ] install    0.07s  unit, config and data dir under /tmp/quickstart-dp718jk9/root
                note: the real script into a temp root; packages and the system user need a host, and this box has no init, so systemctl is a stand-in that recorded: daemon-reload enable solus restart solus
[ok           ] health     0.72s  version:   1.0.0 (ab08d8f)
[ok           ] answer     6.69s  Solus smoke test: reply out.
                note: a real process with a message in and a reply out; the model is a local stub, because this box has no model key

failures a fresh box hits, reproduced:
  - no model key
      prints: problem:   no provider has its key in the environment
      fix:    put a provider key in /etc/solus/solus.env and restart: the free tiers need an account each
  - no bot token
      prints: missing env SOLUS_TG_TOKEN (Telegram token)
      fix:    set SOLUS_TG_TOKEN (BotFather) in /etc/solus/solus.env
  - a second instance on the same data dir
      prints: another solus process already holds .../solus.lock; refusing to start
      fix:    one process per data dir: stop the other one (`sudo systemctl stop solus`)
  - the app api port already in use
      prints: channel:   reachable (app api listening on 35559), data dir ...
      fix:    change app_port in the config, or stop whatever holds it. Health only connects, so a foreign listener on that port looks like your own
  - a box too small for the browser
      prints: contexts_budget(512 MB) = 0, (2048 MB) = 6
      fix:    browser jobs decline cleanly on a small host; do the job without page interaction

total 9.49s, first useful answer 7.48s
```

**Time to first useful answer: 7.5 seconds** on this box, of which 6.7 s is
the process starting, taking a message and answering. The install is 0.07 s
here because it ran against a temp root with the venv step skipped; on a real
VPS the same command spends its time in `apt-get`, the clone and `pip`, which
is minutes rather than seconds and is the one number this box cannot measure.

## What was executed and what was not

| step | how it ran here | what needs a host |
| --- | --- | --- |
| install | the real `deploy/install.sh` into a temp root, clone from a local origin, `systemctl` a stand-in that recorded `daemon-reload`, `enable solus`, `restart solus` | `apt-get`, the `solus` system user, a real systemd, `pip install` |
| health | real: `python -m solus --health` on the config install wrote | nothing |
| answer | real process, real long poll, message in, reply out | the model: a local stub, because this box has no model key. The step says `mocked`, it is not implied |
| failures | each reproduced for real, and the line shown is the line printed | the port case is real on any box |

## The failures, and what changed because of them

Four of the five already printed the fix. The one that did not was found by
following the README as written:

- **The version commands were not runnable on a box.** The README showed
  `python -m solus --version`, which only works from `backend/`, because the
  package is imported from the working directory. On a deployed box that is
  the wrong directory to be in. `solus-ctl` gained `version` and `whats-new`
  modes, and the README now shows those, with the checkout form named
  separately. `tests/test_quickstart.py` asserts every `solus-ctl` mode the
  README shows is one the installer writes.

The port case is worth keeping in mind as a limit rather than a bug: health
only connects to the port, so a foreign listener on `app_port` looks exactly
like your own app api. The fix is the config, and the check cannot tell the
difference.

## Tests

`backend/tests/test_quickstart.py` runs `scripts/quickstart.py --json` and
holds it to its word: the install step ran the real script and recorded the
systemctl calls, health answers with the version, one answer comes back and
its model is marked mocked, the total to first answer is a real number, all
five failures are present with their printed line and their fix, and every
`solus-ctl` mode the README shows exists.
