"""The deploy's soak is still 120 seconds, and it is still the deploy's.

main 12-17: the two duration-bound rehearsals now pass SOLUS_SOAK_SECONDS=5 so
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
             if l.strip().startswith('soak="${SOLUS_SOAK_SECONDS')]
    assert len(lines) == 1, lines
    return lines[0]


def test_the_deploy_soak_defaults_to_120_seconds():
    line = _assignment()
    env = dict(os.environ)
    env.pop("SOLUS_SOAK_SECONDS", None)
    out = subprocess.run(["bash", "-c", f"{line}\nprintf %s \"$soak\""],
                         capture_output=True, text=True, env=env)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "120", out.stdout


def test_the_deploy_soak_can_be_set_and_is_read_from_the_environment():
    line = _assignment()
    env = dict(os.environ, SOLUS_SOAK_SECONDS="7")
    out = subprocess.run(["bash", "-c", f"{line}\nprintf %s \"$soak\""],
                         capture_output=True, text=True, env=env)
    assert out.stdout.strip() == "7", out.stdout


def test_the_soak_has_one_default_and_the_rehearsal_says_what_it_pays():
    """THE REHEARSAL HALF OF THIS IS A SOURCE CHECK, and here is why.

    The two rehearsal runners build their child environment inline, inside
    functions that install five or six times and take minutes; there is no
    function to call that returns the environment without also running the
    rehearsal. So this half reads the source: the runners take soak=5, they
    pass SOLUS_SOAK_SECONDS through, and the transcript carries the sentence
    that says a deploy waits the longer number. A comment could satisfy that,
    which is the weakness - the behavioural half is the slow test
    (test_the_deploy_still_answers_after_the_real_soak) and the deploy half
    above, which run install.sh's own line rather than reading it. When the
    environment block is factored out of the runners, this half should be
    driven instead of read.
    """
    src = open(INSTALL, encoding="utf-8").read()
    assert src.count("SOLUS_SOAK_SECONDS:-") == 1, "a second default appeared"
    # a rehearsal may pay less, and it has to say so in the transcript
    from solus import rehearsal
    import inspect
    for fn in (rehearsal.run_rollback_rehearsal, rehearsal.run_upgrade_rehearsal):
        sig = inspect.signature(fn)
        assert sig.parameters["soak"].default == 5, fn.__name__
    text = inspect.getsource(rehearsal)
    assert "a deploy waits" in text
    assert '"SOLUS_SOAK_SECONDS": str(soak)' in text
