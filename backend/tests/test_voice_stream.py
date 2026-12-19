"""Streaming TTS for a voice reply (#151, docs/COMPARISON.md row 73).

A long reply is spoken in sentence chunks: the first note goes out while the
next chunk is still being made, the order never changes, a chunk that cannot
be spoken goes out as its own words so nothing is lost, and a short reply is
one note exactly as before.

The reply text is complete before any of this runs - the decision to speak at
all is made from the finished reply (tts.policy), so the streaming here is
synthesis and sending, never the model's tokens. See the issue thread for why.
"""
import asyncio

from solus import tts
from test_core import make_app, run

# Four sentences of about a hundred characters each: at the speech chunk size
# this is two pieces, and the cut lands on a sentence end.
S1 = ("First the clinic is booked for tomorrow morning and the doctor sits "
      "at the one near the park. ")
S2 = ("Second the car is coming to pick us up at the gate and the driver "
      "will call when he is outside. ")
S3 = ("Third the chemist has the tablets ready and the shop stays open "
      "until nine in the evening. ")
S4 = ("Fourth the bill was paid from the card and the receipt is in the "
      "folder on the desk. ")
LONG = (S1 + S2 + S3 + S4).strip()


def _app(tmp_path, monkeypatch, fail=(), chunk=None, notes=None, raise_on=()):
    """An app whose voice notes and synthesis are recorded, not performed."""
    app, srv = make_app(tmp_path, {"front": []})
    app.store.kv_set("voice_out", "always")     # a typed reply that speaks
    log = []
    sent = []
    first_note = asyncio.Event()
    n_synth = {"n": 0}

    async def send_voice(audio, ext="ogg", caption="", reply_to=None):
        log.append(("send", audio))
        sent.append(audio)
        first_note.set()
        app.tg.sent.append(("voice", caption))
        return True
    app.tg.send_voice = send_voice

    async def synth(text, cfg, trace=None, voice=tts.DEFAULT_VOICE,
                    language="", want=None):
        n_synth["n"] += 1
        log.append(("synth", text))
        # EVERY CHUNK AFTER THE FIRST WAITS FOR THE FIRST NOTE TO GO OUT.
        # A path that makes every chunk before sending anything waits here
        # until the timeout and fails, instead of quietly passing.
        if n_synth["n"] > 1:
            await asyncio.wait_for(first_note.wait(), 5)
        if text[:4] in raise_on:
            raise RuntimeError("engine broke on this piece")
        if text[:4] in fail:
            return None
        log.append(("made", text))
        return (b"OggS" + text[:6].encode(), "ogg")

    monkeypatch.setattr(tts, "synthesize", synth)
    monkeypatch.setattr(tts, "engine", lambda cfg: "edge")
    monkeypatch.setattr(tts, "engines", lambda cfg: ["edge"])
    # the two voice settings are config fields, not constants (#151): the
    # tests set them the way he would
    if chunk is not None:
        app.cfg.speech_chunk_chars = chunk
    if notes is not None:
        app.cfg.speech_max_notes = notes
    return app, srv, log, sent


def _synths(log):
    return [t for k, t in log if k == "synth"]


def _says(app):
    return [t for k, t in app.tg.sent if k == "text"]


def test_the_next_chunk_is_made_while_the_first_note_is_going_out(
        tmp_path, monkeypatch):
    """The point of the issue: first audio does not wait for the last chunk."""
    app, srv, log, sent = _app(tmp_path, monkeypatch)
    try:
        assert run(app._speak_reply(LONG, 31)) is True
    finally:
        srv.stop()
    kinds = [k for k, _ in log]
    # the fake TTS blocks chunk 2 until a note has been sent, so a run that
    # gets here at all overlapped the two; this pins which came first
    made = [i for i, (k, _t) in enumerate(log) if k == "made"]
    assert kinds.count("send") == 2, log
    assert kinds.index("send") < made[1], log       # note 1 out, then chunk 2
    assert len(sent) == 2


def test_the_chunks_are_the_whole_reply_in_order(tmp_path, monkeypatch):
    app, srv, log, sent = _app(tmp_path, monkeypatch)
    try:
        run(app._speak_reply(LONG, 31))
    finally:
        srv.stop()
    want = [(S1 + S2 + S3).strip(), S4.strip()]
    assert _synths(log) == want, _synths(log)
    # spoken in that order and nothing dropped between the notes
    assert " ".join(_synths(log)).split() == LONG.split()


def test_a_chunk_that_cannot_be_spoken_goes_out_as_its_own_words(
        tmp_path, monkeypatch):
    """A failed chunk is text, in its place: the notes around it still go,
    and the words of the one that failed are not lost."""
    app, srv, log, sent = _app(tmp_path, monkeypatch, fail=("Four",))
    try:
        assert run(app._speak_reply(LONG, 31)) is True
    finally:
        srv.stop()
    assert len(sent) == 1                      # the first chunk still spoke
    said = " ".join(_says(app))
    assert "Fourth the bill" in said, _says(app)


def test_when_nothing_can_be_spoken_the_caller_sends_the_text(
        tmp_path, monkeypatch):
    """No note at all means False, so the reply goes out as text once - and
    not as a pile of pieces plus the whole thing again."""
    app, srv, log, sent = _app(tmp_path, monkeypatch,
                               fail=("Firs", "Four"))
    try:
        assert run(app._speak_reply(LONG, 31)) is False
    finally:
        srv.stop()
    assert sent == [] and _says(app) == []


def test_a_short_reply_is_one_note_and_one_synthesis(tmp_path, monkeypatch):
    """The short path is the old one, line for line: one synthesize call with
    the reply, one note. A guard, not a proof - it is green before the change
    too, and it is what "short replies are unchanged" means."""
    app, srv, log, sent = _app(tmp_path, monkeypatch)
    short = "Your flight lands at six tonight."
    try:
        assert run(app._speak_reply(short, 31)) is True
    finally:
        srv.stop()
    assert _synths(log) == [short] and len(sent) == 1


def test_a_long_reply_is_spoken_in_full_not_cut_at_the_spoken_cap(
        tmp_path, monkeypatch):
    """The old path spoke only the first SPOKEN_MAX characters of a long
    reply and dropped the rest without saying so."""
    app, srv, log, sent = _app(tmp_path, monkeypatch, notes=0)
    long_reply = " ".join([S1.strip()] * 20)          # about 1,900 characters
    try:
        assert run(app._speak_reply(long_reply, 31)) is True
    finally:
        srv.stop()
    assert " ".join(_synths(log)).split() == long_reply.split()
    assert len(_synths(log)) > 1


def test_the_notes_are_capped_and_the_rest_goes_as_words(tmp_path,
                                                         monkeypatch):
    """A reply long enough to be a dozen notes is not a dozen notes: the
    spoken part stops at the cap and the rest goes out as text."""
    app, srv, log, sent = _app(tmp_path, monkeypatch, notes=2)
    long_reply = " ".join([S1.strip(), S2.strip(), S3.strip(), S4.strip(),
                          S1.strip(), S2.strip(), S3.strip(), S4.strip()])
    try:
        assert run(app._speak_reply(long_reply, 31)) is True
    finally:
        srv.stop()
    assert len(sent) == 2
    # the words after the last spoken chunk are written, not dropped
    said = " ".join(_says(app))
    assert "Fourth the bill" in said, _says(app)


def test_the_piece_size_is_a_setting_not_a_constant(tmp_path, monkeypatch):
    """He can make the pieces bigger without a code edit: at 1,000 characters
    this reply is one piece, so it is one note and one synthesis call."""
    app, srv, log, sent = _app(tmp_path, monkeypatch, chunk=1000)
    try:
        assert run(app._speak_reply(LONG, 31)) is True
    finally:
        srv.stop()
    assert _synths(log) == [LONG] and len(sent) == 1


def test_zero_notes_means_every_piece_is_spoken(tmp_path, monkeypatch):
    """0 is not "speak none": it is no limit, so nothing goes out as text."""
    app, srv, log, sent = _app(tmp_path, monkeypatch, notes=0)
    long_reply = " ".join([S1.strip(), S2.strip(), S3.strip(), S4.strip(),
                          S1.strip(), S2.strip(), S3.strip(), S4.strip()])
    try:
        assert run(app._speak_reply(long_reply, 31)) is True
    finally:
        srv.stop()
    assert len(sent) == len(_synths(log)) > 2
    assert _says(app) == []


def test_both_settings_come_from_a_real_config_file(tmp_path):
    """The loader is the other half: what the reply path reads is the key in
    his config file, and the constants are only what happens when it is
    absent."""
    import json
    from solus import config

    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    prov = [{"name": "nim", "base_url": "https://nim.test/v1",
             "model": "m", "api_key_env": "NIM_KEY"}]
    mine = tmp_path / "config.json"
    mine.write_text(json.dumps({
        "paths": {"data": str(data)}, "providers": prov,
        "services": {"app_api": True},
        "speech_chunk_chars": 120, "speech_max_notes": 2}))
    cfg = config.load(str(mine))
    assert (cfg.speech_chunk_chars, cfg.speech_max_notes) == (120, 2)
    assert tts.chunk_chars(cfg) == 120 and tts.max_notes(cfg) == 2

    plain = tmp_path / "plain.json"
    plain.write_text(json.dumps({
        "paths": {"data": str(data)}, "providers": prov,
        "services": {"app_api": True}}))
    cfg2 = config.load(str(plain))
    assert tts.chunk_chars(cfg2) == tts.SPEECH_CHUNK
    assert tts.max_notes(cfg2) == tts.MAX_NOTES


def test_a_piece_whose_synthesis_raises_costs_only_that_piece(
        tmp_path, monkeypatch):
    """A piece that raises is said as words in its place, and every piece
    after it is still synthesized and spoken, not dropped with it."""
    app, srv, log, sent = _app(tmp_path, monkeypatch, chunk=100,
                               raise_on=("Seco",))
    try:
        assert run(app._speak_reply(LONG, 31)) is True
    finally:
        srv.stop()
    made = [t for k, t in log if k == "made"]
    assert [m[:5] for m in made] == ["First", "Third", "Fourt"], made
    assert len(sent) == 3
    assert "Second the car" in " ".join(_says(app)), _says(app)
