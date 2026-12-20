"""Issue #82: the consent page lays the card out instead of flattening it.

At 4a00f49, where the issue was filed, the page put the whole gate summary in
one <pre> - and the summary had already been collapsed to a single line by
consent._clean - so "exact words:", the words themselves and the
standing-approval note ran together in one paragraph, with the card's own
"> " quote prefix showing as text.

These read the page the server actually serves, and the summary the gate
actually stores, rather than a substring of the card builder.
"""
import asyncio
import html

import pytest

from solus import buildinfo, consent, releases

CARD = ("Send this to Priya on Telegram?\nexact words:\n"
        "> I'll be 10 minutes late\n\n"
        "I ask about this one every time: there is no exact key for it.")


@pytest.fixture(autouse=True)
def _gate_store(tmp_path):
    consent.configure(str(tmp_path), "https://solus.test", 900)
    yield
    consent.configure("", "", 900)


def _page(tmp_path, summary):
    """(status, the page as text, the gate) for a gate holding `summary`."""
    from test_appapi import make, req

    async def go():
        api, _ = make(tmp_path)
        await api.start()
        g = consent.open_gate("approve", summary, card="ap-1000000009")
        s, body = await req(api, "GET", f"/c/{g['token']}", token=None)
        await api.stop()
        return s, body.decode("utf-8"), g

    return asyncio.run(go())


def test_the_summary_keeps_the_lines_the_card_was_built_with(tmp_path):
    _s, _page_text, g = _page(tmp_path, CARD)
    assert g["summary"] == CARD
    assert g["summary"].split("\n")[0] == "Send this to Priya on Telegram?"
    assert g["summary"].split("\n")[2] == "> I'll be 10 minutes late"


def test_the_page_puts_the_words_in_their_own_block(tmp_path):
    _s, page, _g = _page(tmp_path, CARD)
    assert "<blockquote>" in page
    words = page.split("<blockquote>", 1)[1].split("</blockquote>", 1)[0]
    assert words == html.escape("I'll be 10 minutes late")
    # the ask is a paragraph of its own, above the block
    before = page.split("<blockquote>", 1)[0]
    assert ('<p class="ask">Send this to Priya on Telegram?</p>'
            in before)
    # the standing-approval note comes after the block, muted, not inside it
    after = page.split("</blockquote>", 1)[1]
    assert ('<p class="muted">I ask about this one every time:'
            in after)
    assert "I ask about this one every time" not in words


def test_the_cards_quote_prefix_never_reaches_the_page(tmp_path):
    _s, page, _g = _page(tmp_path, CARD)
    assert "&gt;" not in page
    assert "> I" not in page


def test_the_version_line_carries_no_sha(tmp_path):
    _s, page, _g = _page(tmp_path, CARD)
    assert f'<p class="muted">solus {releases.version()}</p>' in page
    sha = buildinfo.sha()
    assert f"({sha})" not in page
    assert f"<!-- build {sha} -->" in page


def test_a_message_that_spans_lines_keeps_them(tmp_path):
    card = ("Send this to Priya on Telegram?\nexact words:\n"
            "> first line\n> second line")
    _s, page, _g = _page(tmp_path, card)
    assert "first line\nsecond line" in page


def test_a_command_keeps_a_monospace_block(tmp_path):
    card = "Okay to run this?\nexact command:\n> rm -rf ./old"
    _s, page, _g = _page(tmp_path, card)
    assert '<blockquote class="cmd">rm -rf ./old</blockquote>' in page
