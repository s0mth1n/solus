"""A history search for words he never said comes back empty and says so (#341).

Measured 12-20 on main 7a698d64, with the two rows #157's test seeds plus the
two questions a real turn leaves behind. `history_search` matched any one of
its content words, so:

- "boat insurance premium" came back with "what did I say about the boat" -
  the question that asked for the search - in the same untrusted framing as a
  hit, and nothing said that "insurance" and "premium" appear nowhere;
- "what did I say about the plumber" put his own question above the row it
  asks about, because a row that repeats the question is the newest match;
- a hit that carries one of the query's words never said which ones it did
  not carry, so "plumber" and "boat" read the same to the model.

The rule now, stated once in store.history_search: a row is a hit when it
carries at least one of the words searched AND at least one word the query did
not supply - a row that only repeats the question adds nothing to it. A miss
says where it looked and which words it used; a hit that carries only some of
the words says which ones it does not.

#187 is the reason the words are matched at all: his own phrasing has to find
the row it is about, so the tests below keep those three queries working.
"""
from stick import tools as T
from test_core import make_app, run

PLUMBER = ("the plumber quoted 1800 for the kitchen tap and he comes "
           "thursday")
PASSPORT = ("my passport renewal appointment is at the Wakad office on the "
            "14th and the reference number is WKD-7734")
ASKED_PLUMBER = "what did I say about the plumber"
ASKED_BOAT = "what did I say about the boat"


def _app(tmp_path, *lines):
    app, srv = make_app(tmp_path, [])
    for line in lines:
        app.store.add_message("chat", "user", line)
    return app, srv


def _find(app, query):
    return run(T.run_tool("history_search", {"query": query},
                          T.ToolContext(app.cfg, app.store), app))


def _asked_and_answered(tmp_path):
    """The state a real conversation leaves: the two things he said, then the
    two questions he asked about them."""
    app, srv = _app(tmp_path, PLUMBER, PASSPORT, ASKED_PLUMBER, ASKED_BOAT)
    return app, srv


def test_a_query_of_words_he_never_said_returns_nothing_and_says_so(tmp_path):
    app, srv = _asked_and_answered(tmp_path)
    try:
        out = _find(app, "boat insurance premium")
        assert "no matching messages" in out, out
        # nothing came back wearing a hit's clothes
        assert "plumber" not in out, out
        assert ASKED_BOAT not in out, out
        # and the answer says where it looked and which words it used
        assert "live conversation" in out and "archive" in out, out
        assert "rolling summaries" in out, out
        assert "'boat'" in out and "'insurance'" in out, out
    finally:
        srv.stop()


def test_the_question_that_prompted_the_search_is_not_a_hit(tmp_path):
    """His own question is not something he said about the plumber. It was
    coming back first, above the row it asks for."""
    app, srv = _asked_and_answered(tmp_path)
    try:
        out = _find(app, ASKED_PLUMBER)
        assert "plumber quoted 1800" in out, out
        assert ASKED_PLUMBER not in out, out
    finally:
        srv.stop()


def test_a_hit_that_carries_only_some_of_the_words_says_which(tmp_path):
    """One shared word is not the answer to the rest of the question, and the
    model can only see that if the answer names the words it did not find."""
    app, srv = _app(tmp_path, "the boat ramp is closed for repairs")
    try:
        out = _find(app, "boat insurance")
        assert "boat ramp" in out, out
        assert "note:" in out, out
        assert "'boat'" in out and "'insurance'" in out, out
    finally:
        srv.stop()


def test_the_rows_187_was_added_to_find_still_come_back(tmp_path):
    """#187's purpose, kept: a question in his own words finds the row it is
    about, and the row carrying more of the words comes first."""
    app, srv = _app(tmp_path, PLUMBER, PASSPORT)
    try:
        for q in ("what did I say about the plumber",
                  "did I mention the plumber",
                  "what did I say about the kitchen tap"):
            out = _find(app, q)
            assert "plumber quoted 1800" in out, (q, out)
            assert "no matching messages" not in out, (q, out)
        # a word he never said still finds nothing
        out = _find(app, "what did I say about the boat")
        assert "no matching messages" in out, out
        assert "plumber" not in out, out
    finally:
        srv.stop()


def test_a_query_of_only_question_words_searches_nothing(tmp_path):
    """The frame is not something he said about anything. Searching it is how
    "what did I say" came back with the question itself."""
    app, srv = _app(tmp_path, PLUMBER, ASKED_BOAT)
    try:
        out = _find(app, "what did I say")
        assert "no matching messages" in out, out
        assert ASKED_BOAT not in out, out
        assert "nothing was searched" in out, out
    finally:
        srv.stop()


def test_a_turn_that_calls_it_three_times_ends_on_a_miss(tmp_path):
    """The turn the testing lane measured: three calls, and the model reads
    the last result. Every one of them is a miss now, and the context carries
    all three - nothing is dropped, so nothing correct is superseded."""
    import asyncio
    app, srv = make_app(tmp_path, [
        {"tool_calls": [("history_search", {"query": "boat insurance premium"}),
                        ("history_search",
                         {"query": "what did I say about the boat"}),
                        ("history_search", {"query": "what did I say"})]},
        {"content": "nothing found"}])
    try:
        for line in (PLUMBER, PASSPORT, ASKED_PLUMBER, ASKED_BOAT):
            app.store.add_message("chat", "user", line)
        asyncio.run(app.handle({"text": "what did I say about the boat "
                                        "insurance premium",
                                "message_id": 1}))
        tool = [m["content"] for body in srv.requests
                for m in body["messages"] if m.get("role") == "tool"]
        assert len(tool) == 3, tool
        assert all("no matching messages" in t for t in tool), tool
    finally:
        srv.stop()


def test_the_exclusion_is_the_row_not_the_words(tmp_path):
    """Two rows with the same words, one of them the ask: only the ask goes.
    A text match would hide the older copy too."""
    from stick.store import Store
    st = Store(str(tmp_path))
    first = st.add_message("chat", "user", "the boat is called Zanzibar")
    second = st.add_message("chat", "user", "the boat is called Zanzibar")
    hits = st.history_search("boat zanzibar", exclude_id=second)
    assert len(hits) == 1, hits
    assert f"#{first}" in hits[0], hits[0]
