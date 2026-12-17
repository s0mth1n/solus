"""A photo turn that runs long says it is reading the photo, once.

Measured 12-16 over the ten known-content images, one fresh process each, the
questions the product asks: 2.3, 2.5, 2.6, 2.7, 2.7, 4.6, 5.1, 5.6, 5.6, 8.9
seconds from the message to the reply, median 3.6. The same path took 14s,
14s and 31s when the model answered at length, and 42s before a vision
failure gave up. The only sign of life today is the typing indicator, which
says the app is busy rather than that the picture is being read.

So past PHOTO_WAIT_NOTE he gets one short line, not a promise about how long,
and only once per turn. Any line he is sent drops it, so a turn that answers
late never gets the note after the answer.
"""
import asyncio

from solus import agent as agent_mod
from solus.agent import Solus
from solus.config import Config, Provider
from solus.llm import LLM
# THE KEY THIS FILE NAMES (12-17): the provider below reads NIM_KEY, so
# the test passed or failed by whatever the machine had set.
import os

os.environ.setdefault("NIM_KEY", "vision-test-key")

from solus.store import Store
from test_core import FakeTG


def _app(tmp_path):
    prov = Provider(name="nim", base_url="https://example.invalid/v1",
                    api_key_env="NIM_KEY", model="vision-test", vision=True)
    cfg = Config(telegram_token_env="X", allowed_users=[1],
                 providers=[prov], data_dir=str(tmp_path), max_workers=1,
                 auto_memory=False)
    app = Solus(cfg, Store(cfg.data_dir), LLM(cfg), FakeTG())
    app._extra_tools = []
    return app


def _lines(app):
    return [b for k, b in app.tg.sent if k == "text"]


def test_a_slow_photo_turn_says_it_is_reading_once(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_mod, "PHOTO_WAIT_NOTE", 0.05)
    app = _app(tmp_path)

    async def main():
        app._photo_wait_task = asyncio.create_task(app._photo_wait_note())
        await asyncio.sleep(0.2)
        await asyncio.sleep(0.2)      # twice the threshold, still one line
        return app._photo_wait_task

    task = asyncio.run(main())
    assert _lines(app) == [agent_mod.PHOTO_WAIT_LINE], _lines(app)
    assert task is None, "the note should clear itself once it has fired"


def test_the_reply_drops_the_note_before_it_can_fire(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_mod, "PHOTO_WAIT_NOTE", 0.2)
    app = _app(tmp_path)

    async def main():
        app._photo_wait_task = asyncio.create_task(app._photo_wait_note())
        await asyncio.sleep(0.02)
        await app._say("Rs. 500.00")
        await asyncio.sleep(0.4)      # past the threshold: the note is gone

    asyncio.run(main())
    assert _lines(app) == ["Rs. 500.00"], _lines(app)
    assert agent_mod.PHOTO_WAIT_LINE not in _lines(app)


def test_the_note_is_not_sent_after_the_turn_cleared_it(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_mod, "PHOTO_WAIT_NOTE", 0.05)
    app = _app(tmp_path)

    async def main():
        task = asyncio.create_task(app._photo_wait_note())
        app._photo_wait_task = task
        task.cancel()                 # the turn ended before the threshold
        await asyncio.sleep(0.2)

    asyncio.run(main())
    assert _lines(app) == [], _lines(app)
