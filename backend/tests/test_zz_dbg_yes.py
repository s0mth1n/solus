import asyncio, json, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_core import make_app
from solus.agent import CHAT_SESSION


def run(c):
    return asyncio.run(c)


def _offer_app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "MODEL ANSWER"}] * 3,
                                   "worker": [{"content": "done"}] * 4})
    tid = app.store.task_create(
        "One-page monsoon history PDF",
        "Write a one-page history of the monsoon in India as a PDF", 1)
    app.store.task_finish(tid, "interrupted", "restart", [])
    app.store.kv_set("rerun_offer", json.dumps([tid]))
    app.store.kv_set("rerun_offer_ts", str(time.time()))
    app.store.add_message(CHAT_SESSION, "assistant",
                          'I restarted before I started: "write a one-page '
                          'history of the monsoon". Say the word and I will '
                          "start it.")
    return app, srv, tid


def test_dbg(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "AMEND"}] * 3,
                                  "worker": [{"content": "done"}] * 4})
    tid = app.store.task_create("One-page monsoon history PDF",
                                "Write a one-page history", 1)
    run(app.handle({"text": "okay keep working", "message_id": 900}))
    run(asyncio.sleep(0.4))
    print("\n=== tasks:", [tuple(r) for r in app.store.db.execute(
        "SELECT id, status, title FROM tasks")])
    print("=== sent:", [(k, str(b)[:80]) for k, b in app.tg.sent])
    print("=== reacts:", app.tg.reacts)
    print("=== notes:", [tuple(r) for r in app.store.db.execute(
        "SELECT task_id, text FROM task_notes")])
    srv.stop()
