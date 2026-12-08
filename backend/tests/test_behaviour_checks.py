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
