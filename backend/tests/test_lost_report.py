"""Regression: the four phone prompts that lost their reports. The final
delivered text must carry the worker's real content (headlines with links,
the file name, population numbers, compared prices), never the bare
"<title>, done." line."""

import asyncio

from test_core import make_app, run

from solus import tools as _tools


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


def test_news_headlines_with_links_delivered(tmp_path):
    # the final-check bounce re-runs a short news answer; the retry must
    # never replace the worker's real headlines with its own thinner text
    script = {
        "front": [
            {"tool_calls": [("delegate_task",
                             {"title": "Tech news headlines",
                              "brief": "today's top India tech headlines "
                                       "with links"})]},
            {"content": "On it."},
        ],
        "worker": [
            {"tool_calls": [("web_search", {"query": "India tech news "
                                            "today"})]},
            {"content": "Top tech headlines today: ISRO's Gaganyaan test "
                        "succeeds (thehindu.com/sci-tech/gaganyaan); Apple "
                        "posts record Mumbai sales (livemint.com/tech/apple-"
                        "mumbai); Infosys Q3 beats estimates (moneycontrol."
                        "com/infosys-q3)."},
            # the final-check retry gets only this thinner fallback
            {"content": "could not find more"},
        ],
    }
    app, srv = make_app(tmp_path, script)
    _tools._IMPLS["web_search"] = lambda a, c, ap: "results"

    run(_drain(app, lambda: any(
        "thehindu.com/sci-tech/gaganyaan" in t for t in _texts(app))))
    srv.stop()
    texts = _texts(app)
    assert any("Gaganyaan" in t and "moneycontrol.com" in t for t in texts)
    assert not any(t.strip() == "Tech news headlines, done." for t in texts)


def test_one_page_pdf_reply_names_the_file(tmp_path):
    script = {
        "front": [
            {"tool_calls": [("delegate_task",
                             {"title": "Workout plan PDF",
                              "brief": "one-page PDF of my workout plan, "
                                       "tell me the file name"})]},
            {"content": "On it."},
        ],
        "worker": [
            {"tool_calls": [("pdf", {"kind": "prose", "title": "Workout Plan",
                                     "body": "Push, pull, legs.",
                                     "filename": "workout-plan.pdf"})]},
            {"tool_calls": [("file_done", {"path": "out/workout-plan.pdf"})]},
            {"content": "Your one-page workout plan is ready as "
                        "workout-plan.pdf."},
        ],
    }
    app, srv = make_app(tmp_path, script)

    run(_drain(app, lambda: any(k == "doc" for k, _ in app.tg.sent)))
    srv.stop()
    texts = _texts(app)
    assert any("workout-plan.pdf" in t for t in texts), texts
    assert not any(t.strip() == "Workout plan PDF, done." for t in texts)


def test_population_numbers_from_three_sites_delivered(tmp_path):
    script = {
        "front": [
            {"tool_calls": [("delegate_task",
                             {"title": "City populations",
                              "brief": "largest city populations from 3 "
                                       "sites"})]},
            {"content": "On it."},
        ],
        "worker": [
            {"tool_calls": [("web_search", {"query": "largest cities"})]},
            {"content": "Tokyo is the largest at 37.4 million "
                        "(worldpopulationreview.com), Delhi second at 32.9 "
                        "million (macrotrends.net), Shanghai third at 29.2 "
                        "million (demographia.com). All three are 2025 "
                        "metro estimates."},
        ],
    }
    app, srv = make_app(tmp_path, script)
    # the figures must appear in what the worker read, or the grounding
    # check bounces the answer
    _tools._IMPLS["web_search"] = lambda a, c, ap: (
        "Tokyo 37.4 million\nDelhi 32.9 million\nShanghai 29.2 million")

    run(_drain(app, lambda: any(
        "37.4 million" in t for t in _texts(app))))
    srv.stop()
    texts = _texts(app)
    assert any("32.9 million" in t and "macrotrends.net" in t for t in texts)
    assert not any(t.strip() == "City populations, done." for t in texts)


def test_price_compare_two_sites_delivered(tmp_path):
    # "compare" is document-type work: the worker builds the PDF, and the
    # reply still has to carry the prices it found
    script = {
        "front": [
            {"tool_calls": [("delegate_task",
                             {"title": "iPhone 16 price compare",
                              "brief": "iPhone 16 128GB price on "
                                       "apple.com/in and amazon.in"})]},
            {"content": "On it."},
        ],
        "worker": [
            {"tool_calls": [("pdf", {"kind": "prose", "title": "iPhone 16 price compare",
                                     "body": "apple.com/in Rs 79,900; "
                                             "amazon.in Rs 77,490",
                                     "filename": "iphone16.pdf"})]},
            {"tool_calls": [("file_done", {"path": "out/iphone16.pdf"})]},
            {"content": "iPhone 16 (128GB) is Rs 79,900 on apple.com/in "
                        "and Rs 77,490 on amazon.in. amazon.in is cheaper "
                        "by Rs 2,410."},
        ],
    }
    app, srv = make_app(tmp_path, script)

    # The brief names two sites and no document, so "document only when he
    # names one" refuses the worker's pdf and delivers the answer as text.
    # That is the policy working, not the report being lost: this test used
    # to wait for a doc and therefore waited forever (12-11).
    run(_drain(app, lambda: any("79,900" in t for t in _texts(app))))
    srv.stop()
    texts = _texts(app)
    assert any("79,900" in t and "77,490" in t for t in texts), texts
    assert not any(k == "doc" for k, _ in app.tg.sent), \
        "a document was shipped for an ask that named none"
    assert not any(t.strip() == "iPhone 16 price compare, done."
                   for t in texts)
