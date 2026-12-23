"""The two doors #485 took with the dispatcher, and the number that could not
be cleared (#514).

#485's inventory counted each `COMMANDS` handler's call sites outside
`_command` and named a door for the nine it found. `/ack` and `/project` had
no call site outside it either and were in no table, so both behaviours went
with the command table. Listing projects survives through
`his_things(kind="project")`; creating one did not, and neither did the
acknowledgement that clears the gap line.

WHAT IS ASSERTED IS THE BEHAVIOUR, NOT A SHAPE. The count goes away and the
project row exists. The model is scripted with an answer that would be a
plausible reply, so on a tree without the fix the sentence is answered by the
model and the state is unchanged; `srv.requests == []` is the plain evidence
that with the fix the words were answered by the code and not by a model.
"""
from stick.agent import _gap_lines
from test_core import make_app, run

#: What the model says if it is ever asked. Nothing the fix says.
MODEL = [{"content": "Understood."}]


def _texts(app):
    return [str(b) for k, b in app.tg.sent if k == "text"]


def _stale(app, n=2):
    """`n` answers that were owed and never arrived: the rows the gap line
    counts and the ack clears."""
    for i in range(n):
        did = app.store.delivery_add("telegram", "text",
                                     f"answer {i} he never got\nmore after")
        app.store.delivery_stale(did, "too old")


def test_clearing_the_not_delivered_clears_the_count(tmp_path):
    """The bug in one test: the status readout prints "not delivered: N" and
    nothing on the product could make it smaller."""
    app, srv = make_app(tmp_path, {"front": MODEL, "worker": MODEL})
    _stale(app, 2)
    assert _gap_lines(app.store), "the fixture left nothing to clear"
    try:
        run(app.handle({"text": "clear the not delivered", "message_id": 1}))
        said = " ".join(_texts(app))
    finally:
        srv.stop()
    assert _gap_lines(app.store) == [], _gap_lines(app.store)
    assert "Cleared 2 answer(s) that never arrived." in said, said
    assert srv.requests == [], "clearing the gap cost a model call"


def test_a_paraphrase_of_the_readout_also_clears_it(tmp_path):
    """THE DOOR HAS TO CARRY THE READOUT'S OWN WORDS IN BOTH SPELLINGS. The
    ack exists because it must never be missed with the model down, and
    "never delivered" is one word from the vocabulary the status line prints:
    a door that answered "not delivered" and not "never delivered" would miss
    the sentence the readout itself taught him."""
    app, srv = make_app(tmp_path, {"front": MODEL, "worker": MODEL})
    _stale(app, 1)
    try:
        run(app.handle({"text": "clear the ones that were never delivered",
                        "message_id": 1}))
        said = " ".join(_texts(app))
    finally:
        srv.stop()
    assert _gap_lines(app.store) == [], _gap_lines(app.store)
    assert "Cleared 1 answer(s) that never arrived." in said, said
    assert srv.requests == [], "clearing the gap cost a model call"


def test_a_clearing_word_with_no_subject_is_not_the_ack(tmp_path):
    """The anchor is the vocabulary, not the verb: "clear it" could mean the
    screen, a task, or anything else, so it is left to the model and the
    count stays."""
    app, srv = make_app(tmp_path, {"front": MODEL, "worker": MODEL})
    _stale(app, 1)
    try:
        run(app.handle({"text": "clear it", "message_id": 1}))
    finally:
        srv.stop()
    assert _gap_lines(app.store), "an unanchored 'clear it' cleared the gap"
    assert srv.requests, "the sentence never reached the model"


def test_the_acknowledgement_keeps_the_record(tmp_path):
    """The row is not deleted: what never arrived is still in the delivery
    log, and only the reminder to say it stops."""
    app, srv = make_app(tmp_path, {"front": MODEL, "worker": MODEL})
    _stale(app, 1)
    try:
        run(app.handle({"text": "clear the ones that never arrived",
                        "message_id": 1}))
    finally:
        srv.stop()
    row = app.store.delivery_rows()[0]
    assert row["state"] == "ack", row
    assert row["summary"].startswith("answer 0 he never got"), row


def test_nothing_outstanding_says_everything_got_through(tmp_path):
    app, srv = make_app(tmp_path, {"front": MODEL, "worker": MODEL})
    try:
        run(app.handle({"text": "acknowledge the not delivered",
                        "message_id": 1}))
        said = " ".join(_texts(app))
    finally:
        srv.stop()
    assert "Nothing outstanding: everything got through." in said, said
    assert srv.requests == []


def test_the_status_line_names_the_words_that_clear_it(tmp_path):
    """A door he is not told about is a door he cannot find. The line that
    counts the gaps names the plain words, so the readout and the matcher
    cannot drift apart."""
    app, srv = make_app(tmp_path, {"front": MODEL, "worker": MODEL})
    _stale(app, 1)
    try:
        lines = _gap_lines(app.store)
    finally:
        srv.stop()
    assert lines[0] == "not delivered: 1", lines
    assert "clear the not delivered" in lines[-1], lines


def test_a_new_project_is_created_from_plain_words(tmp_path):
    app, srv = make_app(tmp_path, {"front": MODEL, "worker": MODEL})
    try:
        run(app.handle({"text": "new project kitchen", "message_id": 1}))
        said = " ".join(_texts(app))
    finally:
        srv.stop()
    rows = app.store.project_list()
    assert [r["name"] for r in rows] == ["kitchen"], rows
    assert f"Project {rows[0]['id']}: kitchen." in said, said
    assert srv.requests == [], "creating a project cost a model call"


def test_the_other_phrasings_create_the_same_one_project(tmp_path):
    """The name is the only handle he types, so the same name twice is one
    project - `project_add`'s own rule, reached from both phrasings."""
    app, srv = make_app(tmp_path, {"front": MODEL, "worker": MODEL})
    try:
        run(app.handle({"text": "new project kitchen", "message_id": 1}))
        run(app.handle({"text": "create a project called Kitchen",
                        "message_id": 2}))
    finally:
        srv.stop()
    assert [r["name"] for r in app.store.project_list()] == ["kitchen"]


def test_a_new_project_with_no_name_asks_for_one(tmp_path):
    app, srv = make_app(tmp_path, {"front": MODEL, "worker": MODEL})
    try:
        run(app.handle({"text": "new project", "message_id": 1}))
        said = " ".join(_texts(app))
    finally:
        srv.stop()
    assert "What should the project be called?" in said, said
    assert app.store.project_list() == []


def test_a_sentence_about_work_on_a_project_is_not_swallowed(tmp_path):
    """The matcher is anchored on a name. "new project for the website" is a
    request for work, and it must still reach the worker that reads it that
    way - not become a project called "for the website"."""
    app, srv = make_app(tmp_path, {"front": MODEL, "worker": MODEL})
    try:
        run(app.handle({"text": "new project for the website",
                        "message_id": 1}))
        said = " ".join(_texts(app))
    finally:
        srv.stop()
    assert app.store.project_list() == [], app.store.project_list()
    assert "Project 1" not in said, said
