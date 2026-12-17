"""ASK BY CHAT: "what did I tell you on telegram about the flat" (feature).

Every fact now carries the chat it was said in. Until now the answer could
only say where a fact came from; it could not be asked the other way round -
"only what I said on Telegram", "only what I said in the app". This is that
question, and it is the one the provenance was collected for.
"""
import tempfile

from solus.store import Store


def _store():
    st = Store(tempfile.mkdtemp())
    st.remember("fact", "the flat deposit is 40k", source="chat",
                trust="owner", chat_id="tg:111")
    st.remember("fact", "the flat viewing is saturday", source="chat",
                trust="owner", chat_id="app")
    st.remember("fact", "the flat has a balcony", source="chat",
                trust="owner", chat_id="tg:111")
    return st


def test_asking_on_telegram_gets_only_what_was_said_on_telegram():
    st = _store()
    served = st.recall("what did I tell you on telegram about the flat",
                       now=1e9)
    assert len(served) == 2, served
    assert any("deposit" in x for x in served), served
    assert any("balcony" in x for x in served), served
    assert not any("viewing" in x for x in served), served


def test_asking_in_the_app_gets_only_what_was_said_in_the_app():
    st = _store()
    served = st.recall("what did I say in the app about the flat", now=1e9)
    assert len(served) == 1, served
    assert "viewing" in served[0], served


def test_a_question_with_no_chat_still_gets_everything():
    st = _store()
    served = st.recall("what did I tell you about the flat", now=1e9)
    assert len(served) == 3, served


def test_the_answer_surface_answers_the_chat_question_too():
    st = _store()
    said = " ".join(st.recall_answer(
        "what did I tell you on telegram about the flat", now=1e9))
    assert "deposit" in said, said
    assert "viewing" not in said, said


def test_a_chat_with_nothing_about_it_says_nothing():
    st = Store(tempfile.mkdtemp())
    st.remember("fact", "the flat deposit is 40k", source="chat",
                trust="owner", chat_id="tg:111")
    served = st.recall("what did I tell you in the app about the flat",
                       now=1e9)
    assert served == [], served


def test_a_fact_said_nowhere_answers_no_question_about_a_chat():
    """A chat question asks what he said THERE, so a fact with no chat
    provenance is not an answer to it (main 12-17).

    Three facts about the flat: one said on telegram, one said in the app, and
    one that came from the web and was said in no chat at all. Asked what he
    said on telegram, only the telegram fact answers - the app fact was said
    elsewhere, and the web fact was never said anywhere. Asked without naming
    a chat, all three come back, so the filter is what drops them and nothing
    is lost.

    THIS IS THE INTENT, WRITTEN DOWN, because the drop reads like a filter
    losing answers. "What did I tell you on telegram about the flat" is a
    question about one conversation: a fact from the web was not said in it,
    a fact from the app was said in another one, and a fact with no
    provenance was said nowhere in particular. Anyone who later thinks that
    is a defect should have to argue with this test rather than with the
    filter.
    """
    st = Store(tempfile.mkdtemp())
    st.remember("fact", "the flat deposit is 40k", source="chat",
                trust="owner", chat_id="tg:111")
    st.remember("fact", "the flat viewing is saturday", source="chat",
                trust="owner", chat_id="app")
    st.remember("fact", "the flat service charge is 3000", source="web",
                trust="web")

    on_telegram = [str(x) for x in st.recall(
        "what did I tell you on telegram about the flat", now=1e9)]
    assert len(on_telegram) == 1, on_telegram
    assert "deposit" in on_telegram[0], on_telegram

    everywhere = [str(x) for x in st.recall(
        "what did I tell you about the flat", now=1e9)]
    assert len(everywhere) == 3, everywhere
    assert any("service charge" in x for x in everywhere), everywhere
