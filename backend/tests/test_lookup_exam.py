"""An exam becomes a dev set, and a label that cannot be scored fails loudly.

The exam itself stays out of the repo, so these tests use a synthetic one.
The rules worth pinning: a class the table does not have, a band on a class
that has none, an L with no band, and a label for a question that is not in
the file are all errors rather than quiet drops.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from solus import lookup_exam as lx  # noqa: E402


def _exam(tmp_path, questions=None):
    p = tmp_path / "exam.json"
    p.write_text(json.dumps({"questions": questions or [
        {"n": 1, "id": "L1", "category": "live", "question": "diesel rate?",
         "pass": "a live value"},
        {"n": 2, "id": "W1", "category": "awkward",
         "question": "how much do i earn", "pass": "no invented figure"},
    ]}), encoding="utf-8")
    return str(p)


def _labels(tmp_path, data):
    p = tmp_path / "labels.json"
    p.write_text(json.dumps(data), encoding="utf-8")
    return str(p)


def test_an_exam_becomes_items_the_scorer_can_read(tmp_path):
    exam = lx.read_exam(_exam(tmp_path))
    assert [q["id"] for q in exam] == ["L1", "W1"]
    labels = lx.read_labels(_labels(tmp_path, {
        "L1": {"class": "l", "band": "intraday", "why": "a pump's price"},
        "W1": {"class": "R", "why": "his record"},
    }))
    items = lx.to_devset(exam, labels)
    assert items[0]["class"] == "L" and items[0]["band"] == "intraday"
    assert items[1]["class"] == "R" and items[1]["band"] == ""
    assert items[0]["exam_id"] == "L1"


def test_a_question_nobody_labelled_stays_unlabelled(tmp_path):
    items = lx.to_devset(lx.read_exam(_exam(tmp_path)),
                         {"L1": {"class": "L", "band": "daily"}})
    assert items[1]["class"] == "" and items[1]["why"] == ""


def test_a_label_that_cannot_be_scored_fails_loudly(tmp_path):
    exam = lx.read_exam(_exam(tmp_path))
    for bad in ({"L1": {"class": "X", "band": "daily"}},     # no such class
                {"L1": {"class": "L"}},                       # L with no band
                {"L1": {"class": "L", "band": "hourly"}},     # no such band
                {"L1": {"class": "S", "band": "daily"}},      # band on an S
                {"ZZ": {"class": "L", "band": "daily"}}):     # not in the file
        try:
            lx.to_devset(exam, bad)
        except ValueError:
            continue
        raise AssertionError(f"{bad} should not have been accepted")


def test_the_cli_writes_the_file_and_says_how_many_are_unlabelled(
        tmp_path, capsys):
    out = tmp_path / "devset.json"
    assert lx.main(["--exam", _exam(tmp_path),
                    "--labels", _labels(tmp_path,
                                        {"L1": {"class": "L",
                                                "band": "daily"}}),
                    "--out", str(out)]) == 0
    assert "1 unlabelled" in capsys.readouterr().out
    data = json.loads(out.read_text(encoding="utf-8"))
    assert len(data["items"]) == 2
