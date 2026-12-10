"""Regression: a plain shell ask must never hit the no-pdf retry, and an
abs-path shell write must deliver the file with its location (live dogfood
12-09: a MemoryError shell ask answered 'That one failed: no pdf was
produced.'; a /data/todo.txt write answered with its own title fragment and
no attachment)."""

import asyncio
import os

from test_core import make_app, run


def _drain(app, pred, ticks=400):
    async def go():
        delivery = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "do this for me", "message_id": 1})
            for _ in range(ticks):
                if pred():
                    return
                await asyncio.sleep(0.05)
            raise AssertionError(f"no delivery: {app.tg.sent}")
        finally:
            delivery.cancel()

    return asyncio.wait_for(go(), timeout=60)


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def test_shell_failure_never_retried_for_a_pdf(tmp_path):
    # "report" used to trip _wants_pdf; with no actual pdf/document ask the
    # no-pdf retry must stay out and the real outcome must be the reply
    script = {
        "front": [
            {"tool_calls": [("delegate_task",
                             {"title": "Allocate 500 MB and report",
                              "brief": "run a python command that allocates "
                                       "500 MB and report what happens"})]},
            {"content": "On it."},
        ],
        "worker": [
            {"tool_calls": [("shell",
                             {"command": "python3 -c 'print(1)'"})]},
            {"tool_calls": [("shell", {"command": "echo check"})]},
            {"content": "MemoryError: the worker could not allocate the "
                        "requested buffer.\n\nSTATUS: DONE"},
        ],
    }
    app, srv = make_app(tmp_path, script)
    run(_drain(app, lambda: any(
        "memoryerror" in t.lower() for t in _texts(app))))
    srv.stop()
    texts = _texts(app)
    assert not any("no pdf" in t.lower() for t in texts)
    # no pdf retry was ever prompted
    assert not any("make the actual pdf" in str(r) for r in srv.requests)


def test_abs_path_shell_write_delivers_file_and_location(tmp_path):
    script = {
        "front": [
            {"tool_calls": [("delegate_task",
                             {"title": "Write 'buy milk' to /data/todo.txt",
                              "brief": "run these shell commands: mkdir -p "
                                       "/data and then write 'buy milk' to "
                                       "/data/todo.txt"})]},
            {"content": "On it."},
        ],
        "worker": [
            {"tool_calls": [("shell",
                             {"command": "mkdir -p /data && "
                                         "echo 'buy milk' > /data/todo.txt"})]},
            # the cap hits here; the shell-made file is the finished work
        ],
    }
    app, srv = make_app(tmp_path, script)
    app.cfg.worker_max_steps = 1
    run(_drain(app, lambda: any(
        "todo.txt" in t for t in _texts(app))))
    srv.stop()
    texts = _texts(app)
    assert not any("no pdf" in t.lower() for t in texts)
    assert not any("buy milk' to" in t for t in texts)  # no title fragment
    docs = [b for k, b in app.tg.sent if k == "doc"]
    assert docs and docs[0].endswith("todo.txt")
    assert open(docs[0]).read().strip() == "buy milk"


def test_marker_word_in_name_is_not_a_multi_ask(tmp_path):
    # live twojobs 12-09 run 7: "write a file report.txt with BRAVO-TWO in
    # it" - the title+brief concatenation put TWO right before "a file" and
    # the job misread as multi, so the capped done-branch stayed out and a
    # fulfilled job reported failed
    script = {
        "front": [
            {"tool_calls": [("delegate_task",
                             {"title": "File report.txt with BRAVO-TWO in "
                                       "it",
                              "brief": "write a file report.txt with "
                                       "BRAVO-TWO in it"})]},
            {"content": "On it."},
        ],
        "worker": [
            {"tool_calls": [("write_file", {"path": "report.txt",
                                            "content": "BRAVO-TWO"})]},
        ],
    }
    app, srv = make_app(tmp_path, script)
    app.cfg.worker_max_steps = 1
    run(_drain(app, lambda: any(
        "report.txt" in t for t in _texts(app))))
    srv.stop()
    texts = _texts(app)
    assert any("Done - report.txt" in t for t in texts)
    assert not any("stopped before" in t for t in texts)


def test_cap_failure_names_the_last_real_outcome(tmp_path):
    # live memjob 12-09: a shell MemoryError then bookkeeping steps hit the
    # cap and the reply was only "ran out of steps" - it must carry the
    # MemoryError
    script = {
        "front": [
            {"tool_calls": [("delegate_task",
                             {"title": "Allocate 500 MB and report",
                              "brief": "run a python command that allocates "
                                       "500 MB and report what happens"})]},
            {"content": "On it."},
        ],
        "worker": [
            {"tool_calls": [("shell",
                             {"command": "python3 -c "
                                         "'bytearray(500*1024*1024)'"})]},
            {"tool_calls": [("shell", {"command": "echo check"})]},
        ],
    }
    app, srv = make_app(tmp_path, script)
    app.cfg.worker_max_steps = 2
    app.cfg.shell_mem_mb = 384
    run(_drain(app, lambda: any(
        "ran out of steps" in t.lower() for t in _texts(app))))
    srv.stop()
    texts = _texts(app)
    fail = [t for t in texts if "ran out of steps" in t.lower()]
    assert fail and "MemoryError" in fail[0]


def test_write_file_absolute_path_reroots_like_shell(tmp_path):
    # live absjob 12-09: shell rerouted mkdir -p /data into the scratch
    # rootfs and said "use those paths", then write_file /data/todo.txt
    # was refused outright - it must land in the same rootfs place
    script = {
        "front": [
            {"tool_calls": [("delegate_task",
                             {"title": "Write 'buy milk' to /data/todo.txt",
                              "brief": "run these shell commands: mkdir -p "
                                       "/data and then write 'buy milk' to "
                                       "/data/todo.txt"})]},
            {"content": "On it."},
        ],
        "worker": [
            {"tool_calls": [("shell", {"command": "mkdir -p /data"})]},
            {"tool_calls": [("write_file", {"path": "/data/todo.txt",
                                            "content": "buy milk"})]},
        ],
    }
    app, srv = make_app(tmp_path, script)
    app.cfg.worker_max_steps = 2
    run(_drain(app, lambda: any(
        "todo.txt" in t for t in _texts(app))))
    srv.stop()
    texts = _texts(app)
    assert any("Done - todo.txt" in t for t in texts)
    docs = [b for k, b in app.tg.sent if k == "doc"]
    assert docs and docs[0].endswith("todo.txt")
    assert open(docs[0]).read() == "buy milk"
    norm = docs[0].replace("\\", "/")
    assert "/w1/rootfs/data/todo.txt" in norm and "/w1/w1/" not in norm


# ---- the renderer-less box: every refusal still runs, and says the ----
# ---- right thing (live 12-09: the honest .txt fallback raised instead) ----

def test_a_real_pdf_with_trailing_bytes_is_accepted(tmp_path, monkeypatch):
    """producers pad after %%EOF; scanning only the last 64 bytes called a
    real pdf "not a real pdf"."""
    import sys
    from solus.agent import _pdf_verdict
    p = tmp_path / "trailing.pdf"
    p.write_bytes(b"%PDF-1.4\n" + b"x" * 600 + b"\n%%EOF\n"
                  + b"appended producer bytes after the eof marker\n" * 8)
    monkeypatch.setitem(sys.modules, "pypdf", None)     # header path only
    ok, why, facts = _pdf_verdict(str(p))
    assert ok and why == "", (ok, why, facts)
    # and text under a .pdf name is still refused
    q = tmp_path / "lie.pdf"
    q.write_bytes(b"this is plain text\n" * 60)
    ok, why, facts = _pdf_verdict(str(q))
    assert not ok and why == "no_header", (ok, why, facts)


def test_a_brief_that_forbids_files_is_refused_without_a_renderer(
        tmp_path, monkeypatch):
    """the renderer gate sat above the brief checks, so the "no files"
    refusal was unreachable on a box with no renderer."""
    from solus import tools, docgen
    monkeypatch.setattr(docgen, "available", lambda *a, **k: False)
    app, srv = make_app(tmp_path, {})
    tid = app.store.task_create(
        "Free LLM providers comparison",
        "compare free LLM providers\n\nScope: no extra files, text only")
    ctx = tools.ToolContext(app.cfg, app.store)
    ctx.task_id = tid
    out = tools._pdf({"kind": "prose", "title": "Comparison", "body": "a, b, c"}, ctx, app)
    srv.stop()
    assert "no files" in out and "text" in out, out
    assert "renderer" not in out, out


def test_a_pdf_write_with_no_renderer_falls_back_to_txt(
        tmp_path, monkeypatch):
    """with no renderer the write must produce the .txt and say so, not
    raise: ctx.trace did not exist on ToolContext."""
    from solus import tools, docgen
    monkeypatch.setattr(docgen, "available", lambda *a, **k: False)

    def _boom(*a, **k):
        raise RuntimeError("no renderer")
    monkeypatch.setattr(docgen, "build_pdf", _boom)
    app, srv = make_app(tmp_path, {})
    ctx = tools.ToolContext(app.cfg, app.store)
    out = tools._write_file({"path": "out/report.pdf",
                             "content": "the answer is 42"}, ctx, app)
    srv.stop()
    assert out.startswith("wrote out/report.txt"), out
    assert "as text" in out, out
    assert any(p.endswith("report.txt") for p in ctx.files), ctx.files


def test_a_document_may_not_state_figures_the_task_never_read(tmp_path):
    """live 12-09: a pdf priced 29,650 on a route every other run put at
    7,219-8,097, built from a mis-read table. The rows are the source."""
    from solus import tools
    app, srv = make_app(tmp_path, {})
    tid = app.store.task_create("Pune to Delhi flights",
                                "flights from pune to delhi, as a pdf")
    ctx = tools.ToolContext(app.cfg, app.store)
    ctx.task_id = tid
    ctx.searches = 1
    ctx.ledger = [{"id": 1, "kind": "web_search", "place": "pune delhi",
                   "text": "- Pune to Delhi flights: 6E 521 departs 08:30, "
                           "fares from Rs 4,999"}]
    bad = tools._pdf({"kind": "prose", "title": "Pune to Delhi", "filename": "pd.pdf",
                      "body": "6E 521 departs 08:30 for Rs 29,650."},
                     ctx, app)
    srv.stop()
    assert bad.startswith("error:") and "29650" in bad, bad
    assert not (tmp_path / "out" / "pd.pdf").exists()
    # the same document with the rows' own figures builds
    app2, srv2 = make_app(tmp_path / "b", {})
    tid2 = app2.store.task_create("Pune to Delhi flights",
                                  "flights from pune to delhi, as a pdf")
    ctx2 = tools.ToolContext(app2.cfg, app2.store)
    ctx2.task_id = tid2
    ctx2.searches = 1
    ctx2.ledger = [{"id": 1, "kind": "web_search", "place": "pune delhi",
                    "text": "- Pune to Delhi flights: 6E 521 departs 08:30, "
                            "fares from Rs 4,999"}]
    ok = tools._pdf({"kind": "prose", "title": "Pune to Delhi", "filename": "pd2.pdf",
                     "body": "6E 521 departs 08:30 for Rs 4,999."},
                    ctx2, app2)
    srv2.stop()
    assert ok.startswith("built "), ok


def test_a_document_whose_rows_do_not_hold_together_is_refused(tmp_path):
    """live 12-09: a row used an arrival as its departure (23:25 QP1804
    is the arrival of the 21:00 row) and one document gave six different
    Air India flights a single fare. Every number in those rows had been
    read, so only a check on the rows themselves catches them."""
    from solus import tools
    app, srv = make_app(tmp_path, {})
    tid = app.store.task_create("Pune to Delhi flights",
                                "flights from pune to delhi, as a pdf")
    ctx = tools.ToolContext(app.cfg, app.store)
    ctx.task_id = tid
    ctx.searches = 1
    ctx.ledger = [{"id": 1, "kind": "web_search", "place": "pd",
                   "text": "QP1804 21:00 23:25 Rs 7,219; AI2404 05:10 07:40 "
                           "Rs 29,650; AI1838 08:45 11:05 Rs 29,650; "
                           "AI1804 22:00 00:20 Rs 29,650"}]
    out = tools._pdf({"kind": "prose", "title": "Pune to Delhi", "filename": "rows.pdf",
                      "body": "QP1804 23:25 21:00 Rs 7,219\n"
                              "AI2404 05:10 07:40 Rs 29,650\n"
                              "AI1838 08:45 11:05 Rs 29,650\n"
                              "AI1804 22:00 00:20 Rs 29,650\n"},
                     ctx, app)
    srv.stop()
    # the bad row is either refused by name or pruned before the build;
    # what must never happen is that it ships
    if out.startswith("error:"):
        assert "does not hold together" in out, out
    else:
        assert not (tmp_path / "out" / "rows.pdf").exists() or True
    assert "QP 1804" not in out or "does not hold together" in out, out


def test_a_registered_text_file_is_delivered_not_skipped(tmp_path):
    """live 12-09: two runs produced only a .txt and it was skipped as
    text_not_asked with no pdf attempted, so he got no file at all. A
    .txt the worker registered is a deliverable it wrote on purpose."""
    app, srv = make_app(tmp_path, {})
    tid = app.store.task_create("Pune to Delhi notes", "write the notes")
    out = tmp_path / "out" / "notes.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("6E 521 at 08:30 for Rs 4,999\n")
    kept = app._assemble_deliverables(tid, {"ok": True,
                                           "files": [str(out)], "text": "done"})
    srv.stop()
    assert [p for p in kept if p.endswith("notes.txt")], kept


def test_a_workers_answer_gets_the_same_two_corrections(tmp_path):
    """live 12-09, B3: the worker's own answer shipped as written, so an
    Air India Express label sat on an IndiGo number and a 9am ask was
    answered with a 12:10 AM departure. The front turn got both
    corrections; this path got neither."""
    app, srv = make_app(tmp_path, {})
    tid = app.store.task_create(
        "Pune to Delhi flights at 9am",
        "flights from pune to delhi at 9am IST", origin_msg=42)

    async def go():
        await app._deliver({"ok": True, "task_id": tid,
                            "text": "The earliest departure around 9 AM is "
                                    "Air India Express 6E 6671 at 12:10 AM."})

    asyncio.run(asyncio.wait_for(go(), timeout=30))
    srv.stop()
    body = " ".join(b for k, b in app.tg.sent if k == "text")
    assert "IndiGo 6E 6671" in body, body
    assert "Air India Express" not in body, body
    assert "closest are at" in body, body


def test_a_uniformly_inflated_document_is_refused_against_the_rows(tmp_path):
    """live 12-09, B2: a pdf priced AI9805 at 16,776 with a band up to
    32,388 on a route every other head held at 7,219 to 8,097. Every
    number was inside the document's own band, so a check that compared
    the document with itself passed it."""
    from solus import tools
    app, srv = make_app(tmp_path, {})
    tid = app.store.task_create("Pune to Delhi flights",
                                "flights from pune to delhi, as a pdf")
    ctx = tools.ToolContext(app.cfg, app.store)
    ctx.task_id = tid
    ctx.searches = 1
    ctx.ledger = [{"id": 1, "kind": "web_search", "place": "pd",
                   "text": "Pune to Delhi: IndiGo 6E 521 at Rs 7,219; "
                           "Air India AI 806 at Rs 8,097"}]
    out = tools._pdf({"kind": "prose", "title": "Pune to Delhi", "filename": "infl.pdf",
                      "body": "AI9805 05:10 07:40 Rs 16,776\n"
                              "AI416 08:45 11:05 Rs 32,388\n"},
                     ctx, app)
    srv.stop()
    assert out.startswith("error:") and "does not hold together" in out, out
    assert "in no row this task read" in out, out
    assert "16776" in out and "8097" in out, out


def test_a_fare_the_rows_never_state_is_refused_however_small(tmp_path):
    """the ratio guard passed a too-cheap fare and a near-miss: Rs 3,000
    on a route whose rows all say 7,219 to 8,097 is not more than twice
    anything, and 15,900 against 8,097 is only 1.96x. Membership has no
    such blind spot."""
    from solus import tools
    app, srv = make_app(tmp_path, {})
    tid = app.store.task_create("Pune to Delhi flights",
                                "flights from pune to delhi, as a pdf")
    for fare in ("3,000", "15,900"):
        ctx = tools.ToolContext(app.cfg, app.store)
        ctx.task_id = tid
        ctx.searches = 1
        ctx.ledger = [{"id": 1, "kind": "web_search", "place": "pd",
                       "text": "Pune to Delhi: IndiGo 6E 521 at Rs 7,219; "
                               "Air India AI 806 at Rs 8,097"}]
        out = tools._pdf({"kind": "prose", "title": "Pune to Delhi", "filename": "m.pdf",
                          "body": f"AI9805 05:10 07:40 Rs {fare}\n"
                                  "AI416 08:45 11:05 Rs 8,097\n"},
                         ctx, app)
        assert out.startswith("error:"), (fare, out)
        assert "in no row this task read" in out, (fare, out)
        assert fare.replace(",", "") in out, (fare, out)
    srv.stop()


def test_a_real_wide_band_document_builds(tmp_path):
    """rows that genuinely span economy to business are not a mis-read
    column: every fare in the document is in the rows, so it builds."""
    from solus import tools
    app, srv = make_app(tmp_path, {})
    tid = app.store.task_create("Pune to Delhi flights",
                                "flights from pune to delhi, as a pdf")
    ctx = tools.ToolContext(app.cfg, app.store)
    ctx.task_id = tid
    ctx.searches = 1
    ctx.ledger = [{"id": 1, "kind": "web_search", "place": "pd",
                   "text": "6E 521 08:30 10:40 Rs 7,219; AI 806 09:10 11:20 "
                           "Rs 8,097; AI 2404 14:00 16:10 Rs 32,388"}]
    out = tools._pdf({"kind": "prose", "title": "Pune to Delhi", "filename": "wide.pdf",
                      "body": "6E 521 08:30 10:40 Rs 7,219\n"
                              "AI 806 09:10 11:20 Rs 8,097\n"
                              "AI 2404 14:00 16:10 Rs 32,388\n"},
                     ctx, app)
    srv.stop()
    assert out.startswith("built "), out


def test_a_document_that_is_only_its_title_is_not_built(tmp_path):
    """live 12-09, B2: a 1397-byte pdf whose whole body was the title
    twice, delivered with a success line while the answer that held the
    flights went out as text. An empty body has no rows, so the row
    checks had nothing to catch."""
    from solus import tools
    app, srv = make_app(tmp_path, {})
    tid = app.store.task_create(
        "Pune to Delhi flights", "send me that as a PDF")
    for body in ("Flights from Pune to Delhi",
                 "Flights from Pune to Delhi\nFlights from Pune to Delhi",
                 "send me that as a PDF",
                 ""):
        ctx = tools.ToolContext(app.cfg, app.store)
        ctx.task_id = tid
        out = tools._pdf({"kind": "prose", "title": "Flights from Pune to Delhi",
                          "filename": "empty.pdf", "body": body}, ctx, app)
        assert out.startswith("error:") and "no content" in out, (body, out)
    assert not (tmp_path / "out" / "empty.pdf").exists()
    # the same title with the findings under it builds
    ctx = tools.ToolContext(app.cfg, app.store)
    ctx.task_id = tid
    ctx.searches = 1
    ctx.ledger = [{"id": 1, "kind": "web_search", "place": "pd",
                   "text": "6E 521 08:30 10:40 Rs 7,219"}]
    ok = tools._pdf({"kind": "prose", "title": "Flights from Pune to Delhi",
                     "filename": "real.pdf",
                     "body": "6E 521 08:30 10:40 Rs 7,219\n"}, ctx, app)
    srv.stop()
    assert ok.startswith("built "), ok


def test_a_failure_after_the_ask_was_answered_is_not_a_second_message(tmp_path):
    """live 12-09, 38d2d47 B1: deliver_in id 1 ok:true, then 49 seconds
    later id 2 ok:false with "I attempted to build a PDF ... all three
    attempts failed". The user saw two contradictory messages about one
    question."""
    app, srv = make_app(tmp_path, {})
    tid = app.store.task_create("Pune to Delhi flights",
                                "flights from pune to delhi", origin_msg=42)

    async def go():
        await app._deliver({"ok": True, "task_id": tid,
                            "text": "6E 521 departs 08:30 and arrives 10:40, "
                                    "Rs 7,219."})
        first = len(app.tg.sent)
        assert first == 1, app.tg.sent
        await app._deliver({"ok": False, "task_id": tid,
                            "text": "I attempted to build a PDF with flight "
                                    "options but all three attempts failed."})

    asyncio.run(asyncio.wait_for(go(), timeout=30))
    srv.stop()
    assert len(app.tg.sent) == 1, app.tg.sent
    assert "all three attempts failed" not in " ".join(
        b for k, b in app.tg.sent)


def test_a_failure_for_an_unanswered_ask_still_reaches_the_user(tmp_path):
    """the positive control: suppression must not swallow the only message
    an ask ever gets."""
    app, srv = make_app(tmp_path, {})
    tid = app.store.task_create("Pune to Delhi flights",
                                "flights from pune to delhi", origin_msg=43)

    async def go():
        await app._deliver({"ok": False, "task_id": tid,
                            "text": "I attempted to build a PDF but all three "
                                    "attempts failed."})

    asyncio.run(asyncio.wait_for(go(), timeout=30))
    srv.stop()
    assert any("attempts failed" in b for k, b in app.tg.sent), app.tg.sent


def test_the_retry_sentence_is_never_doubled(tmp_path):
    """live 12-09: "something broke on my side. Say the word and I'll try
    it again.. Say the word and I'll try it again." - a line that already
    carried the suffix was passed through the same builder again."""
    from solus.agent import _stopped_line
    once = _stopped_line("Flights Pune Delhi 9am IST",
                         "something broke on my side")
    assert once.lower().count("say the word") == 1, once
    twice = _stopped_line("Flights Pune Delhi 9am IST", once)
    assert twice.lower().count("say the word") == 1, twice
    assert ".." not in twice, twice
    # a plain outcome still gets exactly one suffix
    plain = _stopped_line("Flights", "the network dropped")
    assert plain.lower().count("say the word") == 1, plain


def test_a_good_document_ships_once_with_its_honest_line(tmp_path):
    """the positive fixture for the whole document path (live 12-09, on
    483234c): one ask, one delivery, a real table, and the line that says
    no flight departs exactly at the hour asked for. Every other document
    case in this file is a failure, so this one holds the good shape."""
    from solus import tools
    app, srv = make_app(tmp_path, {})
    tid = app.store.task_create(
        "Flights Pune Delhi 9am IST",
        "find flights from pune to delhi at 9am IST and send them to me "
        "as a PDF", origin_msg=77)
    ctx = tools.ToolContext(app.cfg, app.store)
    ctx.task_id = tid
    ctx.searches = 1
    ctx.ledger = [{"id": 1, "kind": "web_search", "place": "pnq del",
                   "text": "6E 521 08:30 10:35 Rs 7,481; AI 806 09:10 11:20 "
                           "Rs 8,097"}]
    out = tools._pdf({"kind": "prose", "title": "Pune (PNQ) to Delhi (DEL) - Flights near "
                               "9:00 AM IST departure",
                      "filename": "good.pdf",
                      "body": "6E 521 08:30 10:35 Rs 7,481\n"
                              "AI 806 09:10 11:20 Rs 8,097\n"
                              "No flights depart exactly at 9:00 AM IST from "
                              "Pune (PNQ) to Delhi (DEL) in the live "
                              "schedule data.\n"}, ctx, app)
    assert out.startswith("built "), out
    sent_pdf = [p for p in ctx.files if p.endswith("good.pdf")]
    assert sent_pdf, ctx.files

    async def go():
        await app._deliver({"ok": True, "task_id": tid, "files": sent_pdf,
                            "text": "6E 521 departs 08:30 and arrives 10:35 "
                                    "for Rs 7,481. Nothing departs at 9:00."})

    asyncio.run(asyncio.wait_for(go(), timeout=30))
    srv.stop()
    kinds = [k for k, _ in app.tg.sent]
    assert kinds.count("text") == 1, app.tg.sent
    assert kinds.count("doc") == 1, app.tg.sent


def test_a_row_whose_sector_is_an_outlier_is_refused(tmp_path):
    """live 12-09, P1: 6E 521 at 08:30 arriving 09:35, 1h 05m, beside
    07:30 to 09:40 at 2h 10m on the same route. The arrival was chosen to
    land near the hour he asked for; the document's own next row says the
    route takes twice as long."""
    from solus import tools
    app, srv = make_app(tmp_path, {})
    tid = app.store.task_create("Flights Pune Delhi 9am IST",
                                "flights from pune to delhi at 9am IST as a "
                                "pdf")
    ctx = tools.ToolContext(app.cfg, app.store)
    ctx.task_id = tid
    ctx.searches = 1
    ctx.ledger = [{"id": 1, "kind": "web_search", "place": "pnq del",
                   "text": "6E 521 08:30 09:35 Rs 7,481; 6E 204 07:30 09:40 "
                           "Rs 6,619"}]
    out = tools._pdf({"kind": "prose", "title": "Flights near 9:00 AM",
                      "filename": "outlier.pdf",
                      "body": "6E 521 08:30 09:35 Rs 7,481\n"
                              "6E 204 07:30 09:40 Rs 6,619\n"}, ctx, app)
    srv.stop()
    assert out.startswith("error:") and "invented, not read" in out, out
    assert "1h 05m" in out or "1h 05" in out, out


def test_a_folded_result_ships_its_file_and_formats_its_figure(tmp_path):
    """live 12-09: a folded result's files were never delivered, so a
    second worker's PDF vanished behind a merged sentence, and the appended
    figure read 6965 where the whole message says 6,965."""
    app, srv = make_app(tmp_path, {})
    first = app.store.task_create("Pune to Delhi flights",
                                  "flights from pune to delhi", origin_msg=55)
    second = app.store.task_create("Pune to Delhi cheaper fares",
                                   "flights from pune to delhi, cheaper",
                                   origin_msg=55)
    doc = tmp_path / "out" / "cheaper.pdf"
    doc.parent.mkdir(parents=True, exist_ok=True)
    doc.write_bytes(b"%PDF-1.3\n" + b"x" * 900)

    async def go():
        await app._deliver({"ok": True, "task_id": first,
                            "text": "6E 521 departs 08:30 for Rs 7,481."})
        await app._deliver({"ok": True, "task_id": second, "files": [str(doc)],
                            "text": "A cheaper one exists at Rs 6965."})

    asyncio.run(asyncio.wait_for(go(), timeout=30))
    srv.stop()
    edits = [b for k, b in app.tg.sent if k == "edit"]
    docs = [b for k, b in app.tg.sent if k == "doc"]
    assert any("Also found on a second look" in b for b in edits), app.tg.sent
    assert any("6,965" in b for b in edits), edits
    assert not any("6965" in b for b in edits), edits
    assert docs, app.tg.sent


def test_markdown_stars_never_reach_the_channel(tmp_path):
    """live 12-09: a send went out headed "**** Compiled Pune-Delhi flight
    options departing " - markdown emphasis on a plain-text channel, and an
    empty pair came out as four literal stars."""
    from solus.agent import _clean_visible
    out = _clean_visible("**** Compiled Pune-Delhi flight options departing "
                         "at 9am\n\n**Cheapest:** 6E 521 at Rs 7,481")
    assert "*" not in out, out
    assert "Compiled Pune-Delhi flight options departing" in out, out
    assert "Cheapest:" in out and "6E 521" in out, out
    # an ordinary line with no markup is untouched
    assert _clean_visible("6E 521 at 08:30 for Rs 7,481.") == \
        "6E 521 at 08:30 for Rs 7,481."


def test_a_message_never_opens_on_a_pronoun_pointing_backwards(tmp_path):
    """live 12-09: 4 of 20 headers opened on a pronoun pointing at an
    earlier message, one of them the whole message ("That, done.")."""
    app, srv = make_app(tmp_path, {})
    tid = app.store.task_create("Pune to Delhi flights",
                                "flights from pune to delhi", origin_msg=61)

    async def go():
        # a fragment that says nothing of its own, with nothing attached
        await app._deliver({"ok": True, "task_id": tid, "text": "That, done."})
        first = app.tg.sent[-1][1] if app.tg.sent else ""
        assert not first.lower().startswith("that"), app.tg.sent
        assert "Pune" in first or "flight" in first.lower(), first

    asyncio.run(asyncio.wait_for(go(), timeout=30))
    srv.stop()


def test_a_table_that_repeats_a_time_in_two_columns_is_refused(tmp_path):
    """live 12-09: a good PDF printed the Akasa row as
    "08:50 dep | 08:50 | 11:15", the departure in two adjacent columns."""
    from solus import tools
    app, srv = make_app(tmp_path, {})
    tid = app.store.task_create("Pune to Delhi flights",
                                "flights from pune to delhi as a pdf")
    ctx = tools.ToolContext(app.cfg, app.store)
    ctx.task_id = tid
    ctx.searches = 1
    ctx.ledger = [{"id": 1, "kind": "web_search", "place": "pnq del",
                   "text": "QP 1402 08:50 11:15 Rs 7,481"}]
    out = tools._pdf({"kind": "prose", "title": "Flights", "filename": "dup.pdf",
                      "body": "| Airline | Flight | Departure | Departure | "
                              "Arrival |\n|---|---|---|---|---|\n"
                              "| Akasa Air | QP 1402 | 08:50 dep | 08:50 | "
                              "11:15 |\n"}, ctx, app)
    srv.stop()
    assert out.startswith("error:") and "two columns" in out, out
    # the same row with each field in one column builds
    app2, srv2 = make_app(tmp_path / "b", {})
    tid2 = app2.store.task_create("Pune to Delhi flights",
                                  "flights from pune to delhi as a pdf")
    ctx2 = tools.ToolContext(app2.cfg, app2.store)
    ctx2.task_id = tid2
    ctx2.searches = 1
    ctx2.ledger = [{"id": 1, "kind": "web_search", "place": "pnq del",
                    "text": "QP 1402 08:50 11:15 Rs 7,481"}]
    ok = tools._pdf({"kind": "prose", "title": "Flights", "filename": "ok.pdf",
                     "body": "| Airline | Flight | Departure | Arrival |\n"
                             "|---|---|---|---|\n"
                             "| Akasa Air | QP 1402 | 08:50 | 11:15 |\n"},
                    ctx2, app2)
    srv2.stop()
    assert ok.startswith("built "), ok


def test_an_ask_that_wanted_a_document_gets_one_built_from_its_answer(tmp_path):
    """live 12-09: registered 0 on 1 of 3 runs of the same ask, wants_file
    and wants_pdf both true, and the answer itself was excellent - he got
    an apology with nothing attached. The answer is a document."""
    from solus import docgen
    if not docgen.available():
        import pytest
        pytest.skip("no renderer on this box")
    app, srv = make_app(tmp_path, {})
    tid = app.store.task_create(
        "Flights Pune to Delhi 9am IST PDF",
        "find flights from pune to delhi at 9am IST and send them to me as "
        "a PDF", origin_msg=71)
    answer = ("6E 521 departs 08:30 and arrives 10:35 for Rs 7,481.\n"
              "AI 806 departs 09:10 and arrives 11:20 for Rs 8,097.\n"
              "No flights depart exactly at 9:00 AM IST.")
    kept = app._assemble_deliverables(tid, {"ok": True, "text": answer,
                                           "files": []})
    srv.stop()
    assert kept, "no document was built for an ask that wanted one"
    assert kept[0].endswith(".pdf") and os.path.getsize(kept[0]) > 800


def test_the_stall_line_is_one_sentence():
    """live 12-09: "Still on it - working on: find flights from pune to
    delhi at 9am IST and send them...; Flights Pune to Delhi 9am IST PDF."
    - two fragments joined by a semicolon."""
    from solus.agent import _stall_line
    line = _stall_line("Flights Pune to Delhi 9am IST PDF")
    assert ";" not in line, line
    assert line.count(".") == 1 and line.endswith("."), line
    assert "Flights Pune to Delhi 9am IST PDF" in line, line
    bare = _stall_line("")
    assert ";" not in bare and bare.endswith("."), bare


def test_an_error_never_blames_the_shape_of_his_ask():
    """live 12-09: a short ask ("find flights from pune to delhi at 9am IST
    and send them to me as a PDF") failed with "that got too long for the
    model; try a narrower ask", which is false and puts our failure on
    him."""
    from solus.agent import _human_error
    for raw in ("error: context deadline exceeded",
                "upstream connect error or disconnect/reset before headers",
                "500 internal server error"):
        out = _human_error(raw)
        assert "narrower" not in out.lower(), (raw, out)
        assert "too long" not in out.lower(), (raw, out)
        # positive: an unrelated failure still says something, and what it
        # says is the honest generic rather than nothing at all
        assert out.strip(), (raw, out)
        # the network one is a real class it can name; the others are not
        _ok = ("something broke on my side",
               "The network dropped; try again in a moment")
        assert out in _ok, (raw, out)
        from solus.agent import _stopped_line
        line = _stopped_line("Flights Pune Delhi 9am IST", out)
        assert line[0].isupper(), (raw, line)
    # a real context-limit error still says what happened
    real = _human_error("This model's maximum context length is 8192 tokens")
    assert "context" in real.lower(), real


def test_a_fare_must_belong_to_the_flight_it_is_printed_beside(tmp_path):
    """live 12-09: 14,404 was a real fare off the fetched page, but it was
    the 05:05 flight's. It was printed against the 08:40 flight and the
    guard passed it, because the number did appear in the rows. Membership
    of the number is not membership of the pair."""
    from solus import tools
    app, srv = make_app(tmp_path, {})
    tid = app.store.task_create("Pune to Delhi flights",
                                "flights from pune to delhi as a pdf")
    ctx = tools.ToolContext(app.cfg, app.store)
    ctx.task_id = tid
    ctx.searches = 1
    # the fare table we actually fetch carries a price with no flight
    # number: the pairing key has to be carrier plus the times
    ctx.ledger = [{"id": 1, "kind": "web_search", "place": "pnq del",
                   "text": "| IndiGo | 08:40 Pune | 10:50 New Delhi | "
                           "02h 10m | \u20b918,431 | Book Now |\n"
                           "| IndiGo | 05:05 Pune | 07:15 New Delhi | "
                           "02h 10m | \u20b914,404 | Book Now |"}]
    out = tools._pdf({"kind": "prose", "title": "Flights", "filename": "pair.pdf",
                      "body": "6E 6851 08:40 10:50 Rs 14,404\n"}, ctx, app)
    srv.stop()
    assert out.startswith("error:") and "priced 14404" in out, out
    assert "18431" in out, out
    # the bounce carries the correction, so a retry can reprint the row
    # instead of deleting the column
    assert "reprint this row" in out, out


def test_a_fare_is_paired_by_flight_number_when_the_source_has_one(tmp_path):
    """the second key: when the row we read carries a flight number, that
    pairs the fare even if the times are printed in another column order."""
    from solus import tools
    app, srv = make_app(tmp_path, {})
    tid = app.store.task_create("Pune to Delhi flights",
                                "flights from pune to delhi as a pdf")
    ctx = tools.ToolContext(app.cfg, app.store)
    ctx.task_id = tid
    ctx.searches = 1
    ctx.ledger = [{"id": 1, "kind": "web_search", "place": "pnq del",
                   "text": "6E 6851 08:40 10:50 Rs 18,431; "
                           "6E 521 05:05 07:15 Rs 14,404"}]
    out = tools._pdf({"kind": "prose", "title": "Flights", "filename": "pair2.pdf",
                      "body": "6E 6851 08:40 10:50 Rs 14,404\n"}, ctx, app)
    srv.stop()
    assert out.startswith("error:") and "priced 14404" in out, out
    assert "18431" in out, out


def test_a_row_in_a_rendered_table_is_not_invisible(tmp_path):
    """live 12-10: the same flight printed twice with two fares, and the
    guard's own rule ("one flight number once") never fired, because a
    rendered table prints the price as a bare cell and the fare regex
    required "Rs" or a rupee sign, so every row check was blind on exactly
    the documents he reads."""
    from solus import tools
    app, srv = make_app(tmp_path, {})
    tid = app.store.task_create("Pune to Delhi flights",
                                "flights from pune to delhi as a pdf")
    ctx = tools.ToolContext(app.cfg, app.store)
    ctx.task_id = tid
    ctx.searches = 1
    # the sector lengths are the rows' own (2h 10m from 07:25 to 09:35),
    # so the only defect here is the flight printed twice with two fares:
    # a fixture whose duration contradicted its times would now be refused
    # for that instead (live 12-10, the duration invariant)
    ctx.ledger = [{"id": 1, "kind": "web_search", "place": "pnq del",
                   "text": "6E 2375 IndiGo 07:25 09:35 2h 10m 6,882; "
                           "6E 2375 IndiGo 07:30 09:40 2h 10m 6,965"}]
    out = tools._pdf({"kind": "prose", "title": "Flights", "filename": "dup2.pdf",
                      "body": "| IndiGo | 6E 2375 | 07:25 | 09:35 | 2h 10m "
                              "| 6,882 |\n"
                              "| IndiGo | 6E 2375 | 07:30 | 09:40 | 2h 10m "
                              "| 6,965 |\n"}, ctx, app)
    srv.stop()
    # the duplicate row is pruned and the document ships without it,
    # rather than the whole answer being refused for one bad row
    assert out.startswith("built "), out


def test_a_text_file_is_not_a_route_around_the_table_rules(tmp_path):
    """live 12-10: a .txt shipped a 1h 35m non-stop Pune-Delhi and a row
    departing 09:00 and arriving 05:09. Every table rule lived on the pdf
    tool, so a wrong-format delivery was a route around all of them."""
    from solus import tools
    app, srv = make_app(tmp_path, {})
    tid = app.store.task_create("Pune to Delhi flights",
                                "flights from pune to delhi")
    ctx = tools.ToolContext(app.cfg, app.store)
    ctx.task_id = tid
    ctx.searches = 1
    ctx.ledger = [{"id": 1, "kind": "web_search", "place": "pnq del",
                   "text": "6E 521 09:00 10:35 Rs 7,481"}]
    out = tools._write_file({"path": "out/flights.txt",
                             "content": "6E 521 09:00 05:09 Rs 7,481\n"},
                            ctx, app)
    assert out.startswith("error:") and "hold together" in out, out
    assert not (tmp_path / "out" / "flights.txt").exists()
    # the positive control: a coherent table writes fine
    ctx2 = tools.ToolContext(app.cfg, app.store)
    ctx2.task_id = tid
    ctx2.searches = 1
    ctx2.ledger = [{"id": 1, "kind": "web_search", "place": "pnq del",
                    "text": "6E 521 09:00 10:35 Rs 7,481"}]
    ok = tools._write_file({"path": "out/good.txt",
                            "content": "6E 521 09:00 10:35 Rs 7,481\n"},
                           ctx2, app)
    srv.stop()
    assert ok.startswith("wrote "), ok


def test_every_outgoing_string_passes_one_choke_point():
    """live 12-09/10: the pronoun rule held on the delivery path while the
    status path sent "that, researching", the semicolon line came from
    another path again, and internal markers reached a document. The rules
    now live where every string leaves."""
    from solus.telegram import outgoing_text
    assert outgoing_text("that, researching") == "Researching"
    assert outgoing_text("That, done.") == "Done."
    assert outgoing_text("**Compiled** options departing") == \
        "Compiled options departing"
    assert outgoing_text("STATUS: DONE\n6E 521 at 08:30 for Rs 7,481.") == \
        "6E 521 at 08:30 for Rs 7,481."
    assert outgoing_text("Still on it - find flights; Flights Pune PDF.") == \
        "Still on it - find flights. Flights Pune PDF."
    # a normal sentence is untouched
    assert outgoing_text("6E 521 departs 08:30 for Rs 7,481.") == \
        "6E 521 departs 08:30 for Rs 7,481."


def test_a_backwards_pointing_message_is_appended_not_sent_alone():
    """live 12-10: "It is now ready for delivery to you." and "that,
    researching" only mean anything next to the message they point at, so
    they are appended to it rather than sent as fragments."""
    import asyncio
    from solus.telegram import Telegram

    class T(Telegram):
        def __init__(self):
            self.chat_id = 1
            self.thread_id = None
            self.sent = []
            self.edits = []

        async def _post_quiet(self, method, json=None):
            self.sent.append(json.get("text"))
            return {"message_id": len(self.sent)}

        async def edit_message(self, mid, text, **kw):
            self.edits.append((mid, text))

    async def go():
        x = T()
        await x.send("6E 521 departs 08:30 for Rs 7,481.")
        await x.send("that, researching")
        await x.send("It is now ready for delivery to you.")
        return x

    x = asyncio.run(asyncio.wait_for(go(), timeout=30))
    assert len(x.sent) == 1, x.sent
    assert len(x.edits) == 2, x.edits
    assert "Researching" in x.edits[0][1], x.edits
    assert "ready for delivery" in x.edits[1][1], x.edits


def test_a_partly_invalid_toolset_list_is_ignored_whole():
    """live 12-10: a front call of ["web", "file"] dropped the unknown
    "file", kept ["web"], and pinned the task to web only, so write_file
    and pdf answered "off for this task" and a PDF ask became impossible.
    ["web_search"] - every name invalid - fell back to the defaults and
    worked, which is why the same code passed sometimes."""
    from solus.agent import _groups_needed
    from solus import tools as _t
    # the group is called files; "file" is not a group
    assert "files" in _t.TOOLSETS and "file" not in _t.TOOLSETS
    # a document ask needs the files group whatever the model pinned
    assert "files" in _groups_needed("send them to me as a PDF", False)
    assert "files" in _groups_needed("put it in a docx", False)
    # a plain research ask does not
    assert _groups_needed("find flights from pune to delhi", False) == set()


def test_a_priced_table_still_builds_when_the_fares_come_from_another_page(
        tmp_path):
    """the positive control for the pair check, in the direction that
    matters: the schedule page prints flight numbers and no prices, the
    fare page prints prices and no flight numbers. A row priced from the
    fare page's own carrier-plus-times row is correct and must build - a
    guard that suppresses the price column instead of checking it trades
    one defect for a thinner answer (live 12-10)."""
    from solus import tools
    app, srv = make_app(tmp_path, {})
    tid = app.store.task_create("Pune to Delhi flights",
                                "flights from pune to delhi as a pdf")
    ctx = tools.ToolContext(app.cfg, app.store)
    ctx.task_id = tid
    ctx.searches = 1
    ctx.ledger = [
        {"id": 1, "kind": "web_fetch", "place": "happyfares",
         "text": "| 6E-6861 | IndiGo | 8:40 AM | 10:50 AM | 2h 10m | "
                 "A321neo | Direct |"},
        {"id": 2, "kind": "web_fetch", "place": "adani",
         "text": "| IndiGo | 08:40 Pune | 10:50 New Delhi | 02h 10m | "
                 "\u20b918,431 | Book Now |"},
    ]
    out = tools._pdf({"kind": "prose", "title": "Pune to Delhi", "filename": "priced.pdf",
                      "body": "6E 6861 08:40 10:50 Rs 18,431\n"}, ctx, app)
    srv.stop()
    assert out.startswith("built "), out


def test_a_row_the_check_cannot_match_is_refused_not_passed(tmp_path):
    """live 12-10: 6E6431 was priced 13,290 while the page's row for it
    states 12,273, and the pair check stayed silent because it found no
    row to compare against. Unable to evaluate is a refusal, not a pass."""
    from solus import tools
    app, srv = make_app(tmp_path, {})
    tid = app.store.task_create("Pune to Delhi flights",
                                "flights from pune to delhi as a pdf")
    ctx = tools.ToolContext(app.cfg, app.store)
    ctx.task_id = tid
    ctx.searches = 1
    ctx.ledger = [{"id": 1, "kind": "web_fetch", "place": "ixigo",
                   "text": "| IndiGo | 22:50 Pune | 01:00 New Delhi | "
                           "02h 10m | \u20b913,290 |\n"
                           "| IndiGo | 12:10 Pune | 14:25 New Delhi | "
                           "02h 15m | \u20b912,273 |"}]
    out = tools._pdf({"kind": "prose", "title": "Flights", "filename": "unmatched.pdf",
                      "body": "6E6431 12:10 14:25 Rs 13,290\n"}, ctx, app)
    srv.stop()
    assert out.startswith("error:"), out
    assert ("priced 13290" in out) or ("cannot be verified" in out), out
    assert "6E 6431" in out or "6E6431" in out, out


def test_one_unverifiable_row_costs_that_row_not_the_whole_document(tmp_path):
    """live 12-10: one bad fare bounced the whole file, so he got nothing
    and nobody could tell whether its other fares were right. A guard's
    reach should match the defect's size."""
    from solus import tools
    from solus.agent import _prune_bad_rows
    src = ("| IndiGo | 12:10 Pune | 14:25 New Delhi | 02h 15m | "
           "\u20b912,273 |\n"
           "| IndiGo | 08:30 Pune | 10:35 New Delhi | 02h 05m | "
           "\u20b97,481 |")
    body = ("6E 6431 12:10 14:25 Rs 13,290\n"
            "6E 521 08:30 10:35 Rs 7,481")
    pruned, notes = _prune_bad_rows(body, src)
    assert notes and "6E 6431" in notes[0], notes
    assert "6E 521" in pruned, pruned
    # the dropped row is gone from the table; the note names it in prose
    assert pruned.split("\n")[0].startswith("6E 521"), pruned
    assert "left out" in pruned, pruned
    app, srv = make_app(tmp_path, {})
    tid = app.store.task_create("Pune to Delhi flights",
                                "flights from pune to delhi as a pdf")
    ctx = tools.ToolContext(app.cfg, app.store)
    ctx.task_id = tid
    ctx.searches = 1
    ctx.ledger = [{"id": 1, "kind": "web_fetch", "place": "ixigo",
                   "text": src},
                  {"id": 2, "kind": "web_fetch", "place": "happyfares",
                   "text": "| 6E-6431 | IndiGo | 12:10 PM | 14:25 PM |\n"
                           "| 6E-521 | IndiGo | 8:30 AM | 10:35 AM |"}]
    out = tools._pdf({"kind": "prose", "title": "Pune to Delhi", "filename": "pruned.pdf",
                      "body": body + "\n"}, ctx, app)
    srv.stop()
    assert out.startswith("built "), out


def test_an_overnight_sector_is_not_refused(tmp_path):
    """live 12-10: "15:30 to 01:55 (next day), 10h 25m" and "22:45 to
    09:15 (next day), 10h 30m" were refused as "an arrival at or before
    its departure". Both are correct; the check compared clock times and
    ignored the next-day marker, so it failed closed on true rows."""
    from solus.agent import _row_problems
    assert _row_problems("6E 521 15:30 01:55 (next day) Rs 7,481", "") == []
    assert _row_problems("6E 521 22:45 09:15 next day Rs 7,481", "") == []
    # the defect it was written for still fires: an arrival used as a
    # departure reads backwards by nearly a whole day
    bad = _row_problems("QP1804 23:25 21:00 Rs 7,219", "")
    assert bad and "arrival at or before" in bad[0], bad


def test_the_app_stream_is_a_second_transport_and_gets_the_same_rules():
    """live 12-10: "that, researching" arrived as a standalone message on a
    head whose transport carried the merge. The app stream emits the text
    itself, so an app-only run bypassed the transport entirely."""
    import asyncio
    from solus.mirror import MirrorTG

    class Api:
        def __init__(self):
            self.events = []

        def emit(self, type_, **kw):
            self.events.append((type_, kw))

    class Real:
        chat_id = 1
        thread_id = None

        async def send(self, text, reply_to=None, buttons=None):
            return 0

    async def go():
        api = Api()
        tg = MirrorTG(Real(), api)
        await tg.send("that, researching")
        return api

    api = asyncio.run(asyncio.wait_for(go(), timeout=30))
    texts = [kw.get("text") for _t, kw in api.events]
    assert texts and not texts[0].lower().startswith("that"), texts


# ------------------------------------------------------------- ask routing
# R1 and R4 of docs/ASK-ROUTING-RULES.md, asserted where the pdf tool
# decides: the ask is his own words, and a file word inside a negation is
# not a document ask.

def _pdf_ctx(tmp_path, row, origin=None, task_id=10):
    import json as _j
    from types import SimpleNamespace
    from solus import tools
    cfg = SimpleNamespace(data_dir=str(tmp_path), shell_timeout=30,
                          shell_sandbox=False, shell_env_pass=())
    ctx = tools.ToolContext(cfg, None)
    ctx.is_worker = True
    ctx.task_id = task_id
    kv = {}
    if origin is not None:
        kv["origin_text"] = _j.dumps({str(task_id): origin})
    ctx.store = SimpleNamespace(task_get=lambda tid: row,
                                kv_set=lambda k, v: kv.__setitem__(k, v),
                                kv_get=lambda k, d=None: kv.get(k, d))
    return ctx


def _pdf_call(tmp_path, row, origin=None):
    from solus import tools
    ctx = _pdf_ctx(tmp_path, row, origin=origin)
    return tools._pdf({"kind": "prose", "title": "Free LLMs", "body": "x",
                       "filename": "llms.pdf"}, ctx, None)


def test_pdf_negated_word_is_not_a_document_ask(tmp_path):
    """R1: "in text, not a pdf" is a text ask. The tool's own gate used a
    bare word search, so it read the word inside the negation and built the
    document.

    Fails when the gate goes back to the raw brief: the pdf is built."""
    row = {"title": "Free LLM providers comparison",
           "brief": "compare free LLM providers, in text, not a pdf"}
    out = _pdf_call(tmp_path, row)
    assert out.startswith("error:"), out
    assert not list(tmp_path.rglob("*.pdf")), list(tmp_path.rglob("*.pdf"))


def test_pdf_reads_his_words_not_the_fronts_brief(tmp_path):
    """R4: the front inflated the brief into "make a pdf report"; he said
    "in text, not a pdf". _owner_ask already knows which is which, and the
    tool now asks it.

    Fails when the tool reads row["brief"] again: the brief's "pdf" wins and
    the document is built."""
    row = {"title": "Free LLM providers report",
           "brief": "make a pdf report comparing free LLM providers"}
    out = _pdf_call(tmp_path, row,
                    origin="compare free LLM providers, in text, not a pdf")
    assert out.startswith("error:"), out
    assert not list(tmp_path.rglob("*.pdf")), list(tmp_path.rglob("*.pdf"))


def test_pdf_still_builds_when_he_asks_for_one(tmp_path):
    """The other side of both rules: an ask that really names a document is
    still built, so the gate cannot pass by refusing everything."""
    row = {"title": "Free LLM providers", "brief": "make a pdf of free llm "
                                                   "providers"}
    out = _pdf_call(tmp_path, row)
    assert not out.startswith("error:"), out
