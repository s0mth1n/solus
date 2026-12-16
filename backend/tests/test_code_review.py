import ast
import os

import pytest

from solus import review


BAD = '''import os


def read(path):
    """This never raises, and it always returns the contents."""
    f = open(path)
    return f.read()


def save(path, text):
    if os.path.exists(path):
        open(path, "w").write(text)


def safe(fn):
    try:
        return fn()
    except Exception:
        pass


def make(dirpath):
    os.makedirs(dirpath)
    return True
'''

CLEAN = '''import os


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def save(path, text):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
'''


def _write(tmp_path, name, text):
    p = tmp_path / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return str(p)


def _classes(got):
    return [f["class"] for f in got["findings"]]


# ---- each failure class is found ----------------------------------------

def test_a_swallowed_exception_is_found_with_its_consequence(tmp_path):
    p = _write(tmp_path, "bad.py", BAD)
    got = review.review(p)
    hits = [f for f in got["findings"] if f["class"] == "swallowed exception"]
    assert hits, _classes(got)
    assert hits[0]["line"] == 18
    assert "invisible" in hits[0]["cost"]


def test_a_resource_leak_is_found(tmp_path):
    p = _write(tmp_path, "bad.py", BAD)
    hits = [f for f in review.review(p)["findings"]
            if f["class"] == "resource leak"]
    assert hits
    assert any("leaks handles" in f["cost"] for f in hits)


def test_a_race_between_the_check_and_the_use_is_found(tmp_path):
    p = _write(tmp_path, "bad.py", BAD)
    hits = [f for f in review.review(p)["findings"] if f["class"] == "race"]
    assert hits
    assert "vanish between them" in hits[0]["cost"]


def test_an_unsupported_claim_is_found(tmp_path):
    p = _write(tmp_path, "bad.py", BAD)
    hits = [f for f in review.review(p)["findings"]
            if f["class"] == "unsupported claim"]
    assert hits
    assert "never raises" in hits[0]["cost"]


def test_an_unhandled_path_is_found(tmp_path):
    p = _write(tmp_path, "bad.py", BAD)
    hits = [f for f in review.review(p)["findings"]
            if f["class"] == "unhandled path"]
    assert hits
    assert "second run" in hits[0]["cost"]


def test_a_test_that_cannot_fail_is_found(tmp_path):
    p = _write(tmp_path, "test_x.py", "def test_nothing():\n    pass\n")
    got = review.review(p)
    assert _classes(got) == ["test cannot fail"]
    assert got["findings"][0]["line"] == 1
    assert "passes whether the code works" in got["findings"][0]["cost"]


def test_a_constant_assertion_is_found(tmp_path):
    p = _write(tmp_path, "test_y.py",
               "def test_a():\n    assert True\n")
    assert "test cannot fail" in _classes(review.review(p))


def test_a_test_with_no_assertion_is_found(tmp_path):
    p = _write(tmp_path, "test_z.py",
               "def test_a():\n    x = 1\n    y = 2\n")
    assert "test cannot fail" in _classes(review.review(p))


DOCUMENTED = """def note(store, event):
    \"\"\"Count one event. Never raises.\"\"\"
    try:
        store.count(event)
    except Exception:
        pass
"""


def test_a_documented_swallow_is_not_reported(tmp_path):
    """The quiet may be the point: a function that says it must not raise
    and then swallows is behaving as documented, not shipping a defect."""
    p = _write(tmp_path, "quiet.py", DOCUMENTED)
    got = review.review(p)
    assert got["findings"] == [], got["findings"]
    assert "Nothing here looks like it would cost you anything" in got["text"]


def test_a_true_never_raises_claim_is_not_reported(tmp_path):
    p = _write(tmp_path, "quiet.py", DOCUMENTED)
    assert "unsupported claim" not in _classes(review.review(p))


def test_an_undocumented_swallow_in_the_same_shape_is_still_reported(
        tmp_path):
    text = DOCUMENTED.replace('    """Count one event. Never raises."""\n', "")
    p = _write(tmp_path, "quiet.py", text)
    assert "swallowed exception" in _classes(review.review(p))


# ---- the honest empty ----------------------------------------------------

def test_a_clean_file_says_nothing_is_worth_fixing(tmp_path):
    p = _write(tmp_path, "clean.py", CLEAN)
    got = review.review(p)
    assert got["findings"] == []
    assert "Nothing here looks like it would cost you anything" in got["text"]
    assert "invent one" in got["text"]


# ---- what it reviewed ----------------------------------------------------

def test_it_says_what_it_reviewed(tmp_path):
    p = _write(tmp_path, "clean.py", CLEAN)
    assert "the file clean.py" in review.review(p)["text"]


def test_a_folder_is_reviewed_and_each_file_named(tmp_path):
    _write(tmp_path, "a.py", BAD)
    _write(tmp_path, "sub/b.py", "def f():\n    return 1\n")
    got = review.review(str(tmp_path))
    assert "the folder" in got["text"]
    assert "2 files" in got["text"]
    assert got["files"]


def test_a_patch_is_reviewed_from_its_added_lines(tmp_path):
    patch = _write(tmp_path, "x.patch", """diff --git a/a.py b/a.py
--- a/a.py
+++ b/a.py
@@ -1,2 +1,6 @@
 def f():
-    return 1
+    try:
+        return 1
+    except Exception:
+        pass
""")
    got = review.review(patch)
    assert got["what"] == "a diff"
    assert "swallowed exception" in _classes(got)


def test_diff_text_can_be_reviewed_directly():
    got = review.review("", "--- a/x.py\n+++ b/x.py\n@@ -1 +1,2 @@\n"
                            " x = 1\n+assert True\n")
    assert got["what"] == "a diff"


def test_nothing_to_review_says_so():
    got = review.review("")
    assert "something to review" in got["text"]
    got2 = review.review("/nope/not/here.py")
    assert "nothing at" in got2["text"]


def test_a_file_that_is_not_code_is_not_pretended_to_be_reviewed(tmp_path):
    p = _write(tmp_path, "notes.txt", "hello\n")
    got = review.review(str(tmp_path))
    assert got["findings"] == []


# ---- bounded, and it says what it did not read --------------------------

def test_reading_is_bounded_and_the_limit_is_named(tmp_path, monkeypatch):
    monkeypatch.setattr(review, "MAX_FILES", 2)
    for i in range(5):
        _write(tmp_path, "f%d.py" % i, CLEAN)
    got = review.review(str(tmp_path))
    assert "more than 2 files" in " ".join(got["skipped"])
    assert "I did not read" in got["text"]


def test_a_file_too_big_to_read_is_named_as_skipped(tmp_path, monkeypatch):
    monkeypatch.setattr(review, "MAX_BYTES", 10)
    _write(tmp_path, "big.py", CLEAN)
    got = review.review(str(tmp_path))
    assert any("larger than" in s for s in got["skipped"])


# ---- ranked, and each finding has a concrete cost -----------------------

def test_findings_are_ranked_worst_first(tmp_path):
    p = _write(tmp_path, "bad.py", BAD)
    got = review.review(p)
    sevs = [f["severity"] for f in got["findings"]]
    order = {"high": 0, "medium": 1, "low": 2}
    assert sevs == sorted(sevs, key=lambda s: order[s])
    assert sevs[0] == "high"


def test_every_finding_has_a_file_a_line_and_a_sentence(tmp_path):
    p = _write(tmp_path, "bad.py", BAD)
    for f in review.review(p)["findings"]:
        assert f["path"] and isinstance(f["line"], int) and f["line"] > 0
        assert f["cost"].strip()
        assert len(f["cost"].split()) >= 6, f


# ---- it cannot write -----------------------------------------------------

def test_the_review_module_cannot_write_or_run_anything():
    src = open(review.__file__, encoding="utf-8").read()
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                assert a.name.split(".")[0] not in ("subprocess", "shutil")
        # a call on os or shutil that could change something; a string
        # method called .replace() is not one of them
        if isinstance(node, ast.Attribute) and node.attr in (
                "system", "popen", "spawn", "fork", "remove", "unlink",
                "rename", "replace", "makedirs", "mkdir", "rmtree") \
                and isinstance(node.value, ast.Name) \
                and node.value.id in ("os", "shutil"):
            raise AssertionError("review can change things: %s.%s"
                                 % (node.value.id, node.attr))
    for bad in ("codepatch", "editset", "patchfile"):
        assert ("import %s" % bad) not in src


def test_the_tool_is_registered_and_read_only():
    from solus import tools
    src = open(tools.__file__, encoding="utf-8").read()
    assert '"review_code": _review_code' in src
    body = src.split("async def _review_code", 1)[1].split("\nasync def ",
                                                           1)[0]
    assert "review" in body
    for bad in ("_edit_code", "_write(", "subprocess"):
        assert bad not in body


# ---- a promise that names its case is not an unsupported claim ----------

QUALIFIED = '''def check_claim(doc, name, body):
    """One marker. Never raises for a doc fault; returns it."""
    if not doc:
        raise ValueError(name)
    return name
'''

ABSOLUTE = '''def check_claim(doc, name, body):
    """One marker. This never fails."""
    if not doc:
        raise ValueError(name)
    return name
'''


def test_a_qualified_claim_is_not_flagged():
    """The rule is about absolute promises. "Never raises for a doc fault"
    says which case it means, and the body agrees with it."""
    classes = [f["class"] for f in review.review_text(QUALIFIED, "x.py")]
    assert "unsupported claim" not in classes


def test_an_absolute_claim_over_a_raising_body_is_still_flagged():
    got = [f for f in review.review_text(ABSOLUTE, "x.py")
           if f["class"] == "unsupported claim"]
    assert got and "never fails" in got[0]["cost"]
