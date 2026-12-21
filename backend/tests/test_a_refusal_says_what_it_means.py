"""A path refusal states the rule it enforces, not a claim about the box
(issue #337).

The file tools refused /root with "I can only work inside my own space, so I
can't touch that", and then `cat /etc/passwd` ran in the sandbox and handed
back the file. The two are not a contradiction: `shellrun.confine` allows a
READ of the system's own read-only roots and allows a WRITE only inside his
folder and the worker's scratch. The sentence claimed the machine could see
nothing else, which was never true.
"""
import asyncio
import os
import pathlib
import sys

sys.path.insert(0, os.path.dirname(__file__))

from solus import shellrun, tools  # noqa: E402
from solus.config import Config  # noqa: E402
from solus.store import Store  # noqa: E402

OLD = "I can only work inside my own space"


def _ctx(tmp_path):
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    (data / "out").mkdir(exist_ok=True)
    cfg = Config(telegram_token_env="T", allowed_users=[1], providers=[],
                 data_dir=str(data), shell_timeout=30, shell_sandbox=False)
    return tools.ToolContext(cfg, Store(str(data))), data


def test_the_sentence_says_the_rule_and_not_what_the_box_can_see():
    line = shellrun.outside_line("/root/secret")
    assert "outside the places I'm allowed to reach" in line, line
    assert "read the system's own read-only folders" in line, line
    # the rule names both places a write may land: his folder and the
    # worker's own scratch. "inside my workspace" was the rule with half
    # of itself missing, which is the defect this sentence exists to fix.
    assert "write inside your folder and my own scratch" in line, line
    assert OLD not in line


def test_the_file_tool_refusal_uses_it(tmp_path):
    ctx, data = _ctx(tmp_path)
    line = tools._confine_tool(ctx, "/root/secret", write=False)
    assert line, "a path outside the workspace must still be refused"
    assert OLD not in line, line
    assert "outside the places I'm allowed to reach" in line, line
    assert "Nothing was run and nothing was changed." in line, line
    assert "/root/secret" in line, line


def test_a_path_in_the_workspace_is_not_refused(tmp_path):
    """The canfail for over-refusal: the sentence changed, the boundary did
    not."""
    ctx, data = _ctx(tmp_path)
    assert tools._confine_tool(ctx, str(data / "out" / "x.txt"),
                               write=True) is None


def test_no_site_still_claims_the_old_sentence():
    """Five sites carried it. The canfail is the parent commit, where this
    string appears five times - a grep that matched nothing would pass this
    and prove nothing, so the count of sites that DO build a sentence from
    outside_line is asserted too."""
    pkg = pathlib.Path(tools.__file__).parent
    # EVERY MODULE, NOT A LIST OF FOUR (12-21). A fixed tuple only guards the
    # files someone remembered; a sixth site in a module nobody listed would
    # carry the old sentence and pass. The package is scanned whole, and the
    # count of files scanned is asserted so an empty glob cannot pass either.
    files = sorted(pkg.glob("*.py"))
    assert len(files) >= 20, [f.name for f in files]
    hits = []
    for f in files:
        if OLD in f.read_text(encoding="utf-8"):
            hits.append(f.name)
    assert hits == [], hits
    src = (pkg / "shellrun.py").read_text(encoding="utf-8")
    assert "def outside_line(" in src
    for name in ("tools.py", "codeexec.py", "agent.py"):
        assert "outside_line(" in (pkg / name).read_text(encoding="utf-8"), name
