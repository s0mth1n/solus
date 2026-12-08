"""BEHAVIOUR-FROM-INS-CHATS.md CHECK lines as message+assertion pairs."""
import asyncio
import re
from tests.test_fixes import make_app, run


def test_i1_reminder_ack_names_time_and_what(tmp_path):
    app, srv = make_app(tmp_path, {"front": [
        {"tool_calls": [("set_reminder", {"minutes": 20,
                                          "text": "call surat"})]},
        {"content": "ok"}]})

    async def go():
        await app.handle({"text": "remind me in 20 minutes to call surat",
                          "message_id": 1})
        await asyncio.sleep(1.5)
    run(asyncio.wait_for(go(), timeout=20))
    acks = [b for k, b in app.tg.sent if k == "text" and "Reminder set" in b]
    assert acks and re.search(r"\d{1,2}:\d{2} [AP]M", acks[0]) \
        and "call surat" in acks[0], app.tg.sent
    srv.stop()


def test_g2_no_praise_opener_no_emoji_no_headers():
    from solus.style import clean_reply
    assert clean_reply("Great question! The answer is 42.") == "The answer is 42."
    assert clean_reply("Absolutely! Sure thing. Done.") == "Done."
    assert clean_reply("Done \U0001F389", "ok") == "Done"
    assert clean_reply("Done \U0001F389", "nice \U0001F389") == "Done \U0001F389"
    assert clean_reply("## Plan\n**First** step") == "Plan\nFirst step"
    assert clean_reply("Sure") == "Sure"      # never empties a reply
    assert clean_reply("Sure, I can do that.") == "I can do that."


def test_d1_quick_question_answered_while_long_turn_runs(tmp_path):
    """dogfood BREAK 1: a quick question during a long reply was queued
    behind it and met with "Still on it". The front answers it now."""
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    app.cfg.quick_lane_after = 0.2
    app.cfg.burst_debounce = 0
    app.cfg.chain_hold = 0
    long_done = []

    async def slow(text, photo_id, reply_to, _queue=True):
        await asyncio.sleep(3)
        long_done.append(1)
    app._front_turn_inner = slow

    async def fake_chat(msgs, **kw):
        return {"content": "Dentist is Monday at 4pm."}
    app.llm.chat = fake_chat

    async def go():
        t1 = asyncio.ensure_future(app._safe_handle(
            {"text": "what's on my plate today, in detail", "message_id": 1}))
        await asyncio.sleep(0.6)
        await app._safe_handle({"text": "when is my dentist?",
                                "message_id": 2})
        answered_before_long = not long_done
        await t1
        return answered_before_long
    early = run(asyncio.wait_for(go(), timeout=20))
    texts = [b for k, b in app.tg.sent if k == "text"]
    assert early, "the quick question waited for the long turn"
    assert any("Monday at 4pm" in t for t in texts), texts
    srv.stop()


def test_d1_quick_lane_real_turn_not_a_fake(tmp_path):
    """dogfood 1b on 3239c20, exact shape: a long turn, a quick question
    at +4s ("how much is 28C in F" was met with the stall message and
    answered after the long reply). The REAL turn machinery runs against
    the real HTTP mock; only the model is slow. The quick answer must
    land first."""
    app, srv = make_app(tmp_path, {
        "front": [{"delay": 5,
                   "content": "Photosynthesis turns light into chemical "
                              "energy."}],
        "quick": [{"content": "28C is 82.4F."}]})
    app.cfg.burst_debounce = 0
    app.cfg.chain_hold = 0

    async def go():
        t1 = asyncio.ensure_future(app._safe_handle(
            {"text": "explain photosynthesis in detail", "message_id": 1}))
        await asyncio.sleep(4)          # the dogfood asked at +4s
        t2 = asyncio.ensure_future(app._safe_handle(
            {"text": "how much is 28C in F", "message_id": 2}))
        await asyncio.sleep(1.5)
        order_mid = [b for k, b in app.tg.sent if k == "text"]
        await asyncio.gather(t1, t2)
        return order_mid
    mid = run(asyncio.wait_for(go(), timeout=40))
    final = [b for k, b in app.tg.sent if k == "text"]
    assert any("82.4F" in t for t in mid), \
        f"quick answer did not land during the long turn: {mid}"
    qi = next(i for i, t in enumerate(final) if "82.4F" in t)
    pi = next((i for i, t in enumerate(final) if "Photosynthesis" in t),
              None)
    assert pi is not None, f"long reply never landed: {final}"
    assert qi < pi, final
    srv.stop()
