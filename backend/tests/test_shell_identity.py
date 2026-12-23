"""A shell command must not run as the user that holds the secrets (12-16).

The service runs as the user that reads the env file with his provider keys,
the config, the store and the vault pages. A command that runs as that user
can read all of it, so on a box with no proven sandbox the shell runs as a
separate user that holds none of it, and the box report says which user that
is - or says plainly that it is the key-holding one.

What can be checked here without root: the identity the module resolves, that
it never claims an isolation it cannot deliver, and the two report lines. What
needs root - creating the user and dropping to it - is done by the installer
on the box, and it proves the refusal there (deploy/install.sh, step 7a).
"""
import os
import tempfile
import shutil
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest

from stick import boxreport, shellrun


def _box(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    cfg = tmp_path / "config.yaml"
    cfg.write_text(f"""deployment: "a box"
services:
  app_api: true
providers:
  - name: p1
    base_url: http://127.0.0.1:9/v1
    api_key_env: NOPE_KEY
    model: m1
    keyless: true
paths:
  data: {data}
""")
    return str(cfg), str(data)


def test_with_no_shell_user_it_says_it_runs_as_the_key_holding_user(monkeypatch,
                                                                   tmp_path):
    monkeypatch.delenv("STICK_SHELL_USER", raising=False)
    cfg, data = _box(tmp_path)
    ident = shellrun.shell_identity(data, cfg)
    assert ident["set"] is False
    assert ident["runs_as_shell_user"] is False
    assert ident["reaches_secrets"] is True
    assert "holds the keys" in ident["why"]
    assert ident["effective"]          # a real user name, not ""


def test_a_shell_user_that_is_not_on_the_box_is_not_claimed_as_working(
        monkeypatch, tmp_path):
    monkeypatch.setenv("STICK_SHELL_USER", "no-such-user-here")
    cfg, data = _box(tmp_path)
    ident = shellrun.shell_identity(data, cfg)
    assert ident["set"] is True
    assert ident["runs_as_shell_user"] is False
    assert ident["reaches_secrets"] is True
    assert "not on this box" in ident["why"]


def test_a_real_user_that_cannot_be_dropped_to_is_not_called_isolated(
        monkeypatch, tmp_path):
    """nobody exists on any Linux box; not being root means we cannot drop to
    it, and that must not read as isolation."""
    import pwd
    try:
        pwd.getpwnam("nobody")
    except KeyError:
        pytest.skip("no nobody user")
    monkeypatch.setenv("STICK_SHELL_USER", "nobody")
    cfg, data = _box(tmp_path)
    os.chmod(data, 0o700)
    ident = shellrun.shell_identity(data, cfg)
    assert ident["can_drop"] is False
    assert ident["runs_as_shell_user"] is False


def test_a_shell_command_never_claims_a_drop_it_did_not_do(monkeypatch,
                                                           tmp_path):
    monkeypatch.setenv("STICK_SHELL_USER", "no-such-user-here")
    out = tmp_path / "out.txt"
    with open(out, "w") as f:
        rc, note = shellrun.run("printf hello", str(tmp_path), 20, f,
                                data_dir=tempfile.mkdtemp(),
                                sandbox=False)
    assert rc == 0
    assert "hello" in out.read_text()
    # it ran as this process, and the note says so instead of pretending
    assert "NOT" in note and "not on this box" in note


def test_the_box_report_says_which_user_shell_runs_as(monkeypatch, tmp_path):
    cfg, data = _box(tmp_path)
    monkeypatch.delenv("STICK_SHELL_USER", raising=False)
    r = boxreport.collect(cfg)
    sec = [s for s in r["sections"] if s["name"] == "shell"][0]
    assert sec["ok"] is False
    assert sec["line"].startswith("shell: runs as ")
    assert "holds the keys" in sec["line"]
    assert r["ok"] is False


def test_the_report_is_fine_when_the_shell_user_is_proven(monkeypatch,
                                                          tmp_path):
    cfg, data = _box(tmp_path)
    monkeypatch.setattr(shellrun, "shell_identity", lambda *a, **k: {
        "user": "stick-shell", "uid": 997, "gid": 997, "set": True,
        "can_drop": True, "reaches_secrets": False, "why": "",
        "effective": "stick-shell", "runs_as_shell_user": True})
    r = boxreport.collect(cfg)
    sec = [s for s in r["sections"] if s["name"] == "shell"][0]
    assert sec["ok"] is True
    assert "stick-shell" in sec["line"]


def test_the_drop_needs_the_capability_not_root(monkeypatch):
    """The unit runs as the user that holds the keys, so `geteuid() == 0` was
    the wrong test and the drop never happened on any installed box. A
    process with CAP_SETUID and CAP_SETGID may change to another uid, which is
    all the drop needs (main 12-16)."""
    assert shellrun.can_drop_to_shell_user(os.geteuid()) is False
    if os.geteuid() == 0 or shutil.which("setpriv") is None:
        pytest.skip("root or no setpriv here: the capability path is the "
                    "only one to judge")
    monkeypatch.setattr(shellrun, "_has_caps", lambda *n: True)
    assert shellrun.can_drop_to_shell_user(997) is True
    monkeypatch.setattr(shellrun, "_has_caps", lambda *n: False)
    assert shellrun.can_drop_to_shell_user(997) is False


def test_the_unit_carries_the_two_capabilities():
    """A comment is not a grant: the unit file has to carry them, or the code
    above has nothing to find at boot."""
    unit = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "..", "deploy", "stick.service")
    with open(unit, encoding="utf-8") as f:
        text = f.read()
    assert "AmbientCapabilities=CAP_SETUID CAP_SETGID" in text
    assert "CapabilityBoundingSet=CAP_SETUID CAP_SETGID" in text
    assert "User=" in text and "User=root" not in text


def test_a_sandboxed_command_drops_first_then_clears_caps(monkeypatch):
    """bwrap 0.9 refuses to start when the process that execs it holds
    ambient capabilities ("Unexpected capabilities but not setuid"), so the
    caps have to be used for the uid change and cleared before bwrap execs.
    Caps on the unit with bwrap refusing was a dead sandbox on every box.

    THE DROP IS LATCHED IN THE PROCESS, NOT IN THIS BOX (12-17).
    sandbox._DROP_FAILED is set by the first real probe whose dropped attempt
    fails, and from then on shellrun.drops() is False for the rest of the
    process - so this test read the no-drop prefix whenever an earlier test
    had run such a probe, and passed only when it had not. Measured: green
    alone, red behind one real probe that attempted the drop. It asserts what
    the prefix is on a box that can drop and has not been seen to fail at it,
    so it says that here instead of inheriting whichever one ran before it.
    """
    from stick import sandbox
    monkeypatch.setattr(sandbox, "_DROP_FAILED", False, raising=False)
    monkeypatch.setattr(sandbox, "_DROP_WHY", "", raising=False)
    prefix = shellrun._exec_prefix({"can_drop": True, "uid": 997, "gid": 997})
    assert prefix[0] == "setpriv"
    assert "--reuid=997" in prefix and "--regid=997" in prefix
    assert prefix.index("--ambient-caps=-all") > prefix.index("--reuid=997")
    assert "--inh-caps=-all" in prefix
    assert prefix[-1] == "--"
    # a box that cannot drop still clears them, which is what makes bwrap
    # start there at all
    assert shellrun._exec_prefix({"can_drop": False}) == [
        "setpriv", "--ambient-caps=-all", "--inh-caps=-all", "--"]


def test_the_probe_runs_the_same_argv_a_command_gets(monkeypatch, tmp_path):
    """A probe without the prefix measured a process bwrap never sees, which
    is how a box with the caps and a dead sandbox read as PASS."""
    from stick import sandbox
    seen = {}

    def fake(argv, cwd, canary, inside, timeout):
        seen.setdefault("argv", argv)
        return 1, "fake: no", False, "unchanged"

    monkeypatch.setattr(sandbox, "_probe_run", fake)
    prefix = ["setpriv", "--reuid=997", "--regid=997", "--clear-groups",
              "--ambient-caps=-all", "--inh-caps=-all", "--"]
    ok, why, _detail, _no_proc = sandbox.probe(str(tmp_path), "/bin/bwrap",
                                               use_cache=False, prefix=prefix)
    assert ok is False
    assert seen["argv"][:len(prefix)] == prefix, seen["argv"][:len(prefix)]


def test_the_scratch_is_shared_with_the_shell_user(monkeypatch, tmp_path):
    """After the drop the command is the shell user, so a per-task scratch the
    app created for itself cannot even be bound by bwrap: every command failed
    with "Can't find source path .../out/w1: Permission denied" on a box whose
    sandbox otherwise worked."""
    import grp
    # chown to a group needs membership of it, which is exactly the case on a
    # real box: the installer adds the app user to the shell user's group
    mine = {g.gr_name for g in grp.getgrall()
            if g.gr_gid in os.getgroups() and g.gr_gid != os.getgid()}
    names = sorted(mine)
    if not names:
        pytest.skip("this process is in no secondary group to share with")
    monkeypatch.setenv("STICK_SHELL_USER", names[0])
    d = tmp_path / "out" / "w1"
    shellrun.make_scratch(str(d))
    st = os.stat(d)
    assert st.st_gid == grp.getgrnam(names[0]).gr_gid
    assert st.st_mode & 0o2070 == 0o2070, oct(st.st_mode)
    parent = os.stat(tmp_path / "out")
    assert parent.st_gid == grp.getgrnam(names[0]).gr_gid
    assert parent.st_mode & 0o2070 == 0o2070, oct(parent.st_mode)


def test_doctor_counts_short_secrets_and_withholds_their_names(tmp_path):
    """The store can hold secrets shorter than the redaction filter masks (a
    value saved before the floor), while the docs promise stored secrets are
    scrubbed. Doctor reports the count in its normal output and never the
    names: this output can be captured or forwarded and the name of a secret
    is itself information (main 12-16)."""
    from stick import doctor, secrets
    secrets.configure(str(tmp_path))
    # 8 is the length at which redaction is reliable in every process: 4-7
    # are masked only by a process that opened the store, 1-3 never (main
    # 12-16, measured table). Both of these are short, and the one at 8 is not
    # save() refuses a value below REDACT_MIN now, so the two short ones are
    # written the way the store holds them: what was saved before the floor
    secrets._write({"short-one": {"value": "abc", "hosts": ["example.com"]},
                    "short-two": {"value": "abcd",
                                  "hosts": ["example.com"]}})
    secrets.save("long-enough", "abcdefgh", ["example.com"])
    assert secrets.REDACT_MIN == 8
    assert secrets.short_values() == 2

    class _Nil:
        """A stand-in for every setting this test does not care about: false,
        empty, callable and comparable, so doctor's other checks read it
        harmlessly instead of raising."""

        def __call__(self, *a, **k):
            return []

        def __getattr__(self, name):
            return _Nil()

        def __bool__(self):
            return False

        def __len__(self):
            return 0

        def __iter__(self):
            return iter(())

        def __getitem__(self, key):
            return _Nil()

        def __str__(self):
            return ""

        def __eq__(self, other):
            return False

        def __hash__(self):
            return 0

        def __le__(self, other):
            return False

        def __ge__(self, other):
            return False

        def __lt__(self, other):
            return False

        def __gt__(self, other):
            return False

    class _Cfg:
        data_dir = str(tmp_path)
        # doctor reads this to find the config file it was loaded from; the
        # catch-all below would hand it a stand-in and _raw_config would try
        # to open that as a path
        _loaded_from = ""
        providers = []
        telegram_on = False
        app_api = False
        timezone = "UTC"
        shell_sandbox = False
        shell_sandbox_required = False
        heartbeat_minutes = 0

        def unkeyed(self):
            return []

        def any_usable(self):
            return True

        def __getattr__(self, name):        # any other setting reads empty
            return _Nil()

    class _LLM:
        def provider_states(self):
            return []

    class _App:
        cfg = _Cfg()
        llm = _LLM()

        def __getattr__(self, name):        # anything else doctor asks for
            return _Nil()

    checks = doctor.doctor(_App(), "")["checks"]
    line = next(c for c in checks if c["id"] == "secrets_short")
    assert line["level"] == "warn"
    assert "2 stored secrets shorter than 8 characters" in line["message"], line
    for name in ("short-one", "also-short", "long-enough"):
        assert name not in line["message"], line
    assert "captured or forwarded" in line["message"], line


def test_the_report_asks_the_running_service_about_the_caps(monkeypatch,
                                                            tmp_path):
    """THE CHECKER IS NOT THE AGENT (main 12-18). The doctor runs in its own
    process, started without the unit's AmbientCapabilities, so "this process
    cannot drop to it" answered about the checker and not about the agent: his
    box printed BAD shell all day while the service held both caps and the
    in-turn shell ran commands as the shell user. The line has to come from the
    process that runs the commands."""
    cfg, data = _box(tmp_path)
    monkeypatch.setattr(shellrun, "shell_identity", lambda *a, **k: {
        "user": "stick-shell", "uid": 997, "gid": 989, "set": True,
        "can_drop": False, "reaches_secrets": False,
        "why": ("stick-shell cannot read them, but this process cannot drop "
                "to it: it has neither root nor CAP_SETUID and CAP_SETGID"),
        "effective": "stick", "runs_as_shell_user": False})
    monkeypatch.setattr(shellrun, "service_holds_caps", lambda p: True)
    r = boxreport.collect(cfg)
    sec = [s for s in r["sections"] if s["name"] == "shell"][0]
    assert sec["ok"] is True, sec
    assert "the running service holds" in sec["line"], sec["line"]
    # when the service does not hold them either, the alarm stays
    monkeypatch.setattr(shellrun, "service_holds_caps", lambda p: None)
    r = boxreport.collect(cfg)
    sec = [s for s in r["sections"] if s["name"] == "shell"][0]
    assert sec["ok"] is False, sec


def test_service_caps_are_read_from_the_process_not_the_caller(monkeypatch,
                                                               tmp_path):
    """The reader itself: a pid file that names a process without the two caps
    is False, an unreadable or stale one is None, and the caller must not turn
    either into "fine"."""
    pid_file = tmp_path / "stick.pid"
    pid_file.write_text(str(os.getpid()))
    # this test process does not hold CAP_SETUID/CAP_SETGID
    assert shellrun.service_holds_caps(str(pid_file)) in (False, None)
    pid_file.write_text("not a pid")
    assert shellrun.service_holds_caps(str(pid_file)) is None
    assert shellrun.service_holds_caps(str(tmp_path / "missing.pid")) is None
