"""Dogfood run10 repro on the real delegate->worker->delivery path:
D1 duplicate milestone lines across a retry, D2 pdf scope on a text ask,
K3 chat+tool dual write."""
import asyncio
import os

from stick.store import Store
from search_fake import install_fake_search
from test_core import make_app, run, turns_called


def test_d2_text_ask_never_builds_and_never_ships_an_empty_entry(tmp_path,
                                                                monkeypatch):
    """Real path: 'short text' ask -> a stubborn worker's pdf calls are
    refused, the forced-final delivers honest words and no file entry.

    A clear work ask now takes the fast delegate path, which hands the
    worker his own words: no Scope line is built there (the Scope line
    belongs to the delegate_task tool), so the rule it carried is held one
    level lower, by the pdf tool's own gate. This test guards the outcome,
    so that is what it asserts.
    """
    script = {"front": [
        {"tool_calls": [("delegate_task",
                         {"title": "Free LLM providers comparison",
                          "brief": "compare free LLM providers and give a "
                                   "short text answer"})]},
        {"content": "On it."}],
        "worker": [
        {"tool_calls": [("web_search", {"query": "free llm providers"})]},
        {"tool_calls": [("pdf", {"kind": "prose", "title": "Free LLMs", "body": "x",
                                 "filename": "llms.pdf"})]},
        {"tool_calls": [("pdf", {"kind": "prose", "title": "Free LLMs", "body": "x",
                                 "filename": "llms.pdf"})]},
        {"tool_calls": [("pdf", {"kind": "prose", "title": "Free LLMs", "body": "x",
                                 "filename": "llms.pdf"})]},
        {"content": "Free tiers: OpenRouter free models, Gemini free tier, "
                    "Groq free tier. Shortest path: OpenRouter."}]}
    app, srv = make_app(tmp_path, script)
    # the search this test runs must answer the same way on every box
    install_fake_search(monkeypatch, app.cfg, results=[
        "OpenRouter free models - https://openrouter.ai/docs",
        "Gemini free tier - https://ai.google.dev/pricing"])

    async def go():
        delivery = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "compare free LLM providers, "
                                      "short text please", "message_id": 1})
            for _ in range(400):
                rows = app.store.tasks()
                if rows and rows[0]["status"] in ("done", "failed"):
                    break
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.5)
        finally:
            delivery.cancel()
    run(asyncio.wait_for(go(), timeout=90))

    row = app.store.task_get(app.store.tasks()[0]["id"])
    assert row["brief"].startswith("compare free LLM providers")
    assert not list(tmp_path.rglob("*.pdf")), list(tmp_path.rglob("*.pdf"))
    docs = [p for k, p in app.tg.sent if k in ("doc", "photo")]
    assert docs == []                                # no file entry at all
    assert any("OpenRouter" in str(t) for k, t in app.tg.sent
               if k == "text"), app.tg.sent          # the words did arrive
    srv.stop()


def test_a_fresh_process_does_not_repeat_the_milestone(tmp_path):
    """the dedupe lived in a dict on the app instance, so the worker's own
    process (or a bounce that started a fresh one) re-sent the identical
    line; the store now holds what was said (live 12-09)."""
    app, srv = make_app(tmp_path, {})

    async def go():
        first = await app._milestone(
            "web_search", "Free LLM providers comparison", None, task_id=7)
        app.__dict__.pop("_milestone_sent", None)      # a fresh process
        again = await app._milestone(
            "web_search", "Free LLM providers comparison", None, task_id=7)
        other = await app._milestone(
            "pdf", "Free LLM providers comparison", None, task_id=7)
        return first, again, other
    first, again, other = run(go())
    srv.stop()
    # THE LATER MILESTONE EDITS THE MESSAGE, IT DOES NOT SEND A SECOND ONE
    # (main 12-13). This assertion used to expect two texts, which pinned the
    # older shape while the comment two lines below describes the newer one -
    # the test disagreeing with itself. Measured: one text, one edit, and all
    # three calls return the same id.
    lines = [b for k, b in app.tg.sent if k == "text"]
    assert lines == ["Free LLM providers comparison, researching"], lines
    edits = [b for k, b in app.tg.sent if k == "edit"]
    assert edits == ["Free LLM providers comparison, writing the PDF"], edits
    # AND IT EDITS THAT MESSAGE: the same id the first call returned, which is
    # the property - an edit that landed on some other message would satisfy
    # the bodies above and be a different defect.
    assert app.tg.edits == [(first, edits[0])], app.tg.edits
    # THE REPEAT HANDS BACK THE LINE IT ALREADY SENT, NOT None (main 12-15).
    # This clause used to read `again is None`, which was true when the
    # dedupe only suppressed. Since 12-13 a repeat returns the existing
    # message id so a later milestone EDITS that message instead of sending
    # a second one (two messages for one task, main 12-13), and returning
    # None would tell the caller nothing exists. The outcome this test is
    # named for is the line above - one "researching" line for one task
    # across a fresh process - and it still holds.
    # AND THE LATER MILESTONE HANDS BACK THE SAME MESSAGE, because that is the
    # message it edited. This clause used to require other != first, from the
    # days when the later milestone sent its own message; with the edit it is
    # the same id, and requiring a different one would fail the very behaviour
    # the assertion above now pins.
    assert first and again == first and other == first, (first, again, other)


def test_d1_retry_never_resends_the_same_milestone(tmp_path):
    """Real path: a worker that comes back empty is bounced once and
    re-run; the re-run must not send the owner a second identical
    '..., researching' line."""
    script = {"front": [
        {"tool_calls": [("delegate_task",
                         {"title": "Free LLM providers comparison",
                          "brief": "compare free LLM providers and give a "
                                   "short text answer"})]},
        {"content": "On it."}],
        "worker": [
        {"tool_calls": [("web_search", {"query": "free llm providers"})]},
        {"content": ""},                      # empty: bounced and re-run
        {"tool_calls": [("web_search", {"query": "free llm providers 2"})]},
        {"content": "OpenRouter, Gemini and Groq have free tiers."}]}
    app, srv = make_app(tmp_path, script)
    # THE ACK IS HELD FOR A MOMENT SINCE 12-17 (cfg.ack_delay_s, 4s by
    # default) so a task that answers in a second costs one message. This
    # worker answers in under a second, so with the shipped hold there is no
    # line at all and nothing to count - which made this assertion vacuous
    # rather than true (measured 12-19: the only text was the answer and the
    # trace said task_ack_dropped). The subject is the BOUNCE, so the hold is
    # set short and the worker is held past it: the line goes out first, the
    # empty pass is bounced and re-run, and D1 says he still reads it once.
    app.cfg.ack_delay_s = 0.2
    real = type(app)._worker_run

    async def slow(*a, **k):
        await asyncio.sleep(1.0)      # past the hold, not past the test
        return await real(app, *a, **k)

    app._worker_run = slow

    async def go():
        delivery = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "compare free LLM providers, "
                                      "short text please", "message_id": 1})
            for _ in range(400):
                rows = app.store.tasks()
                if rows and rows[0]["status"] in ("done", "failed"):
                    break
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.5)
        finally:
            delivery.cancel()
    run(asyncio.wait_for(go(), timeout=90))

    lines = [b for k, b in app.tg.sent if k == "text"
             and (b.endswith("now.") or b.startswith("Picking that back up"))]
    # the line is the ack delegate() sends, in our own words for the work
    # (main 12-16: it used to be his ask handed back with ", researching"
    # on the end), and D1's point is unchanged: exactly one line, never a
    # second on the bounce
    # ONE LINE, AND IT PROMISES NOTHING (12-19): the ack no longer ends with
    # "I'll send you the result when it's done". The exact wording is pinned in
    # tests/test_retry_ack.py; this test's point is that the retry sends one
    # ack and never a second on the bounce.
    assert len(lines) == 1, lines
    # the front door decides this turn before the model: the scripted
    # front lane is never entered (scripts/script_inventory.py)
    assert turns_called(srv) == {}, turns_called(srv)
    srv.stop()


def test_k3_one_message_one_fact_whatever_the_paths(tmp_path):
    """Real path: the owner states a fact; the extraction lane returns two
    wordings and the front model also calls remember - the fact lands
    once, live."""
    script = {"front": [
        {"tool_calls": [("remember", {"kind": "fact",
                                      "text": "plumber 1800"})]},
        {"content": "Noted."}],
        "memory": [
        {"content": "fact: the plumber costs 1800\n"
                    "fact: plumber 1800"}]}
    app, srv = make_app(tmp_path, script)
    run(app.handle({"text": "the plumber costs 1800, save it",
                    "message_id": 1}))
    for _ in range(100):
        n = app.store.db.execute(
            "SELECT count(*) c FROM memory WHERE superseded_by IS NULL"
            ).fetchone()["c"]
        if n:
            break
        import time
        time.sleep(0.05)
    import time
    time.sleep(1.5)          # the async extraction pass lands
    live = app.store.db.execute(
        "SELECT id, text, source FROM memory WHERE superseded_by IS NULL"
        ).fetchall()
    assert len(live) == 1, [dict(r) for r in live]
    srv.stop()


def test_k3_extraction_variants_from_one_message_stay_one_row(tmp_path):
    """The extractor's own variants ('costs' / 'charges') are not a
    subset pair; the same-message guard still keeps one live row."""
    st = Store(str(tmp_path))
    a = st.remember("fact", "the plumber costs 1800 today", source="chat",
                    source_message_id=7)
    b = st.remember("fact", "the plumber costs 1800 roughly", source="chat",
                    source_message_id=7)
    c = st.remember("fact", "plumber 1800", source="tool", trust="agent",
                    source_message_id=7)
    live = st.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL").fetchall()
    assert len(live) == 1, [r["text"] for r in live]
    # two real facts in one message (same value, distinct subjects)
    # never merge
    st.remember("fact", "mom's flight lands 6pm", source="chat",
                source_message_id=9)
    st.remember("fact", "dad's flight lands 6pm", source="chat",
                source_message_id=9)
    pair = st.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL"
        " AND text LIKE '%flight%'").fetchall()
    assert len(pair) == 2, [r["text"] for r in pair]
    # a different message with a genuinely different fact still lands
    d = st.remember("fact", "the electrician costs 2400", source="chat",
                    source_message_id=8)
    assert d is not None


def test_d2_negated_file_word_never_becomes_a_document_ask(tmp_path,
                                                           monkeypatch):
    """'in text, not a pdf' carries a file word only as a negation, so it
    must never become a document ask.

    This used to be pinned on the Scope line the delegate carried to the
    worker. A clear work ask now takes the fast delegate path, which builds
    no Scope line, so the rule has to hold where the document is actually
    built: nothing is built and no file ships. It does not hold today - the
    gate reads the word "pdf" inside "not a pdf" as a document ask, builds
    the worker's pdf and delivers it (live shape: the milestones read "in
    text, not PDF, writing the PDF").
    """
    script = {"front": [
        {"tool_calls": [("delegate_task",
                         {"title": "Free LLM providers comparison",
                          "brief": "compare free LLM providers, in text, "
                                   "not a pdf"})]},
        {"content": "On it."}],
        "worker": [
        # two searches: with one weak hit the answer is refused unread
        # (weak_search_gate), which would measure that gate instead of this
        # one. The pdf the worker would build is pinned at the tool in
        # test_pdf_gate; here the question is what ships.
        {"tool_calls": [("web_search", {"query": "free llm providers"})]},
        {"tool_calls": [("web_search", {"query": "openrouter free tier"})]},
        {"content": "Free tiers: OpenRouter free models, Gemini free tier, "
                    "Groq free tier."},
        {"content": "Free tiers: OpenRouter free models, Gemini free tier, "
                    "Groq free tier."},
        {"content": "Free tiers: OpenRouter free models, Gemini free tier, "
                    "Groq free tier."}]}
    app, srv = make_app(tmp_path, script)
    # ITS OWN STATE (main 12-11): alone, this test used the real search chain
    # and weak_search_gate refused the answer unread; with the file it passed
    # only because a sibling had left the chain pointing at a fake. A test
    # whose outcome depends on which other test shares its worker is a coin,
    # not a test.
    install_fake_search(monkeypatch, app.cfg, results=[
        {"title": "Free LLM providers", "url": "https://example.com/llm",
         "snippet": "OpenRouter free models, Gemini free tier, Groq free "
                    "tier."}])

    async def go():
        delivery = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "compare free LLM providers, "
                                      "in text, not a pdf",
                              "message_id": 1})
            for _ in range(400):
                rows = app.store.tasks()
                if rows and rows[0]["status"] in ("done", "failed"):
                    break
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.5)
        finally:
            delivery.cancel()
    run(asyncio.wait_for(go(), timeout=90))

    row = app.store.task_get(app.store.tasks()[0]["id"])
    assert row["brief"].startswith("compare free LLM providers")
    # the worker's scratch is under out/w<id>, so the old check for
    # out/llms.pdf could never see the file it was looking for
    assert [p for k, p in app.tg.sent if k in ("doc", "photo")] == [], \
        app.tg.sent
    assert not list(tmp_path.rglob("*.pdf")), list(tmp_path.rglob("*.pdf"))
    assert any("OpenRouter" in str(t) for k, t in app.tg.sent
               if k == "text"), app.tg.sent
    srv.stop()


def test_empty_file_entry_is_never_emitted(tmp_path):
    """A falsy path in a delivery produces no file event at all."""
    from stick import mirror
    sent = []

    class API:
        def emit(self, type, **kw):
            sent.append((type, kw))

    class Real:
        async def send_document(self, path, caption=""):
            sent.append(("real_doc", path))
            return 1

        async def send_photo(self, path, caption="", *a, **k):
            sent.append(("real_photo", path))
            return 1

    m = mirror.MirrorTG(Real(), API())
    run(m.send_document(""))
    run(m.send_photo(""))
    assert sent == []


LONG = ("OpenRouter free models: 20 req/min, no card. Groq free tier: fast "
        "Llama and Qwen, daily token caps. Cerebras free tier: very fast, "
        "small context. Pick OpenRouter first, Groq for speed.")


def _d2_run(tmp_path, delegate_brief, ask, worker):
    script = {"front": [
        {"tool_calls": [("delegate_task",
                         {"title": "Free LLM providers comparison",
                          "brief": delegate_brief})]},
        {"content": "On it."}], "worker": worker}
    app, srv = make_app(tmp_path, script)

    async def go():
        delivery = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": ask, "message_id": 1})
            for _ in range(400):
                rows = app.store.tasks()
                if rows and rows[0]["status"] in ("done", "failed"):
                    break
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.5)
        finally:
            delivery.cancel()
    run(asyncio.wait_for(go(), timeout=90))
    return app, srv


def test_d2b_short_comparison_text_answer_is_the_result(tmp_path):
    """Run10 retest: 'a short comparison' names no file. A worker that
    ends with a text answer is done, not 'no pdf produced', and no
    no-pdf retry is triggered."""
    app, srv = _d2_run(
        tmp_path, "compare free LLM providers",
        "give me a short comparison of free LLM providers",
        [{"content": LONG}, {"content": LONG}])
    row = app.store.task_get(app.store.tasks()[0]["id"])
    assert row["status"] == "done", row
    assert any("OpenRouter" in str(p) for k, p in app.tg.sent), app.tg.sent
    assert not [p for k, p in app.tg.sent if k in ("doc", "photo")]
    srv.stop()


def test_d2b_text_fallback_when_retry_makes_no_calls(tmp_path):
    """Even if the brief reaches the worker without the Scope line, a
    substantive text answer for an ask that never says pdf is delivered."""
    from stick.agent import _wants_pdf
    assert not _wants_pdf("Free LLM providers comparison",
                          "compare free LLM providers\n\nScope: do exactly "
                          "what he asked and nothing else. No extra files, "
                          "PDFs, reports or messages unless he asked for one.")
    assert _wants_pdf("Brief", "make a pdf report of the monsoon")


def test_a5_ambiguous_ask_gets_one_clarifying_question(tmp_path):
    """Run10 A5: 'can you sort that thing for tomorrow' got two questions.
    The prompt asks for one; the reply policy trims a stacked pair to the
    first on the real handle() path.

    A vague ask is answered by the referent guard before the front model is
    called at all (REG-178), so what this pins is the promise, not the
    front's words: exactly one question, and no worker started to guess
    what 'that thing' is. The front script stays as the second line of
    defence if the guard ever stops firing.
    """
    from stick import prompts
    assert "ONE short clarifying question" in prompts.FRONT
    script = {"front": [{"content": "Could you specify what 'that thing' "
                                    "refers to? Also, what time tomorrow "
                                    "are you thinking about?"}]}
    app, srv = make_app(tmp_path, script)
    run(app.handle({"text": "can you sort that thing for tomorrow",
                    "message_id": 1}))
    texts = [t for k, t in app.tg.sent if k == "text"]
    assert len(texts) == 1, texts              # one question, never two
    assert "?" in texts[0], texts
    assert app.store.tasks() == [], app.store.tasks()   # no worker guesses
    srv.stop()


def test_one_question_leaves_real_content_and_lists_alone():
    from stick.agent import _one_question as q
    two = "Your flight is at 6. Want a reminder? Need a cab?"
    assert q(two) == two                    # a statement carries content
    lst = "1. what is it?\n2. when?"
    assert q(lst) == lst
    assert q("Sure, which one? And for when?") == "Sure, which one?"
    assert q("What do you mean?") == "What do you mean?"
    assert q("x" * 300 + "? a? b?") == "x" * 300 + "? a? b?"   # long: kept
