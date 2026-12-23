### Run 1: the command exactly as given
```
$ python3 -c 'from tests import rehearsal; print(rehearsal.main(fast_venv=True, soak=20))'
Traceback (most recent call last):
  File "<string>", line 1, in <module>
    from tests import rehearsal; print(rehearsal.main(fast_venv=True, soak=20))
    ^^^^^^^^^^^^^^^^^^^^^^^^^^^
ImportError: cannot import name 'rehearsal' from 'tests' (unknown location)
EXIT=1
```

### Run 2: solus.rehearsal, python3 = a venv with requirements-dev.txt (system python3 had none of the runtime packages)
```
source: /home/claude/solus
        ref main, head bd49a23
root:   /tmp/solus-rehearsal-lc34a0fe/root
        empty before this run: nothing of Solus is here
        venv: system python3 (fast run; a real deploy builds the venv and installs requirements.txt)
[1/7] install from nothing
        install.sh exit 1
        install output, last 15 lines:
        | /tmp/solus-rehearsal-lc34a0fe/root/opt/solus/backend/stick/shellresolve.py:42: SyntaxWarning: invalid escape sequence '\m'
        |   The quoting is read the way the shell reads it, in both directions: ``r\m``
        | Traceback (most recent call last):
        |   File "<frozen runpy>", line 203, in _run_module_as_main
        |   File "<frozen runpy>", line 88, in _run_code
        |   File "/tmp/solus-rehearsal-lc34a0fe/root/opt/solus/backend/stick/__main__.py", line 28, in <module>
        |     from .agent import Solus
        |   File "/tmp/solus-rehearsal-lc34a0fe/root/opt/solus/backend/stick/agent.py", line 49, in <module>
        |     from . import (docread, lookup, memfiles, photo_doc, photo_pdf,
        |     ...<2 lines>...
        |                    rows as rowsmod, sources, summ, tools, vision)
        |   File "/tmp/solus-rehearsal-lc34a0fe/root/opt/solus/backend/stick/tools.py", line 25, in <module>
        |     import httpx
        | ModuleNotFoundError: No module named 'httpx'
        | install: the preflight failed (above). Nothing was started.
        branch main, user solus, config /tmp/solus-rehearsal-lc34a0fe/root/etc/solus, data /tmp/solus-rehearsal-lc34a0fe/root/var/lib/solus
        [1/9] host packages
        test root: no packages to install
        [2/9] swap for a small host
        16087 MB RAM, no swap active: nothing to do at this size
        [3/9] system user solus
        test root: no system user
        [3/9] shell user solus-shell
        test root: no shell user
        [4/9] code in /tmp/solus-rehearsal-lc34a0fe/root/opt/solus
        main is a branch on the remote: resolved to the commit bd49a2376b11 now,
        so what lands is this commit and not whatever the branch is by then
        cloning /home/claude/solus (main)
        code: bd49a2376b11
        build stamp: bd49a2376b11
        [5/9] python venv + dependencies
        test run: venv and pip skipped
        [6/9] config /tmp/solus-rehearsal-lc34a0fe/root/etc/solus/config.yaml
        overrides applied: telegram on, data /tmp/solus-rehearsal-lc34a0fe/root/var/lib/solus/data, app api off
        [7/9] keys in /tmp/solus-rehearsal-lc34a0fe/root/etc/solus/solus.env
        kept the keys already in the file (names only): NVIDIA_API_KEY
        the agent shell cannot be sandboxed as solus will see it (without the unit's capabilities: systemd-run is not on this box)
        runuser: user solus does not exist or the user entry does not contain all the required fields
        It is required, so a shell command is refused with that reason
        instead of running unconfined: the shell is unusable until this
        is fixed. This is the one thing the install could not prove.
        [7/9] log rotation
        installed /etc/logrotate.d/solus (data/log.jsonl: weekly, 4 kept)
        [8/9] systemd unit + operator command
        rehearsal: systemd is not called here; the unit above is what a VPS runs
        [9/9] preflight, start, health
        [9/9] preflight, start, health (rehearsal: started here, not by systemd)
        The quoting is read the way the shell reads it, in both directions: ``r\m``
        File "<frozen runpy>", line 203, in _run_module_as_main
        File "<frozen runpy>", line 88, in _run_code
        File "/tmp/solus-rehearsal-lc34a0fe/root/opt/solus/backend/stick/__main__.py", line 28, in <module>
        from .agent import Solus
        File "/tmp/solus-rehearsal-lc34a0fe/root/opt/solus/backend/stick/agent.py", line 49, in <module>
        from . import (docread, lookup, memfiles, photo_doc, photo_pdf,
        ...<2 lines>...
        rows as rowsmod, sources, summ, tools, vision)
        File "/tmp/solus-rehearsal-lc34a0fe/root/opt/solus/backend/stick/tools.py", line 25, in <module>
        import httpx
FAIL  install.sh finished clean (exit 1)
FAIL  the start reached "solus up" (no poll in the install output)
PASS  the bot token was never printed (not in the install output)
[2/7] what it put where
PASS  code in the prefix (/tmp/solus-rehearsal-lc34a0fe/root/opt/solus)
FAIL  the venv imports the package (ModuleNotFoundError: No module named 'httpx')
PASS  config written for a VPS (0o640, /tmp/solus-rehearsal-lc34a0fe/root/etc/solus/config.yaml)
PASS  keys in a 0600 env file, not the config (0o600, /tmp/solus-rehearsal-lc34a0fe/root/etc/solus/solus.env)
PASS  unit: restarts always, starts on boot, not root, preflight first (/tmp/solus-rehearsal-lc34a0fe/root/etc/systemd/system/solus.service)
PASS  operator command installed with its modes (/tmp/solus-rehearsal-lc34a0fe/root/usr/local/bin/solus-ctl)
PASS  log rotation installed
[3/7] preflight, start, health (what systemd runs)
FAIL  health says the process is up (as_main
  File "<frozen runpy>", line 88, in _run_code
  File "/tmp/solus-rehearsal-lc34a0fe/root/opt/solus/backend/stick/__main__.py", line 28, in <module>
    from .agent import Solus
  File "/tmp/solus-rehearsal-lc34a0fe/root/opt/solus/backend/stick/agent.py", line 49, in <module>
    from . import (docread, lookup, memfiles, photo_doc, photo_pdf,
    ...<2 lines>...
                   rows as rowsmod, sources, summ, tools, vision)
  File "/tmp/solus-rehearsal-lc34a0fe/root/opt/solus/backend/stick/tools.py", line 25, in <module>
    import httpx
ModuleNotFoundError: No module named 'httpx'
)
FAIL  it holds the data-dir lock with a live pid (pid None)
FAIL  the store opens
        stopped the installer's process (pid None) so the rehearsal can start it itself
[4/7] a message in, an answer out
PASS  the first answer runs against the model stub (a copy of the installed config with provider 1 pointed at the stub; paths, telegram and limits unchanged)
FAIL  it came up on the installed config (/tmp/solus-rehearsal-lc34a0fe/agent-1.log, exit 1)
FAIL  the owner's message got an answer
FAIL  the model was called (0 request(s))
PASS  the stranger got nothing
FAIL  the exchange is in the store (0 rows in messages)
FAIL  the app records its own poll age (no tg_last_poll stamp)
        waiting 30s for the next poll stamp
FAIL  a new poll round-trip is stamped while it runs (None -> None)
FAIL  the poll age is still inside the limit (None)
[5/7] a poll that never answers, and two minutes of uptime
FAIL  a message pushed while a poll was hanging still gets an answer (0s, no an answer to a message pushed while a poll was hanging: the agent exited with 1 after 0s)
FAIL  the poll that hung was really served (0 hung poll(s))
FAIL  health is up while the channel was hanging (ok=False err=)
        waiting 20s to reach 20s of uptime
FAIL  still answering after 20s up
FAIL  health is still up after the soak
FAIL  the app records its own poll age (no tg_last_poll stamp)
        waiting 30s for the next poll stamp
FAIL  a new poll round-trip is stamped while it runs (None -> None)
FAIL  the poll age is still inside the limit (None)
[6/7] a reboot: the process dies, the box comes back
        killed pid None the way a reboot does
FAIL  it came back up (/tmp/solus-rehearsal-lc34a0fe/agent-2.log)
FAIL  health is up again, on a new pid (pid None -> None)
[7/7] what it knew before the reboot, it still knows
FAIL  the first answer survived the restart (0 rows, same as before)
FAIL  a second message after the restart is answered too
FAIL  health still ok at the end

rehearsal FAILED: 9/32 checks passed
1

real	1m23.323s
user	0m2.461s
sys	0m0.394s
EXIT=0
```

### Run 3: solus.rehearsal, after installing backend/requirements.txt into the system python3
```
$ python3 -c 'from solus import rehearsal; print(rehearsal.main(fast_venv=True, soak=20))'
source: /home/claude/solus
        ref main, head bd49a23
root:   /tmp/solus-rehearsal-zei83rf_/root
        empty before this run: nothing of Solus is here
        venv: system python3 (fast run; a real deploy builds the venv and installs requirements.txt)
[1/7] install from nothing
        install.sh exit 0
        branch main, user solus, config /tmp/solus-rehearsal-zei83rf_/root/etc/solus, data /tmp/solus-rehearsal-zei83rf_/root/var/lib/solus
        [1/9] host packages
        test root: no packages to install
        [2/9] swap for a small host
        16087 MB RAM, no swap active: nothing to do at this size
        [3/9] system user solus
        test root: no system user
        [3/9] shell user solus-shell
        test root: no shell user
        [4/9] code in /tmp/solus-rehearsal-zei83rf_/root/opt/solus
        main is a branch on the remote: resolved to the commit bd49a2376b11 now,
        so what lands is this commit and not whatever the branch is by then
        cloning /home/claude/solus (main)
        code: bd49a2376b11
        build stamp: bd49a2376b11
        [5/9] python venv + dependencies
        test run: venv and pip skipped
        [6/9] config /tmp/solus-rehearsal-zei83rf_/root/etc/solus/config.yaml
        overrides applied: telegram on, data /tmp/solus-rehearsal-zei83rf_/root/var/lib/solus/data, app api off
        [7/9] keys in /tmp/solus-rehearsal-zei83rf_/root/etc/solus/solus.env
        kept the keys already in the file (names only): NVIDIA_API_KEY
        the agent shell cannot be sandboxed as solus will see it (without the unit's capabilities: systemd-run is not on this box)
        runuser: user solus does not exist or the user entry does not contain all the required fields
        It is required, so a shell command is refused with that reason
        instead of running unconfined: the shell is unusable until this
        is fixed. This is the one thing the install could not prove.
        [7/9] log rotation
        installed /etc/logrotate.d/solus (data/log.jsonl: weekly, 4 kept)
        [8/9] systemd unit + operator command
        rehearsal: systemd is not called here; the unit above is what a VPS runs
        [9/9] preflight, start, health
        [9/9] preflight, start, health (rehearsal: started here, not by systemd)
        The quoting is read the way the shell reads it, in both directions: ``r\m``
        preflight ok; starting it the way the unit does
        solus up (pid 2418), log /tmp/solus-rehearsal-zei83rf_/root/var/lib/solus/install-start.log
        and a channel can reach it
        watching the pulse for up to 120s: answering once is not the same as
        still answering
        still answering 10s after it started
PASS  install.sh finished clean (9 steps)
PASS  the start reached "solus up" (the process polled)
PASS  the bot token was never printed (not in the install output)
[2/7] what it put where
PASS  code in the prefix (/tmp/solus-rehearsal-zei83rf_/root/opt/solus)
PASS  the venv imports the package (/home/claude/solus/backend/stick/__init__.py)
PASS  config written for a VPS (0o640, /tmp/solus-rehearsal-zei83rf_/root/etc/solus/config.yaml)
PASS  keys in a 0600 env file, not the config (0o600, /tmp/solus-rehearsal-zei83rf_/root/etc/solus/solus.env)
PASS  unit: restarts always, starts on boot, not root, preflight first (/tmp/solus-rehearsal-zei83rf_/root/etc/systemd/system/solus.service)
PASS  operator command installed with its modes (/tmp/solus-rehearsal-zei83rf_/root/usr/local/bin/solus-ctl)
PASS  log rotation installed
[3/7] preflight, start, health (what systemd runs)
PASS  health says the process is up (status ok)
PASS  it holds the data-dir lock with a live pid (pid 2418)
PASS  the store opens
        stopped the installer's process (pid 2418) so the rehearsal can start it itself
[4/7] a message in, an answer out
PASS  the first answer runs against the model stub (a copy of the installed config with provider 1 pointed at the stub; paths, telegram and limits unchanged)
PASS  it came up on the installed config (/tmp/solus-rehearsal-zei83rf_/agent-1.log)
PASS  the owner's message got an answer (Solus smoke test: reply out.)
PASS  the model was called (1 request(s))
PASS  the stranger got nothing
PASS  the exchange is in the store (3 rows in messages)
PASS  the app records its own poll age (19.2s)
        waiting 30s for the next poll stamp
PASS  a new poll round-trip is stamped while it runs (1797661926.599 -> 1797661966.721)
PASS  the poll age is still inside the limit (9.049490690231323)
[5/7] a poll that never answers, and two minutes of uptime
PASS  a message pushed while a poll was hanging still gets an answer (55s, Solus smoke test: reply out.)
PASS  the poll that hung was really served (1 hung poll(s))
PASS  health is up while the channel was hanging (ok=True err=)
PASS  still answering after 20s up (Solus smoke test: reply out.)
PASS  health is still up after the soak
PASS  the app records its own poll age (11.3s)
        waiting 30s for the next poll stamp
PASS  a new poll round-trip is stamped while it runs (1797662025.852 -> 1797662066.009)
PASS  the poll age is still inside the limit (1.1854534149169922)
[6/7] a reboot: the process dies, the box comes back
        killed pid 2418 the way a reboot does
PASS  it came back up (/tmp/solus-rehearsal-zei83rf_/agent-2.log)
PASS  health is up again, on a new pid (pid 2418 -> 4455)
[7/7] what it knew before the reboot, it still knows
PASS  the first answer survived the restart (7 rows, same as before)
PASS  a second message after the restart is answered too (Solus smoke test: reply out.)
PASS  health still ok at the end

rehearsal passed: 32/32 checks, deploy -> first answer -> a hung poll -> two minutes up -> reboot -> still answered
0

real	3m7.191s
user	0m8.146s
sys	0m1.172s
EXIT=0
```
