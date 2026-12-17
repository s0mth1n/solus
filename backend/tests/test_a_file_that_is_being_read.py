"""A file or a voice note says it is being worked on, once.

The photo lane learned this on 12-16: the typing indicator says the app is
busy, not that the picture is being read, so a slow photo turn gets one short
line past PHOTO_WAIT_NOTE. The same machinery was never armed for the two
lanes that need it most (12-17):

- a document is fetched, saved and run through docread before anything is
  said, so a 300-page PDF sat there with no acknowledgement;
- a voice note is transcribed before anything is said, so the FIRST thing he
  saw about his own note was it being read back to him, a minute later.

Same grace, same single slot, one line per turn. Any line he is sent cancels
it, so a turn that answers late never gets the note after the answer, and a
turn that finishes inside the grace never gets it at all.

THE ONCE-NESS IS A PAIR, AND NEITHER HALF CAN BE TESTED ALONE. _arm_wait_note
refuses to arm when the slot is taken, and _photo_wait_note returns unless the
slot is its own task. Remove either one on its own and every test here stays
green, because the other still holds: only removing BOTH reds
test_arming_twice_in_one_turn_is_still_one_line. So do not read a green suite
after touching one guard as proof that guard works, and do not delete one of
them as redundant - it is the other half of a defence that is only real
together.
"""
import asyncio

from solus import agent as agent_mod
from solus.agent import Solus
from solus.config import Config, Provider
from solus.llm import LLM
from solus.store import Store
from test_core import FakeTG


def _app(tmp_path):
    # THE KEY IS DELIBERATELY ABSENT, AND THE NAME SAYS SO (12-17). The
    # provider exists for the config shape only - no test here calls a model,
    # they arm the wait note and check what he is told - so naming a real
    # variable (NIM_KEY) made the file pass only if the machine happened to
    # carry it, which is the ambient state test_test_env_hygiene exists to
    # stop. "NOKEY" is the hygiene rule's own word for a key meant to be
    # absent; nothing is set, and nothing needs to be.
    prov = Provider(name="nim", base_url="https://example.invalid/v1",
                    api_key_env="NIM_NOKEY", model="vision-test", vision=True)
    cfg = Config(telegram_token_env="X", allowed_users=[1],
                 providers=[prov], data_dir=str(tmp_path), max_workers=1,
                 auto_memory=False)
    app = Solus(cfg, Store(cfg.data_dir), LLM(cfg), FakeTG())
    app._extra_tools = []
    return app


def _lines(app):
    return [b for k, b in app.tg.sent if k == "text"]


def test_a_slow_voice_note_says_it_is_listening_once(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_mod, "PHOTO_WAIT_NOTE", 0.05)
    app = _app(tmp_path)

    async def main():
        app._arm_wait_note(agent_mod.VOICE_WAIT_LINE)
        await asyncio.sleep(0.2)
        await asyncio.sleep(0.2)      # twice the threshold, still one line
        return app._photo_wait_task

    task = asyncio.run(main())
    assert _lines(app) == [agent_mod.VOICE_WAIT_LINE], _lines(app)
    assert task is None, "the note should clear itself once it has fired"


def test_a_slow_file_says_it_is_reading_once(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_mod, "PHOTO_WAIT_NOTE", 0.05)
    app = _app(tmp_path)

    async def main():
        app._arm_wait_note(agent_mod.DOC_WAIT_LINE)
        await asyncio.sleep(0.4)

    asyncio.run(main())
    assert _lines(app) == [agent_mod.DOC_WAIT_LINE], _lines(app)


def test_a_turn_that_finishes_inside_the_grace_says_nothing(tmp_path,
                                                           monkeypatch):
    """A wait line on a fast turn is a promise the product is working when it
    has already finished."""
    monkeypatch.setattr(agent_mod, "PHOTO_WAIT_NOTE", 0.3)
    app = _app(tmp_path)

    async def main():
        app._arm_wait_note(agent_mod.DOC_WAIT_LINE)
        await asyncio.sleep(0.02)
        await app._say("Here is what it says.")
        await asyncio.sleep(0.5)      # past the grace: nothing else arrives

    asyncio.run(main())
    assert _lines(app) == ["Here is what it says."], _lines(app)


def test_arming_twice_in_one_turn_is_still_one_line(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_mod, "PHOTO_WAIT_NOTE", 0.05)
    app = _app(tmp_path)

    async def main():
        app._arm_wait_note(agent_mod.DOC_WAIT_LINE)
        app._arm_wait_note(agent_mod.DOC_WAIT_LINE)
        await asyncio.sleep(0.4)

    asyncio.run(main())
    assert _lines(app) == [agent_mod.DOC_WAIT_LINE], _lines(app)


def test_the_voice_lane_arms_the_note_before_it_does_anything(tmp_path,
                                                              monkeypatch):
    """The note is armed on the way in, not after the transcript: a minute of
    nothing is the defect, so the line cannot wait for the work it is about."""
    app = _app(tmp_path)
    armed = []
    monkeypatch.setattr(app, "_arm_wait_note", lambda line: armed.append(line))

    async def main():
        await app._voice({"message_id": 7, "voice_file_id": "v1",
                          "voice_duration": 12, "voice_mime": "audio/ogg"})

    asyncio.run(main())
    assert armed == [agent_mod.VOICE_WAIT_LINE], armed
