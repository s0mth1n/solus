"""He undoes an exchange in plain words, and nothing is deleted (12-19, row 143).

THE ASK. "scratch my last message", "forget the last bit", "go back to before
I said the flights". The owner's design rule for all of Solus: it understands
the request, it does not need a command.

WHAT IT DOES. The rows are archived, not deleted: the next turn's history and
the fold stop reading them, `chat_row` still returns them, and nothing on his
files or outside the chat is touched. The reply says both plainly.

THE REVIEW ADDED TWO THINGS (12-19). The undo phrases were narrowed to ones
that can only mean the last exchange - "forget it" and "drop that" are at
least as often "drop the topic" - and there is a plain-words way back
("bring that back"), because an archive nobody can undo is a delete in a
softer word. Both are tested here, including through the plain-command entry.

WHAT IS DELIBERATELY NOT TOUCHED: "undo that" already means the ACTION undo
(`_UNDO_PLAIN` -> `_undo_action`), and that stays exactly as it is. The
exchange phrases are separate words, so the tested meaning of "undo that" does
not move. The task ledger and its obligation rows are not read or written by
any of this, and the summary cursor is left where it points.
"""
import asyncio

from solus.agent import Solus
from solus.store import Store


def _store(tmp_path):
    return Store(str(tmp_path))


def _seed(store):
    store.add_message("chat", "user", "book the goa flight for the 24th")
    store.add_message("chat", "assistant", "Looking into it.")
    store.add_message("chat", "user", "what is the weather")
    store.add_message("chat", "assistant", "Mild, 24 degrees.")


def test_the_last_exchange_leaves_the_history_and_the_fold(tmp_path):
    store = _store(tmp_path)
    _seed(store)
    before = [r["content"] for r in store.history("chat", 10)]
    assert "what is the weather" in before
    n = store.archive_last_exchange("chat")
    assert n == 2, n                      # his message and the reply after it
    after = [r["content"] for r in store.history("chat", 10)]
    assert "what is the weather" not in after
    assert "book the goa flight for the 24th" in after
    # the fold does not carry them either
    assert all("what is the weather" not in r["content"]
               for r in store.chat_rows_after(0, "chat"))


def test_nothing_is_deleted(tmp_path):
    store = _store(tmp_path)
    _seed(store)
    store.archive_last_exchange("chat")
    rows = store.db.execute(
        "SELECT id, content FROM messages WHERE session='chat' ORDER BY id"
    ).fetchall()
    assert len(rows) == 4, "a row was deleted by an archive"
    assert store.chat_row(rows[-2]["id"])["content"] == "what is the weather"


def test_going_back_to_before_something_he_said(tmp_path):
    store = _store(tmp_path)
    _seed(store)
    row = store.message_like("the goa flight", "chat")
    assert row is not None and "goa flight" in row["content"]
    n = store.archive_after(int(row["id"]) - 1, "chat")
    assert n == 4
    assert store.history("chat", 10) == []


def test_a_reply_is_not_where_he_said_it(tmp_path):
    """`message_like` reads his own rows only: a reply carrying the word is
    not the place "before I said X" points at."""
    store = _store(tmp_path)
    store.add_message("chat", "assistant", "you said the goa flight")
    assert store.message_like("the goa flight", "chat") is None


def _app(tmp_path):
    app = type("A", (), {})()
    app.store = Store(str(tmp_path))
    app.trace = lambda *a, **k: None
    app.said = []

    async def _send_and_record(text, reply_to=None, path=""):
        app.said.append(text)

    app._send_and_record = _send_and_record
    return app


def test_the_phrase_archives_and_the_reply_says_what_it_did(tmp_path):
    app = _app(tmp_path)
    _seed(app.store)
    ok = asyncio.run(Solus._undo_plain(app, "scratch my last message",
                                       {"message_id": 1}))
    assert ok is True
    assert app.said, "nothing was said back"
    line = app.said[-1]
    assert "Archived the last" in line, line
    assert "Nothing on your files or outside the chat was undone" in line, line
    contents = [r["content"] for r in app.store.history("chat", 10)]
    assert "what is the weather" not in contents


def test_an_ordinary_message_is_not_an_undo(tmp_path):
    app = _app(tmp_path)
    _seed(app.store)
    assert asyncio.run(Solus._undo_plain(app, "what is the weather",
                                         {"message_id": 1})) is False
    assert app.said == []


def test_undo_that_still_belongs_to_the_action_undo(tmp_path):
    """"undo that" keeps its tested meaning; the exchange phrases are the
    separate way in."""
    from solus import agent as A

    assert A._UNDO_PLAIN.match("undo that")
    assert not A._UNDO_EXCHANGE.match("undo that")


# ---- the review's two answers: narrower phrases, and a way back (12-19) ----


def test_an_ambiguous_phrase_is_not_an_undo(tmp_path):
    """"forget it" and "drop that" are at least as often "drop the topic" as
    they are an undo, so they are ordinary text now (12-19, review of row
    143). An archive he did not mean is a deletion he did not choose."""
    app = _app(tmp_path)
    _seed(app.store)
    for phrase in ("forget it", "drop that", "forget that", "drop it",
                   "never mind, forget it"):
        assert asyncio.run(Solus._undo_plain(
            app, phrase, {"message_id": 1})) is False, phrase
    assert app.said == []
    assert len(app.store.history("chat", 10)) == 4


def test_the_phrases_that_name_the_exchange_still_work():
    """The narrowing is a rule about meaning, not a shorter list of verbs."""
    from solus import agent as A

    for phrase in ("scratch my last message", "forget the last bit",
                   "take back my last ask", "unsend my last message",
                   "scratch that", "take back what I said"):
        assert A._UNDO_EXCHANGE.match(phrase), phrase
    for phrase in ("forget it", "drop that", "forget that", "drop it"):
        assert not A._UNDO_EXCHANGE.match(phrase), phrase


def test_the_reply_names_the_way_back(tmp_path):
    app = _app(tmp_path)
    _seed(app.store)
    asyncio.run(Solus._undo_plain(app, "scratch my last message",
                                  {"message_id": 1}))
    assert "bring that back" in app.said[-1], app.said[-1]


def test_bringing_it_back_restores_the_exchange(tmp_path):
    store = _store(tmp_path)
    _seed(store)
    store.archive_last_exchange("chat")
    assert "what is the weather" not in [r["content"]
                                         for r in store.history("chat", 10)]
    n = store.restore_last_exchange("chat")
    assert n == 2, n
    contents = [r["content"] for r in store.history("chat", 10)]
    assert "what is the weather" in contents
    assert any("what is the weather" in r["content"]
               for r in store.chat_rows_after(0, "chat")),         "the fold still does not carry it"


def test_restore_brings_back_only_the_last_undo(tmp_path):
    """A second undo is not swept up by the way back: the batch is the ids
    that one undo archived, not everything archived."""
    store = _store(tmp_path)
    store.add_message("chat", "user", "first ask")
    store.add_message("chat", "assistant", "first reply")
    store.add_message("chat", "user", "second ask")
    store.add_message("chat", "assistant", "second reply")
    assert store.archive_last_exchange("chat") == 2      # the second exchange
    assert store.archive_last_exchange("chat") == 2      # the first exchange
    assert store.history("chat", 10) == []
    assert store.restore_last_exchange("chat") == 2
    contents = [r["content"] for r in store.history("chat", 10)]
    assert contents == ["first ask", "first reply"], contents


def test_the_restore_runs_through_the_plain_path(tmp_path):
    app = _app(tmp_path)
    _seed(app.store)
    asyncio.run(Solus._undo_plain(app, "scratch my last message",
                                  {"message_id": 1}))
    ok = asyncio.run(Solus._restore_plain(app, "bring that back",
                                          {"message_id": 2}))
    assert ok is True
    assert "Brought back the last 2 messages" in app.said[-1], app.said[-1]
    assert "what is the weather" in [r["content"]
                                     for r in app.store.history("chat", 10)]


def test_a_second_restore_says_there_is_nothing_to_bring_back(tmp_path):
    app = _app(tmp_path)
    _seed(app.store)
    asyncio.run(Solus._undo_plain(app, "scratch my last message",
                                  {"message_id": 1}))
    asyncio.run(Solus._restore_plain(app, "bring that back",
                                     {"message_id": 2}))
    asyncio.run(Solus._restore_plain(app, "unforget the last one",
                                     {"message_id": 3}))
    assert "nothing archived" in app.said[-1], app.said[-1]


def test_an_ordinary_message_is_not_a_restore(tmp_path):
    app = _app(tmp_path)
    _seed(app.store)
    assert asyncio.run(Solus._restore_plain(
        app, "bring the weather", {"message_id": 1})) is False
    assert app.said == []


def test_the_way_back_is_reachable_from_the_plain_path(tmp_path):
    """The words have to reach it, not just the method: this drives the same
    plain-command entry the chat uses, so an unwired restore is caught."""
    app = _app(tmp_path)
    _seed(app.store)
    asyncio.run(Solus._undo_plain(app, "scratch my last message",
                                  {"message_id": 1}))
    # the plain path calls these on `self`, so bind them to the stand-in
    app._restore_plain = lambda t, i: Solus._restore_plain(app, t, i)
    app._undo_plain = lambda t, i: Solus._undo_plain(app, t, i)
    ok = asyncio.run(Solus._plain_command_inner(
        app, "bring that back", {"message_id": 2}))
    assert ok is True
    assert "Brought back" in app.said[-1], app.said[-1]
    assert "what is the weather" in [r["content"]
                                     for r in app.store.history("chat", 10)]


# ---- the review's hold (12-19): starting with the verb is not the request


def test_a_sentence_that_starts_like_a_restore_is_his_text(tmp_path):
    """"put it back in the fridge" opens exactly like "put it back".

    The first cut anchored at the start only, so this was taken as a restore,
    the model never saw the sentence, and he was told there was nothing
    archived to bring back - the app eating a normal sentence, which is worse
    than the missing feature the route was added for. The words after "back"
    are what say which thing he means.
    """
    app = _app(tmp_path)
    _seed(app.store)
    asyncio.run(Solus._undo_plain(app, "scratch my last message",
                                  {"message_id": 1}))
    said_before = list(app.said)
    for phrase in ("put it back in the fridge",
                   "bring it back to the shop tomorrow",
                   "put that back on the shelf",
                   "bring that back when you are done"):
        assert asyncio.run(Solus._restore_plain(
            app, phrase, {"message_id": 2})) is False, phrase
    assert app.said == said_before, app.said[len(said_before):]
    # and the exchange it could have been about is still archived, untouched
    assert app.store.archived_batch("chat") == 2
    assert "what is the weather" not in [r["content"]
                                         for r in app.store.history("chat", 10)]


class _NextRoute(Exception):
    """The plain path got past the restore route and on to the next one,
    which is where a sentence it does not own has to end up."""


def test_the_plain_path_lets_that_sentence_through(tmp_path):
    """The route is the plain-command entry, so the sentence has to come out
    of it unhandled - that is what puts it in front of the model. The next
    route is stubbed to stand up and say so, because the entry goes on to ask
    about workspaces, clocks and corrections, none of which this stand-in has.
    """
    app = _app(tmp_path)
    _seed(app.store)
    asyncio.run(Solus._undo_plain(app, "scratch my last message",
                                  {"message_id": 1}))
    said_before = list(app.said)

    async def _next(*a, **k):
        raise _NextRoute

    app._workspace_ask = _next
    app._restore_plain = lambda t, i: Solus._restore_plain(app, t, i)
    app._undo_plain = lambda t, i: Solus._undo_plain(app, t, i)
    try:
        ok = asyncio.run(Solus._plain_command_inner(
            app, "put it back in the fridge", {"message_id": 2}))
    except _NextRoute:
        ok = None
    assert ok is None, "the plain path answered a sentence it should pass on"
    assert app.said == said_before, app.said[len(said_before):]
    assert app.store.archived_batch("chat") == 2


def test_a_bare_restore_with_nothing_archived_is_his_text(tmp_path):
    """The "nothing archived" line belongs to a request that really was made.
    A bare "bring that back" with no undo behind it is his sentence: there is
    nothing for the pronoun to point at, so it goes to the model."""
    app = _app(tmp_path)
    _seed(app.store)
    assert asyncio.run(Solus._restore_plain(
        app, "bring that back", {"message_id": 1})) is False
    assert app.said == []


def test_a_restore_that_names_the_exchange_is_answered_even_with_nothing(tmp_path):
    """Naming the exchange cannot mean anything else, so it is answered, and
    that is where the honest "nothing archived" line belongs."""
    app = _app(tmp_path)
    _seed(app.store)
    ok = asyncio.run(Solus._restore_plain(
        app, "bring back my last message", {"message_id": 1}))
    assert ok is True
    assert "nothing archived" in app.said[-1], app.said[-1]


def test_the_restore_phrases_and_what_is_not_one():
    from solus import agent as A

    for phrase in ("bring that back", "put it back", "restore that",
                   "unforget that", "bring that back please",
                   "bring back my last message", "unforget the last one",
                   "restore what I said", "undo the undo"):
        assert (A._RESTORE_EXCHANGE.match(phrase)
                or A._RESTORE_BARE.match(phrase)), phrase
    for phrase in ("put it back in the fridge", "bring it back to the shop",
                   "put that back on the shelf", "bring the weather",
                   "restore the backup from last night"):
        assert not A._RESTORE_EXCHANGE.match(phrase), phrase
        assert not A._RESTORE_BARE.match(phrase), phrase
