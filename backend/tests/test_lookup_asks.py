"""The dev set from his own asks, and the one thing it must not do.

Design note 12-10 section 6: develop against the classes, not the exam, and
the cheapest honest source is his past asks. Pulling them is a script's job;
labelling them is not, because the class is the prediction under test. So
these tests pin both halves: the asks come out, and the classes stay empty
with the reason written where a reader will find it.
"""
import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(__file__))

from stick import lookup_asks as la  # noqa: E402
from stick import lookup_metrics as lm  # noqa: E402


def _store(tmp_path, rows=(), imported=()):
    p = tmp_path / "solus.db"
    con = sqlite3.connect(str(p))
    con.executescript("""
        CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT,
                               session TEXT, role TEXT, content TEXT, ts REAL);
        CREATE TABLE import_msgs (import_id INTEGER, idx INTEGER, ts REAL,
                                  sender TEXT, text TEXT, raw_date TEXT,
                                  h TEXT);
    """)
    for i, (role, text) in enumerate(rows):
        con.execute("INSERT INTO messages (session, role, content, ts) "
                    "VALUES ('s', ?, ?, ?)", (role, text, 1000 + i))
    for i, (sender, text) in enumerate(imported):
        con.execute("INSERT INTO import_msgs (import_id, idx, ts, sender, "
                    "text) VALUES (1, ?, ?, ?, ?)", (i, 2000 + i, sender, text))
    con.commit()
    con.close()
    return str(p)


def test_an_ack_is_not_an_ask_and_a_question_is():
    assert la.looks_like_ask("what's diesel going for in pune")
    assert la.looks_like_ask("check the gold rate")
    assert la.looks_like_ask("is it raining")
    assert la.looks_like_ask("how many days until the 25th")
    for no in ("ok", "thanks!", "hmm", "<media omitted>", "yes", "5"):
        assert not la.looks_like_ask(no), no


def test_an_ask_carrying_a_credential_is_never_copied_into_the_dev_set():
    """The file gets handed to a person to label, and his history has pasted
    keys in it: the ask goes, whatever it asked."""
    for text in ("is this the key ghp_" + "a" * 24,
                 "check sk-" + "b" * 24 + " for me",
                 "what is " + "c" * 40):
        assert not la.looks_like_ask(text), text
    assert la.asks_from(["is this the key ghp_" + "a" * 24,
                         "what's the diesel rate"]) == [
        "what's the diesel rate"]


def test_the_asks_keep_their_order_and_drop_repeats():
    texts = ["what's diesel going for",
             "ok",
             "What's diesel going for?",
             "book me a cab to the airport"]
    out = la.asks_from(texts)
    assert out[0] == "what's diesel going for"
    assert "book me a cab to the airport" in out
    assert len(out) == 2, out


def test_his_own_messages_come_out_and_the_agent_turns_do_not(tmp_path):
    p = _store(tmp_path, rows=[
        ("user", "what's the diesel rate in pune"),
        ("assistant", "The diesel rate is not checked this turn."),
        ("user", "thanks"),
    ])
    assert la.read_store(p) == ["what's the diesel rate in pune"]


def test_the_whatsapp_import_needs_a_named_owner(tmp_path):
    """Every other sender in an imported file is someone else, so their asks
    are not his and an unnamed owner imports nothing."""
    p = _store(tmp_path, imported=[
        ("Tester", "how much is a litre of diesel"),
        ("Priya", "where did you put the keys"),
    ])
    assert la.read_store(p) == []
    assert la.read_store(p, owner="Tester") == [
        "how much is a litre of diesel"]


def test_the_written_dev_set_is_unlabelled_by_design(tmp_path):
    out = tmp_path / "devset.json"
    n = la.write_devset(str(out), ["what's the diesel rate", "is it raining"])
    assert n == 2
    data = json.loads(out.read_text(encoding="utf-8"))
    assert "class is the prediction under test" in data["_about"]
    for it in data["items"]:
        assert it["ask"] and it["class"] == "" and it["why"] == ""
    # and the scorer refuses to read it as a clean run
    res = lm.score([{"event": "turn_start", "text": "what's the diesel rate"},
                    {"event": "turn_end"}], data["items"])
    assert res["unlabelled"] == 2
    assert "carry no class" in lm.report(res)


def test_the_cli_writes_a_file_and_refuses_an_empty_one(tmp_path, capsys):
    p = _store(tmp_path, rows=[("user", "what's the diesel rate")])
    out = tmp_path / "devset.json"
    assert la.main(["--store", p, "--out", str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["items"][0]["ask"] \
        == "what's the diesel rate"
    quiet = tmp_path / "quiet"
    quiet.mkdir()
    empty = _store(quiet, rows=[("user", "ok")])
    assert la.main(["--store", empty, "--out", str(tmp_path / "n.json")]) == 2
    assert "no asks found" in capsys.readouterr().out


def test_asks_can_come_from_a_json_dump_of_any_source(tmp_path):
    """A source that is not a Solus store still gets the same extraction and
    the same unlabelled output, so the box's own history is not the only
    thing this can read."""
    src = tmp_path / "rows.json"
    src.write_text(json.dumps([
        {"text": "what's the diesel rate"},
        {"body": "ok"},
        "is it raining",
    ]), encoding="utf-8")
    assert la.asks_from_json(str(src)) == ["what's the diesel rate",
                                          "is it raining"]
    assert la.main(["--from-json", str(src),
                    "--out", str(tmp_path / "d.json")]) == 0


def test_a_store_that_does_not_exist_is_not_a_crash(tmp_path):
    assert la.read_store(str(tmp_path / "missing.db")) == []
