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
