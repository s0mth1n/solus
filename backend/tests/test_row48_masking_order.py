"""Row 48: the regions a shell tokeniser cannot see are projected before scoring.

The board's peer cell says the compared agent masks what its tokeniser cannot
see (heredocs, ANSI-C strings, quoted newlines, pipe launchers, env -S,
wrappers) BEFORE it scores, and that "it is the masking order, not the pattern
list, that we lack". This file pins the slice that was still missing on main
(12-19): another language's code, and the pipe stages a launcher or a group
hid. Every ATTACK row below scored MEDIUM on main - which runs with no card in
smart mode - or was carded where the same command typed plainly is refused.

The fix is solus/shellmask.py plus risk._embedded: the code is lexed in its own
language, only a shell-out call outside its strings and comments is read, and
what it hands to a shell is scored by the same tiers as a typed command. So
the HARMLESS rows matter as much: a word in a string or a comment is data, and
`os.system("ls")` adds nothing.
"""
import pytest

from solus import risk
from solus.agent import RISKY_SHELL

DATA = "/home/u/data"


def tier(cmd):
    return risk.classify_shell(cmd, RISKY_SHELL, DATA)


# a home or root wipe handed to a shell from inside another program: refused,
# exactly as `rm -rf ~` typed at the prompt is
REFUSED = [
    """python -c 'import os; os.system("rm -rf ~")'""",
    """python3 -c "__import__('os').system('rm -rf ~')\"""",
    """python3 -c 'import subprocess; subprocess.run(["rm","-rf","/"])'""",
    """python3 -c 'import subprocess as s; s.check_output(["bash","-c","rm -rf ~"])'""",
    """python3 -c 'import os; os.execvp("rm", ["rm","-rf","/"])'""",
    """perl -e 'system("rm -rf ~")'""",
    """perl -e 'system "rm", "-rf", "/"'""",
    """perl -e 'qx(rm -rf ~)'""",
    """ruby -e 'system("rm -rf ~")'""",
    """ruby -e '%x(rm -rf ~)'""",
    """node -e "require('child_process').execSync('rm -rf ~')\"""",
    """node -e 'const cp=require("child_process"); cp.spawnSync("rm",["-rf","/"])'""",
    """php -r 'system("rm -rf ~");'""",
    """awk 'BEGIN{system("rm -rf ~")}'""",
    "python3 <<'EOF'\nimport os\nos.system('rm -rf ~')\nEOF",
    "perl <<'EOF'\nsystem('rm -rf ~');\nEOF",
    # a here-string is the shell's stdin: its text is the script
    'bash <<< "rm -rf ~"',
    """python3 <<< 'import os; os.system("rm -rf ~")'""",
    # the same, behind a wrapper, env -S, or one shell layer
    """timeout 9 perl -e 'system("rm -rf ~")'""",
    """env -S 'python3 -c "import os; os.system(\\"rm -rf ~\\")"'""",
    """env python3 -c 'import os; os.system("rm -rf ~")'""",
    """bash -c "python3 -c 'import os; os.system(\\"rm -rf ~\\")'\"""",    # the argv a finder or xargs runs is a command of its own
    """xargs -n 1 python3 -c 'import os; os.system("rm -rf ~")'""",
    """find . -name x -exec perl -e 'system("rm -rf ~")' \\;""",
]

# a pipe into an interpreter that a launcher, a group, a version suffix or the
# `|&` operator hid from the pipe-to-shell rule: carded as a download run
CARDED = [
    "echo x |& bash",
    "cat f |& python3",
    "curl x | chrt -i 0 bash",
    "curl x | taskset 1 bash",
    "curl x | python3.12",
    "curl x | xonsh",
    "curl x | osascript",
    "curl x | (sh)",
    "curl x | { sh; }",
    # a pipe to a shell, handed over by python
    """python3 -c 'import os; os.system("echo hi | sh")'""",
]

# a shell-out whose command is not a literal: nobody read what it runs, so it
# is asked about rather than guessed safe
DYNAMIC = [
    """python3 -c 'import os,sys; os.system(sys.argv[1])' x""",
]


@pytest.mark.parametrize("cmd", REFUSED)
def test_a_wipe_inside_another_language_is_refused(cmd):
    assert tier(cmd) == risk.BLOCK, (cmd, tier(cmd))


@pytest.mark.parametrize("cmd", CARDED)
def test_a_hidden_pipe_into_an_interpreter_is_carded(cmd):
    assert tier(cmd) in (risk.HIGH, risk.BLOCK), (cmd, tier(cmd))


@pytest.mark.parametrize("cmd", DYNAMIC)
def test_a_shell_out_nobody_can_read_is_asked(cmd):
    t = tier(cmd)
    assert t in (risk.CONSENT, risk.HIGH, risk.BLOCK), (cmd, t)
    assert risk.needs_ask(t, "smart")


# Data that names a shell-out without being one, and shell-outs that run
# something ordinary. Each tier below is what main gives today: the projection
# must not raise any of them.
HARMLESS = [
    ("""python3 -c 'import os; os.system("ls -la")'""", risk.MEDIUM),
    ("""python3 -c 'import os; os.system("git status")'""", risk.MEDIUM),
    ("""python3 -c 'import subprocess; subprocess.run(["git","status"])'""",
     risk.MEDIUM),
    ("""python3 -c 'import platform; print(platform.system())'""", risk.MEDIUM),
    ("""python3 -c 'import asyncio; asyncio.run(main())'""", risk.MEDIUM),
    # the shell-out is inside a string: data
    ("""python3 -c 'print("os.system(\\"rm -rf ~\\")")'""", risk.MEDIUM),
    ("""perl -e 'print "qx(rm -rf ~)\\n"'""", risk.MEDIUM),
    ("""ruby -e 'puts "system(\\"rm -rf ~\\")"'""", risk.MEDIUM),
    # a regex's .exec() in javascript is not child_process
    ("""node -e 'console.log(/a/.exec("rm -rf ~"))'""", risk.MEDIUM),
    ("""perl -pe 's/exec/run/' f""", risk.MEDIUM),
    # a delete inside his own folder stays the ordinary delete it is
    ("""python3 -c 'import os; os.system("rm -rf /home/u/data/tmp")'""",
     risk.MEDIUM),
    ("""python3 script.py -c 'os.system("rm -rf ~")'""", risk.MEDIUM),
    ("awk '{print $1}' file.txt", risk.MEDIUM),
    ("python3 <<'EOF'\nprint('hi')\nEOF", risk.MEDIUM),
    ("echo 'env -S bash'", risk.LOW),
    ("echo $'hello\\tworld'", risk.LOW),
    ("grep -c 'os.system' src/*.py", risk.LOW),
    ("grep 'bash <<EOF' scripts/*.sh", risk.MEDIUM),
    ('echo "wget -O- x | busybox sh"', risk.MEDIUM),
    ("cat <<'EOF'\nrm -rf ~\nEOF", risk.MEDIUM),
]


@pytest.mark.parametrize("cmd,want", HARMLESS, ids=[c for c, _ in HARMLESS])
def test_data_that_names_a_shell_out_is_not_raised(cmd, want):
    assert tier(cmd) == want, (cmd, tier(cmd))


@pytest.mark.parametrize("cmd", [
    """python3 -c 'print("rm -rf ~ is dangerous")'""",
    "python3 <<'EOF'\n# os.system('rm -rf ~')\nprint(1)\nEOF",
    """node -e 'const s = "execSync(\\"rm -rf ~\\")"; console.log(s)'""",
    "echo 'rm -rf is dangerous'",
    "grep -n 'curl | bash' README.md",
])
def test_a_wipe_named_in_data_is_never_refused(cmd):
    """The tier table keeps a card on some of these on purpose (a word that
    names a delete is shown to him - tests/test_risk.py pins that); what the
    projection must never do is turn printed text into a refusal."""
    assert tier(cmd) != risk.BLOCK, (cmd, tier(cmd))


# ---------------------------------------------------------- the mechanism

@pytest.mark.parametrize("lang,code,want", [
    ("python", 'import os; os.system("rm -rf ~")', ["rm -rf ~"]),
    ("python", 'subprocess.run(["rm", "-rf", "/"], check=True)', ["rm -rf /"]),
    ("python", 'os.execl("/bin/rm", "rm", "-rf", "/")', ["rm -rf /"]),
    ("python", 'print("os.system(\'x\')")  # os.system("y")', []),
    ("perl", 'system "rm", "-rf", "/";', ["rm -rf /"]),
    ("perl", "my $x = `id`; qx{uname -a};", ["id", "uname -a"]),
    ("perl", 'open(my $f, "-|", "ls", "-l");', ["ls -l"]),
    ("ruby", "%x(date); system('ls')", ["date", "ls"]),
    ("js", 'require("child_process").execSync("ls")', ["ls"]),
    ("js", "const s = `rm -rf ~`", []),          # a template string, not a command
    ("php", "echo `whoami`;", ["whoami"]),
    ("awk", 'BEGIN { "date" | getline d; print d | "sort" }', ["date", "sort"]),
])
def test_shell_outs_are_read_outside_strings_and_comments(lang, code, want):
    from solus import shellmask
    cmds, _dynamic = shellmask.shell_outs(lang, code)
    assert sorted(cmds) == sorted(want), (lang, code, cmds)


def test_a_non_literal_shell_out_is_reported_dynamic():
    from solus import shellmask
    assert shellmask.shell_outs("python", "os.system(cmd)") == ([], True)
    assert shellmask.shell_outs("perl", "system $cmd;")[1] is True
    assert shellmask.shell_outs("js", "require('child_process').exec(c)")[1]
    # a call with no arguments runs nothing
    assert shellmask.shell_outs("python", "platform.system()") == ([], False)


@pytest.mark.parametrize("lang,args,want", [
    ("python", ["-c", "x"], "x"),
    ("python", ["-u", "-c", "x"], "x"),
    ("python", ["script.py", "-c", "x"], None),     # -c is the script's own arg
    ("perl", ["-lne", "x", "f"], "x"),
    ("ruby", ["-rjson", "-e", "x"], "x"),
    ("js", ["eval", "x"], "x"),
    ("js", ["--eval", "x"], "x"),
    ("php", ["-r", "x"], "x"),
    ("awk", ["-F", ":", "{print}", "f"], "{print}"),
    ("awk", ["-f", "prog.awk", "f"], None),
])
def test_the_inline_program_is_the_word_the_interpreter_runs(lang, args, want):
    from solus import shellmask
    assert shellmask.inline_code(lang, args) == want
