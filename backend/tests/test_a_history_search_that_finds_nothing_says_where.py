"""An empty history search says where it looked (#241, and #78's sentence).

"no matching messages" named nothing - not the room, not the words, not the
window - so a reader could not tell an empty history from a query that could
never match. The distinction matters on this tool: the store requires every
word to appear, so a question phrased as a sentence usually matches nothing.
"""
import time

from solus import tools
from solus.store import Store


class Ctx:
    def __init__(self, store):
        self.store = store


def _seeded(tmp_path):
    st = Store(str(tmp_path))
    old = time.time() - 5 * 86400
    for i, m in enumerate([
            "my passport renewal appointment is at the Wakad office on the "
            "14th and the reference number is WKD-7734",
            "the plumber quoted 1800 for the kitchen tap and he comes "
            "thursday"], start=1):
        st.db.execute("INSERT INTO messages(session, role, content, ts) "
                      "VALUES ('chat','user',?,?)", (m, old + i))
    st.db.commit()
    return st


def test_a_miss_names_the_rooms_the_words_and_the_window(tmp_path):
    out = tools._history_search({"query": "what did I say about the boat"},
                                Ctx(_seeded(tmp_path)), None)
    assert "nothing matched in his chat history" in out, out
    assert "live conversation" in out and "archive" in out, out
    assert "rolling summaries" in out, out
    # the window belongs to the messages: the summaries are searched without
    # an age limit, so the sentence says so rather than folding them in
    assert "with no age limit" in out, out
    # the words it actually searched, and that the rest of the sentence was
    # not looked for: "boat" is the sixth word and the store keeps four
    assert "'what'" in out and "'about'" in out, out
    assert "the first four of the 6 words" in out, out
    assert "365 days" in out, out
    assert "Nothing was changed" in out, out


def test_a_hit_is_unchanged_and_carries_no_nothing_matched(tmp_path):
    out = tools._history_search({"query": "plumber"}, Ctx(_seeded(tmp_path)),
                                None)
    assert "plumber quoted 1800" in out, out
    assert "nothing matched" not in out, out


def test_a_query_with_no_searchable_word_says_nothing_was_searched(tmp_path):
    """The store returns [] before it builds a clause when no word is longer
    than two letters, so the answer may not name rooms or a window - the
    honest sentence is that the words were too short to search with."""
    out = tools._history_search({"query": "do it"}, Ctx(_seeded(tmp_path)),
                                None)
    assert "no word longer than two letters" in out, out
    assert "nothing was searched" in out, out
    assert "365 days" not in out, out
    assert "rolling summaries" not in out, out
