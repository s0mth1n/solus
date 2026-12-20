"""The same answer has to read right on every door (COMPARISON row: message
shape). One long, realistic answer - a paragraph, a list, a code block, a
link inside a sentence, a bare URL, a file name - driven through the real
front door with all three transports wired up:

  * Telegram: the real Telegram transport, with only its HTTP call faked, so
    its own split and HTML render run;
  * WhatsApp: the real channel, against a fake Cloud API;
  * the app: the real MirrorTG in front of a fake app API.

What is asserted on each door: parts arrive in order, nothing is dropped,
no part exceeds the channel's limit, no URL is cut in two, a list item is
never separated from its words, a fenced block keeps its whitespace and is
never left dangling open, and a channel without markdown never gets raw
markers.
"""

import asyncio
import html
import json
import re

from test_core import make_app, run
from test_whatsapp import FakeGraph, creds, OWNER
from solus import whatsapp as wa
from solus.msgshape import split as shape_split, for_whatsapp
from solus.telegram import Telegram, _split, _rendered, TG_LIMIT
from solus import mirror

URL = "https://example.com/reports/2026/iceland-population-review?utm_source=chat"
BARE = "https://example.com/raw/iceland-population-2026.csv"
CODE = ("```python\nfor row in rows:\n    if row.city == 'Reykjavik':\n"
        "        print(row.name, row.population)\n```")
PARA = ("The registry figure and the estimate differ by a few thousand "
        "people, and the difference is the people who moved between the two "
        "releases, plus the small correction Statistics Iceland published "
        "in the same quarter about the capital region's boundary change. ")
ANSWER = (
    "Here is what I found on Iceland's population, with the caveat that the "
    "registry figure and the estimate differ by a few thousand people.\n\n"
    + PARA * 8 + "\n\n"
    "What the sources say:\n"
    + "\n".join(f"- Point {i}: the registry counted "
                f"{350000 + i * 1000:,} residents in that release." for i in
                range(1, 13))
    + "\n\n"
    "The exact query I ran is this, so you can repeat it:\n"
    + CODE + "\n\n"
    + PARA * 10
    + f"The full report is at {URL} and the summary file I saved is "
    "iceland_population_2026.csv in your out folder. Ask me for the raw "
    f"table if you want it: {BARE}.\n"
)


def source_urls(text):
    return set(re.findall(r"https?://[^\s<>\[\]\"']+", text))


def urls_intact(parts, source):
    """No part holds a truncated URL, and every URL from the source arrives
    whole somewhere."""
    wanted = source_urls(source)
    seen = set()
    for part in parts:
        for url in source_urls(part):
            if url not in wanted:
                return False
            seen.add(url)
    return seen == wanted


class FakeAppAPI:
    """Stands in for the app's event stream: records what it is told."""

    def __init__(self):
        self.events = []

    def emit(self, type_, **fields):
        self.events.append((type_, fields))
        return len(self.events)

    def history_id_of(self, message_id):
        return None

    def record_user(self, text, attachments=None):
        return 1


class RecordingTelegram(Telegram):
    """The real transport, with only the HTTP call replaced."""

    def __init__(self):
        super().__init__("tok", [1])
        self.payloads = []

    async def _post(self, method, **kwargs):
        body = kwargs.get("json") or {}
        if method == "sendMessage":
            self.payloads.append(body)
            return {"message_id": len(self.payloads)}
        return {"ok": True, "result": True}

    def texts(self):
        return [p.get("text", "") for p in self.payloads]


def wa_bodies(graph):
    out = []
    for call in graph.calls:
        if not call["path"].endswith("/messages"):
            continue
        body = json.loads(call["body"] or b"{}")
        if body.get("type") == "text":
            out.append(body["text"]["body"])
    return out


def wire_all(app, monkeypatch, graph):
    tg = RecordingTelegram()
    ch = wa.WhatsApp(creds(), app.store, on_message=app.handle, port=0)
    api = FakeAppAPI()
    monkeypatch.setattr(wa, "GRAPH", f"http://127.0.0.1:{graph.port}")
    # the app's mirror sees the same words Telegram does
    app.tg = mirror.MirrorTG(wa.ChannelTG(tg, ch, default_of=app._channel_now),
                             api)
    return tg, ch, api


def strip_html(text):
    return html.unescape(re.sub(r"<[^>]+>", "", text))


def test_a_long_answer_reads_right_on_every_door(tmp_path, monkeypatch):
    """The same answer, taken on each door in turn: capped, in order, whole,
    and never carrying raw markers into a channel that cannot show them."""
    script = {"front": [{"content": ANSWER}] * 3}
    app, srv = make_app(tmp_path, script)
    graph = None

    async def go():
        nonlocal graph
        graph = await FakeGraph().start()
        tg, ch, api = wire_all(app, monkeypatch, graph)
        try:
            # 1. he asks on Telegram
            await app.handle({"text": "population of iceland?",
                              "message_id": 501})
            # 2. he asks the same on WhatsApp
            await ch._dispatch(ch.item_for(
                {"id": "wamid.shape", "type": "text",
                 "text": {"body": "and the same for iceland?"}}, OWNER))
            # 3. and in the app
            await app.handle({"text": "same again please", "message_id": -501,
                              "source": "app"})
            await asyncio.sleep(0.2)
        finally:
            await ch.close()
            await graph.stop()
        return tg, ch, api

    tg, ch, api = run(go())

    # --- Telegram: the real transport, its own cap and render
    parts = [strip_html(p) for p in tg.texts()]
    assert len(parts) >= 1
    assert all(len(p) <= TG_LIMIT for p in tg.payloads and
               [x.get("text", "") for x in tg.payloads])
    assert "Here is what I found" in parts[0]
    assert "Ask me for the raw table" in " ".join(parts)
    assert urls_intact(parts, ANSWER)

    # --- WhatsApp: its own markup and its own cap
    wparts = wa_bodies(graph)
    assert wparts and all(len(p) <= wa.TEXT_LIMIT for p in wparts)
    assert "Here is what I found" in wparts[0]
    assert urls_intact(wparts, ANSWER)
    assert not any("**" in p or p.lstrip().startswith("#") for p in wparts)

    # --- the app: one event per turn, the whole answer, the same words
    replies = [f for t, f in api.events if t == "reply"]
    # "SAME AGAIN" IS NEW WORK (12-19, #154): the app message starts its own
    # turn rather than folding into the one before it, so the answer that was
    # still in flight when it arrived is marked as answering an earlier
    # message. That marker is a sentence in front of the answer, not a
    # different answer: what this test holds is the shape of the long reply,
    # so it reads the answer under the marker.
    assert len(replies) == 3
    for r in replies:
        body = r["text"]
        if "This answers your earlier message" in body:
            body = body.split("\n\n", 1)[-1]
        assert body.startswith("Here is what I found"), body[:120]
        assert URL in r["text"] and BARE in r["text"]
    # the app and Telegram are given the same words
    from solus.msgshape import for_plain
    def flat(t):
        return " ".join(for_plain(t).split())
    # the same words on both: same opening, same closing, same URLs
    assert flat(replies[0]["text"])[:200] == flat("\n".join(parts))[:200]
    assert flat(replies[0]["text"])[-120:] == flat("\n".join(parts))[-120:]
    for url in (URL, BARE):
        assert url in replies[0]["text"] and url in " ".join(parts)
    srv.stop()


def test_a_multiline_answer_keeps_its_shape_on_every_door(tmp_path,
                                                          monkeypatch):
    """A list and a code block, driven straight at both transports: the list
    arrives in one piece, the code keeps its whitespace, and neither is cut
    through the middle."""
    multi = ("What the sources say:\n"
             + "\n".join(f"- Point {i}: the registry counted "
                          f"{350000 + i * 1000:,} residents." for i in
                          range(1, 13))
             + "\n\nThe query:\n" + CODE + "\n\nDone.")
    app, srv = make_app(tmp_path, {})
    graph = None

    async def go():
        nonlocal graph
        graph = await FakeGraph().start()
        tg, ch, api = wire_all(app, monkeypatch, graph)
        try:
            tg.chat_id = 1
            await tg.send(multi)
            ch.to = OWNER
            await ch.send(multi)
        finally:
            await ch.close()
            await graph.stop()
        return tg

    tg = run(go())
    tg_parts = [strip_html(p) for p in tg.texts()]
    wa_parts = wa_bodies(graph)
    for door, parts in (("telegram", tg_parts), ("whatsapp", wa_parts)):
        assert len(parts) == 1, (door, len(parts))
        body = parts[0]
        assert "Point 1:" in body and "Point 12:" in body, door
        # the code keeps its indentation, and it is one block
        assert "    if row.city == 'Reykjavik':" in body, door
    assert wa_parts[0].count("```") == 2          # WhatsApp's mono fence
    assert "**" not in wa_parts[0]
    srv.stop()


def test_a_message_at_the_limit_is_cut_where_it_still_reads():
    """One paragraph, no blank lines, just over the limit: the cut lands
    between sentences and the rest follows, in order."""
    sentence = "The registry counted residents in that release, per region. "
    text = sentence * 80
    parts = shape_split(text, 1000)
    assert len(parts) > 1
    assert all(len(p) <= 1000 for p in parts)
    assert " ".join(parts).split() == text.split()
    for p in parts[:-1]:
        assert p.rstrip().endswith("."), p[-40:]


def test_a_url_is_never_cut_in_two():
    url = "https://example.com/" + "a" * 300
    text = ("See " + url + " for the whole table, and then read the note "
            "that follows it about the estimate.") * 6
    parts = shape_split(text, 400)
    assert urls_intact(parts, text)
    assert any(url in p for p in parts)


def test_a_url_longer_than_the_limit_is_still_never_cut():
    """The one thing the splitter may hand out over its limit.

    A URL longer than the cap cannot be split without turning one reachable
    page into two dead strings, so it travels whole and the parts either side
    stay inside the cap. The test above uses a URL shorter than the limit,
    which the line-based split keeps whole for a different reason - deleting
    the atomic-URL branch leaves it green (12-17), so this is the case that
    pins the branch."""
    url = "https://example.com/" + "a" * 900
    parts = shape_split("see " + url + " now", 400)
    assert any(url in p for p in parts), [len(p) for p in parts]
    assert all(len(p) <= 400 for p in parts if url not in p), \
        [len(p) for p in parts]


def test_a_long_code_block_is_split_and_every_part_is_still_code():
    body = "\n".join(f"    value_{i} = compute({i})" for i in range(200))
    text = "```python\n" + body + "\n```"
    parts = shape_split(text, 800)
    assert len(parts) > 1
    for p in parts:
        assert p.startswith("```python")
        assert p.rstrip().endswith("```")
        assert len(p) <= 800
    assert "value_0 = compute(0)" in parts[0]
    assert "value_199 = compute(199)" in parts[-1]


def test_a_list_item_is_never_separated_from_its_words():
    """A bullet travels with the lines that continue it.

    The splitter may cut between paragraphs, lines, items, sentences and
    words, but never inside one item: a bullet alone at the bottom of a
    message with its words at the top of the next reads as a broken answer.
    The first half is the plain case. The second half is the case that pins
    the item-absorption branch, because there the cut lands exactly between a
    bullet line and its wrapped continuation unless the two are one unit -
    disable the branch and the continuation moves to the next part.
    """
    text = "Things to do:\n" + "\n".join(
        f"{i}. Item {i} with a wrapped line that continues the same item "
        f"because it is long enough to wrap." for i in range(1, 20))
    parts = shape_split(text, 300)
    for p in parts:
        for line in p.split("\n"):
            if re.match(r"^\d{1,3}[.)]\s+", line):
                assert "Item" in line, p

    # 106 + 1 + 38 fits inside 200, so as separate units the bullet would
    # close one part and its words would open the next
    lead = ("The registry export for the region was checked twice before the "
            "release went out to every door that night.")
    bullet = "1. Check the count against the export."
    wrapped = "Then confirm every region row still matches what the board saw."
    text = "\n".join([lead, bullet, wrapped, "Closing line of the answer."])
    parts = shape_split(text, 200)
    assert len(parts) > 1, parts
    for p in parts:
        last = p.rstrip().split("\n")[-1]
        assert not re.match(r"^\d{1,3}[.)]\s+\S", last), p
        if bullet in p:
            assert wrapped in p, p


def test_a_heading_is_never_the_last_line_of_a_message():
    """A heading belongs to the text under it (12-17).

    The packer closes a message when the next paragraph does not fit, so a
    heading that fit at the end of it sits alone at the bottom of one message
    with its own text at the top of the next. Read on a phone that is a
    fragment, and the answer looks broken in the middle for no reason.
    """
    para = "This sentence explains the thing below it. " * 6
    text = ("Intro line.\n\n" + para + "\n\n## What is left\n\n"
            + para * 4)
    parts = shape_split(text, 400)
    assert len(parts) > 1, parts
    for p in parts[:-1]:
        last = p.rstrip().split("\n")[-1]
        assert not re.match(r"^#{1,6}\s+", last), p[-100:]
    # the heading is in exactly one part, and its text is in that same part
    holders = [p for p in parts if "## What is left" in p]
    assert len(holders) == 1, holders
    assert "This sentence" in holders[0], holders[0][-200:]


def test_markdown_becomes_the_channels_own_markup():
    src = ("## Heading\n\n**bold** and __italic__ and `code`.\n\n"
           "[the report](https://example.com/r) is here.")
    wa_text = for_whatsapp(src)
    assert "##" not in wa_text and "**" not in wa_text
    assert "*bold*" in wa_text and "_italic_" in wa_text
    assert "the report: https://example.com/r" in wa_text
    # Telegram renders the same source to HTML, not to markers
    rich = _rendered(src)
    # no raw marker of any kind on the rich door either: a heading is its
    # words, and the plain fallback for the same source already read that way
    assert all("**" not in html_text and "##" not in html_text
               for html_text, _ in rich), rich
    assert "Heading" in " ".join(h for h, _ in rich)
    assert any("<b>bold</b>" in html_text for html_text, _ in rich)
    assert any("<a href=" in html_text for html_text, _ in rich)


def test_the_plain_fallback_keeps_every_word():
    """A channel with no formatting gets the words, not the markers, and
    nothing is lost when a markup render is rejected."""
    rendered = _rendered(ANSWER)
    joined = " ".join(plain for _, plain in rendered)
    for html_text, plain in rendered:
        assert "<" not in plain and "**" not in plain
    for needle in ("Here is what I found", "Point 12:",
                   "The exact query I ran is this", "Ask me for the raw table",
                   URL):
        assert needle in joined or needle in "".join(
            p for p in [html.unescape(h) for h, _ in rendered]), needle
