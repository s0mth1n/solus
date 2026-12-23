"""Entry point: python -m stick [config path]

Also: python -m stick doctor [config] [--fix] [--json] for the self-check
and its safe repairs, --check for the deploy preflight, --health for the
deploy health line, --budget for what the box is using against its bounds,
--status for the whole box on one screen,
--backup-check for whether the newest backup restores,
--migrations for the schema version list, --upgrade-check for whether this
build's migrations would run on the live database, --migrate to bring the data
dir up to this build now, --version for what this build is,
--whats-new for what changed since he last asked, --update for whether
this box can update itself and to run it,
--smoke for the end-to-end deploy path, --rehearse for the whole deploy on a
box that has never had Solus (install, first answer, restart), and
--rehearse-upgrade for an existing install upgraded to this build."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
import time

from . import config as config_mod
from . import privatefs
from .agent import Stick
from .llm import LLM
from .store import Store
from .pairing import Pairing
from .telegram import Telegram


def acquire_lock(data_dir: str):
    """One process per data dir: a second solus against the same db
    corrupts state and double-answers. Where fcntl is missing the lock is
    skipped (embedded hosts run one agent per app anyway)."""
    os.makedirs(data_dir, exist_ok=True)
    # ONE OWNER, ONE MESSAGE (main 12-19): the Store claims the directory now,
    # so this calls the same helper instead of taking a second flock of its
    # own. The claim is held for the life of the process by the same registry
    # the Store uses, so the Store's own claim inside this process reuses this
    # descriptor rather than conflicting with it.
    from . import dirlock
    try:
        return dirlock.claim(data_dir, exclusive=True)
    except dirlock.StoreBusy as e:
        raise SystemExit(str(e)) from None


def _shell_unusable(kind: str, why: str) -> str:
    """The install-stopping sentence, in three cases, each naming the shell
    as the thing that cannot work and the box as otherwise fine (main 12-16)."""
    head = {
        "missing": "the agent's shell cannot be sandboxed because bubblewrap "
                   "is not usable here",
        "could_not_run": "the agent's shell cannot be sandboxed because the "
                         "sandbox probe could not run",
        "ran": "the agent's shell cannot be sandboxed because the probe ran "
               "and the confinement did not hold",
    }.get(kind, "the agent's shell cannot be sandboxed")
    return (f"{head}: {why}. Nothing else is wrong with this box. "
            "SOLUS_REQUIRE_SANDBOX is set, so a shell command is refused "
            "rather than run unconfined, which makes the shell unusable "
            "until this is fixed.")


def _sandbox_boot_note(require: bool, proven: bool, reason: str) -> str:
    """The boot line for a sandbox that is required and not proven, or "".

    Required-and-unproven means start, refuse shell commands and say why. It
    never means "do not start": a bot with no shell is still a bot he can talk
    to, and a bot that will not start is nothing (main 12-16). This is a
    function so the decision can be tested without booting an app.
    """
    if not require or proven:
        return ""
    return ("[boot] the sandbox is required and could not be proven here ("
            + (reason or "the probe did not answer") + "): starting anyway, "
            "and every shell command is refused until a probe can measure it")


def check(cfg_path: str) -> int:
    """Preflight for a deploy (systemd ExecStartPre): one line per problem,
    exit 1 on any, "ok" and exit 0 otherwise. No network, no side effects
    beyond making the data dir."""
    problems = []
    try:
        cfg = config_mod.load(cfg_path)
    except Exception as e:  # noqa: BLE001
        # A BAD EDIT MUST NOT TAKE HIM OFFLINE AND SILENT (main 12-17). The
        # unit's ExecStartPre failing means systemd retries and the process
        # never starts, so nothing can tell him anything. Put the last config
        # that loaded back, once, and let this start go ahead on it.
        from . import configguard
        note = configguard.rollback(cfg_path, configguard.data_dir_for(cfg_path),
                                    f"{type(e).__name__}: {str(e)[:200]}")
        if note and note.get("restored"):
            try:
                cfg = config_mod.load(cfg_path)
            except Exception as again:  # noqa: BLE001 - the snapshot is bad too
                # ONE ATTEMPT, NEVER A LOOP: a snapshot that also fails to
                # load is left to fail the start, and the unit's StartLimit
                # is what stops systemd retrying it for ever.
                print(f"config: {type(e).__name__}: {str(e)[:160]}")
                print("config: the last good config did not load either: "
                      f"{type(again).__name__}: {str(again)[:160]}")
                return 1
            print("config: " + configguard.line(note))
        else:
            print(f"config: {type(e).__name__}: {str(e)[:160]}")
            return 1
    if cfg.telegram_on and not cfg.telegram_token:
        problems.append(f"missing env {cfg.telegram_token_env} (Telegram token)")
    if not cfg.telegram_on and not cfg.whatsapp_on:
        problems.append("telegram is off: set telegram.enabled or "
                        "SOLUS_TG_ENABLED=1 (or turn on whatsapp.enabled)")
    if cfg.telegram_on and not cfg.allowed_users \
            and cfg.telegram_unknown_senders == "silent":
        # a deploy answers one person: with no id and strangers ignored,
        # the bot is running and unreachable, which is the worst state to
        # discover later
        problems.append("telegram.allowed_users is empty and unknown senders "
                        "are ignored: set your numeric Telegram user id "
                        "(SOLUS_TG_ALLOWED_USERS=123456789)")
    if cfg.telegram_on and cfg.allowed_users:
        # THE ALLOWLIST IS THE ONE LINE THAT MUST NOT BE GUESSED (owner
        # 12-16: two Telegram ids, one per account). Print what was parsed,
        # so a deploy can see both ids arrived instead of discovering later
        # that only the first one can talk to the bot.
        ids = ", ".join(str(u) for u in cfg.allowed_users)
        print(f"telegram allowlist: {len(cfg.allowed_users)} id(s) parsed "
              f"({ids})")
    if cfg.whatsapp_on:
        # the channel only starts when all three are there (stick/whatsapp.py)
        try:
            from . import whatsapp as _wa
            _creds = _wa.load_credentials(cfg)
        except Exception as e:      # noqa: BLE001
            _creds = None
            problems.append(f"whatsapp credentials unreadable: "
                            f"{type(e).__name__}")
        if _creds is not None:
            if not _creds.ready:
                problems.append("whatsapp is on but missing "
                                + ", ".join(_creds.missing)
                                + " (Messaging page or the env file)")
            elif not _creds.allowed:
                problems.append("whatsapp.allowed_numbers is empty: every "
                                "sender is a stranger and nothing is answered")
            else:
                print(f"whatsapp allowlist: {len(_creds.allowed)} number(s) "
                      f"parsed, webhook {cfg.whatsapp_host}:"
                      f"{cfg.whatsapp_port}{cfg.whatsapp_path}")
                if not _creds.verify_token:
                    print("note: whatsapp.verify_token is empty: Meta's GET "
                          "handshake will be refused until one is set")
    if not cfg.any_usable():
        problems.append("no provider has its key in the environment")
    try:
        os.makedirs(cfg.data_dir, exist_ok=True)
        probe = os.path.join(cfg.data_dir, ".write-test")
        open(probe, "w").close()
        os.remove(probe)
    except OSError as e:
        problems.append(f"data dir not writable: {cfg.data_dir} ({e.strerror})")
    try:
        from . import shellrun
        # THE GUARD IS THE CONFIG, NOT THE BINARY (main 12-16). This whole
        # block sat under `if not bwrap_available()`, so on a box WITH
        # bubblewrap and a probe that said the confinement did not hold,
        # --check printed "ok" and exited 0 with nothing about the sandbox:
        # the silent start, which is worse than a refusal.
        if True:
            # WHICH OF THE THREE IT WAS (main 12-16): bubblewrap missing, the
            # probe could not run, or the probe ran and the confinement did
            # not hold. One sentence for all three sends someone hunting for
            # a package that is installed, so each says its own case, with
            # the probe's own words when it had any.
            _kind = shellrun.sandbox_kind()
            _why = shellrun.sandbox_reason()
            if bool(getattr(cfg, "shell_sandbox_required", False)):
                # NO VERDICT MAY STOP THE UNIT (main 12-16). On the box a probe
                # that printed p:inside=ok beside a no_write verdict exited 1
                # here, systemd restarted it, NRestarts climbed and the daemon
                # never ran. A bot that will not start is strictly worse than a
                # bot whose shell is refused, because one of them he can still
                # talk to. Every verdict except confined is a note now: the
                # service starts, and a shell command is refused with the
                # reason.
                # THE STATE DECIDES, NOT THE KIND STRING (main 12-16):
                # sandbox_kind() returns "" for a box that PASSED, and the
                # old test here read "" as a measured leak - so a healthy box
                # printed "the agent's shell cannot be sandboxed" at every
                # start, and a real leak (kind "ran") was described as
                # unmeasured. Branch on the state the probe reports.
                _st_now = shellrun.sandbox_state()
                _state = str(_st_now.get("state") or "")
                _reason = str(_st_now.get("reason") or "")
                if _state == "passed":
                    pass
                elif _reason in ("probe_no_write", "probe_workspace_unwritable"):
                    # THE WORKSPACE IS NOT A LEAK (main 12-16). These two are
                    # in sandbox_kind's "ran" bucket, but they say the write
                    # inside the sandbox did not land - the folder or the user
                    # the shell runs as is the thing to look at, not the
                    # boundary. Saying "the confinement did not hold" here
                    # reports a leak that was never measured, on the box this
                    # preflight exists for.
                    print("note: the sandbox could not be shown to work here ("
                          + _why + "), so the folder or the user the shell "
                          "runs as is the thing to look at. The service "
                          "starts, and a shell command is refused")
                elif _reason == "probe_leaked":
                    # A MEASURED LEAK, SAID PLAINLY AND STILL NOT FATAL
                    # (main 12-16): the probe ran and the confinement did not
                    # hold. The sentence names it; the service still starts
                    # and every shell command is refused.
                    print(_shell_unusable("ran", _why)
                          + " Starting anyway: a shell that is refused is "
                            "better than a service that will not run.")
                else:
                    # UNKNOWN IS NOT A LEAK (main 12-16). On his box the
                    # probe's own preconditions do not hold - the canary path
                    # does not exist inside, a write to / hits a read-only
                    # filesystem - and that was read as a failed confinement,
                    # so every start attempt was refused and the box went into
                    # a restart loop. A probe that cannot run says so and the
                    # box starts, with the sandbox required and unproven: a
                    # shell command is still refused, which is the safe half,
                    # and his channel stays up.
                    print("note: the sandbox could not be proven here (" +
                          _why + "), so it is required and unproven: the "
                          "service starts, and a shell command is refused "
                          "until a probe can measure it")
            else:
                print("note: no sandbox in force (" + _why + "), so a shell "
                      "command runs unconfined")
    except Exception as e:      # noqa: BLE001 - never break a boot
        # A CRASHED CHECK IS NOT A PASS (main 12-16): this swallowed the
        # error, problems stayed empty, and check() printed "ok" and exited 0
        # - the same output as a healthy sandbox. Say what happened instead.
        print(f"note: the sandbox check could not be completed "
              f"({type(e).__name__}: {str(e)[:120]}), so nothing is known "
              "about the shell here; the service starts and a shell command "
              "is refused")
    for p in problems:
        print(p)
    if not problems:
        print("ok")
    return 1 if problems else 0


def _pin_config_env(cfg_path: str) -> str:
    """The config the app was given, in the environment, for every reader.

    THE CONFIG A READER LOOKS FOR IS THE ONE THE APP WAS GIVEN (main 12-16).
    deploy/solus.service runs `python -m stick /etc/solus/config.yaml` with
    WorkingDirectory=/opt/solus/backend, so the path arrives as argv[0] and
    nothing in the tree sets SOLUS_CONFIG. A reader that fell back to
    ./config.yaml therefore looked for /opt/solus/backend/config.yaml, which is
    not there, and read that as "no config" - which is how a config saying
    shell_sandbox_required: true never reached the shell gate at all. Pinning
    it here fixes every future reader of the config, not only that one.
    """
    path = os.path.abspath(cfg_path)
    os.environ["SOLUS_CONFIG"] = path
    return path


def _seconds_arg(flag: str, default: float) -> float:
    """`--soak 30` / `--soak=30` from argv, default otherwise."""
    for i, a in enumerate(sys.argv):
        if a == flag and i + 1 < len(sys.argv):
            try:
                return float(sys.argv[i + 1])
            except ValueError:
                return default
        if a.startswith(flag + "="):
            try:
                return float(a.split("=", 1)[1])
            except ValueError:
                return default
    return default


async def amain() -> None:
    # A boot that writes nothing for three minutes cannot be told apart from a
    # hang, and one did exactly that on a cold box. Every step says it is
    # starting, before the work, so the last line names what was in progress.
    print("[boot] starting", flush=True)
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    cfg_path = _pin_config_env(args[0] if args else "config.yaml")
    setup_mode = False
    if not os.path.exists(cfg_path):
        # a fresh box: boot into setup with what can be inferred, and let
        # the chat ask the rest (stick/firstrun.py). No hand-edited config.
        cfg = config_mod.Config(
            telegram_token_env="SOLUS_TG_TOKEN", allowed_users=[],
            providers=[], data_dir=os.path.abspath("data"), app_api=True,
            deployment="a VPS (set up from chat)")
        cfg.timezone = "Asia/Calcutta"
        cfg._loaded_from = os.path.abspath(cfg_path)
        setup_mode = True
        print("[setup] no config at " + cfg_path + ": starting in first-run "
              "setup", flush=True)
    else:
        from . import configguard
        try:
            cfg = config_mod.load(cfg_path)
        except Exception as e:  # noqa: BLE001
            # the same one-attempt restore as --check, for a start that did
            # not go through the preflight (a manual run, a test, a unit
            # without ExecStartPre)
            note = configguard.rollback(
                cfg_path, configguard.data_dir_for(cfg_path),
                f"{type(e).__name__}: {str(e)[:200]}")
            if not (note and note.get("restored")):
                raise
            cfg = config_mod.load(cfg_path)
            print("config: " + configguard.line(note), flush=True)
        else:
            configguard.snapshot(cfg_path, cfg.data_dir)

    # A DEATH LEAVES A STACK (main 12-21, #538): armed here, on the real
    # start path and before the store is opened - the crash this is for is
    # inside the SQLite commit that records the poll offset (#282), so arming
    # after the store exists would miss the one thing it is for. Not at
    # import: a module the tests import must not install a handler in the
    # test process.
    from . import crashdump as _crashdump
    _crashdump.arm(cfg.data_dir, "app")

    if cfg.telegram_on and not cfg.telegram_token:
        raise SystemExit(f"missing env {cfg.telegram_token_env} (Telegram bot token)")
    if not cfg.telegram_on and (cfg.allowed_users or cfg.telegram_token):
        print("[telegram] a token or allowed_users is set but telegram.enabled "
              "is not true, so Telegram stays OFF. Set telegram.enabled: true "
              "or SOLUS_TG_ENABLED=1 to use it.", flush=True)
    missing = cfg.unkeyed()
    if missing:
        print("=" * 60, flush=True)
        print("WARNING: providers SKIPPED, no API key in the environment:", flush=True)
        for p in missing:
            print(f"  - {p.name} ({p.model}): set {p.api_key_env}", flush=True)
        print("  These providers will be skipped on every call until the "
              "key exists.", flush=True)
        print("=" * 60, flush=True)
    if not cfg.any_usable():
        raise SystemExit("no provider is usable: every provider needs a key "
                         "that is missing from the environment")

    # IS THE SHELL SANDBOXED? (main 12-12, item B) An unsandboxed instance
    # used to be invisible: the only mention was the preflight note, and it
    # exits 0, so a deploy passed without anyone knowing.
    print(f"[boot] config read from {cfg_path}", flush=True)
    print("[boot] checking the sandbox", flush=True)
    try:
        from . import shellrun as _srs
        _bwrap = bool(_srs.bwrap_available())
    except Exception:  # noqa: BLE001
        _bwrap = False
    # ONE SWITCH (main 12-16): SOLUS_REQUIRE_SANDBOX is the only one. systemd
    # loads it and the installer writes it, so it wins over the config file,
    # and the boot line says which of the two it read. Two switches that can
    # disagree is how a box ends up unconfined while looking configured.
    _env_req = str(os.environ.get("SOLUS_REQUIRE_SANDBOX", "")).strip()
    _req_src = "env" if _env_req else "config"
    _require = bool(getattr(cfg, "shell_sandbox_required", False))
    # THE WORD IS EARNED (main 12-16): "sandboxed" is printed only for what the
    # probe actually proved - a workspace write, a canary it could not read or
    # write, a read-only root, and no network. A box where a command could still
    # open a socket printed "sandboxed" and that was a false claim.
    _st = _srs.sandbox_state() if _bwrap else {"state": "not_run", "reason": ""}
    print(f"[sandbox] bubblewrap={'yes' if _bwrap else 'NO'} "
          f"case={_srs.sandbox_kind() or 'proven'} "
          f"shell={'sandboxed' if _bwrap else 'UNSANDBOXED'} "
          f"required={'yes' if _require else 'no'}({_req_src}) "
          f"probe={_st.get('state', '?')} "
          f"drop={'off' if _st.get('drop') else 'on'} "
          f"workspace={_srs.workspace_root()}",
          flush=True)
    # A BOT WITH NO SHELL IS STILL A BOT (main 12-16). This used to raise
    # SystemExit, so a box whose sandbox could not be PROVEN would not start
    # at all: systemd retried, the install stopped at step 9, and he lost the
    # channel over a shell. Required-and-unproven starts, refuses every shell
    # command, and says why.
    _note = _sandbox_boot_note(_require, _bwrap, _srs.sandbox_reason())
    if _note:
        print(_note, flush=True)

    # one process per data dir: a second solus against the same db corrupts
    # state and double-answers messages (seen during a deploy restart)
    lock_fd = acquire_lock(cfg.data_dir)  # noqa: F841 (held for life)
    try:                       # health reads it; the lock is the real proof
        with open(os.path.join(cfg.data_dir, "solus.pid"), "w") as f:
            f.write(str(os.getpid()))
    except OSError:
        pass
    # AND WHICH BUILD THAT PROCESS LOADED (main 12-19). The install's no-op
    # rule needs the running process's build; the app API answers it only on a
    # box that turned the API on, and the install's own default turns it off,
    # so a re-run over a working box restarted the agent every time. This is
    # the same answer on disk, tied to this pid and the kernel's start time for
    # it so a record cannot outlive the process that wrote it. A record is
    # never worth a failed boot: it is written after the lock, and a box that
    # cannot write it keeps running and simply gets restarted by an install.
    try:
        from . import runningbuild as _runningbuild
        _runningbuild.write(cfg.data_dir)
    except Exception:          # noqa: BLE001 - not a reason to refuse to boot
        pass

    print(f"[boot] opening the store in {cfg.data_dir}", flush=True)
    # A STORE THIS BUILD CANNOT READ IS NOT STARTED (live 12-16): a migration
    # that cannot run, or a column that could not be added, used to come up
    # as a process that answered every turn with "Something broke on my
    # side". It stops here instead, with the reason on stdout, because a
    # process that cannot read its store is not up.
    try:
        store = Store(cfg.data_dir)
    except Exception as e:      # noqa: BLE001
        from . import migrations as _mig
        if isinstance(e, (_mig.TooNew, _mig.MigrationError,
                          _mig.SchemaError)):
            print(f"[boot] cannot open the store: {e}", flush=True)
            sys.exit(1)
        raise
    llm = LLM(cfg)
    if cfg.telegram_enabled:
        tg = Telegram(cfg.telegram_token, cfg.allowed_users, store,
                      pairing=Pairing(os.path.join(cfg.data_dir, "telegram_pairing.json")),
                      unknown=cfg.telegram_unknown_senders)
    else:
        from .telegram import NullTG
        tg = NullTG()
    app = Stick(cfg, store, llm, tg)
    # A RESTORE IS SAID ONCE, AT BOOT, BY THE THING THAT TALKS TO HIM: the
    # preflight printed it to a journal he does not read.
    try:
        from . import configguard as _cg
        app._config_note = _cg.take_note(cfg.data_dir)
    except Exception:       # noqa: BLE001 - no note is not an error
        app._config_note = None
    if setup_mode:
        app._setup_mode = True
    # The long poll is what answers him; the channel's identity and its
    # command menu are nice to have and must never hold the poll back. Say we
    # are up, then give setup a bound: a network that black-holes a request
    # used to delay "solus up" by the client's full timeout, twice.
    print("[boot] starting the long poll", flush=True)
    print("solus up", flush=True)
    try:
        await asyncio.wait_for(tg.setup(), timeout=20)
    except asyncio.TimeoutError:
        print("[boot] the channel did not answer in 20s; the poll carries on "
              "without its menu", flush=True)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    runner = asyncio.create_task(app.run_forever())
    waiter = asyncio.create_task(stop.wait())
    try:
        await asyncio.wait({runner, waiter},
                           return_when=asyncio.FIRST_COMPLETED)
        if not runner.done():
            print("shutting down: parking tasks", flush=True)
            await app.shutdown()
            await tg.close()          # aborts the long poll
            await asyncio.wait({runner}, timeout=5)
        if not runner.done():
            runner.cancel()
            await asyncio.wait({runner}, timeout=2)
        elif not runner.cancelled() and runner.exception():
            raise runner.exception()  # surface a crashed loop
    finally:
        waiter.cancel()
        await llm.close()
        await tg.close()
        store.close()


class _NullStore:
    """The kv a one-off command needs when there is no data dir to read: it
    remembers nothing, so the answer is "everything". """

    def kv_get(self, k, default=""):
        return default

    def kv_set(self, k, v):
        return None


def _migrations_pending(data_dir: str) -> bool:
    """Are there migrations to run? Read from the file, never by opening it.

    NO STORE HERE (main 12-17), for two reasons. This used to call a helper
    that was never written into the file, so `--migrate` - install.sh's step
    4c/9 - raised NameError before migrating anything, and every upgrade from
    a different schema died with the service stopped. And it must not open the
    store at all: an open-and-close is SQLite's last-close checkpoint, which
    removes the -wal and -shm a running agent is holding.

    A read-only connection cannot write, checkpoint or unlink, so the schema
    version is read the way deploy/install.sh already reads it: PRAGMA
    user_version. No file at all is not pending - a first install makes its
    store when the agent first starts, and there is nothing to migrate here.
    A file that cannot be read answers "pending", so the caller takes the path
    that reports the fault instead of quietly doing nothing.
    """
    import sqlite3
    from . import migrations as mig
    path = os.path.join(data_dir, "solus.db")
    if not os.path.exists(path):
        return False
    try:
        con = sqlite3.connect("file:" + path + "?mode=ro", uri=True,
                              timeout=5.0)
    except sqlite3.Error:
        return True
    try:
        row = con.execute("PRAGMA user_version").fetchone()
    except sqlite3.Error:
        return True
    finally:
        con.close()
    try:
        found = int(row[0] if row else 0)
        return found < int(mig.CURRENT)
    except (TypeError, ValueError):
        return True


if __name__ == "__main__":
    # before anything is created: every file and folder this process makes for
    # him is his alone (12-16). HERE, NOT AT IMPORT (12-19, row 140): the
    # embedded host imports this module for acquire_lock, and an import must
    # not change the umask of a process this program does not own.
    privatefs.harden()
    if sys.argv[1:2] == ["doctor"] or "--doctor" in sys.argv:
        # solus doctor [config] [--fix] [--json]: the checks, and the safe
        # repairs. Never starts the agent.
        from . import doctor as doctor_mod
        _a = [a for a in sys.argv[1:]
              if not a.startswith("--") and a != "doctor"]
        sys.exit(doctor_mod.main(_a[0] if _a else "config.yaml",
                                 fix="--fix" in sys.argv,
                                 as_json="--json" in sys.argv,
                                 dry_run="--dry-run" in sys.argv))
    if "--check" in sys.argv:
        _a = [a for a in sys.argv[1:] if not a.startswith("--")]
        sys.exit(check(_a[0] if _a else "config.yaml"))
    if "--install-check" in sys.argv:
        # THE INSTALL PROVES ITSELF (main 12-16): one real message through the
        # agent's own channel, and the turn it starts must reach the agent's
        # own record as answered. A started process is not a working one.
        from . import installcheck
        _a = [a for a in sys.argv[1:] if not a.startswith("--")]
        sys.exit(installcheck.main(_a[0] if _a else "config.yaml"))
    if "--health" in sys.argv:
        # is it up, which providers are configured, is Telegram live
        from . import health as health_mod
        _a = [a for a in sys.argv[1:] if not a.startswith("--")]
        sys.exit(health_mod.main(_a[0] if _a else "config.yaml",
                                 as_json="--json" in sys.argv))
    if "--compare-orphans" in sys.argv:
        # the whole-database question, read-only (main 12-19): does anything at
        # all differ between a parked WAL's database and the live one, table by
        # table, not just the memory rows
        _a = [a for a in sys.argv[1:] if not a.startswith("--")]
        from . import configguard as _cg2
        from . import walcompare
        try:
            _dd = _cg2.data_dir_for(_a[0] if _a else "config.yaml")
        except Exception as e:      # noqa: BLE001
            print(f"compare-orphans: cannot read the data dir: "
                  f"{type(e).__name__}: {str(e)[:160]}")
            sys.exit(2)
        print(json.dumps(walcompare.compare_all(_dd), indent=2, sort_keys=True))
        sys.exit(0)
    if "--import-orphans" in sys.argv:
        # read the parked WALs and put back the facts the live store never got.
        # DRY RUN UNLESS TOLD OTHERWISE (12-19): this touches memory he believes
        # is stored, so the default prints what it would do and writes nothing.
        _a = [a for a in sys.argv[1:] if not a.startswith("--")]
        _write = "--write" in sys.argv
        try:
            cfg = config_mod.load(_a[0] if _a else "config.yaml")
        except Exception as e:      # noqa: BLE001
            print(f"import-orphans: config: {type(e).__name__}: {str(e)[:160]}")
            sys.exit(2)
        from . import walimport
        # A DRY RUN OPENS NO STORE AT ALL (main 12-19). Opening one is what
        # applies a pending migration and runs the boot repair, so a command
        # whose name says it will not write could have written. The dry run
        # reads the live facts through a mode=ro connection and never builds a
        # Store; only --write opens one, takes the claim, and imports.
        if not _write:
            print(json.dumps(walimport.import_all(cfg.data_dir, cfg.data_dir,
                                                  dry_run=True),
                             indent=2, sort_keys=True))
            sys.exit(0)
        from .store import Store
        try:
            store = Store(cfg.data_dir)
        except Exception as e:      # noqa: BLE001
            # a live agent holds the dir, or the store will not open: say which
            print(f"import-orphans: cannot open the store: "
                  f"{type(e).__name__}: {str(e)[:200]}")
            sys.exit(3)
        try:
            got = walimport.import_all(store, cfg.data_dir, dry_run=False)
        finally:
            store.close()
        print(json.dumps(got, indent=2, sort_keys=True))
        sys.exit(0)
    if "--stop" in sys.argv:
        # a stop that waits for the claim instead of guessing (main 12-19)
        _a = [a for a in sys.argv[1:] if not a.startswith("--")]
        _secs = 30.0
        for i, a in enumerate(sys.argv):
            if a == "--timeout" and i + 1 < len(sys.argv):
                try:
                    _secs = float(sys.argv[i + 1])
                except ValueError:
                    pass
        try:
            cfg = config_mod.load(_a[0] if _a else "config.yaml")
        except Exception as e:      # noqa: BLE001
            print(f"stop: config: {type(e).__name__}: {str(e)[:160]}")
            sys.exit(2)
        from . import dirlock
        pid = None
        try:
            with open(os.path.join(cfg.data_dir, "solus.pid")) as fh:
                pid = int((fh.read() or "0").strip() or 0)
        except (OSError, ValueError):
            pid = None
        if pid:
            try:
                os.kill(pid, signal.SIGTERM)
                print(f"stop: asked pid {pid} to stop")
            except OSError as e:
                print(f"stop: pid {pid} could not be signalled: {e}")
        else:
            print("stop: no pid file, waiting for the data dir to go quiet")
        t0 = time.time()
        while time.time() - t0 < _secs:
            if dirlock.state(cfg.data_dir) != "held":
                print(f"stop: the data dir is free after "
                      f"{time.time() - t0:.1f}s")
                sys.exit(0)
            time.sleep(0.2)
        print(f"stop: the agent still holds {cfg.data_dir} after {_secs:.0f}s"
              + (f" (pid {pid})" if pid else "")
              + "; it did not stop. Nothing was killed.")
        sys.exit(1)
    if "--migrate" in sys.argv:
        # bring the data dir's schema up to this build, now, and say what
        # happened. The install runs this after the code changes and before
        # the restart, so an upgrade either finishes migrated or says so.
        from .store import Store
        _a = [a for a in sys.argv[1:] if not a.startswith("--")]
        try:
            cfg = config_mod.load(_a[0] if _a else "config.yaml")
        except Exception as e:      # noqa: BLE001
            print(f"migrate: config: {type(e).__name__}: {str(e)[:160]}")
            sys.exit(2)
        # OPENING AND CLOSING IS NOT NOTHING (main 12-17): this ran on a
        # live data dir during install.sh's step 4c/9, printed "already at
        # schema 4, nothing to do", and on the way out removed the live
        # store's -wal and -shm from disk while the agent still held them as
        # (deleted) - the close is SQLite's last-close checkpoint. So the
        # store is not opened at all when a live process holds the dir, and
        # not opened when there is nothing pending either.
        from . import health as health_mod
        if health_mod.lock_state(cfg.data_dir) == "held":
            print("migrate: a live agent holds this data dir. Stop the unit "
                  "first: opening the store here closes it again, and that "
                  "close unlinks the -wal and -shm the agent is holding.")
            sys.exit(3)
        if not _migrations_pending(cfg.data_dir):
            print("migrate: the schema is current; nothing to do, and the "
                  "store was not opened")
            sys.exit(0)
        try:
            store = Store(cfg.data_dir)
        except Exception as e:      # noqa: BLE001
            from . import migrations as mig
            if isinstance(e, (mig.TooNew, mig.MigrationError,
                              mig.SchemaError)):
                print(str(e))
                sys.exit(1)
            raise
        try:
            m = store.migration or {}
            if m.get("applied"):
                print(f"migrate: schema {m['from']} -> {m['to']} "
                      f"({len(m['applied'])} migration(s))")
                if m.get("backup"):
                    print(f"migrate: backup before the change: {m['backup']}")
            else:
                print(f"migrate: already at schema "
                      f"{store.migration and store.migration.get('to', '?')}"
                      f", nothing to do")
        finally:
            store.close()
        sys.exit(0)
    if "--upgrade-check" in sys.argv:
        # would the migrations this build needs run cleanly? Runs them on a
        # copy of the live database and touches nothing.
        from . import upgrade as upgrade_mod
        _a = [a for a in sys.argv[1:] if not a.startswith("--")]
        try:
            cfg = config_mod.load(_a[0] if _a else "config.yaml")
        except Exception as e:      # noqa: BLE001
            print(f"upgrade-check: config: {type(e).__name__}: {str(e)[:160]}")
            sys.exit(2)
        from .store import SCHEMA
        p = upgrade_mod.preflight(cfg.data_dir, new_schema_text=SCHEMA)
        print(upgrade_mod.render_preflight(p))
        if "--json" in sys.argv:
            print(json.dumps(p))
        sys.exit(0 if p["ok"] else 1)
    if "--version" in sys.argv:
        from . import releases
        i = releases.info()
        e = releases.entry(i["version"])
        print(f"solus {i['version']} (build {i['build']})"
              + (f", released {e['date']}" if e and e["date"] else ""))
        sys.exit(0)
    if "--whats-new" in sys.argv:
        # what changed since he last asked, from the changelog, not from git
        from . import releases
        from . import config as config_mod
        from .store import Store
        _a = [a for a in sys.argv[1:] if not a.startswith("--")]
        store = None
        try:
            cfg = config_mod.load(_a[0] if _a else "config.yaml")
            store = Store(cfg.data_dir)
        except Exception as e:      # noqa: BLE001
            from .migrations import TooNew
            if isinstance(e, TooNew):
                print(str(e))
                sys.exit(1)
            # no config, no store: still answer from the changelog, with no
            # memory of what he saw (everything newer than nothing)
            store = _NullStore()
        try:
            print(releases.whats_new_text(store, mark=True))
        finally:
            if hasattr(store, "close"):
                store.close()
        sys.exit(0)
    if "--status" in sys.argv:
        # one screen: health, disk, memory, backup, budget
        from . import boxreport
        _a = [a for a in sys.argv[1:] if not a.startswith("--")]
        sys.exit(boxreport.main(_a[0] if _a else "config.yaml",
                                as_json="--json" in sys.argv))
    if "--backup-check" in sys.argv:
        # does the newest backup actually restore? One line, exit 1 if not
        from . import backupcheck
        _a = [a for a in sys.argv[1:] if not a.startswith("--")]
        try:
            cfg = config_mod.load(_a[0] if _a else "config.yaml")
        except Exception as e:      # noqa: BLE001
            print(f"backup-check: config: {type(e).__name__}: {str(e)[:160]}")
            sys.exit(2)
        r = backupcheck.verify(cfg.data_dir)
        print(backupcheck.line(r))
        if "--json" in sys.argv:
            print(json.dumps(r))
        sys.exit(0 if r["ok"] else 1)
    if "--migrations" in sys.argv:
        # the schema version list, in order, with what each migration does
        from . import migrations as migrations_mod
        for row in migrations_mod.describe():
            print(f"{row['version']:>3}  {row['name']:<18}"
                  f"{'data' if row['data'] else 'ddl ':<5}"
                  f"{'down' if row['has_down'] else '    '}  {row['what']}")
        print(f"current: {migrations_mod.CURRENT}")
        sys.exit(0)
    if "--budget" in sys.argv:
        # what the box is using and the rule each store obeys, one line each
        from . import budget as budget_mod
        _a = [a for a in sys.argv[1:] if not a.startswith("--")]
        sys.exit(budget_mod.main(_a[0] if _a else "config.yaml",
                                 as_json="--json" in sys.argv))
    if "--update" in sys.argv:
        # what is installed, and the installer's own upgrade, from the box
        from . import update as update_mod
        _a = [a for a in sys.argv[1:] if not a.startswith("--")]
        sys.exit(update_mod.main(_a, as_json="--json" in sys.argv))
    if "--smoke" in sys.argv:
        # the deploy path end to end with a fake token and a mocked model
        from . import smoke as smoke_mod
        sys.exit(smoke_mod.main())
    if "--rehearse-rollback" in sys.argv:
        # upgrade, then roll it back: the older build has to read data the
        # newer one migrated
        from . import rehearsal as rehearsal_mod
        sys.exit(rehearsal_mod.main_rollback(
            fast_venv="--fast-venv" in sys.argv,
            keep="--keep" in sys.argv))
    if "--rehearse-upgrade" in sys.argv:
        # an existing install upgraded to this build: his data, config and
        # pairing kept, and the new version says what changed
        from . import rehearsal as rehearsal_mod
        sys.exit(rehearsal_mod.main_upgrade(
            fast_venv="--fast-venv" in sys.argv,
            keep="--keep" in sys.argv))
    if "--rehearse" in sys.argv:
        # the whole deploy on a box that has never had it: install.sh for
        # real, into an empty root, then first answer, a hung poll, a couple
        # of minutes of uptime and a restart
        from . import rehearsal as rehearsal_mod
        sys.exit(rehearsal_mod.main(
            fast_venv="--fast-venv" in sys.argv,
            keep="--keep" in sys.argv,
            soak=_seconds_arg("--soak", 120.0),
            hang=_seconds_arg("--hang", 0.0)))
    try:
        asyncio.run(amain())
    except Exception as e:      # noqa: BLE001
        from . import migrations
        if isinstance(e, migrations.TooNew):
            print(str(e))
            sys.exit(1)
        # WHY IT DIED, WRITTEN WHERE THE NEXT BOOT CAN READ IT (main 12-16):
        # systemd restarts this process five seconds later, so a crash is a
        # gap the owner never sees and never hears explained.
        try:
            from . import crashnote
            crashnote.write(sys.argv[1:], e)
        except Exception:       # noqa: BLE001 - never mask the real error
            pass
        raise
