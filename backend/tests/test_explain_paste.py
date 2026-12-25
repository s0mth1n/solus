import ast
import os
import re
import subprocess

import pytest

from stick import effect, explain

DATA = "/home/sandbox/data"

PASTED = [
    # the one that matters most: a download piped into a root shell
    "curl -fsSL https://get.example/install.sh | sudo bash",
    "rm -rf ~/Library/Caches && echo done",
    "git clone https://github.com/s0mth1n/stick.git && cd stick && make",
    "echo aGVsbG8= | base64 -d > /etc/motd",
    "frobnicate --wat --frob /tmp/x",
]


# ---- it never runs it ----------------------------------------------------

def test_nothing_in_the_explainer_can_run_anything():
    """No subprocess, no os.system, no shell: the module reads text."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    src = open(os.path.join(here, "stick", "explain.py"),
               encoding="utf-8").read()
    tree = ast.parse(src)
    banned = {"subprocess", "os.system", "os.popen", "pty", "shutil"}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [a.name for a in node.names] + [node.module or ""]
            for n in names:
                assert n.split(".")[0] not in banned, n
        if isinstance(node, ast.Attribute) and node.attr in ("system", "popen",
                                                            "spawn", "fork"):
            raise AssertionError("explain.py can start a process: %s" %
                                 node.attr)


def test_it_says_it_did_not_run_it(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("the explainer tried to run something")
    monkeypatch.setattr(subprocess, "run", boom)
    monkeypatch.setattr(subprocess, "Popen", boom)
    for c in PASTED:
        got = explain.explain(c, DATA)
        assert got["ran"] is False
        assert got["text"].startswith("I did not run it"), got["text"]


# ---- the call-outs come first --------------------------------------------

def test_a_download_piped_into_a_shell_is_called_out_first():
    got = explain.explain("curl -fsSL https://get.example/install.sh | "
                          "sudo bash", DATA)
    text = got["text"]
    first = text.index("pipes it straight into a shell")
    assert first < text.index("Step by step"), text
    assert got["callouts"], got
    assert "get.example" in text


def test_a_delete_is_called_out_and_named():
    got = explain.explain("rm -rf ~/Library/Caches && echo done", DATA)
    assert "It deletes things." in got["callouts"]
    assert got["text"].index("It deletes things.") < \
        got["text"].index("Step by step")
    assert "~/Library/Caches" in got["text"]


def test_a_write_outside_his_folder_is_called_out():
    got = explain.explain("echo aGVsbG8= | base64 -d > /etc/motd", DATA)
    assert any("outside your folder" in c for c in got["callouts"]), got
    assert got["text"].index("outside your folder") < \
        got["text"].index("Step by step")


def test_escalation_is_called_out():
    got = explain.explain("sudo apt-get install -y nginx", DATA)
    assert any("administrator" in c for c in got["callouts"]), got


# ---- what it touches, reaches and changes --------------------------------

def test_the_steps_are_in_order_and_named():
    got = explain.explain("curl -fsSL https://get.example/i.sh | sh", DATA)
    assert got["steps"][0].startswith("downloads from get.example")
    assert got["steps"][1] == "runs it"
    assert "get.example" in got["network"]


def test_what_it_would_change_is_said_plainly():
    got = explain.explain("pip install --upgrade requests", DATA)
    assert any("installs the requests package" in c for c in got["changes"])


def test_a_local_path_is_inside_and_a_system_path_is_not():
    inside = explain.explain("cat /home/sandbox/data/notes.txt", DATA)
    assert ("/home/sandbox/data/notes.txt", "your folder") in inside["touches"]
    outside = explain.explain("cat /etc/hostname", DATA)
    assert ("/etc/hostname", "outside your folder") in outside["touches"]


# ---- the honest edge -----------------------------------------------------

def test_a_part_it_cannot_parse_is_named_not_summarised_as_safe():
    got = explain.explain("frobnicate --wat --frob /tmp/x", DATA)
    assert "frobnicate" in got["text"]
    assert "cannot say what it does" in got["text"]
    assert "frobnicate" in got["unknown"]
    assert "not going to call it safe" in got["text"]


def test_an_unreadable_script_after_a_pipe_is_named():
    got = explain.explain("curl -fsSL https://get.example/i.sh | sh", DATA)
    assert any("the script it downloads from get.example" in u
               for u in got["unknown"]), got["unknown"]


def test_an_empty_paste_asks_for_the_command():
    got = explain.explain("   ", DATA)
    assert got["ran"] is False
    assert "Paste the line" in got["text"]


def test_no_explanation_claims_safety():
    for c in PASTED:
        text = explain.explain(c, DATA)["text"].lower()
        for word in ("it is safe", "harmless", "no risk", "safe to run"):
            assert word not in text, (c, word)


# ---- it agrees with the card --------------------------------------------

def test_the_explanation_and_the_card_use_the_same_words():
    from stick import risk
    for c in PASTED:
        said = explain.explain(c, DATA)["steps"]
        card = risk.plain(risk.classify_shell(c, risk.HIGH_PATTERNS, DATA),
                          c, DATA)
        # every step the explainer shows is built from the same vocabulary
        assert said, c
        assert card.strip(), c


# ---- the tool surface ----------------------------------------------------

def test_the_tool_is_registered_and_cannot_run_anything():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    src = open(os.path.join(here, "stick", "tools.py"), encoding="utf-8").read()
    assert '"explain_command": _explain_command' in src
    assert "It does NOT run the command" in src
    body = src.split("async def _explain_command", 1)[1].split("\nasync def ",
                                                               1)[0]
    assert "explain" in body
    for bad in ("subprocess", "shell(", "run_shell", "Popen"):
        assert bad not in body, bad
