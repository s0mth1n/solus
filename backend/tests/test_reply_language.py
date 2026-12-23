"""Reply in the language he writes in (COMPARISON row 108).

Measured on main 88ffcfab before this row: a Hinglish message ("kal shaam
paanch baje yaad dila dena") produced a front prompt with no language
instruction anywhere in it - not one line mentioning language, Hindi,
Hinglish or Devanagari - so the model chose the reply language on its own.
The detector already existed in the tree (tts.detect_language, used for voice
replies); nothing in the text path asked it.

The clause appears only for Hindi and Hinglish, so the English prompt is
unchanged, and the language is sticky: "ok" is not a signal to switch back.
"""
import re

from test_core import make_app, run


def _app(tmp_path):
    return make_app(tmp_path, {"front": [{"content": "theek hai"}] * 6,
                               "worker": [{"content": "done"}] * 4})


def _prompt_after(app, srv, text, mid):
    before = len(srv.requests)
    run(app.handle({"text": text, "message_id": mid}))
    for body in srv.requests[before:]:
        msg = (body.get("messages") or [{}])[0].get("content", "")
        if "Stick, the owner's front chat agent" in str(msg):
            return str(msg)
    return ""


def _lang_lines(prompt):
    return [l for l in prompt.split("\n")
            if re.search(r"(?i)\bhinglish\b|\bwrote in hindi\b", l)]


def test_a_hinglish_message_tells_the_model_to_answer_in_hinglish(tmp_path):
    app, srv = _app(tmp_path)
    prompt = _prompt_after(app, srv, "kal shaam paanch baje yaad dila dena", 1)
    srv.stop()
    assert "He wrote in Hinglish" in prompt, _lang_lines(prompt)
    assert "answer in Hinglish" in prompt, _lang_lines(prompt)


def test_a_short_answer_keeps_the_language_he_was_using(tmp_path):
    """Two English words carry no language of their own. Without the sticky
    rule the first "ok" or "do it" flips a Hinglish conversation to English,
    because tts.detect_language reads any short Latin message as English."""
    app, srv = _app(tmp_path)
    _prompt_after(app, srv, "kal shaam paanch baje yaad dila dena", 2)
    srv.stop()
    assert app._reply_language("do it") == "hinglish"
    assert "He wrote in Hinglish" in app._lang_clause("do it")
    assert app._reply_language("ok") == "hinglish"
    # a real English sentence is a signal, and it switches back
    assert app._reply_language("remind me tomorrow evening please") == "en"
    assert app._lang_clause("remind me tomorrow evening please") == ""


def test_an_english_message_carries_no_language_clause(tmp_path):
    app, srv = _app(tmp_path)
    prompt = _prompt_after(app, srv, "remind me tomorrow at five in the evening",
                           4)
    srv.stop()
    assert not _lang_lines(prompt), _lang_lines(prompt)


def test_hindi_in_devanagari_is_named(tmp_path):
    app, srv = _app(tmp_path)
    prompt = _prompt_after(app, srv, "कल शाम पाँच बजे याद दिला देना", 5)
    srv.stop()
    assert "He wrote in Hindi" in prompt, _lang_lines(prompt)


def test_the_detector_is_ours_and_says_which_of_the_three(tmp_path):
    app, srv = _app(tmp_path)
    srv.stop()
    assert app._reply_language("kal shaam paanch baje yaad dila dena") == "hinglish"
    assert app._reply_language("कल शाम पाँच बजे") == "hi"
    assert app._reply_language("remind me tomorrow evening please") == "en"
