"""A claim that rests on one page is not corroboration (row 65, main 12-17).

The row's gap was "a cross-check for single-page claims": web_research read
several pages, quoted them with their URLs, and then said nothing about
whether the sentence the model was about to write was carried by one page or
by three. One page is the shape that gets repeated as fact.

PEER READ, per the owner's rule: cloned NousResearch/hermes-agent shallow at
HEAD and read the web files - tools/web_tools.py 586 lines,
web_tools_extract.py 308, web_tools_rescue.py 164, web_tools_truncate.py 198,
web_result_cache.py 338 - plus a grep of all 178 files under tools/ for
corroborat / cross-check / single source. Hermes has no claim cross-check in
its web path: their extract module is provider resolution and URL validation,
their cache is a disk cache, their rescue is a keyless retry. So there is
nothing to port for this row, and what is built here is our own docanswer
rule (the same content words, the same minimum) applied to the excerpts the
research actually read, which is the mechanism this tree already uses for his
documents.
"""
from stick import research


def _brief(pages):
    """pages: [(sid, url, text), ...] as a Brief the check can read."""
    b = research.Brief(question="q")
    for sid, url, text in pages:
        b.sources.append(research.Source(sid=sid, url=url, ok=True))
        b.excerpts.append(research.Excerpt(sid=sid, url=url, text=text))
    return b


TWO = [
    ("S1", "https://a.example/x", "The Pixel 9 costs 799 dollars at launch."),
    ("S2", "https://b.example/y", "Google's Pixel 9 costs 799 dollars."),
]
ONE = [
    ("S1", "https://a.example/x", "The Pixel 9 costs 799 dollars at launch."),
    ("S2", "https://b.example/y", "A camera review with nothing about price."),
]


def test_a_claim_two_pages_carry_is_grounded_and_not_flagged():
    got = research.check(_brief(TWO), ["the Pixel 9 costs 799 dollars"])
    assert got["grounded"], got
    row = got["grounded"][0]
    assert row["single"] is False, row
    assert sorted(row["sids"]) == ["S1", "S2"], row


def test_a_claim_one_page_carries_is_grounded_and_flagged():
    """The row's subject. The claim is TRUE in the pages read and it is still
    one source, so the answer must say so rather than call it verified."""
    got = research.check(_brief(ONE), ["the Pixel 9 costs 799 dollars"])
    assert got["grounded"], got
    row = got["grounded"][0]
    assert row["single"] is True, row
    assert row["sids"] == ["S1"], row
    said = research.render_claims(got)
    assert "RESTS ON ONE PAGE" in said, said


def test_a_claim_no_page_carries_is_refused_with_the_words_it_lacked():
    got = research.check(_brief(ONE), ["the Pixel 9 ships with a charger"])
    assert not got["grounded"], got
    row = got["refused"][0]
    assert row["sid"] == "S1", row
    assert "does not carry" in row["why"], row
    assert "charger" in row["why"], row["why"]
    assert "not in the pages read" in research.render_claims(got)


def test_a_sentence_with_no_checkable_words_is_refused_plainly():
    got = research.check(_brief(ONE), ["it is"])
    assert got["refused"] and "no words" in got["refused"][0]["why"], got


def test_nothing_to_check_renders_nothing():
    assert research.render_claims(research.check(_brief(ONE), [])) == ""


def test_the_tool_offers_claims():
    """The wiring, not just the module: the schema takes claims, so a caller
    can ask for the check."""
    from stick import tools
    schemas = getattr(tools, "TOOLS", None) or []
    found = [t for t in schemas
             if (t.get("function") or {}).get("name") == "web_research"]
    if found:
        props = found[0]["function"]["parameters"]["properties"]
        assert "claims" in props, props
    else:
        # the registry is assembled elsewhere in this build; the schema text
        # is still the contract the model reads
        import inspect
        src = inspect.getsource(tools)
        assert '"claims": {"type": "array"' in src


def test_the_check_lands_in_what_the_tool_hands_the_model(tmp_path, monkeypatch):
    """THE EDGE, not the function (main 12-17): the schema taking claims proves
    nothing about the path. This drives tools._web_research itself, with only
    the network layer replaced by a canned Brief, and asserts the check is in
    the text the tool returns. Red if the block is never appended, which is the
    wiring failure a function test cannot see."""
    import asyncio
    import types

    from stick import tools
    from test_core import make_app

    app, _srv = make_app(tmp_path, [{"content": "ok"}])
    canned = _brief(ONE)
    canned.question = "what does the Pixel 9 cost"

    async def fake_research(question, cfg, **kw):
        return canned

    monkeypatch.setattr(research, "research", fake_research)
    ctx = types.SimpleNamespace(cfg=app.cfg, is_worker=False, task_id=None,
                                store=app.store)
    body = asyncio.run(asyncio.wait_for(tools._web_research(
        {"question": "what does the Pixel 9 cost",
         "claims": ["the Pixel 9 costs 799 dollars"]}, ctx, app), timeout=30))
    assert isinstance(body, str), body
    assert "CLAIM CHECK" in body, body
    assert "RESTS ON ONE PAGE" in body, body
    assert "the Pixel 9 costs 799 dollars" in body, body
