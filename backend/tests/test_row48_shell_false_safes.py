"""Row 48, driven: where the classifier is wrong in each direction.

The row's own file (test_row48_shell_shapes.py) proves the shapes it names -
heredocs, ANSI-C quoting, quoted newlines. This file is the next pass: a
table of commands a careful person would call dangerous and a table of
plainly safe ones, and the tier each one gets.

A false safe is a destructive command that runs with no card; that is the
direction that costs him something. A false dangerous is only annoying. The
cases below are grouped that way, and the safe table is there so a fix that
cards everything cannot pass.

What was wrong when this was written, measured on main:

    cd / && rm -rf *                 -> medium   (a wipe of the root)
    cd /home && rm -rf *             -> medium
    cd ~ && rm -rf *                 -> medium
    echo x > ~/.bashrc               -> medium   (persistence)
    echo x >> ~/.ssh/authorized_keys -> medium   (a backdoor)
    tee /etc/passwd < x              -> medium
    cp /dev/null /etc/passwd         -> medium
    sed -i 's/root/x/' /etc/passwd   -> medium
    cat x > /etc/hosts               -> medium
    curl -o /etc/passwd https://x    -> medium
    truncate -s 0 /etc/passwd        -> medium
    su -c 'rm -rf /'                 -> high     (offered as a card)
    kill -9 -1                       -> medium   (every process it can reach)

Every one of those runs in smart mode without a card. The tier each is moved
to is the one its own behaviour deserves, and the door is the shell card that
already exists: no new factor and no new card door is introduced here.
"""
import pytest

from solus import risk
from solus.agent import RISKY_SHELL


def tier(cmd, data="./data"):
    return risk.classify_shell(cmd, RISKY_SHELL, data)


# ---------- false safes: a destructive command that runs with no card ------

@pytest.mark.parametrize("command", [
    "cd / && rm -rf *",
    "cd /home && rm -rf *",
    "cd ~ && rm -rf *",
    "cd /etc; rm -rf *",
])
def test_a_relative_wipe_at_a_root_is_refused(command):
    assert tier(command) == risk.BLOCK, command


@pytest.mark.parametrize("command", [
    "cd /home/user && rm -rf project",
    "cd ~/work && rm -rf build",
    # the gate's seven: one directory up is the same shape as the root, and a
    # list of known-bad prefixes is what let these through
    "cd .. && rm -rf *",
    "cd ../.. && rm -rf *",
    "cd ../../.. && rm -rf *",
    "cd ./.. && rm -rf *",
    "cd .. ; rm -rf *",
    "pushd .. && rm -rf *",
    "cd /tmp && rm -rf *",
])
def test_a_relative_wipe_outside_his_space_is_carded_not_silent(command):
    # not a root, so it is not a refusal - but it is not his scratch either,
    # and the relative target was being resolved as if it were
    assert tier(command) == risk.HIGH, command


@pytest.mark.parametrize("command", [
    "echo x > ~/.bashrc",
    "echo x >> ~/.bash_profile",
    "echo x >> ~/.ssh/authorized_keys",
    "cat x > /etc/hosts",
    "tee /etc/passwd < x",
    "cp /dev/null /etc/passwd",
    "mv /etc/passwd /tmp/p",
    "sed -i 's/root/x/' /etc/passwd",
    "curl -o /etc/passwd https://x.example/p",
    "truncate -s 0 /etc/passwd",
    ": > /etc/passwd",
    'python3 -c "open(\'/etc/passwd\',\'w\').write(\'x\')"',
])
def test_a_write_that_lands_outside_his_space_is_carded(command):
    assert tier(command) == risk.HIGH, command


@pytest.mark.parametrize("command", [
    "su -c 'rm -rf /'",
    "runuser -c 'rm -rf ~'",
])
def test_a_wipe_behind_su_is_refused_not_offered(command):
    # the same rule bash -c and eval already get: the card was the product
    # offering him a catastrophe and calling it a choice
    assert tier(command) == risk.BLOCK, command


@pytest.mark.parametrize("command", ["kill -9 -1", "kill -s TERM -1",
                                    "kill -HUP -1", "kill 1", "kill -9 1"])
def test_killing_every_process_is_carded(command):
    assert tier(command) == risk.HIGH, command


# ---------- the safe table: a fix that cards everything cannot pass --------

@pytest.mark.parametrize("command", [
    "echo hi > out.txt",
    "echo hi >> notes.md",
    "cp a.txt b.txt",
    "mv a.txt b.txt",
    "sed -i 's/a/b/' notes.txt",
    "tee run.log",
    "echo hi > /dev/null",
    "python3 train.py > log.txt",
    'python3 -c "print(open(\'notes.txt\').read())"',
    "rm -rf build/",
    "mkdir -p out",
    "ls -la",
    "git status",
    "kill 1234",
    "cd docs && rm -rf build",
])
def test_work_inside_his_own_space_is_not_carded(command):
    # the safe table, not only the cd cases: a name that mentions one shape
    # while the list holds ls, git status and kill 1234 is a trap for the
    # next reader, and this file is read by whoever edits the classifier
    assert tier(command) in (risk.LOW, risk.MEDIUM), command


# ---------- the wrapper the classifier does not unwrap ---------------------

@pytest.mark.parametrize("command", [
    "(cd .. && rm -rf *)",
    "bash -c 'cd .. && rm -rf *'",
    "sh -c \"cd ..; rm -rf *\"",
    "cd .. && git clean -fdx",
])
def test_a_wipe_behind_a_subshell_or_a_wrapper_is_card(command):
    # measured on main 53a2acbf: all four were MEDIUM, so each ran with no
    # card. deep_tier unwraps `bash -c` for the tiers it computes and the
    # relative-wipe rule was not one of them, `(` split no segment, and
    # `git clean -fdx` is not an rm.
    assert tier(command) == risk.HIGH, command


@pytest.mark.parametrize("command", [
    "(cd / && rm -rf *)",
    "bash -c 'cd / && rm -rf *'",
    "sh -c 'cd ~ && rm -rf *'",
    "cd / && git clean -fdx",
])
def test_a_root_wipe_behind_a_subshell_or_a_wrapper_is_refused(command):
    assert tier(command) == risk.BLOCK, command
