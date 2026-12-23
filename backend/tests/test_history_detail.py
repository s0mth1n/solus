"""The detail behind the summary (row 1), ported from picoclaw's seahorse.

One name, two jobs: history_search finds what he said and now prints the id of
every live row it hits, and the same tool given ids returns those messages word
for word from behind the running summary.

What is pinned here, both directions:

- a turn that compaction replaced comes back word for word when it is asked
  for by id, and a search hit carries the id that opens it;
- a search that matches nothing returns nothing, and an id that is not a
  message is named rather than swapped for a plausible neighbour, because a
  line he never wrote is worse than no line at all;
- an ordinary turn still compacts, and one call cannot page the compacted
  region back - the bound is what stops the summary becoming optional.

The mechanism is picoclaw's (pkg/seahorse/short_retrieval.go::Grep and
::ExpandMessages, tool_grep.go, tool_expand.go, registered in
pkg/agent/context_seahorse.go); the code is ours, because they are Go and this
is Python.
"""

from stick import summ
from stick import tools as T
from test_core import make_app, run


def _agent(tmp_path, replies=None):
    app, srv = make_app(tmp_path, replies or [])
    app.cfg.history_messages = 4
    return app, srv


def _ctx(app):
    return T.ToolContext(app.cfg, app.store)


def _fill(app, n):
    for i in range(n):
        app.store.add_message("chat", "user" if i % 2 == 0 else "assistant",
                              f"message {i} code Q{i:04d}x")


def _open(app, ids):
    return run(T.run_tool("history_search", {"ids": ids}, _ctx(app), app))


def _find(app, query):
    return run(T.run_tool("history_search", {"query": query}, _ctx(app), app))


def _rolled(tmp_path, first=None, count=60):
    """An app whose summary has folded everything but the last few rows,
    with `first` written before the fill so the fold covers it."""
    app, srv = _agent(tmp_path)
    rid = app.store.add_message("chat", "user", first) if first else None
    _fill(app, count)
    assert run(app._roll_summary()) is True
    return app, srv, rid, int(app.store.chat_summary()["upto"])


def test_a_compacted_turn_comes_back_word_for_word(tmp_path):
    # long enough that a snippet could not hold it: the fact sits in the
    # middle, and the whole line has to come back, not its first characters
    line = ("he said the deposit is 25000 and it is due friday and the "
            "account he read out ends 4417 and then he talked about the "
            "roof and the gate and the neighbours for a while, and after "
            "all of that the number that matters is still 25000")
    assert len(line) > 200
    app, srv, rid, upto = _rolled(tmp_path, first=line)
    assert rid and rid <= upto          # the fold really did replace it
    out = _open(app, [rid])
    assert line in out                  # verbatim, not summarised
    srv.stop()


def test_a_search_hit_carries_the_id_that_opens_it(tmp_path):
    line = "the deposit is 25000 and it is due friday"
    app, srv, rid, upto = _rolled(tmp_path, first=line)
    hit = _find(app, "deposit 25000")
    assert f"#{rid}" in hit             # the id is printed with the hit
    assert line in _open(app, [rid])    # and opening it returns the words
    srv.stop()


def test_a_query_that_matches_nothing_returns_nothing(tmp_path):
    """A miss is a miss. The failure this row is about is the plausible
    neighbour: a line he never wrote, handed back because something had to
    be handed back."""
    app, srv, rid, upto = _rolled(tmp_path, first="the deposit is due friday")
    miss = _find(app, "zanzibarquux")
    assert "no matching messages" in miss
    assert "deposit" not in miss and "message 0" not in miss
    srv.stop()


def test_an_ordinary_turn_still_compacts(tmp_path):
    app, srv = _agent(tmp_path)
    _fill(app, 60)
    assert run(app._roll_summary()) is True
    first = int(app.store.chat_summary()["upto"])
    assert first > 0 and app.store.chat_summary()["text"]
    # reading detail back does not move the summary, and nothing was deleted
    _find(app, "message")
    assert int(app.store.chat_summary()["upto"]) == first
    _fill(app, 40)
    assert run(app._roll_summary()) is True
    assert int(app.store.chat_summary()["upto"]) > first
    assert app.store.db.execute(
        "SELECT COUNT(*) FROM messages").fetchone()[0] == 100
    srv.stop()


def test_one_call_cannot_page_the_region_back(tmp_path):
    app, srv, rid, upto = _rolled(tmp_path, first="the deposit is due friday")
    out = _open(app, list(range(1, upto + 1)))
    assert "refused" in out
    assert str(summ.REOPEN_MAX_IDS) in out      # the bound is named
    assert "deposit" not in out                # and nothing was returned
    srv.stop()


def test_a_long_message_comes_back_cut_and_says_so(tmp_path):
    long_line = "start " + ("padding words " * 400) + "end"
    app, srv, rid, upto = _rolled(tmp_path, first=long_line)
    out = _open(app, [rid])
    assert "start" in out
    assert "cut " in out and "the message is longer" in out
    assert "end" not in out.replace("the message is longer", "")
    assert len(out) < len(long_line)
    srv.stop()


def test_an_id_that_is_not_a_message_is_named_and_nothing_is_substituted(
        tmp_path):
    app, srv, rid, upto = _rolled(tmp_path, first="the deposit is due friday")
    out = _open(app, [999999])
    assert "999999" in out and "no such message" in out
    assert "deposit" not in out
    srv.stop()


def test_a_message_after_the_summary_is_not_reachable(tmp_path):
    """The range is the summary's own id range. Past it the model already
    holds the message verbatim, so a tool that reached it would be answering
    with what is already in front of it."""
    app, srv, rid, upto = _rolled(tmp_path, first="the deposit is due friday")
    live = app.store.add_message("chat", "user", "said after the fold")
    out = _open(app, [live])
    assert "not behind the summary" in out
    assert "said after the fold" not in out
    srv.stop()


def test_with_no_summary_there_is_nothing_behind_one(tmp_path):
    app, srv = _agent(tmp_path)
    _fill(app, 3)
    rid = app.store.add_message("chat", "user", "the deposit is due friday")
    out = _open(app, [rid])
    assert "no running summary" in out and "deposit" not in out
    srv.stop()


def test_an_empty_call_teaches_the_two_shapes(tmp_path):
    app, srv = _agent(tmp_path)
    _fill(app, 3)
    out = run(T.run_tool("history_search", {}, _ctx(app), app))
    assert "query" in out and "ids" in out
    srv.stop()


def test_the_front_is_offered_it_and_a_group_never_is():
    class C:
        is_worker = False
        enabled_toolsets = T.front_default_toolsets()
        disabled_toolsets = None
        offered = None
        toolset_ceiling = None
        read_only_task = False
        no_screen = False
        scheduled_reduced = False
        front_admin_gate = True

    names = {t["function"]["name"]
             for t in T.filter_tools(T.FRONT_TOOLS, C())}
    assert "history_search" in names        # a mechanism nothing loads is not
    assert "history_search" in T._IMPLS     # one: the schema and the handler
    assert "history_search" in T.GROUP_PRIVATE_READERS
    assert "history_detail" not in T._IMPLS  # the second name is gone


def test_the_prompt_names_the_tool_that_exists(tmp_path):
    """The line under the summary has to name a tool the model can call.

    Found by building a real turn's system message rather than reading the
    code: after the fold renamed the tool, the prompt still said
    history_detail, so the way back was named and did not exist. A name in
    the prompt is a promise the tool table has to keep."""
    import tempfile
    from test_core import make_app as _make
    app, srv = _make(tempfile.mkdtemp(), [])
    app.cfg.timezone = "Asia/Calcutta"
    app.store.add_message("chat", "user", "the deposit is 25000")
    app.store.chat_summary_set("He asked about the deposit. It is 25000.",
                               1)
    system = app._front_messages("what did i say about the deposit")[0]["content"]
    assert "history_search(ids=[...])" in system
    assert "history_detail" not in system
    srv.stop()
