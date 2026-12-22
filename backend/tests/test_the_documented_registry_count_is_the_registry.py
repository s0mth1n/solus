"""The registry's size in the document is the registry's size.

Rule 5 of docs/CHECKS-THAT-CANNOT-FAIL.md, applied to that document: a count
must be able to move. The paragraph on the registry said "three entries" while
`canfail_registry.json` held 156 - a number nothing read, so nothing could ever
tell the reader it had stopped being true, which is the defect the document is
about.

Bites both ways: add or remove an entry and this fails; change the number in
the document and this fails. The sentence is read by its own words rather than
by "the first integer in the file", so a rewrite that drops the sentence is a
failure too, not a silent pass.
"""
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
DOC = os.path.join(REPO, "docs", "CHECKS-THAT-CANNOT-FAIL.md")
REGISTRY = os.path.join(REPO, "backend", "scripts", "canfail_registry.json")

SENTENCE = re.compile(r"The registry holds \*\*(\d+) entries\*\*")


def _documented_count() -> int:
    with open(DOC, encoding="utf-8") as f:
        text = f.read()
    got = SENTENCE.findall(text)
    assert len(got) == 1, (
        "the sentence this test reads is gone, or there are now %d of them: "
        "the count has to be stated once for it to be checkable" % len(got))
    return int(got[0])


def test_the_count_in_the_document_is_the_count_in_the_registry():
    with open(REGISTRY, encoding="utf-8") as f:
        got = json.load(f)
    entries = got if isinstance(got, list) else got.get("entries", [])
    assert _documented_count() == len(entries), (
        "docs/CHECKS-THAT-CANNOT-FAIL.md says the registry holds %d entries "
        "and canfail_registry.json holds %d" % (_documented_count(),
                                                len(entries)))
