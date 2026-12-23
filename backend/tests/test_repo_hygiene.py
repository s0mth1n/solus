import os

import pytest

from stick import hygiene


def _tree(tmp_path, files: dict) -> str:
    root = str(tmp_path / "repo")
    for name, text in files.items():
        p = os.path.join(root, name)
        os.makedirs(os.path.dirname(p) or root, exist_ok=True)
        with open(p, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
    return root


def _classes(got):
    return [f["class"] for f in got["findings"]]


DEAD = '''def used():
    return 1


def never_anywhere():
    return 2


def main():
    return used()
'''


# ---- each kind is found --------------------------------------------------

def test_a_function_nothing_calls_is_found(tmp_path):
    root = _tree(tmp_path, {"a.py": DEAD})
    got = hygiene.sweep(root)
    hits = [f for f in got["findings"] if f["class"] == "never called"]
    assert [f["name"] for f in hits] == ["never_anywhere"]
    assert hits[0]["line"] == 5
    assert "nothing pays him back" in hits[0]["cost"]


def test_a_helper_duplicated_in_two_files_is_found(tmp_path):
    same = "def _norm(text):\n    return text.strip()\n"
    root = _tree(tmp_path, {"a.py": same + "\n\ndef f():\n    return _norm('x')\n",
                            "b.py": same + "\n\ndef g():\n    return _norm('y')\n"})
    got = hygiene.sweep(root)
    hits = [f for f in got["findings"] if f["class"] == "defined twice"]
    assert hits
    assert "_norm is the same function in a.py, b.py" in hits[0]["cost"]


def test_two_functions_with_the_same_name_but_different_bodies_are_not_dupes(
        tmp_path):
    root = _tree(tmp_path, {"a.py": "def main():\n    return 1\n",
                            "b.py": "def main():\n    return 2\n"})
    got = hygiene.sweep(root)
    assert "defined twice" not in _classes(got)


def test_a_test_that_cannot_fail_is_found(tmp_path):
    root = _tree(tmp_path, {"tests/test_x.py": "def test_nothing():\n    pass\n"})
    got = hygiene.sweep(root)
    assert "test cannot fail" in _classes(got)


def test_a_silent_handler_is_found(tmp_path):
    root = _tree(tmp_path, {"a.py":
                            "def f(fn):\n    try:\n        return fn()\n"
                            "    except Exception:\n        pass\n"})
    assert "swallowed exception" in _classes(hygiene.sweep(root))


def test_a_todo_that_names_a_decision_is_found(tmp_path):
    root = _tree(tmp_path, {"a.py": "def f():\n    return 1\n\n"
                                    "# TODO: decide whether this should retry\n"})
    got = hygiene.sweep(root)
    hits = [f for f in got["findings"] if f["class"] == "unrecorded decision"]
    assert hits
    assert hits[0]["line"] == 4
    assert "nobody wrote down" in hits[0]["cost"]


# ---- what it refuses to judge, and that it says so ----------------------

def test_a_function_referenced_by_name_in_a_string_is_not_dead(tmp_path):
    root = _tree(tmp_path, {"a.py": DEAD + '\n\nNAMES = ["never_anywhere"]\n'})
    assert "never called" not in _classes(hygiene.sweep(root))


def test_a_function_reached_by_getattr_is_not_dead(tmp_path):
    root = _tree(tmp_path, {"a.py": DEAD +
                            '\n\nhandler = getattr(x, "never_anywhere")\n'})
    assert "never called" not in _classes(hygiene.sweep(root))


def test_an_exported_function_is_not_dead(tmp_path):
    root = _tree(tmp_path, {"pkg/__init__.py": 'from .a import never_anywhere\n',
                            "pkg/a.py": DEAD})
    assert "never called" not in _classes(hygiene.sweep(root))


def test_a_decorated_function_is_not_dead(tmp_path):
    root = _tree(tmp_path, {"a.py": "@app.route('/x')\n"
                                    "def never_anywhere():\n    return 2\n"})
    assert "never called" not in _classes(hygiene.sweep(root))


def test_a_method_is_not_judged_dead(tmp_path):
    root = _tree(tmp_path, {"a.py":
                            "class A:\n    def handle_data(self, x):\n"
                            "        return x\n"})
    assert "never called" not in _classes(hygiene.sweep(root))


def test_the_report_says_what_it_did_not_judge(tmp_path):
    root = _tree(tmp_path, {"a.py": DEAD +
                            '\n\nNAMES = ["never_anywhere"]\n'})
    got = hygiene.sweep(root)
    assert got["skipped"].get("string")
    assert "only referenced by name in a string" in got["text"]


# ---- ranked, and honest about the size ----------------------------------

def test_findings_are_ranked_worst_first(tmp_path):
    root = _tree(tmp_path, {
        "a.py": "def f(fn):\n    try:\n        return fn()\n"
                "    except Exception:\n        pass\n",
        "b.py": "# TODO: decide\n",
        "c.py": DEAD,
    })
    got = hygiene.sweep(root)
    order = {"high": 0, "medium": 1, "low": 2}
    sevs = [f["severity"] for f in got["findings"]]
    assert sevs == sorted(sevs, key=lambda s: order[s])


def test_the_counts_cover_everything_even_when_the_list_is_capped(tmp_path):
    files = {"m%d.py" % i: "# TODO: decide %d\n" % i for i in range(30)}
    root = _tree(tmp_path, files)
    got = hygiene.sweep(root)
    assert got["total"] == 30
    assert got["by_class"]["unrecorded decision"] == 30
    assert "30" in got["text"].splitlines()[0]


def test_a_clean_repo_says_nothing_is_wrong(tmp_path):
    root = _tree(tmp_path, {"a.py": "def f():\n    return 1\n\n\n"
                                    "print(f())\n"})
    got = hygiene.sweep(root)
    assert got["findings"] == []
    assert "Nothing here looks like it would cost you later" in got["text"]


def test_every_finding_has_a_file_a_line_and_a_reason(tmp_path):
    root = _tree(tmp_path, {"a.py": DEAD, "b.py": "# FIXME: later\n"})
    for f in hygiene.sweep(root)["findings"]:
        assert f["path"] and isinstance(f["line"], int) and f["line"] > 0
        assert len(f["cost"].split()) >= 8


# ---- the tools -----------------------------------------------------------

class _Ctx:
    def __init__(self, data_dir):
        self.cfg = type("C", (), {"data_dir": data_dir})()
        self.store = type("S", (), {"kv_get": lambda k, d=None: d,
                                    "kv_set": lambda k, v: None})()

    def data_path(self, p):
        return os.path.join(self.cfg.data_dir, p)


class _App:
    def __init__(self, grant=True):
        self.grant = grant
        self.cards = []

    async def _ask_request(self, summary, action_key="", park_front=False):
        self.cards.append(summary)
        return self.grant

    def trace(self, *a, **k):
        pass


def _run(coro):
    """One coroutine, one loop of its own.

    The thread's current event loop is whatever an earlier test left behind,
    and a test that ran before this one with asyncio.run() leaves none at all
    - which is how a file that passes on its own failed in a full run.
    """
    import asyncio
    return asyncio.run(coro)


def test_the_sweep_tool_returns_the_report(tmp_path):
    from stick import tools
    root = _tree(tmp_path, {"a.py": DEAD})
    out = _run(tools._hygiene_sweep({"path": root}, _Ctx(root), _App()))
    assert "I swept" in out
    assert "never called" in out


def test_a_finding_is_fixed_through_the_existing_path(tmp_path):
    from stick import tools
    root = _tree(tmp_path, {"a.py":
                            "def f(fn):\n    try:\n        return fn()\n"
                            "    except Exception:\n        pass\n"})
    app = _App()
    out = _run(tools._hygiene_fix({"path": root, "which": "swallowed exception",
                                   "test": "python3 -c 'pass'"}, _Ctx(root),
                                  app))
    assert app.cards, "the fix was not shown on a card"
    assert "raise" in open(os.path.join(root, "a.py"), encoding="utf-8").read()
    assert "The review no longer reports that finding" in out


def test_a_dead_function_says_what_the_change_would_be(tmp_path):
    from stick import tools
    root = _tree(tmp_path, {"a.py": DEAD})
    out = _run(tools._hygiene_fix({"path": root, "which": "never called"},
                                  _Ctx(root), _App()))
    assert out.startswith("error:")
    assert "cannot fix this one mechanically" in out
    assert "The finding:" in out


def test_the_tools_are_registered():
    from stick import tools
    src = open(tools.__file__, encoding="utf-8").read()
    assert '"hygiene_sweep": _hygiene_sweep' in src
    assert '"hygiene_fix": _hygiene_fix' in src


def test_the_sweep_writes_nothing(tmp_path):
    root = _tree(tmp_path, {"a.py": DEAD})
    before = {n: open(os.path.join(root, n), encoding="utf-8").read()
              for n in os.listdir(root)}
    hygiene.sweep(root)
    after = {n: open(os.path.join(root, n), encoding="utf-8").read()
             for n in os.listdir(root)}
    assert before == after
