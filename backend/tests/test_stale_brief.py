import asyncio
from test_core import make_app, run


def _deleg(title, brief, **k):
    return {"tool_calls": [("delegate_task", {"title": title, "brief": brief, **k})]}


def _app(tmp_path, front):
    app, srv = make_app(tmp_path, {"front": front, "worker": [{"content": "done"}]})
    tid = app.store.task_create(
        "How many files are in your workspace",
        "Count the files in your workspace and tell me how many there are", 1)
    app.store.task_finish(tid, "done", "There are 12 files.", [])
    return app, srv


CUR = ("use the files toolset to make a text file notes.txt with the word "
       "world, then read it back")


def test_old_workspace_task_never_replaces_the_new_brief(tmp_path):
    front = [_deleg("How many files are in your workspace",
                    "Count the files in your workspace and tell me how many"),
             _deleg("How many files are in your workspace",
                    "Count the files in your workspace"),
             {"content": "On it."}]
    app, srv = _app(tmp_path, front)

    async def go():
        await app.handle({"text": CUR, "message_id": 70})
        await asyncio.sleep(0.3)
    run(go())
    new = app.store.recent_task_texts(1)[0]
    assert "workspace" not in (new["title"] + new["brief"]).lower().split("scope:")[0]
    assert "notes.txt" in new["brief"]
    srv.stop()


def test_old_title_with_new_brief_is_rebuilt(tmp_path):
    front = [_deleg("How many files are in your workspace", CUR),
             _deleg("How many files are in your workspace", CUR),
             {"content": "On it."}]
    app, srv = _app(tmp_path, front)

    async def go():
        await app.handle({"text": CUR, "message_id": 71})
        await asyncio.sleep(0.3)
    run(go())
    new = app.store.recent_task_texts(1)[0]
    assert "workspace" not in new["title"].lower(), new["title"]
    srv.stop()


def _old_tasks(app):
    for title, brief in (
            ("Write a night-shift baker story",
             "Write a 250-word story about a night-shift baker and save it as a text file"),
            ("How many files are in your workspace",
             "Count the files in your workspace and report how many there are, save the count as a text file")):
        tid = app.store.task_create(title, brief, 1)
        app.store.task_finish(tid, "done", "ok", [])


def test_new_single_file_request_never_revises_an_old_task(tmp_path):
    front = [_deleg("Make notes", CUR), {"content": "On it."}]
    app, srv = make_app(tmp_path, {"front": front, "worker": [{"content": "done"}]})
    _old_tasks(app)
    before = len(app.store.recent_task_texts(50))

    async def go():
        await app.handle({"text": CUR, "message_id": 80})
        await asyncio.sleep(0.4)
    run(go())
    rows = app.store.recent_task_texts(50)
    assert len(rows) == before + 1
    new = rows[0]
    assert "revised" not in new["title"].lower()
    assert "baker" not in new["brief"].lower() and "workspace" not in new["brief"].lower()
    srv.stop()


def test_real_revision_of_a_finished_task_still_works(tmp_path):
    from stick.agent import _NEW_FILE_ASK, _REFERS_BACK
    assert _NEW_FILE_ASK.search("make a text file notes.txt with the word world")
    assert not _NEW_FILE_ASK.search("make the Chera comparison include prices")
    assert _REFERS_BACK.search("make that file again with the word moon")


def test_list_reply_is_delivered_whole_not_cut_mid_item():
    from stick.agent import _report_reply, _answer_reply
    inline = ("Files found in Download: 1. 2026-12-07_06-17-02_813.hprof (51.06 MB) "
              "2. a.pdf (1 MB) 3. b.zip (3 MB) 4. c.jpg (2 MB) 5. d.txt (1 KB)")
    out = _report_reply(inline)
    assert "5. d.txt" in out and out.endswith("(1 KB)")
    lines = "Files:\n" + "\n".join(f"{i}. file{i}.txt" for i in range(1, 15))
    out = _report_reply(lines)
    assert "14. file14.txt" in out
    assert "14. file14.txt" in _answer_reply(lines)
    prose = " ".join(f"Sentence number {i} is here." for i in range(10))
    assert _report_reply(prose) == prose


def test_text_file_task_never_needs_a_pdf():
    from stick.agent import _wants_pdf
    assert not _wants_pdf("Make notes", "make notes.txt with the word world, then read it back and report the content")
    assert not _wants_pdf("Notes", "write a text file with a short report of the day")
    assert _wants_pdf("Brief", "make a pdf report of the monsoon")
    assert _wants_pdf("Itinerary", "plan a guide to Kerala")


def test_stale_bounce_is_not_a_failed_call_and_paraphrase_is_fine():
    from stick.agent import _words, _GENERIC_BRIEF
    for w in ("containing", "named", "return", "directory", "phone"):
        assert w in _GENERIC_BRIEF
