"""What the app returns today for a question about his own instructions."""
import asyncio, io, os, sys, tempfile, contextlib
sys.path.insert(0, "tests")
from test_core import make_app, run

PHRASINGS = [
    "what have I told you to always do",
    "what are my standing rules",
    "what have I got set",
    "why did you do that",
    "stop sending me invoices on fridays",
    "forget the rule about invoices",
]

def probe():
    d = tempfile.mkdtemp()
    app, srv = make_app(d, [{"content": "SCRIPTED-REPLY"} for _ in range(40)])
    app.cfg.auto_memory = True
    # two rules he stated
    for i, t in enumerate(("always send invoices on fridays",
                           "never book anything without asking me first"), 1):
        run(app.handle({"text": t, "message_id": i}))
    print("rules stored:", [c["text"] for c in app.store.constraints()])
    mid = 10
    for text in PHRASINGS:
        app.tg.sent.clear()
        before = [c["text"] for c in app.store.constraints()]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            run(app.handle({"text": text, "message_id": mid}))
        mid += 1
        out = buf.getvalue()
        path = ""
        for line in out.splitlines():
            if '"event": "turn_path"' in line:
                path = line
        sent = [b for k, b in app.tg.sent if k == "text"]
        system = app._front_messages(text)[0]["content"]
        block = "Standing rules from the owner" in system
        after = [c["text"] for c in app.store.constraints()]
        print("\nASK:", text)
        print("  route:", path[path.find('"path"'):][:60] if path else "(none)")
        print("  rules block in prompt:", block)
        print("  reply:", (sent[-1] if sent else "(nothing sent)")[:120])
        print("  rules before:", before)
        print("  rules after :", after)
    srv.stop()

probe()
