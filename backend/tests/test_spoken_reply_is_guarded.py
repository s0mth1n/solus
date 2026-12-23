"""The reply that is spoken goes through the same guards as text (#161).

_speak_reply took the finished string straight to synthesis, so a claim the
outgoing guards would have corrected in text went out uncorrected in a voice
note, which cannot be edited afterwards. This drives the speak path with a
guard that rewrites the words and checks the synthesiser got the guarded
words; with the _guard_spoken call removed it hears the original.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

from stick import outgoing  # noqa: E402
from test_voice8 import _voice_app, run  # noqa: E402


def test_the_spoken_words_are_the_guarded_words(tmp_path, monkeypatch):
    app, srv, voices, synth = _voice_app(
        tmp_path, "Your flight is at six.", monkeypatch)
    try:
        def rewriting(text, ctx=None, kind=None):
            if isinstance(text, str) and "six" in text:
                return text.replace("six", "seven"), ["fake_number_guard"]
            return text, []
        monkeypatch.setattr(outgoing, "apply", rewriting)
        app.store.kv_set("voice_out", "always")
        assert run(app._speak_reply("Your flight is at six.", 31)) is True
        assert synth == ["Your flight is at seven."], synth
        assert len(voices) == 1
    finally:
        srv.stop()
