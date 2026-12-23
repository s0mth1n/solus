"""Both directions of the weak-search citation rule, in one place.

The gate has now been wrong in both directions on the same day:
- it refused a worker answer that was built on real hits (run10 d2), because
  it judged the shape of the search output and never looked at the answer;
- then it accepted an answer that only repeated the TITLE of an irrelevant
  hit (test_fixes::test_worker_answer_from_weak_search_is_not_delivered),
  because the hit's domain label appeared in the answer - and the label was
  the ask's own subject.

The rule these pin: naming a source counts only when the ask did not already
name it, and when a hit's page was actually read, what the page says decides.
"""
import types

from stick.agent import _answer_cites_results


def _ctx(hits, tried, pages=None):
    ctx = types.SimpleNamespace(search_hits=list(hits),
                                search_tried=list(tried))
    ctx.fetched_urls = list((pages or {}).keys())
    return ctx


def _patch_pages(monkeypatch, pages):
    from stick import tools

    def fake_get(ctx, url):
        return ("sha-" + url, pages.get(url, ""))
    monkeypatch.setattr(tools, "_page_text_get", fake_get)


def test_an_answer_built_on_real_hits_is_delivered(monkeypatch):
    _patch_pages(monkeypatch, {})
    ctx = _ctx(["OpenRouter free models - https://openrouter.ai/docs",
                "Gemini free tier - https://ai.google.dev/pricing"],
               ["free llm providers"])
    answer = ("Free tiers: OpenRouter free models, Gemini free tier, Groq "
              "free tier. Shortest path: OpenRouter.")
    assert _answer_cites_results(answer, ctx) is True


def test_an_answer_repeating_the_title_of_an_irrelevant_hit_is_refused(
        monkeypatch):
    _patch_pages(monkeypatch, {})
    ctx = _ctx(["WEAK MATCH: the best result lacks: agent, android. IT IS "
                "PROBABLY OFF-TOPIC. Do not state urls "
                "https://solus.co.in/ https://getsol.us/"],
               ["solus agent android"])
    # "Solus" is the ask's own subject, so naming it cites nothing
    assert _answer_cites_results("Top result: Solus | Home", ctx) is False


def test_a_read_page_decides_over_its_title(monkeypatch):
    _patch_pages(monkeypatch,
                 {"https://solus.co.in/": "This page is about paint shops."})
    ctx = _ctx(["Solus | Home - https://solus.co.in/"],
               ["find the solus agent"])
    assert _answer_cites_results("Top result: Solus | Home", ctx) is False
    # the same page, and an answer that uses what the page actually says
    assert _answer_cites_results(
        "The page is about paint shops, not the agent.", ctx) is True
