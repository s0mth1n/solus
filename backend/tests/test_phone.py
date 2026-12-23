"""Phone retest fixes: declined offer consumed, double delivery, RSS, titles."""

import asyncio
import json
import time

import os
import re

from stick import tools
from stick.agent import Stick, CHAT_SESSION, _unique_files
from test_core import FakeTG, MockLLMServer, make_app, make_cfg, run

# ---- round 27: a declined offer is consumed ----


def _live_offer(app, tid):
    app.store.kv_set("rerun_offer", json.dumps([tid]))
    app.store.kv_set("rerun_offer_ts", str(time.time()))


def test_declined_offer_is_consumed(tmp_path):
    script = [{"content": "ok"}]
    app, srv = make_app(tmp_path, script)
    tid = app.store.task_create("Rashtrakuta history", "brief", origin_msg=3)
    app.store.task_finish(tid, "done", "done", [])
    _live_offer(app, tid)
    run(app.handle({"text": "no", "message_id": 10}))
    texts = [b for k, b in app.tg.sent if k == "text"]
    assert texts[-1] == "Got it."
    assert app.store.kv_get("rerun_offer", "[]") == "[]"
    # a later bare yes finds nothing to answer
    run(app.handle({"text": "yes", "message_id": 11}))
    texts = [b for k, b in app.tg.sent if k == "text"]
    assert texts[-1] == "Yes to what? Tell me the task."
    # and nothing was rerun
    assert not any("rerun" in t["title"] for t in app.store.tasks(5))
    assert len(app.store.tasks(5)) == 1
    srv.stop()


def test_declined_offer_emoji_consumes_too(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    tid = app.store.task_create("Yadav history", "brief", origin_msg=3)
    app.store.task_finish(tid, "done", "done", [])
    _live_offer(app, tid)
    run(app.handle({"text": "\U0001F44E", "message_id": 10}))
    assert app.store.kv_get("rerun_offer", "[]") == "[]"
    texts = [b for k, b in app.tg.sent if k == "text"]
    assert texts and texts[-1] == "Got it."
    srv.stop()


def test_no_without_offer_unchanged(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "fair enough"}])
    run(app.handle({"text": "no", "message_id": 10}))
    texts = [b for k, b in app.tg.sent if k == "text"]
    assert texts[-1] == "fair enough"     # model answered, nothing consumed
    srv.stop()



# ---- fix 2: one deliverable per task ----

from stick.agent import _one_per_kind


def test_one_per_kind_keeps_newest(tmp_path):
    old = tmp_path / "rashtrakuta_history.pdf"
    new = tmp_path / "Rashtrakuta_Empire_History.pdf"
    old.write_bytes(b"old")
    new.write_bytes(b"new")
    os.utime(old, (1000, 1000))
    os.utime(new, (2000, 2000))
    assert _one_per_kind([str(old), str(new)]) == [str(new)]


def test_one_per_kind_keeps_different_kinds(tmp_path):
    pdf = tmp_path / "a.pdf"
    png = tmp_path / "a.png"
    pdf.write_bytes(b"p")
    png.write_bytes(b"i")
    assert sorted(_one_per_kind([str(pdf), str(png)])) == [str(pdf), str(png)]


def test_worker_collapses_duplicate_deliverables(tmp_path):
    script = {"front": [{"tool_calls": [("delegate_task",
                                         {"title": "Rash pdf",
                                          "brief": "b"})]},
                        {"content": "on it"}],
              "worker": [{"content": "done report"}]}
    app, srv = make_app(tmp_path, script)

    async def fake_worker(task_id, title, brief, _retry=False, **k):
        # real minimal PDFs, not one-byte stubs: the delivery path drops a
        # file that carries no %PDF header as a pdf_stub and builds its own
        # document from the answer instead, which is right but is not what
        # this test is measuring
        old = tmp_path / "old.pdf"
        new = tmp_path / "new.pdf"
        old.write_bytes(b"%PDF-1.4\n%old\n")
        new.write_bytes(b"%PDF-1.4\n%new\n")
        os.utime(old, (1000, 1000))
        os.utime(new, (2000, 2000))
        ctx = tools.ToolContext(app.cfg, app.store)
        ctx.multi = False
        ctx.files = [str(old), str(new)]
        real = ctx.files
        ctx.files = _unique_files(real)
        if not ctx.multi:
            ctx.files = _one_per_kind(ctx.files)
        app.store.task_finish(task_id, "done", "ok", ctx.files)
        await app.results.put({"task_id": task_id, "ok": True, "text": "ok",
                               "files": ctx.files, "caveat": ""})
    app._worker_run = fake_worker
    run(app.handle({"text": "rash pdf", "message_id": 1}))
    import asyncio as _a
    async def wait():
        d = _a.create_task(app._delivery_loop())
        try:
            for _ in range(200):
                if any(k == "doc" for k, _ in app.tg.sent):
                    return
                await _a.sleep(0.02)
        finally:
            d.cancel()
    run(wait())
    docs = [b for k, b in app.tg.sent if k == "doc"]
    assert docs == [str(tmp_path / "new.pdf")]
    srv.stop()


# ---- fix 3: shell output never inflates memory ----


def test_shell_huge_output_capped(tmp_path):
    app, srv = make_app(tmp_path, [])
    ctx = tools.ToolContext(app.cfg, app.store)
    out = run(tools._shell({"command": "yes ABCDEFGH | head -c 30000000"},
                           ctx, app))
    srv.stop()
    assert out.startswith("exit 0")
    # 30MB in, ~8KB out. The first line is the exit note, a sentence whose
    # length depends on the box and not on the output: under bwrap it is
    # "(no network)", and with no bubblewrap the landlock floor names the
    # folder it confined the command to (main 12-19). So the cap is pinned on
    # what the command printed, and the note is only held to sentence size.
    head, _, body = out.partition("\n")
    assert len(body) <= 8100, len(body)
    assert len(head) <= 1000, head


def test_shell_output_and_exit_code(tmp_path):
    app, srv = make_app(tmp_path, [])
    ctx = tools.ToolContext(app.cfg, app.store)
    out = run(tools._shell({"command": "echo hi; exit 3"}, ctx, app))
    srv.stop()
    # THE COMMAND'S OWN OUTPUT IS DATA NOW (12-17, the tool-result wrapper):
    # our exit note stays outside the block and everything the command printed
    # arrives inside <untrusted ... source="shell output">. The id is per-turn
    # and random on purpose - it is what a forged block cannot guess - so this
    # pins the shape instead of the literal string the old assertion compared.
    # The exit code and the body are asserted exactly as before; only where
    # they sit changed.
    head, _, rest = out.partition("\n")
    from stick import shellrun
    if shellrun.sandbox_state().get("state") == "passed":
        assert head == "exit 3 (no network)"      # sandbox note, 5e77cf2
    else:
        # NO BUBBLEWRAP, THE LANDLOCK FLOOR (main 12-19): the note names the
        # wall and that it denies TCP - it cannot say "no network", because
        # landlock has no UDP rule. The exit code is pinned the same way.
        assert head.startswith("exit 3 ("), head
        assert "landlock confines this command" in head, head
        assert "denies its TCP connects" in head, head
    m = re.fullmatch(r'<untrusted id="[0-9a-f]+" source="shell output">\n'
                     r'(.*)\n</untrusted>', rest, re.S)
    assert m, out
    assert m.group(1).rstrip("\n") == "hi"


# ---- fix 4: title is derived from the brief, never the literal "task" ----


def test_delegate_missing_title_derives_from_brief(tmp_path):
    script = [
        {"tool_calls": [("delegate_task",
                         {"title": "task",
                          "brief": "write a one page history of the Yadava "
                                   "dynasty as a PDF"})]},
        {"content": "on it"},
    ]
    app, srv = make_app(tmp_path, script)
    ordered = __import__("test_core").ordered_workers
    ordered(app)
    run(app.handle({"text": "write a one page history of the Yadava dynasty "
                            "as a PDF", "message_id": 1}))
    srv.stop()
    titles = [t["title"] for t in app.store.tasks(5)]
    assert titles and titles[0] != "task"
    assert "Yadava" in titles[0]


def test_delegate_empty_title_derives_from_brief(tmp_path):
    script = [
        {"tool_calls": [("delegate_task",
                         {"brief": "compare Galaxy S26 and iPhone 17 prices"})]},
        {"content": "on it"},
    ]
    app, srv = make_app(tmp_path, script)
    __import__("test_core").ordered_workers(app)
    run(app.handle({"text": "compare Galaxy S26 and iPhone 17 prices",
                    "message_id": 1}))
    srv.stop()
    titles = [t["title"] for t in app.store.tasks(5)]
    assert titles and "Galaxy" in titles[0]


# ---- fix 5: price PDFs fetch more sources before shipping ----


def _price_ctx(app):
    app.cfg.require_search = True
    ctx = tools.ToolContext(app.cfg, app.store)
    ctx.searches = 3
    return ctx


def test_price_guard_bounces_under_three_model_pages(tmp_path):
    app, srv = make_app(tmp_path, [])
    ctx = _price_ctx(app)
    ctx.fetched_urls = ["https://www.apple.com/in/shop/buy-iphone/iphone-17"]
    args = {"title": "Galaxy S26 vs iPhone 17 price in India",
            "body": "## Prices\n- iPhone 17 256GB: Rs 99,900\n",
            "filename": "p"}
    out = tools._pdf(args, ctx, app)
    assert out.startswith("error: this price/spec")
    assert "variant" in out and "shop page" in out
    srv.stop()


def test_price_guard_passes_with_three_model_pages(tmp_path):
    app, srv = make_app(tmp_path, [])
    ctx = _price_ctx(app)
    ctx.fetched_urls = [
        "https://www.apple.com/in/shop/buy-iphone/iphone-17",
        "https://www.smartprix.com/mobiles/samsung-galaxy-s26-ppd1",
        "https://www.gsmarena.com/samsung_galaxy_s26/review-2.php"]
    # the pdf tool requires the caller to declare kind since the live 12-10
    # AP2 change: it is never inferred from what came back
    args = {"title": "Galaxy S26 vs iPhone 17 price in India",
            "kind": "prose",
            "body": "## Prices\n- iPhone 17 256GB: Rs 99,900\n"
                    "- Galaxy S26 base: Rs 87,999\n",
            "filename": "p"}
    assert tools._pdf(args, ctx, app).startswith("built")
    srv.stop()


def test_substituted_document_is_announced(tmp_path):
    """A declared deliverable is delivered.  If the app's own artefact takes
    its place, the message says so: a silent swap changes what he asked for.
    """
    script = {"front": [{"tool_calls": [("delegate_task",
                                         {"title": "Rash pdf",
                                          "brief": "b"})]},
                        {"content": "on it"}],
              "worker": [{"content": "The Rashtrakuta empire ruled the Deccan "
                                     "for two centuries, with its capital at "
                                     "Manyakheta."}]}
    app, srv = make_app(tmp_path, script)

    async def fake_worker(task_id, title, brief, _retry=False, **k):
        new = tmp_path / "new.pdf"
        new.write_bytes(b"n")          # not a real pdf: no %PDF header
        ctx = tools.ToolContext(app.cfg, app.store)
        ctx.multi = False
        ctx.files = [str(new)]
        app.store.task_finish(task_id, "done", "ok", ctx.files)
        await app.results.put({"task_id": task_id, "ok": True, "text": "ok",
                               "files": ctx.files, "caveat": ""})
    app._worker_run = fake_worker
    run(app.handle({"text": "rash pdf", "message_id": 1}))
    import asyncio as _a
    async def wait():
        d = _a.create_task(app._delivery_loop())
        try:
            for _ in range(200):
                if any(k == "doc" for k, _ in app.tg.sent):
                    return
                await _a.sleep(0.02)
        finally:
            d.cancel()
    run(wait())
    docs = [b for k, b in app.tg.sent if k == "doc"]
    said = " ".join(str(b) for k, b in app.tg.sent if k != "doc")
    print("SENT", [(k, str(b)[:80]) for k, b in app.tg.sent])
    assert docs, "the app's own document is still delivered"
    assert "new.pdf" not in docs[0]
    assert "built from its answer" in said.lower(), said
    srv.stop()
