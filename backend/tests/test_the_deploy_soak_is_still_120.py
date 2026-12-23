"""The deploy's soak is still 120 seconds, and it is still the deploy's.

main 12-17: the two duration-bound rehearsals now pass STICK_SOAK_SECONDS=5 so
they can run at all, and the thing they stopped paying has to be held by
something or the next tidy-up lowers it for everybody. So this pins the real
number where it lives - install.sh - by running the line that reads it rather
than by searching for the string, and it pins that no second default crept in.
"""
import os
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
INSTALL = os.path.join(REPO, "deploy", "install.sh")


def _assignment() -> str:
    src = open(INSTALL, encoding="utf-8").read()
    lines = [l.strip() for l in src.splitlines()
             if l.strip().startswith('soak="${STICK_SOAK_SECONDS')]
    assert len(lines) == 1, lines
    return lines[0]


def test_the_deploy_soak_defaults_to_120_seconds():
    line = _assignment()
    env = dict(os.environ)
    env.pop("STICK_SOAK_SECONDS", None)
    out = subprocess.run(["bash", "-c", f"{line}\nprintf %s \"$soak\""],
                         capture_output=True, text=True, env=env)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "120", out.stdout


def test_the_deploy_soak_can_be_set_and_is_read_from_the_environment():
    line = _assignment()
    env = dict(os.environ, STICK_SOAK_SECONDS="7")
    out = subprocess.run(["bash", "-c", f"{line}\nprintf %s \"$soak\""],
                         capture_output=True, text=True, env=env)
    assert out.stdout.strip() == "7", out.stdout


def test_the_soak_has_one_default_and_the_rehearsal_says_what_it_pays():
    """THE REHEARSAL HALF OF THIS IS A SOURCE CHECK, and here is why.

    The two rehearsal runners build their child environment inline, inside
    functions that install five or six times and take minutes; there is no
    function to call that returns the environment without also running the
    rehearsal. So this half reads the source: the runners take soak=5, they
    pass STICK_SOAK_SECONDS through, and the transcript carries the sentence
    that says a deploy waits the longer number. A comment could satisfy that,
    which is the weakness - the behavioural half is the slow test
    (test_the_deploy_still_answers_after_the_real_soak) and the deploy half
    above, which run install.sh's own line rather than reading it. When the
    environment block is factored out of the runners, this half should be
    driven instead of read.
    """
    src = open(INSTALL, encoding="utf-8").read()
    assert src.count("STICK_SOAK_SECONDS:-") == 1, "a second default appeared"
    # a rehearsal may pay less, and it has to say so in the transcript
    from stick import rehearsal
    import inspect
    for fn in (rehearsal.run_rollback_rehearsal, rehearsal.run_upgrade_rehearsal):
        sig = inspect.signature(fn)
        assert sig.parameters["soak"].default == 5, fn.__name__
    text = inspect.getsource(rehearsal)
    assert "a deploy waits" in text
    assert '"STICK_SOAK_SECONDS": str(soak)' in text


def test_the_soak_verdict_reads_the_installs_own_words():
    """A liveness failure reported as itself, not as a failed upgrade.

    install.sh's soak_check returns 1 from two places, both about liveness after
    the soak. The rehearsal used to read that exit code as "the upgrade
    finished", so a dead agent at 120s was reported as a broken upgrade while
    every later check read a tree the upgrade had updated correctly (main
    12-17). These are the three lines the install can print, and the verdict
    the rehearsal now takes from them."""
    from stick.rehearsal import _soak_verdict

    ok, line = _soak_verdict("install: it is gone 120s after it started (pid 12).")
    assert ok is False and "it is gone 120s" in line, (ok, line)

    ok, line = _soak_verdict("install: it answered at boot and not 120s later "
                             "(health deadline 60s), so it has wedged.")
    assert ok is False and "has wedged" in line, (ok, line)

    ok, line = _soak_verdict("  still answering 5s after it started")
    assert ok is True and line.startswith("still answering"), (ok, line)

    ok, line = _soak_verdict("nothing about a soak here")
    assert ok is None and "no post-soak line" in line, (ok, line)


def test_a_missing_config_is_a_failed_check_not_a_traceback(tmp_path):
    """A rehearsal of a broken install has to say why, not raise.

    gate 3 drove this: _stub_config was called unguarded right after the
    old-revision install check, so a failed install ended the rehearsal in
    FileNotFoundError instead of a line naming the missing config (12-17).
    """
    import pytest as _pytest
    from stick.rehearsal import _NoConfig, _stub_config

    missing = tmp_path / "etc" / "config.yaml"
    with _pytest.raises(_NoConfig) as exc:
        _stub_config(str(missing), str(tmp_path / "out.yaml"), "http://stub")
    assert str(missing) in str(exc.value), exc.value


def test_every_install_site_keeps_the_installs_output():
    """All six, counted as CALLS, not as text.

    The first version counted the string "_install_tail(rep, out)" in the
    source, and gate 3 broke it by replacing a real call with a comment that
    still contained the string: 6 passed with a site that had no tail. A
    comment does not parse as a call, so this counts ast.Call nodes - the
    _install_tail calls against the install.sh _run sites, found the same way.
    """
    import ast
    import inspect
    from stick import rehearsal

    tree = ast.parse(inspect.getsource(rehearsal))

    def _is_attr(node, name):
        return (isinstance(node, ast.Attribute) and node.attr == name)

    tails = 0
    installs = 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        if isinstance(fn, ast.Name) and fn.id == "_install_tail":
            tails += 1
        elif isinstance(fn, ast.Name) and fn.id == "_run":
            # an install site is a _run whose argv names deploy/install.sh
            for arg in node.args:
                if not isinstance(arg, ast.List):
                    continue
                names = [n.value for el in arg.elts for n in ast.walk(el)
                         if isinstance(n, ast.Constant)
                         and isinstance(n.value, str)]
                # an old build's own installer, run before the move to Stick,
                # is an install site too
                old = any(isinstance(n, ast.Call)
                          and isinstance(n.func, ast.Name)
                          and n.func.id == "_installer_for"
                          for el in arg.elts for n in ast.walk(el))
                if old or any(n.endswith("install.sh") for n in names):
                    installs += 1
    assert installs == 6, installs
    assert tails == installs, f"{tails} tails for {installs} installs"


def test_a_skipped_soak_is_not_judged_and_every_consumer_guards():
    """STICK_SOAK_SECONDS=0 skips the soak, so there is nothing to judge.

    install.sh prints "soak skipped (STICK_SOAK_SECONDS=0)" and returns 0
    without waiting, and none of the three liveness lines appears. Two callers
    skipped the check on None and two asserted `_soak_ok is True`, so the same
    install would have been judged differently on different paths.

    This counts CONSUMERS, not guards. The first version counted `if _soak_ok
    is not None` nodes and checked that the literal "_soak_ok is True" was
    absent, so gate 7 added `rep.check("probe", bool(_soak_ok), _soak_line)`
    and the test passed - the guarantee was "these five guards still exist",
    not "every consumer guards". Now every rep.check that mentions _soak_ok
    has to sit inside one of those Ifs, whatever shape it takes.
    """
    import ast
    import inspect
    from stick import rehearsal

    ok, line = rehearsal._soak_verdict(
        "  soak skipped (STICK_SOAK_SECONDS=0)\ninstall: done")
    assert ok is None, (ok, line)
    assert "soak skipped" in line, line

    tree = ast.parse(inspect.getsource(rehearsal))
    parent = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parent[child] = node

    def _mentions(node, name):
        return any(isinstance(n, ast.Name) and n.id == name
                   for n in ast.walk(node))

    def _guarded_by_soak(call):
        cur = parent.get(call)
        while cur is not None:
            if isinstance(cur, ast.If) and isinstance(cur.test, ast.Compare):
                left = cur.test.left
                if (isinstance(left, ast.Name) and left.id == "_soak_ok"
                        and any(isinstance(o, ast.IsNot)
                                for o in cur.test.ops)):
                    return True
            cur = parent.get(cur)
        return False

    consumers = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        if not (isinstance(fn, ast.Attribute) and fn.attr == "check"):
            continue
        if _mentions(node, "_soak_ok"):
            consumers.append(node)
    assert consumers, "no consumer found: the counter is looking at nothing"
    unguarded = [n.lineno for n in consumers if not _guarded_by_soak(n)]
    assert not unguarded, (
        f"{len(unguarded)} rep.check consumer(s) of _soak_ok are not inside an "
        f"`if _soak_ok is not None:` guard, at lines {unguarded}")
