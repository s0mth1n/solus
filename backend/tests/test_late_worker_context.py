import asyncio
import os
import sys
import tempfile
import time
from pathlib import Path

from test_core import make_app
from solus.agent import _late_brief_label


def test_late_brief_label_uses_short_first_clause_and_word_boundary():
    assert _late_brief_label("backup comparison") == "backup comparison"
    assert _late_brief_label(
        "Make me a PDF comparing Restic and Borg for my backup setup. "
        "Also include lengthy pricing notes and a source list.") == (
            "PDF comparing Restic and Borg for your backup setup")
    clipped = _late_brief_label(
        "Make me a very detailed PDF comparing many different backup options "
        "for a small team with prices, citations, and a full analysis.",
        limit=40)
    assert len(clipped) <= 40
    assert clipped == "very detailed PDF comparing many"


def test_late_worker_result_names_brief_when_title_is_ambiguous(tmp_path):
    script = {
        "front": [],
        "worker": [
            {"delay": 1.5, "tool_calls": [("pdf", {
                "kind": "prose", "title": "Restic vs Borg backup comparison",
                "body": "## Comparison\nRestic is simpler; Borg is flexible.\n"
                        "## Recommendation\nRestic for a small team.",
                "pick": "Restic", "filename": "backup-tool-comparison.pdf",
                "sources": ["example-source, 2026"]})]},
            {"tool_calls": [("file_done", {
                "path": "out/backup-tool-comparison.pdf"})]},
            {"content": "Here is the PDF.\nSTATUS: DONE"},
        ],
    }
    app, srv = make_app(tmp_path, script)
    app.cfg.burst_debounce = 0.1
    app.cfg.chain_hold = 0.0
    app.cfg.chain_max_hold = 0.0

    async def no_redirect(text, task):
        return False
    app._is_steer = no_redirect
    events = []
    t0 = time.monotonic()
    def mark(kind, **fields):
        events.append((time.monotonic() - t0, kind, fields))

    old_send = app.tg.send
    async def send(text, *args, **kwargs):
        result = await old_send(text, *args, **kwargs)
        mark("text", text=text)
        return result
    app.tg.send = send
    old_doc = app.tg.send_document
    async def send_document(path, *args, **kwargs):
        result = await old_doc(path, *args, **kwargs)
        mark("document", path=path, caption=kwargs.get("caption"),
             name=kwargs.get("name"))
        return result
    app.tg.send_document = send_document

    async def wait_for(pred, timeout=12):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if pred():
                return True
            await asyncio.sleep(0.01)
        return False

    async def go():
        delivery = asyncio.create_task(app._delivery_loop())
        try:
            await app._route({
                "text": "Make me a PDF comparing Restic and Borg for my backup setup.",
                "message_id": 100})
            assert await wait_for(lambda: bool(app.store.tasks()))
            task_id = int(app.store.tasks()[0]["id"])
            assert await wait_for(lambda: any(
                "background worker" in str(
                    (request.get("messages") or [{}])[0].get("content", ""))
                for request in srv.requests))
            # The title may be generic even though the stored task brief is
            # specific. Keep the original message and brief unchanged.
            app.store.db.execute(
                "UPDATE tasks SET title=? WHERE id=?", ("the PDF", task_id))
            app.store.db.commit()
            assert app.store.task_get(task_id)["brief"] == (
                "Make me a PDF comparing Restic and Borg for my backup setup.")
            srv.script["front"] = [
                {"content": "The Moon's phases come from our changing view "
                            "of its sunlit half."},
                {"content": "A solar eclipse blocks the Sun; a lunar eclipse "
                            "darkens the Moon."},
            ]
            mark("worker_in_flight", task_id=task_id)
            await app._route({"text": "Could you explain why the Moon has phases?",
                              "message_id": 101})
            assert await wait_for(lambda: any(
                kind == "text" and "Moon's phases" in fields.get("text", "")
                for _, kind, fields in events))
            await asyncio.sleep(0.35)
            await app._route({"text": "What is the difference between a solar and lunar eclipse?",
                              "message_id": 102})
            assert await wait_for(lambda: any(
                kind == "text" and "solar eclipse blocks" in fields.get("text", "")
                for _, kind, fields in events))
            assert await wait_for(lambda:
                app.store.task_get(task_id)["status"] != "running")
            await asyncio.sleep(0.1)
            texts = [(when, fields["text"]) for when, kind, fields in events
                     if kind == "text"]
            later1 = next(i for i, (_, text) in enumerate(texts)
                          if "Moon's phases" in text)
            later2 = next(i for i, (_, text) in enumerate(texts)
                          if "solar eclipse blocks" in text)
            late = next((when, text) for when, text in texts
                        if "Here is the PDF." in text)
            assert later1 < later2 < next(i for i, (_, text) in enumerate(texts)
                                           if "This answers your earlier message about the PDF comparing" in text)
            first_line = late[1].splitlines()[0]
            assert first_line == (
                "This answers your earlier message about the PDF comparing "
                "Restic and Borg for your backup setup - here it is."), first_line
            assert "Here is the PDF." in late[1]
            doc = next(fields for _, kind, fields in events if kind == "document")
            assert doc["name"] == "backup-tool-comparison.pdf" or \
                   str(doc["path"]).endswith("backup-tool-comparison.pdf")
            assert late[0] > texts[next(i for i, (_, text) in enumerate(texts)
                                        if "solar eclipse blocks" in text)][0]
        finally:
            delivery.cancel()

    try:
        asyncio.run(asyncio.wait_for(go(), timeout=30))
    finally:
        srv.stop()
