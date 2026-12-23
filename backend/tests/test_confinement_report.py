"""The doctor has to answer "is the shell confined on THIS machine" from
evidence, not from whether bubblewrap is installed.

Every test here breaks one fact and checks that the line changes for that
fact: a probe that could not run is a red, never a pass.
"""
import os

from stick import doctor, sandbox as sb


def _launcher_ok(monkeypatch, path="/usr/bin/bwrap"):
    monkeypatch.setattr(sb, "resolve_launcher", lambda *a, **k: path)


def _missing_launcher(monkeypatch):
    def gone(*a, **k):
        raise sb.SandboxError("launcher_missing", "bwrap")
    monkeypatch.setattr(sb, "resolve_launcher", gone)


def test_a_box_without_bubblewrap_is_not_confined_and_says_install_it(
        monkeypatch):
    _missing_launcher(monkeypatch)
    rep = doctor.confinement_report()
    assert rep["level"] == "warn"
    assert rep["confined"] is False
    assert "NOT confined" in rep["line"]
    assert "bubblewrap is not installed" in rep["line"]
    assert "launcher_missing" not in rep["line"]
    assert "bubblewrap" in rep["fix"]
    assert rep["facts"]["launcher"] is False


def test_a_host_that_blocks_the_namespaces_names_that_and_not_installing(
        monkeypatch):
    """Present is not permitted: the binary is there and the kernel says no."""
    _launcher_ok(monkeypatch)
    monkeypatch.setattr(
        doctor, "_unshare_ok",
        lambda *a, **k: (False, "bwrap: setting up uid map: Permission denied"))
    monkeypatch.setattr(sb, "probe", lambda *a, **k: (False, "probe_failed"))
    monkeypatch.setattr(doctor, "_env_unreadable_inside",
                        lambda *a, **k: ("absent", "there is no env file on this "
                                            "box"))
    rep = doctor.confinement_report()
    assert rep["level"] == "warn"
    assert rep["confined"] is False
    assert "Permission denied" in rep["line"]
    # the targeted profile first, the global switch as the fallback, and
    # never "run the service as root" - root is the condition that makes the
    # shell dangerous (main 12-16)
    assert "AppArmor profile for /usr/bin/bwrap" in rep["fix"]
    assert rep["fix"].index("AppArmor profile") < rep["fix"].index("sysctls")
    assert "as root" not in rep["fix"]
    assert "unconfined" in rep["fix"]


def test_a_probe_that_could_not_run_is_a_red_not_a_pass(monkeypatch):
    """The one thing the doctor must never do: call an unmeasured shell
    confined."""
    _launcher_ok(monkeypatch)
    monkeypatch.setattr(doctor, "_unshare_ok", lambda *a, **k: ("unreadable", ""))

    def boom(*a, **k):
        raise OSError("cannot fork")

    monkeypatch.setattr(sb, "probe", boom)
    rep = doctor.confinement_report()
    assert rep["level"] == "fail"
    assert rep["confined"] is False
    assert "could not be checked" in rep["line"]
    assert "not known to be confined" in rep["line"]


def test_an_env_file_a_sandboxed_command_can_read_is_not_confined(
        monkeypatch):
    _launcher_ok(monkeypatch)
    monkeypatch.setattr(doctor, "_unshare_ok", lambda *a, **k: ("unreadable", ""))
    monkeypatch.setattr(sb, "probe", lambda *a, **k: ("unreadable", ""))
    monkeypatch.setattr(
        doctor, "_env_unreadable_inside",
        lambda *a, **k: ("readable", "a sandboxed command can read "
                                   "/etc/solus/solus.env"))
    rep = doctor.confinement_report()
    assert rep["level"] == "warn"
    assert rep["confined"] is False
    assert "a sandboxed command can read /etc/solus/solus.env" in rep["line"]


def test_every_fact_holding_is_confined(monkeypatch):
    _launcher_ok(monkeypatch)
    monkeypatch.setattr(doctor, "_unshare_ok", lambda *a, **k: ("unreadable", ""))
    monkeypatch.setattr(sb, "probe", lambda *a, **k: ("unreadable", ""))
    monkeypatch.setattr(doctor, "_env_unreadable_inside",
                        lambda *a, **k: ("unreadable", ""))
    rep = doctor.confinement_report()
    assert rep["level"] == "ok"
    assert rep["confined"] is True
    assert "confined on this machine" in rep["line"]
    assert rep["facts"]["namespace"] and rep["facts"]["probe"]


def test_the_doctor_row_takes_the_report_level_and_words(tmp_path,
                                                         monkeypatch):
    """The row is the report: a red report is a red row, not a skip."""
    from test_core import make_app

    monkeypatch.setattr(doctor, "confinement_report",
                        lambda *a, **k: {"level": "fail", "confined": False,
                                         "unknown": True, "reason": "x",
                                         "line": "The shell's confinement "
                                                 "could not be checked.",
                                         "fix": "Run solus doctor again.",
                                         "facts": {}})
    app, srv = make_app(tmp_path, [])
    try:
        d = doctor.doctor(app)
    finally:
        srv.stop()
    rows = {c["id"]: c for c in d["checks"]}
    assert rows["sandbox"]["level"] == "fail", rows.get("sandbox")
    assert "could not be checked" in rows["sandbox"]["message"]


def test_a_user_the_shell_runs_as_that_is_not_on_the_box_is_unknown(
        monkeypatch):
    """An answer about a user that does not exist is not an answer."""
    monkeypatch.setattr(doctor, "_target_user",
                        lambda *a, **k: ("nosuchuser-xyz", "the data folder"))
    rep = doctor.confinement_report()
    assert rep["level"] == "fail"
    assert rep["confined"] is False
    assert "nosuchuser-xyz" in rep["line"]


def test_measured_as_the_user_the_shell_runs_as_is_named(monkeypatch):
    import pwd
    from stick import sandbox as sb
    me = pwd.getpwuid(doctor.os.geteuid()).pw_name
    # every fact is stubbed, the launcher too: a box with no bubblewrap must
    # not answer for the launcher before the user is ever named
    _launcher_ok(monkeypatch)
    monkeypatch.setattr(doctor, "_target_user",
                        lambda *a, **k: (me, "the data folder"))
    monkeypatch.setattr(doctor, "_unshare_ok", lambda *a, **k: ("unreadable", ""))
    monkeypatch.setattr(sb, "probe", lambda *a, **k: ("unreadable", ""))
    monkeypatch.setattr(doctor, "_env_unreadable_inside",
                        lambda *a, **k: ("unreadable", ""))
    rep = doctor.confinement_report()
    assert rep["level"] == "ok"
    assert rep["facts"]["as_user"] == me
    assert f"as {me}" in rep["line"]


class _Done:
    def __init__(self, returncode=1, stderr=b"", stdout=b""):
        self.returncode, self.stderr, self.stdout = returncode, stderr, stdout


class _Cfg:
    def __init__(self, data_dir=""):
        self.data_dir = data_dir


def test_the_user_named_is_the_service_user_not_whoever_ran_the_check(
        monkeypatch, tmp_path):
    """Run as root, the sentence must still name the user the service runs as
    - a security line that overstates is the one people stop believing."""
    from stick import sandbox as sb
    monkeypatch.delenv("SOLUS_SHELL_USER", raising=False)
    monkeypatch.setattr(doctor, "_unit_user", lambda: ("solus", "the unit"))
    monkeypatch.setattr(doctor, "_unshare_ok", lambda *a, **k: ("unreadable", ""))
    monkeypatch.setattr(sb, "probe", lambda *a, **k: (False, "probe_failed"))
    monkeypatch.setattr(doctor, "_env_unreadable_inside",
                        lambda *a, **k: ("absent", "none"))
    rep = doctor.confinement_report(_Cfg(str(tmp_path)))
    assert "runs as solus" in rep["line"], rep["line"]
    assert "runs as root" not in rep["line"]


def test_with_nothing_to_name_it_says_the_user_the_service_runs_as(
        monkeypatch):
    from stick import sandbox as sb
    monkeypatch.delenv("SOLUS_SHELL_USER", raising=False)
    monkeypatch.setattr(doctor, "_unit_user", lambda: ("", ""))
    monkeypatch.setattr(doctor, "_unshare_ok", lambda *a, **k: ("unreadable", ""))
    monkeypatch.setattr(sb, "probe", lambda *a, **k: (False, "probe_failed"))
    monkeypatch.setattr(doctor, "_env_unreadable_inside",
                        lambda *a, **k: ("absent", "none"))
    rep = doctor.confinement_report(_Cfg(""))
    assert "the user the service runs as" in rep["line"], rep["line"]
    assert "root" not in rep["line"]


def test_the_unit_wins_over_the_data_folder_owner(monkeypatch, tmp_path):
    monkeypatch.delenv("SOLUS_SHELL_USER", raising=False)
    unit = tmp_path / "solus.service"
    unit.write_text("[Service]\nUser=solus\n", encoding="utf-8")
    monkeypatch.setattr(doctor, "_UNITS", (str(unit),))
    user, why = doctor._service_user(_Cfg(str(tmp_path)))
    assert user == "solus" and "User=" in why


def test_the_shell_user_setting_wins_over_the_unit(monkeypatch, tmp_path):
    monkeypatch.setenv("SOLUS_SHELL_USER", "shellu")
    user, why = doctor._service_user(_Cfg(str(tmp_path)))
    assert user == "shellu" and why == "SOLUS_SHELL_USER"


def test_a_check_that_raised_is_unknown_and_never_confined(monkeypatch):
    """The gate's demonstration on 4e0eb760: with the other facts true and the
    env-file check raising, the report came back confined with the sentence
    "There is no env file on this box to read" - false, the file was there and
    the check failed. A check nobody could take is a red."""
    from stick import sandbox as sb
    # "the other facts true" includes the launcher, or a box with no
    # bubblewrap answers launcher_missing and never reaches the env check
    _launcher_ok(monkeypatch)
    monkeypatch.setattr(doctor, "_unshare_ok", lambda *a, **k: (True, ""))
    monkeypatch.setattr(sb, "probe", lambda *a, **k: (True, ""))
    monkeypatch.setattr(
        doctor, "_env_unreadable_inside",
        lambda *a, **k: ("unknown",
                         "the env file could not be checked (OSError)"))
    rep = doctor.confinement_report()
    assert rep["level"] == "fail", rep
    assert rep["confined"] is False, rep
    assert "no env file" not in rep["line"], rep["line"]
    assert "could not be checked" in rep["line"], rep["line"]


def test_absent_is_only_said_when_the_filesystem_said_so(monkeypatch):
    """Absent and unknown are different answers, and only one of them is
    established by os.path.exists()."""
    from stick import sandbox as sb
    _launcher_ok(monkeypatch)
    monkeypatch.setattr(doctor, "_unshare_ok", lambda *a, **k: (True, ""))
    monkeypatch.setattr(sb, "probe", lambda *a, **k: (True, ""))
    monkeypatch.setattr(doctor, "_env_unreadable_inside",
                        lambda *a, **k: ("absent", "there is no env file"))
    rep = doctor.confinement_report()
    assert rep["level"] == "ok" and rep["confined"] is True, rep
    assert "no env file" in rep["line"], rep["line"]


def test_a_canary_left_by_a_killed_probe_is_swept_and_a_live_one_is_not(
        tmp_path):
    """A finally never runs on SIGKILL, so the sweep is the only thing that
    removes a canary the killed probe left. The age condition is the one that
    would break a box rather than litter it: a probe running right now must
    keep its canary."""
    import time
    from stick import sandbox as sb
    stale = time.time() - 7200
    old = tmp_path / "solus-probe-outside-4242"
    old.write_text("unchanged", encoding="utf-8")
    os.utime(old, (stale, stale))
    olddir = tmp_path / "solus-sandbox-probe-1"
    olddir.mkdir()
    os.utime(olddir, (stale, stale))
    live = tmp_path / "solus-probe-outside-9999"
    live.write_text("unchanged", encoding="utf-8")
    gone = sb.sweep_leftovers(str(tmp_path), force=True)
    assert not old.exists() and not olddir.exists(), gone
    assert live.exists(), "a probe that may still be running was pulled away"
    assert len(gone) == 2, gone


def test_the_sweep_runs_once_per_process_unless_forced(tmp_path):
    from stick import sandbox as sb
    sb._SWEPT.clear()
    assert sb.sweep_leftovers(str(tmp_path)) == []
    # the second call is a no-op: it sits on the probe's own path
    stale = tmp_path / "solus-probe-outside-77"
    stale.write_text("x", encoding="utf-8")
    os.utime(stale, (1, 1))
    assert sb.sweep_leftovers(str(tmp_path)) == []
    assert stale.exists()
    assert sb.sweep_leftovers(str(tmp_path), force=True) == [str(stale)]


def test_every_probe_reason_has_words_in_the_doctor():
    """The doctor prints _REASON_WORDS.get(reason, reason), so a label with no
    entry puts a raw token in the one line he reads: "Shell commands are NOT
    confined on this machine: probe_no_proc_failed." Driven off the labels the
    probe can actually return, so the next label someone adds cannot go
    unworded."""
    import re
    from stick import sandbox

    src = open(sandbox.__file__, encoding="utf-8").read()
    labels = set(re.findall(r'"(probe_[a-z_]+)"', src))
    assert len(labels) >= 5, f"the label extraction broke, not the code: {labels}"
    missing = sorted(lab for lab in labels if lab not in doctor._REASON_WORDS)
    assert not missing, f"no words for {missing}"
    dead = sorted(k for k in doctor._REASON_WORDS
                  if k.startswith("probe_") and k not in labels)
    assert not dead, f"words for a label the probe can no longer return: {dead}"


def test_no_report_line_ever_carries_a_raw_probe_token(monkeypatch):
    """Every failure the probe can report reads as a sentence."""
    from stick import sandbox as sb
    for label in sorted(doctor._REASON_WORDS):
        if not label.startswith("probe_"):
            continue
        monkeypatch.setattr(doctor, "_unshare_ok", lambda *a, **k: (True, ""))
        monkeypatch.setattr(sb, "probe",
                            lambda *a, **k: (False, label, "", False))
        monkeypatch.setattr(doctor, "_env_unreadable_inside",
                            lambda *a, **k: ("absent", "none"))
        rep = doctor.confinement_report()
        assert label not in rep["line"], (label, rep["line"])
