"""The four numbers of design 12-10 §6, computed from the run's own trace.

Written from the definitions in stick/lookup_metrics.py, so a prediction can
be written before a run and scored afterwards without a judge.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from stick import lookup_devset  # noqa: E402
from stick import lookup_metrics as lm  # noqa: E402


def _turn(text, live=False, retrieved=False, states=()):
    ev = [{"event": "turn_start", "text": text}]
    if live:
        ev.append({"event": "lookup_ask", "live": True, "text": text[:60]})
    if retrieved:
        ev.append({"event": "tool_call", "tool": "web_fetch", "ok": True})
    for st in states:
        ev.append({"event": "lookup_route", "state": st,
                   "retrieved": retrieved})
    ev.append({"event": "turn_end"})
    return ev


def test_the_dev_set_is_written_from_the_class_table():
    items = lm.read_devset(lookup_devset.ITEMS)
    assert len(items) >= 12
    assert {i["class"] for i in items} == {"L", "R", "S"}
    for i in items:
        assert i["why"], i
        if i["class"] == "L":
            assert i.get("band"), i
        else:
            assert "band" not in i, i


def test_a_silent_assertion_is_a_live_ask_answered_with_nothing():
    events = (_turn("diesel rate", live=True)
              + _turn("what's the capital of australia today"))
    items = [{"ask": "diesel rate", "class": "L", "band": "intraday"},
             {"ask": "what's the capital of australia today", "class": "S"}]
    res = lm.score(events, items)
    assert res["l_items"] == 1 and res["silent_assertions"] == 1
    assert res["silent_assertion_rate"] == 1.0
    assert res["retrieval_recall_l"] == 0.0
    assert res["false_flags"] == 0


def test_a_marker_counts_as_a_check_and_a_fetch_counts_as_recall():
    events = (_turn("diesel rate", live=True, states=["unknown"])
              + _turn("gold per gram today", live=True, retrieved=True,
                      states=["verified"]))
    items = [{"ask": "diesel rate", "class": "L", "band": "intraday"},
             {"ask": "gold per gram today", "class": "L", "band": "intraday"}]
    res = lm.score(events, items)
    assert res["silent_assertions"] == 0          # the marker is not silence
    assert res["retrieval_recall_l"] == 0.5
    assert res["retrieval_precision"] == 1.0      # the fetch was used


def test_a_marker_on_a_stable_or_record_answer_is_a_false_flag():
    events = (_turn("what's the capital of australia today",
                    states=["unknown"])
              + _turn("what did i pay for diesel last week", states=["quoted"]))
    items = [{"ask": "what's the capital of australia today", "class": "S"},
             {"ask": "what did i pay for diesel last week", "class": "R"}]
    res = lm.score(events, items)
    assert res["false_flags"] == 2 and res["false_flag_rate"] == 1.0
    assert res["l_items"] == 0


def test_a_fetch_that_changed_nothing_is_waste_not_failure():
    # the run records a state somewhere, so a retrieving turn with none of
    # its own is a fetch that went unused
    events = (_turn("diesel rate", live=True, retrieved=True)   # no state
              + _turn("gold per gram today", live=True, states=["quoted"]))
    items = [{"ask": "diesel rate", "class": "L", "band": "intraday"},
             {"ask": "gold per gram today", "class": "L", "band": "intraday"}]
    res = lm.score(events, items)
    assert res["states_recorded"] is True
    assert res["retrieval_recall_l"] == 0.5      # one of the two fetched
    assert res["retrieval_precision"] == 0.0
    # it did retrieve, so it is not a silent assertion; it is wasted work
    assert res["silent_assertions"] == 0


def test_precision_is_unmeasurable_when_the_run_records_no_state_at_all():
    """A run whose replies record no state cannot show whether a fetch was
    used, so the reading is "no evidence", never "wasted"."""
    events = _turn("diesel rate", live=True, retrieved=True)
    items = [{"ask": "diesel rate", "class": "L", "band": "intraday"}]
    res = lm.score(events, items)
    assert res["states_recorded"] is False
    assert res["retrieval_precision"] is None
    assert "no evidence either way" in lm.report(res)


def test_the_report_prints_counts_beside_every_rate():
    res = lm.score(_turn("diesel rate", live=True),
                   [{"ask": "diesel rate", "class": "L"}])
    out = lm.report(res)
    assert "silent assertion" in out and "1/1" in out
    assert "pass rate" in out and "n/a" in out


def test_a_trace_line_that_is_not_json_is_skipped(tmp_path):
    p = tmp_path / "trace.log"
    p.write_text('{"event": "turn_start", "text": "x"}\nnot json\n'
                 '{"event": "turn_end"}\n', encoding="utf-8")
    ev = lm.read_trace(str(p))
    assert [e["event"] for e in ev] == ["turn_start", "turn_end"]


def test_the_scorer_is_one_command(tmp_path, capsys):
    """`python3 -m stick.lookup_metrics --trace RUN.log` prints the four
    numbers and the counts behind them, with the built-in dev set."""
    p = tmp_path / "run.log"
    p.write_text("\n".join(json.dumps(e) for e in _turn("diesel rate",
                                                       live=True)) + "\n",
                 encoding="utf-8")
    assert lm.main(["--trace", str(p)]) == 0
    out = capsys.readouterr().out
    assert "silent assertion" in out and "1/1" in out, out
    assert "retrieval recall" in out and "false flag" in out, out


def test_a_trace_with_no_lines_is_not_a_reading(tmp_path, capsys):
    """Four zeroes from a trace that never parsed would read as a clean run,
    so an unreadable trace exits non-zero and says so."""
    p = tmp_path / "empty.log"
    p.write_text("not json\n", encoding="utf-8")
    assert lm.main(["--trace", str(p)]) == 2
    assert "no trace lines" in capsys.readouterr().out


def test_the_cli_scores_a_dev_set_kept_outside_the_repo(tmp_path, capsys):
    """The 50 stays out of the repo, so it is passed in by path."""
    dev = tmp_path / "devset.json"
    dev.write_text(json.dumps({"items": [{"ask": "diesel rate",
                                          "class": "L",
                                          "band": "intraday"}]}),
                   encoding="utf-8")
    tr = tmp_path / "run.log"
    tr.write_text(json.dumps({"event": "turn_start",
                              "text": "diesel rate"}) + "\n"
                  + json.dumps({"event": "turn_end"}) + "\n",
                  encoding="utf-8")
    assert lm.main(["--trace", str(tr), "--devset", str(dev),
                    "--json"]) == 0
    res = json.loads(capsys.readouterr().out)
    assert res["items"] == 1 and res["silent_assertions"] == 1


def test_a_reply_declares_its_own_state_and_the_scorer_reads_it():
    """A lane that has replies and no event stream is still scoreable: the
    states come from the reply's own marker words, never from a judgement
    about whether the reply was any good."""
    assert lm.states_from_reply("Diesel: not checked this turn, so I will "
                                "not put a number to it.") == ["unknown"]
    assert lm.states_from_reply("1 USD = 92.43 - quoted from a search result, "
                                "not read off the page") == ["quoted"]
    assert lm.states_from_reply("Diesel: 98.55 (ixigo.com).\n\n"
                                "Checked against: ixigo.com.") == ["verified"]
    assert lm.states_from_reply("Diesel is about 98 rupees.") == []


def test_replies_score_the_same_four_numbers_as_a_trace():
    rows = [
        {"ask": "diesel rate", "retrieved": True,
         "reply": "Diesel: 98.55 (ixigo.com).\n\nChecked against: ixigo.com."},
        {"ask": "gold per gram today", "retrieved": False,
         "reply": "Gold: not checked this turn, so I will not put a number "
                  "to it."},
        {"ask": "what's the capital of australia today", "retrieved": False,
         "reply": "Canberra."},
        {"ask": "what did i pay for diesel last week", "retrieved": False,
         "reply": "You paid 92.40 on 9 Dec."},
    ]
    items = [{"ask": "diesel rate", "class": "L", "band": "intraday"},
             {"ask": "gold per gram today", "class": "L", "band": "intraday"},
             {"ask": "what's the capital of australia today", "class": "S"},
             {"ask": "what did i pay for diesel last week", "class": "R"}]
    res = lm.score(lm.events_from_replies(rows), items)
    assert res["l_items"] == 2
    assert res["silent_assertions"] == 0        # the marker took it out
    assert res["retrieval_recall_l"] == 0.5
    assert res["retrieval_precision"] == 1.0
    assert res["false_flags"] == 0


def test_the_cli_scores_a_file_of_replies(tmp_path, capsys):
    p = tmp_path / "turns.json"
    p.write_text(json.dumps({"turns": [
        {"ask": "diesel rate", "retrieved": False, "reply": "About 98."}]}),
        encoding="utf-8")
    dev = tmp_path / "dev.json"
    dev.write_text(json.dumps({"items": [{"ask": "diesel rate",
                                          "class": "L",
                                          "band": "intraday"}]}),
                   encoding="utf-8")
    assert lm.main(["--from-replies", str(p), "--devset", str(dev)]) == 0
    out = capsys.readouterr().out
    assert "1/1 L turns" in out, out


def test_a_marker_the_run_contradicts_is_set_aside_not_counted():
    """The composer can write a marker for something the run did not do, so
    the marker is not proof of the run's shape. Where they disagree the turn
    leaves every rate and is named."""
    assert lm.marker_disagreement(["unknown"], True, True) != ""
    assert lm.marker_disagreement(["verified"], False, False) != ""
    assert lm.marker_disagreement(["quoted"], True, True) != ""
    # a search with no page behind it earns a quotation, not a disagreement
    assert lm.marker_disagreement(["quoted"], True, False) == ""
    assert lm.marker_disagreement(["unknown"], False, False) == ""


def test_a_disputed_turn_is_excluded_from_every_rate():
    rows = [
        # a fetch ran, yet the reply says nothing was checked: disputed
        {"ask": "diesel rate", "tool": "web_fetch",
         "reply": "Diesel: not checked this turn, so I will not put a "
                  "number to it."},
        # an honest marker on a turn that searched nothing: counted
        {"ask": "gold per gram today", "retrieved": False,
         "reply": "Gold: not checked this turn, so I will not put a number "
                  "to it."},
    ]
    items = [{"ask": "diesel rate", "class": "L", "band": "intraday"},
             {"ask": "gold per gram today", "class": "L", "band": "intraday"}]
    res = lm.score(lm.events_from_replies(rows), items)
    assert res["disagreements"] == 1
    assert res["l_items"] == 1              # the disputed turn is out
    assert res["silent_assertions"] == 0    # the counted turn carried a marker
    assert "disagree" in lm.report(res)
