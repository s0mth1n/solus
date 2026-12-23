"""Board row 143: an edited message reruns from there (VISION design rule 1,
Delegation: redirecting stops the old job and starts the new one).

Telegram redelivers an edit under the message's old id. Before this, the new
wording was answered but never stored, and a run the old wording started kept
going. Now an edit to his latest message sets that exchange aside (kept, not
deleted), stops what it started and answers the new wording; an edit to an
older message is read as a change; a cosmetic edit gets one reaction."""
import asyncio

from test_core import make_app, run

ASK = "suggest a name for my grey cat"
EDIT = "suggest a name for my black cat"


def _rows(app, session="chat"):
    return [(r[0], r[1]) for r in app.store.db.execute(
        "SELECT role, content FROM messages WHERE session=? ORDER BY id",
        (session,)).fetchall()]


def _archived(app, session):
    return app.store.db.execute(
        "SELECT role, content, origin_id FROM history_archive WHERE session=?"
        " ORDER BY id", (session,)).fetchall()


def _total(app):
    return (app.store.db.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
            + app.store.db.execute(
                "SELECT COUNT(*) FROM history_archive").fetchone()[0])


def _req_text(body):
    return "\n".join(str(m.get("content") or "") for m in body["messages"])


def _turn(app, text, mid, edited=False):
    item = {"text": text, "message_id": mid}
    if edited:
        item["edited"] = True
    run(app._turn(item))


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def test_an_edit_to_his_latest_message_reruns_from_there(tmp_path):
    app, srv = make_app(tmp_path, {"front": [
        {"content": "How about Smoky?"},
        {"content": "How about Shadow?"}]})
    try:
        _turn(app, ASK, 5)
        assert any("Smoky" in c for _r, c in _rows(app)), _rows(app)
        _turn(app, EDIT, 5, edited=True)
        live = " ".join(c for _r, c in _rows(app))
        assert "black cat" in live, live
        assert "grey cat" not in live, live
        assert "Smoky" not in live, live
        last = _req_text(srv.requests[-1])
        assert "black cat" in last and "Smoky" not in last, last[-800:]
        assert "grey cat" not in last, last[-800:]
    finally:
        srv.stop()


def test_the_old_rows_are_archived_not_deleted(tmp_path):
    app, srv = make_app(tmp_path, {"front": [
        {"content": "How about Smoky?"},
        {"content": "How about Shadow?"}]})
    try:
        _turn(app, ASK, 5)
        before = _total(app)
        _turn(app, EDIT, 5, edited=True)
        assert _total(app) >= before
        arch = _archived(app, "edited:5")
        assert arch, "nothing was archived"
        assert any(r[0] == "user" and "grey cat" in r[1] for r in arch), arch
        assert all(r[2] for r in arch), arch
        # set aside, not a conversation he had
        ids = [x["id"] for x in app.store.list_sessions()["sessions"]]
        assert "edited:5" not in ids, ids
    finally:
        srv.stop()


def test_a_running_task_from_the_old_wording_is_stopped(tmp_path):
    app, srv = make_app(tmp_path, {"front": [
        {"content": "How about Smoky?"},
        {"content": "How about Shadow?"}]})
    try:
        _turn(app, ASK, 5)
        tid = _new_task(app, 5, "cat name list")

        async def go():
            w = asyncio.ensure_future(asyncio.sleep(60))
            app.workers[tid] = w
            await app._turn({"text": EDIT, "message_id": 5, "edited": True})
            await asyncio.sleep(0)
            return w
        w = asyncio.run(go())
        assert w.cancelled()
        assert app.store.task_get(tid)["status"] == "cancelled"
        said = " ".join(_texts(app))
        assert 'I stopped "cat name list"' in said, said
    finally:
        srv.stop()


def _new_task(app, origin, title):
    return app.store.task_create(title, "brief", origin_msg=origin)


def test_a_finished_task_is_named_as_done(tmp_path):
    app, srv = make_app(tmp_path, {"front": [
        {"content": "How about Smoky?"},
        {"content": "How about Shadow?"}]})
    try:
        _turn(app, ASK, 5)
        tid = _new_task(app, 5, "cat name list")
        app.store.task_finish(tid, "done", "ten names", [])
        _turn(app, EDIT, 5, edited=True)
        said = " ".join(_texts(app))
        assert '"cat name list" already finished' in said, said
        assert "stays as it is" in said, said
        assert "I stopped" not in said, said
    finally:
        srv.stop()


def test_an_edit_to_an_older_message_is_read_as_a_change(tmp_path):
    app, srv = make_app(tmp_path, {"front": [
        {"content": "How about Smoky?"},
        {"content": "Cats sleep a lot."},
        {"content": "Then Shadow suits."}]})
    try:
        _turn(app, ASK, 5)
        _turn(app, "why do cats sleep so much", 6)
        _turn(app, EDIT, 5, edited=True)
        assert not _archived(app, "edited:5")
        live = [c for r, c in _rows(app) if r == "user"]
        note = [c for c in live if "changed an earlier message" in c]
        assert note and "grey cat" in note[0] and "black cat" in note[0], live
        assert len(note) == 1, live
        last = _req_text(srv.requests[-1])
        assert "changed an earlier message" in last, last[-800:]
    finally:
        srv.stop()


def test_an_edit_inside_the_summary_is_not_rewound(tmp_path):
    app, srv = make_app(tmp_path, {"front": [
        {"content": "How about Smoky?"},
        {"content": "Then Shadow suits."}]})
    try:
        _turn(app, ASK, 5)
        top = app.store.db.execute(
            "SELECT MAX(id) FROM messages").fetchone()[0]
        app.store.chat_summary_set("He asked for a cat name.", top, "chat")
        _turn(app, EDIT, 5, edited=True)
        assert not _archived(app, "edited:5")
        live = [c for r, c in _rows(app) if r == "user"]
        assert any("changed an earlier message" in c for c in live), live
    finally:
        srv.stop()


def test_a_cosmetic_edit_changes_nothing(tmp_path):
    app, srv = make_app(tmp_path, {"front": [
        {"content": "How about Smoky?"},
        {"content": "SHOULD NOT BE ASKED"}]})
    try:
        _turn(app, "Suggest a name for my grey cat", 5)
        n_req = len(srv.requests)
        rows = _rows(app)
        _turn(app, "suggest a name for my grey cat.", 5, edited=True)
        assert len(srv.requests) == n_req
        assert _rows(app) == rows
        assert not _archived(app, "edited:5")
        assert "SHOULD NOT BE ASKED" not in " ".join(_texts(app))
    finally:
        srv.stop()


def test_the_replaced_wording_is_not_recalled(tmp_path):
    app, srv = make_app(tmp_path, {"front": [
        {"content": "How about Smoky?"},
        {"content": "How about Shadow?"}]})
    try:
        _turn(app, ASK, 5)
        _turn(app, EDIT, 5, edited=True)
        assert _archived(app, "edited:5")
        hits = app.store.history_search("grey cat")
        assert not any("grey cat" in str(h) for h in hits), hits
    finally:
        srv.stop()


def test_a_slash_word_still_rewinds_nothing(tmp_path):
    app, srv = make_app(tmp_path, {"front": [
        {"content": "How about Smoky?"},
        {"content": "Okay."}, {"content": "Okay."}]})
    try:
        _turn(app, ASK, 5)
        before = _rows(app)
        _turn(app, "/rewind 2", 6)
        _turn(app, "/undo", 7)
        assert app.store.db.execute(
            "SELECT COUNT(*) FROM history_archive WHERE session LIKE "
            "'edited:%'").fetchone()[0] == 0
        assert all(r in _rows(app) for r in before)
    finally:
        srv.stop()


def test_the_same_edit_handed_in_twice_is_answered_once(tmp_path):
    app, srv = make_app(tmp_path, {"front": [
        {"content": "How about Smoky?"},
        {"content": "How about Shadow?"},
        {"content": "SHOULD NOT BE ASKED"}]})
    try:
        _turn(app, ASK, 5)
        _turn(app, EDIT, 5, edited=True)
        n_req = len(srv.requests)
        _turn(app, EDIT, 5, edited=True)
        assert len(srv.requests) == n_req
        assert "SHOULD NOT BE ASKED" not in " ".join(_texts(app))
    finally:
        srv.stop()
