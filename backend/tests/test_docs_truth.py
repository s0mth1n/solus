"""The docs-truth checker holds itself to the same rule it holds the docs.

A checker that can be satisfied by a typo is worse than none: the marker has
to fail loudly when its backing is gone, when the behaviour it names is gone,
and when a row claims a feature the build ships switched off.
"""
import dataclasses
import importlib.util
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_BACKEND = os.path.dirname(_HERE)
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

_spec = importlib.util.spec_from_file_location(
    "docs_truth", os.path.join(_BACKEND, "scripts", "docs_truth.py"))
DT = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(DT)


def _doc(tmp_path, body, name="DOC.md"):
    p = tmp_path / name
    p.write_text(body, encoding="utf-8")
    return str(p)


NL = "\n"
ESC = "\\"


def _statuses(results):
    return {r["claim"]: r["status"] for r in results}


def test_a_claim_with_its_backing_still_there_passes(tmp_path):
    # A FIXTURE HAS TO PASS THE RULE IT TESTS (12-17): this one backed its
    # claim with `superseded_by`, which appears 42 times in store.py, so the
    # checker's own example failed the checker's own uniqueness rule. A rule
    # whose examples do not pass it is the least convincing version of it.
    doc = _doc(tmp_path, "a line <!--claim: store | "
                         "code=solus/store.py::def _owner_merge(self, "
                         "live_row, new_text: str): -->\n")
    res = list(DT.check([doc]))
    assert _statuses(res) == {"store": "checked"}


def test_a_claim_whose_backing_is_gone_fails_and_says_what_went(tmp_path):
    doc = _doc(tmp_path, "a line <!--claim: store | "
                         "code=solus/store.py::no_such_symbol_anywhere -->\n")
    res = list(DT.check([doc]))
    assert res[0]["status"] == "failed"
    assert "no_such_symbol_anywhere" in res[0]["detail"]


def test_a_claim_about_a_behaviour_whose_test_is_gone_fails(tmp_path):
    doc = _doc(tmp_path, "a line <!--claim: quick | "
                         "test=tests/test_core.py::test_that_was_deleted -->\n")
    res = list(DT.check([doc]))
    assert res[0]["status"] == "failed"
    assert "no longer exists" in res[0]["detail"]


def test_a_config_default_that_moved_fails(tmp_path):
    doc = _doc(tmp_path, "a line <!--claim: browser | "
                         "config=browser_enabled=True -->\n")
    res = list(DT.check([doc]))
    assert res[0]["status"] == "failed"
    assert "defaults to False" in res[0]["detail"]


def test_a_row_built_and_off_without_saying_so_fails(tmp_path):
    body = ("| 1 | Browser automation | browser.py, 14 tools | other | "
            "Solus ahead | 3 | none | C |\n"
            "<!--claim: row_1 | row=1 | config=browser_enabled -->\n")
    doc = _doc(tmp_path, body, name="COMPARISON.md")
    res = list(DT.check([doc]))
    assert res[0]["status"] == "failed"
    assert "off" in res[0]["detail"]


def test_a_row_built_and_off_that_says_so_passes(tmp_path):
    body = ("| 1 | Browser automation | browser.py, 14 tools, off by default "
            "until the owner turns it on | other | Solus ahead | 3 | none | C |\n"
            "<!--claim: row_1 | row=1 | config=browser_enabled -->\n")
    doc = _doc(tmp_path, body, name="COMPARISON.md")
    res = list(DT.check([doc]))
    assert res[0]["status"] == "checked"


def test_a_row_that_is_not_built_is_not_asked_to_say_off(tmp_path):
    body = ("| 1 | Browser automation | None | other | other ahead | 3 | "
            "build it | C |\n"
            "<!--claim: row_1 | row=1 | config=browser_enabled -->\n")
    doc = _doc(tmp_path, body, name="COMPARISON.md")
    res = list(DT.check([doc]))
    assert res[0]["status"] == "checked"


def test_unverified_is_counted_and_never_a_pass(tmp_path):
    doc = _doc(tmp_path, "a line <!--claim: wa | unverified=no adapter to "
                         "look for -->\n")
    res = list(DT.check([doc]))
    assert res[0]["status"] == "unverified"
    assert "could not be backed" in DT.report(res)


def test_a_marker_that_names_nothing_checkable_fails(tmp_path):
    doc = _doc(tmp_path, "a line <!--claim: vague -->\n")
    res = list(DT.check([doc]))
    assert res[0]["status"] == "failed"
    assert "names nothing" in res[0]["detail"]


def test_a_made_up_marker_kind_fails(tmp_path):
    doc = _doc(tmp_path, "a line <!--claim: x | vibes=good -->\n")
    res = list(DT.check([doc]))
    assert res[0]["status"] == "failed"
    assert "unknown marker kind" in res[0]["detail"]


def test_a_missing_marker_passes_while_the_thing_is_absent(tmp_path):
    doc = _doc(tmp_path, "a line <!--claim: gap | "
                         "missing=solus/store.py::no_such_symbol_anywhere "
                         "-->" + NL)
    res = list(DT.check([doc]))
    assert _statuses(res) == {"gap": "checked"}


def test_a_missing_marker_is_stale_the_day_the_thing_appears(tmp_path):
    # the row says a feature is absent; the day the code has it, the row needs
    # a re-score. That is good news, so it gets its own status rather than
    # sharing one with a broken claim: a red that means "someone shipped it"
    # is the red everybody learns to ignore.
    doc = _doc(tmp_path, "a line <!--claim: gap | "
                         "missing=solus/store.py::superseded_by -->" + NL)
    res = list(DT.check([doc]))
    assert res[0]["status"] == "stale"
    assert "re-score" in res[0]["detail"]


def test_a_missing_marker_with_no_needle_is_about_the_file_itself(tmp_path):
    doc = _doc(tmp_path, "a line <!--claim: gap | "
                         "missing=solus/store.py:: -->" + NL)
    res = list(DT.check([doc]))
    assert res[0]["status"] == "stale"
    assert "exists now" in res[0]["detail"]
    doc = _doc(tmp_path, "a line <!--claim: gap | "
                         "missing=solus/no_such_file_xyz.py:: -->" + NL, name="B.md")
    assert _statuses(list(DT.check([doc]))) == {"gap": "checked"}


def test_a_route_marker_is_printed_as_unverified_never_as_a_pass(tmp_path):
    doc = _doc(tmp_path, "a line <!--claim: later | "
                         "route=a tool that does not exist yet -->" + NL)
    res = list(DT.check([doc]))
    assert res[0]["status"] == "unverified"
    assert "a tool that does not exist yet" in res[0]["detail"]


def test_a_marker_written_for_a_table_row_parses(tmp_path):
    # inside a markdown table the marker's own separators are written escaped,
    # and the needles have to come back whole or every row fails on a stray
    # backslash that was only ever there to protect the table
    doc = _doc(tmp_path, "| 9 | x | y | <!--claim: row_9 " + ESC + "| "
                         "code=solus/store.py::def _owner_merge(self, "
                         "live_row, new_text: str): " + ESC + "| "
                         "code=solus/store.py::def search_documents(self "
                         "--> |" + NL)
    res = list(DT.check([doc]))
    assert res[0]["status"] == "checked", res[0]["detail"]


def test_a_marker_with_two_code_fields_checks_the_first_one(tmp_path):
    """THE DEFECT (12-19): kinds was one value per kind, so a marker writing
    code= twice kept only the second and the first could rot in the tree while
    the doc still read as guarded. COMPARISON.md has 68 markers carrying more
    than one literal field."""
    doc = _doc(tmp_path, "a line <!--claim: two | "
                         "code=solus/store.py::no_such_symbol_anywhere | "
                         "code=solus/store.py::def search_documents(self "
                         "-->\n")
    res = list(DT.check([doc]))
    assert res[0]["status"] == "failed", res[0]
    assert "no_such_symbol_anywhere" in res[0]["detail"], res[0]


def test_a_marker_with_two_code_fields_checks_the_second_one(tmp_path):
    doc = _doc(tmp_path, "a line <!--claim: two | "
                         "code=solus/store.py::def search_documents(self | "
                         "code=solus/store.py::no_such_symbol_anywhere "
                         "-->\n")
    res = list(DT.check([doc]))
    assert res[0]["status"] == "failed", res[0]
    assert "no_such_symbol_anywhere" in res[0]["detail"], res[0]


def test_a_marker_with_two_good_code_fields_passes_and_names_both(tmp_path):
    doc = _doc(tmp_path, "a line <!--claim: two | "
                         "code=solus/store.py::def search_documents(self | "
                         "code=solus/store.py::def add_message(self "
                         "-->\n")
    res = list(DT.check([doc]))
    assert res[0]["status"] == "checked", res[0]
    assert "search_documents" in res[0]["detail"], res[0]
    assert "add_message" in res[0]["detail"], res[0]


def test_the_real_docs_pass_today():
    res = list(DT.check())
    bad = [r for r in res if r["status"] == "failed"]
    assert not bad, bad
    assert len(res) >= 20
    assert all(r["doc"] in DT.DOCS for r in res)

def test_a_stale_marker_fails_the_process(tmp_path):
    """The exit code is the contract, not the list a function returns.

    The gate found the stale status wired into the per-doc breakdown and
    nowhere that mattered: the run printed "1 stale, 0 failed" and exited 0,
    so a tree whose document contradicted it passed. This asserts the exit
    code, because that is what a person or a pipeline reads.
    """
    doc = _doc(tmp_path, "a line <!--claim: gap | "
                         "missing=solus/store.py::superseded_by -->" + NL)
    res = list(DT.check([doc]))
    assert res[0]["status"] == "stale"
    assert DT.main(["--doc", str(doc)]) == 1


def test_a_moved_anchor_fails_as_changed_and_a_gone_one_as_missing(tmp_path):
    """Row 135: the checker that reads every marker says the same as the
    audit (12-19). A literal whose symbol is still in the file under another
    signature fails as CHANGED, naming what it expected and what it found; a
    symbol that is gone fails as MISSING. Both fail the run."""
    src = tmp_path / "m.py"
    src.write_text("def compact(msgs: list, win: int, *, capped: bool = False"
                   ") -> list:\n    return msgs\n", encoding="utf-8")
    doc = _doc(tmp_path, "a <!--claim: moved | code=" + str(src)
               + "::def compact(msgs: list, win: int) -> list: -->" + NL
               + "b <!--claim: gone | code=" + str(src)
               + "::def vanished(x): -->" + NL)
    res = {r["claim"]: r for r in DT.check([doc])}
    assert res["moved"]["status"] == "failed"
    moved = res["moved"]["detail"]
    assert "CHANGED" in moved and "MISSING" not in moved, moved
    assert "win: int) -> list:" in moved and "capped: bool = False" in moved
    assert res["gone"]["status"] == "failed"
    gone = res["gone"]["detail"]
    assert "MISSING" in gone and "CHANGED" not in gone, gone
    assert "def vanished(x):" in gone
    assert DT.main(["--doc", str(doc)]) == 1


def _config_counts():
    """What the board's sentence has to say: the Config dataclass's own
    figures, counted the way the sentence counts them."""
    from solus.config import Config
    fields = dataclasses.fields(Config)
    return (len(fields),
            sum(1 for f in fields
                if f.default is not dataclasses.MISSING
                or f.default_factory is not dataclasses.MISSING))


def test_a_row_whose_config_count_matches_the_dataclass_passes(tmp_path):
    """Row 104 states how many fields the Config dataclass has and how many
    carry a default. Both figures are recomputed from the dataclass, so the
    sentence passes only while it is the tree's."""
    total, defaulted = _config_counts()
    body = (f"| 104 | Config model | mapped onto one dataclass: {total} "
            f"fields, {defaulted} of them defaulted, the three that are not "
            f"being the ones a run cannot invent | "
            f"<!--claim: row_104 | count=fields --> |\n")
    res = list(DT.check([_doc(tmp_path, body)]))
    assert _statuses(res) == {"row_104": "checked"}, res


def test_a_config_count_that_has_moved_is_a_red(tmp_path):
    """The failure this check exists for: fields land and the sentence keeps
    its old figures. Row 104 read 168 and 165 against a dataclass of 172 and
    169, and no instrument compared them. The detail names both numbers, so
    the reader is told what to write instead of being sent to count."""
    total, defaulted = _config_counts()
    body = (f"| 104 | Config model | mapped onto one dataclass: {total - 4} "
            f"fields, {defaulted - 4} of them defaulted | "
            f"<!--claim: row_104 | count=fields --> |\n")
    res = list(DT.check([_doc(tmp_path, body)]))
    assert res[0]["status"] == "failed", res
    assert f"has {total} and {defaulted}" in res[0]["detail"], res[0]["detail"]
    assert f"{total - 4} fields" in res[0]["detail"], res[0]["detail"]


def test_a_count_target_this_checker_does_not_read_is_a_red(tmp_path):
    """count= takes one target. A made-up one must fail rather than pass as
    a marker the checker quietly skipped."""
    body = ("| 104 | Config model | 172 fields, 169 of them defaulted | "
            "<!--claim: row_104 | count=everything --> |\n")
    res = list(DT.check([_doc(tmp_path, body)]))
    assert res[0]["status"] == "failed", res
    assert "count=fields" in res[0]["detail"], res[0]["detail"]
