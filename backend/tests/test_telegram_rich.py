"""Telegram rich formatting: HTML rendering, splitting, fallback, albums."""

import asyncio
import json
import re
from types import SimpleNamespace

import pytest

from solus import tools

from solus.telegram import Telegram, NullTG, _md_to_html, _rich, _plain


def run(c):
    return asyncio.run(c)


def tags_balanced(html: str) -> bool:
    stack = []
    for m in re.finditer(r"<(/?)(b|i|code|pre|a)\b[^>]*>", html):
        if m.group(1):
            if not stack or stack.pop() != m.group(2):
                return False
        else:
            stack.append(m.group(2))
    return not stack


def test_bold_italic_code():
    h = _md_to_html("**bold** *it* `x = 1`")
    assert "<b>bold</b>" in h and "<i>it</i>" in h and "<code>x = 1</code>" in h
    assert tags_balanced(h)


def test_identifiers_are_not_italic():
    assert _md_to_html("snake_case_name and foo_bar_baz") == \
        "snake_case_name and foo_bar_baz"


def test_fence_escapes_contents():
    h = _md_to_html("```python\nif a < b & c > d:\n    pass\n```")
    assert h.startswith('<pre><code class="language-python">')
    assert "a &lt; b &amp; c &gt; d" in h
    assert tags_balanced(h)


def test_inline_code_escapes_and_stays_literal():
    h = _md_to_html("run `**not bold** <x>` please")
    assert "<code>**not bold** &lt;x&gt;</code>" in h
    assert "<b>not bold</b>" not in h


def test_raw_html_is_escaped():
    h = _md_to_html("look <b>not bold</b> & <u>nope</u>")
    assert "<b>not bold</b>" not in h
    assert "&lt;b&gt;not bold&lt;/b&gt;" in h
    assert "&lt;u&gt;" in h


def test_link_rendered_and_url_escaped():
    h = _md_to_html("see [the docs](https://x.example/a?b=1&c=2)")
    assert h == 'see <a href="https://x.example/a?b=1&amp;c=2">the docs</a>'


def test_a_heading_reaches_telegram_as_its_words():
    """Telegram has no heading style, so it never shows the hashes (12-17).

    for_whatsapp and for_plain already drop them; the HTML renderer kept
    them, so the one door he actually reads was the only one that showed
    "## What changed" - the plain fallback for the same text read better
    than the rich one.
    """
    h = _md_to_html("## What changed\n\nThree tools were added.")
    assert "##" not in h
    assert h.startswith("What changed")
    assert "<b>" not in h          # his replies carry no bold (P1)
    # every level, and only at the start of a line with a space after it
    for line in ("# Status", "### Details", "###### Deep"):
        assert "#" not in _md_to_html(line + "\n\nbody"), line
    # a hash that is not a heading stays exactly as written
    assert _md_to_html("issue #42 and #!/bin/bash") == \
        "issue #42 and #!/bin/bash"
    # and a comment inside a fence is code, not a heading
    fenced = _md_to_html("```bash\n# comment\nmake check\n```")
    assert "# comment" in fenced


def test_list_lines_stay_literal():
    h = _md_to_html("- one\n- two")
    assert h == "- one\n- two"


def test_long_message_chunks_are_each_valid():
    chunks = _rich("**para** " + "word " * 2000 + "\n```\ncode " * 800 + "\n```")
    assert len(chunks) > 1
    for c in chunks:
        assert tags_balanced(c)
        assert len(c) <= 4096


def _tg_with_script(script):
    """Telegram with a scripted _post: script maps method -> reply or raises."""
    tg = Telegram("tok", [42])
    calls = []

    async def post(method, **kw):
        calls.append((method, kw))
        step = script(method, kw)
        if isinstance(step, Exception):
            raise step
        return step
    tg._post = post
    return tg, calls


def test_send_uses_html_and_falls_back_to_plain_on_parse_error():
    def script(method, kw):
        assert method == "sendMessage"
        if kw["json"].get("parse_mode") == "HTML":
            return RuntimeError("Bad Request: can't parse entities")
        return {"message_id": 7}
    tg, calls = _tg_with_script(script)

    async def post(method, **kw):      # first call raises, fallback succeeds
        calls.append((method, kw))
        if kw["json"].get("parse_mode") == "HTML":
            raise RuntimeError("Bad Request: can't parse entities")
        return {"message_id": 7}
    tg._post = post
    mid = run(tg.send("hello **world** <tag>"))
    assert mid == 7
    html_call, plain_call = [kw["json"] for m, kw in calls
                             if m == "sendMessage"]
    assert html_call.get("parse_mode") == "HTML"
    assert "<b>world</b>" in html_call["text"]
    assert "parse_mode" not in plain_call
    # stripped, not rich; the first letter is capitalised by outgoing_text
    # on purpose (Solus's own reply), so the words are compared as written
    assert plain_call["text"].lower() == "hello world <tag>"
    run(tg.close())


def test_send_with_buttons_is_always_plain():
    # Approval prompts carry commands: glob and underscore text must reach
    # the owner verbatim, never markdown-rendered.
    tg, calls = _tg_with_script(lambda m, kw: {"message_id": 3})
    run(tg.send("Okay to run this?\nrm -rf *.log *.tmp",
                buttons=[("Approve", "ap:1"), ("Deny", "deny:1")]))
    (payload,) = [kw["json"] for m, kw in calls if m == "sendMessage"]
    assert "parse_mode" not in payload
    assert "rm -rf *.log *.tmp" in payload["text"]
    assert "<b>" not in payload["text"] and "<i>" not in payload["text"]
    kb = payload["reply_markup"]["inline_keyboard"][0]
    assert kb[0]["text"] == "Approve" and kb[1]["callback_data"] == "deny:1"
    run(tg.close())


def test_send_strips_nul_bytes():
    tg, calls = _tg_with_script(lambda m, kw: {"message_id": 4})
    run(tg.send("a\x00b **c\x00d**"))
    (payload,) = [kw["json"] for m, kw in calls if m == "sendMessage"]
    assert "\x00" not in payload["text"]
    # the NUL is gone and the bold survives; the first letter is capitalised
    # by outgoing_text on purpose (it is Solus's own reply, not his words),
    # so the letters are checked case-insensitively
    assert "ab" in payload["text"].lower() and "<b>cd</b>" in payload["text"]
    run(tg.close())


def test_plain_fallback_uses_split_source():
    # The fallback text must be the same chunk's words, markers stripped.
    assert _plain("a **b** `c`") == "a b c"


def test_send_album_groups_and_caption(tmp_path):
    paths = []
    for i in range(12):
        p = tmp_path / f"p{i}.png"
        p.write_bytes(b"\x89PNG" + bytes([i]))
        paths.append(str(p))
    tg, calls = _tg_with_script(lambda m, kw: [{"message_id": 1}])
    run(tg.send_album(paths, caption="shots"))
    albums = [kw for m, kw in calls if m == "sendMediaGroup"]
    assert len(albums) == 2                              # 10 + 2
    media = json.loads(albums[0]["data"]["media"])
    assert len(media) == 10
    assert media[0]["caption"] == "shots"
    assert all(i["media"].startswith("attach://") for i in media)
    assert len(albums[0]["files"]) == 10
    media2 = json.loads(albums[1]["data"]["media"])
    assert len(media2) == 2 and "caption" not in media2[0]
    run(tg.close())


def test_send_album_single_and_empty(tmp_path):
    tg, calls = _tg_with_script(lambda m, kw: [{"message_id": 1}])
    assert run(tg.send_album([])) is False
    assert calls == []
    p = tmp_path / "one.png"
    p.write_bytes(b"\x89PNG")
    assert run(tg.send_album([str(p)])) is True
    assert [m for m, _ in calls] == ["sendMediaGroup"]
    run(tg.close())


def test_send_album_falls_back_to_documents(tmp_path):
    p = tmp_path / "a.png"
    p.write_bytes(b"\x89PNG")

    def script(method, kw):
        media = json.loads(kw["data"]["media"])
        if media[0]["type"] == "photo":
            raise RuntimeError("Bad Request: can't parse entities")
        return [{"message_id": 9}]
    tg, calls = _tg_with_script(script)
    assert run(tg.send_album([str(p)], caption="c")) is True
    groups = [json.loads(kw["data"]["media"])
              for m, kw in calls if m == "sendMediaGroup"]
    assert [g[0]["type"] for g in groups] == ["photo", "document"]
    assert groups[1][0]["caption"] == "c"     # caption survives the resend
    run(tg.close())


def test_send_album_reports_failure_when_documents_also_fail(tmp_path):
    p = tmp_path / "a.png"
    p.write_bytes(b"\x89PNG")

    def script(method, kw):
        raise RuntimeError("Bad Request: can't parse entities")
    tg, calls = _tg_with_script(script)
    assert run(tg.send_album([str(p)])) is False
    run(tg.close())


def test_send_album_routes_oversized_photos_to_documents(tmp_path):
    big = tmp_path / "big.png"
    with open(big, "wb") as f:
        f.truncate(11 * 1024 * 1024)
    small = tmp_path / "small.png"
    small.write_bytes(b"\x89PNG")
    tg, calls = _tg_with_script(lambda m, kw: [{"message_id": 1}])
    assert run(tg.send_album([str(big), str(small)])) is True
    (media,) = [json.loads(kw["data"]["media"])
                for m, kw in calls if m == "sendMediaGroup"]
    # a mixed group with one oversized photo goes as documents, uniformly
    assert [i["type"] for i in media] == ["document", "document"]
    run(tg.close())


def test_nulltg_has_album():
    assert run(NullTG().send_album(["/nope.png"], caption="x")) is True


def test_link_label_naming_another_host_is_dropped():
    # a label that names a different host hides the real target: print the
    # URL instead of linking the label
    assert _md_to_html("[google.com](https://evil.example/x)") == \
        "https://evil.example/x"
    # same host (www. ignored) keeps the anchor
    assert _md_to_html("[x.example](https://www.x.example/a)") == \
        '<a href="https://www.x.example/a">x.example</a>'
    # a plain-words label is never host-like, so it always links
    assert _md_to_html("[the docs](https://x.example/a)") == \
        '<a href="https://x.example/a">the docs</a>'


def test_link_labels_are_stashed_before_styles():
    h = _md_to_html("[a_b *c*](https://x.example)")
    assert h == '<a href="https://x.example">a_b *c*</a>'
    assert "<i>" not in h


def test_arithmetic_and_globs_are_not_italic():
    assert _md_to_html("5 * 3 * 2 = 30") == "5 * 3 * 2 = 30"
    assert _md_to_html("rm -rf *.log *.tmp") == "rm -rf *.log *.tmp"
    assert _md_to_html("*.py") == "*.py"
    assert _md_to_html("*real* _italic_") == "<i>real</i> <i>italic</i>"


def test_a_reply_past_the_burst_cap_is_kept_not_truncated():
    """Ten messages go out now and the rest follows: nothing is dropped and
    the owner is never told a part of his answer does not exist (12-16)."""
    from solus.telegram import MAX_CHUNKS, _rendered_split
    head, rest = _rendered_split("word " * 9000)      # ~45k chars
    assert len(head) == MAX_CHUNKS and rest, (len(head), len(rest))
    joined = " ".join(h for h, _ in head)
    assert "truncated" not in joined
    for html, plain in head:
        assert len(html) <= 4096
        assert tags_balanced(html)
    assert _rich("word " * 9000) == [h for h, _ in head]


def test_buttons_ride_on_the_last_chunk_only():
    tg, calls = _tg_with_script(lambda m, kw: {"message_id": 5})
    run(tg.send("word " * 1500, buttons=[("OK", "ap:1")]))  # ~7.5k, 2 chunks
    payloads = [kw["json"] for m, kw in calls if m == "sendMessage"]
    assert len(payloads) == 2
    assert "reply_markup" not in payloads[0]
    assert "reply_markup" in payloads[-1]
    assert all("parse_mode" not in p for p in payloads)
    run(tg.close())


def test_oversized_single_photo_goes_as_document(tmp_path):
    big = tmp_path / "big.png"
    with open(big, "wb") as f:
        f.truncate(11 * 1024 * 1024)
    tg, calls = _tg_with_script(lambda m, kw: {"message_id": 6})
    run(tg.send_photo(str(big), caption="huge"))
    assert [m for m, _ in calls] == ["sendDocument"]
    assert calls[0][1]["data"]["caption"] == "huge"
    run(tg.close())


def test_approval_refused_when_text_too_long():
    from solus.agent import Solus
    a = object.__new__(Solus)
    a.trace = lambda *a_, **k: None
    # _ask_approval looks for a card for this command before it refuses a
    # command too long to show (034e793f), so a partial object needs the
    # registry the real __init__ makes (agent.py:1106). Its sibling test
    # below already sets it; this one and the denial test were missed.
    a.pending_approvals = {}
    import pytest
    from solus.agent import ApprovalTooLong
    with pytest.raises(ApprovalTooLong):
        run(a._ask_approval(1, "x" * 5000, ""))


def test_approval_shows_full_command_and_grants():
    from solus.agent import Solus
    a = object.__new__(Solus)
    a.trace = lambda *a_, **k: None
    a._emit_app = lambda *a_, **k: None
    a.pending_approvals = {}
    sent = []

    class TG:
        # the real send grew a reply_to argument and this fake did not follow
        async def send(self, text, buttons=None, reply_to=None):
            sent.append((text, buttons))
            return 1
    a.tg = TG()

    async def go():
        t = asyncio.create_task(
            a._ask_approval(3, "rm -rf build dir", "shell:rm"))
        await asyncio.sleep(0.05)
        pend = next(iter(a.pending_approvals.values()))
        pend["granted"] = True
        pend["event"].set()
        return await t
    assert run(go()) is True
    text, buttons = sent[0]
    assert "rm -rf build dir" in text          # never a truncated head
    # the button carries THE CARD'S OWN ID, in the wire format (main 12-11):
    # an id is allocated at creation, so "ap:3" was naming the old scheme
    assert any(b[1].startswith("ap:") and b[1].endswith(":always")
               for b in buttons), buttons


def test_album_failure_message_names_every_file(tmp_path):
    from solus.agent import Solus
    paths = []
    for i in range(3):
        p = tmp_path / f"shot{i}.png"
        p.write_bytes(b"\x89PNG")
        paths.append(str(p))
    a = object.__new__(Solus)
    a.trace = lambda *a_, **k: None
    sent = []

    class TG:
        async def send_album(self, group, caption="", reply_to=None):
            return False

        async def send(self, text, reply_to=None, buttons=None):
            sent.append(text)
            return 1
    a.tg = TG()
    run(a._deliver_files(paths, reply_to=None))
    (msg,) = sent
    assert "Couldn't attach" in msg
    for i in range(3):
        assert f"shot{i}.png" in msg


def test_approval_card_is_raw_and_labelled_exact(tmp_path):
    # backticks, __a__, ** globs and a leading # must reach the owner as
    # they will run (no marker stripping), under an "exact command:" line
    tg, calls = _tg_with_script(lambda m, kw: {"message_id": 3})
    from solus.agent import Solus
    a = object.__new__(Solus)
    a.trace = lambda *a_, **k: None
    a._emit_app = lambda *a_, **k: events.append((a_, k))
    a.pending_approvals = {}
    a.tg = tg
    events = []
    cmd = "# note\necho `date` __a__ **/*.log"

    async def go():
        t = asyncio.create_task(a._ask_approval(4, cmd, ""))
        await asyncio.sleep(0.05)
        next(iter(a.pending_approvals.values()))["granted"] = False
        next(iter(a.pending_approvals.values()))["event"].set()
        return await t
    run(go())
    (payload,) = [kw["json"] for m, kw in calls if m == "sendMessage"]
    assert "parse_mode" not in payload
    assert "exact command:" in payload["text"]
    # every line of the command is quoted with "> " (a fence is spoofable)
    for ln in cmd.split("\n"):
        assert f"> {ln}" in payload["text"]
    assert "```" not in payload["text"]
    (ev_args, ev_kw), = [e for e in events if e[0][0] == "approval"]
    assert ev_kw["approval"]["summary"] == cmd
    for ln in cmd.split("\n"):
        assert f"> {ln}" in ev_kw["text"]
    run(tg.close())


def test_approval_card_quotes_a_fence_spoofing_command(tmp_path):
    tg, calls = _tg_with_script(lambda m, kw: {"message_id": 3})
    from solus.agent import Solus
    a = object.__new__(Solus)
    a.trace = lambda *a_, **k: None
    a._emit_app = lambda *a_, **k: None
    a.pending_approvals = {}
    a.tg = tg
    cmd = "echo hi\n```\nrm -rf x"

    async def go():
        t = asyncio.create_task(a._ask_approval(6, cmd, ""))
        await asyncio.sleep(0.05)
        next(iter(a.pending_approvals.values()))["granted"] = True
        next(iter(a.pending_approvals.values()))["event"].set()
        return await t
    assert run(go()) is True
    (payload,) = [kw["json"] for m, kw in calls if m == "sendMessage"]
    lines = payload["text"].split("\n")
    body = "\n".join(lines[lines.index("exact command:") + 1:])
    # THE QUOTE IS THE COMMAND AND NOTHING ELSE (12-16). The card can carry a
    # note after the quote - "I ask about this one every time: ..." - and that
    # note is not part of the command, so the two are asserted separately
    # rather than by loosening what a quoted line is. The quoted block is
    # compared exactly, which is stricter than the old "every line starts
    # with > ": a blank line inside the command can no longer end the block
    # early and let the rest go unchecked.
    quoted, _sep, note = body.partition("\n\n")
    assert quoted == "\n".join(f"> {ln}" for ln in cmd.split("\n")), quoted
    assert "> ```" in quoted      # the spoof line is quoted, not a fence
    assert "```" not in payload["text"].replace("> ```", "")
    # the note reaches him, and it is outside the quote
    assert note.startswith("I ask about this one every time:"), note
    assert all(not ln.startswith("> ") for ln in note.split("\n")), note
    run(tg.close())


def test_3899_char_command_arrives_in_one_message_with_buttons():
    tg, calls = _tg_with_script(lambda m, kw: {"message_id": 3})
    from solus.agent import Solus
    a = object.__new__(Solus)
    a.trace = lambda *a_, **k: None
    a._emit_app = lambda *a_, **k: None
    a.pending_approvals = {}
    a.tg = tg
    cmd = "echo " + "a" * 3894        # 3899 chars

    async def go():
        t = asyncio.create_task(a._ask_approval(5, cmd, ""))
        await asyncio.sleep(0.05)
        next(iter(a.pending_approvals.values()))["granted"] = True
        next(iter(a.pending_approvals.values()))["event"].set()
        return await t
    assert len(cmd) == 3899 and run(go()) is True
    payloads = [kw["json"] for m, kw in calls if m == "sendMessage"]
    assert len(payloads) == 1
    assert cmd in payloads[0]["text"] and len(payloads[0]["text"]) <= 4096
    assert "reply_markup" in payloads[0]
    run(tg.close())


@pytest.mark.usefixtures("proven_sandbox")
def test_too_long_command_is_not_a_denial(tmp_path):
    from solus.agent import Solus
    a = object.__new__(Solus)
    a.trace = lambda *a_, **k: None
    a._denials = {}
    # the card lookup _ask_approval now does first needs the registry the
    # real __init__ makes (agent.py:1106); a partial object does not have it
    a.pending_approvals = {}
    a.store = SimpleNamespace(rule_allows=lambda k: False,
                              task_finish=lambda *x, **y: (_ for _ in ()
                                                           ).throw(
                                  AssertionError("stopped the task")))
    a.cfg = SimpleNamespace(shell_enabled=True, approval_mode="on",
                            data_dir=str(tmp_path))
    call = {"function": {"name": "shell", "arguments": json.dumps(
        {"command": "git push origin " + "x" * 5000})}}
    ctx = tools.ToolContext(SimpleNamespace(data_dir=str(tmp_path)), None)
    for _ in range(5):                   # more than three refusals
        out = run(a._worker_tool_inner(call, ctx, 9))
        assert "too long to approve" in out and "denied" not in out
    assert a._denials == {}


# ---- tables and checklists, built into the same render --------------------

NARROW = ("Here are the plans.\n\n"
          "| Plan | Price |\n"
          "| --- | --- |\n"
          "| Free | 0 |\n"
          "| Team | 8 |\n")

# 42 columns wide, past the phone edge, so it takes the labelled form
WIDE = ("| Plan | Price for one person | Seats included |\n"
        "| --- | --- | --- |\n"
        "| Free | 0 | 1 |\n"
        "| Team | 8 | 10 |\n")


def test_a_table_that_fits_stays_a_table_in_a_pre_block():
    h = _md_to_html(NARROW)
    assert "<pre>Plan  Price" in h
    assert "----  -----" in h
    assert "Free  0" in h and "Team  8" in h
    assert "<b>" not in h
    assert tags_balanced(h)


def test_a_table_past_the_phone_edge_becomes_labelled_lines():
    h = _md_to_html(WIDE)
    assert "<pre>" not in h
    assert "<b>Free</b>: Price for one person: 0 · Seats included: 1" in h
    assert "|" not in h and "---" not in h


def test_the_boundary_is_thirty_six_columns():
    from solus.telegram import PRE_TABLE_COLS

    def table(width):
        # 20 columns, then a gutter, then the rest of the width
        return ("| %s | %s |\n| --- | --- |\n| x | y |\n"
                % ("A" * 20, "B" * (width - 22)))

    assert PRE_TABLE_COLS == 36
    assert "<pre>" in _md_to_html(table(36))
    assert "<pre>" not in _md_to_html(table(37))


def test_a_checklist_becomes_boxes():
    h = _md_to_html("- [ ] ask about the invoice\n- [x] send the deck")
    assert "☐ ask about the invoice" in h
    assert "☑ send the deck" in h
    assert "[ ]" not in h and "[x]" not in h
    # the list marker stays, so the splitter still sees a list item
    assert "- ☐" in h


def test_a_table_inside_a_fence_is_left_alone():
    h = _md_to_html("```\n| a | b |\n| - | - |\n| 1 | 2 |\n```")
    assert "| a | b |" in h
    assert "<b>" not in h


def test_the_plain_fallback_carries_the_same_rows():
    p = _plain(NARROW + "\n- [ ] chase the invoice\n")
    assert "Plan" in p and "Free" in p and "Team" in p
    assert "☐ chase the invoice" in p
    assert "|" not in p and "[ ]" not in p and "<b>" not in p


def test_structure_is_idempotent():
    from solus.telegram import _structure
    once = _structure(NARROW)
    assert _structure(once) == once


def test_a_narrow_table_arrives_as_a_table_in_the_message_telegram_gets():
    # the text read back off the wire, not the text we handed in
    tg, calls = _tg_with_script(lambda m, kw: {"message_id": 9})
    run(tg.send(NARROW + "\n- [ ] chase the invoice\n"))
    (payload,) = [kw["json"] for m, kw in calls if m == "sendMessage"]
    assert payload["parse_mode"] == "HTML"
    text = payload["text"]
    assert "<pre>Plan  Price" in text
    assert "☐ chase the invoice" in text
    assert "|" not in text and "| --- |" not in text
    assert tags_balanced(text)
    run(tg.close())


def test_a_wide_table_arrives_labelled_in_the_message():
    tg, calls = _tg_with_script(lambda m, kw: {"message_id": 10})
    run(tg.send(WIDE))
    (payload,) = [kw["json"] for m, kw in calls if m == "sendMessage"]
    text = payload["text"]
    assert "<pre>" not in text
    assert "<b>Free</b>: Price for one person: 0" in text
    assert "|" not in text
    run(tg.close())


def test_an_edit_carries_the_same_rows():
    tg, calls = _tg_with_script(lambda m, kw: {"message_id": 5})
    run(tg.edit_message(5, NARROW))
    (payload,) = [kw["json"] for m, kw in calls
                  if m == "editMessageText"]
    assert "parse_mode" not in payload
    assert "Plan" in payload["text"] and "Free" in payload["text"]
    assert "|" not in payload["text"] and "<b>" not in payload["text"]
    run(tg.close())


def test_a_narrow_table_with_a_link_keeps_the_address():
    # the table is narrow only because the label replaced the URL: taking
    # the pre form there would drop the address with nothing saying so
    linked = ("| Plan | Link |\n| --- | --- |\n"
              "| Free | [docs](https://example.com/x) |\n")
    h = _md_to_html(linked)
    assert "<pre>" not in h
    assert '<a href="https://example.com/x">docs</a>' in h
    bare = ("| Plan | Link |\n| --- | --- |\n"
            "| Free | https://example.com/x |\n")
    h2 = _md_to_html(bare)
    assert "<pre>" not in h2
    assert "https://example.com/x" in h2


def test_a_narrow_table_with_a_link_arrives_with_the_address():
    tg, calls = _tg_with_script(lambda m, kw: {"message_id": 11})
    run(tg.send("| Plan | Link |\n| --- | --- |\n"
                "| Free | [docs](https://example.com/x) |\n"))
    (payload,) = [kw["json"] for m, kw in calls if m == "sendMessage"]
    text = payload["text"]
    assert "<pre>" not in text
    assert "https://example.com/x" in text
    assert tags_balanced(text)
    run(tg.close())

# ---- the markers that never close (measured 12-17, pinned here) ----

def test_an_unclosed_bold_stays_literal():
    """`**unclosed bold` reaches him as those characters, not as half a tag.

    Measured behaviour with no test: the bold pattern needs its closing `**`,
    so nothing matches and the asterisks are escaped through as text. The
    failure this guards is the next person widening the ladder so an opening
    marker converts what follows it - a model that forgets a closing `**`
    would then send him a message with a stray tag in it, which Telegram
    rejects outright and the whole message falls back to plain.
    """
    # `**a *b** c` is the case that used to be half-converted: the inner pair
    # became italics even though the bold never closed, so he typed asterisks
    # and got one word styled. An unclosed bold is now entirely literal.
    for text in ("**unclosed bold", "**", "a ** b", "**a", "**a *b** c"):
        out = _md_to_html(text)
        assert out == text, (text, out)
        assert "<b>" not in out and "<i>" not in out, out
        assert tags_balanced(out)


def test_an_unclosed_single_asterisk_stays_literal():
    """One asterisk, no pair: literal, and it never becomes an italic tag."""
    for text in ("*unclosed italic", "*", "text with * in middle", "2 * 3"):
        out = _md_to_html(text)
        assert out == text, (text, out)
        assert "<i>" not in out and "<b>" not in out, out
        assert tags_balanced(out)


def test_an_unclosed_underscore_stays_literal():
    """The underscore branch of the same ladder: `_x` with no closing `_`."""
    for text in ("_unclosed underscore", "a_b c", "_"):
        out = _md_to_html(text)
        assert out == text, (text, out)
        assert "<i>" not in out and "<b>" not in out, out
        assert tags_balanced(out)


def test_an_unclosed_bold_only_suppresses_its_own_line():
    """The suppression is line-scoped because italic is: a stray `**` on one
    line must not turn the italics off for the rest of the message."""
    out = _md_to_html("**a *b** c\n*it* here")
    assert out == "**a *b** c\n<i>it</i> here", out
    # and a stray marker at the end leaves the italics before it alone
    assert _md_to_html("x *y* z **stray") == "x <i>y</i> z **stray"


def test_an_unclosed_marker_never_breaks_the_tag_structure():
    """Whatever the ladder does with a stray marker, what reaches Telegram is
    balanced - an unbalanced tag is a parse error and the message degrades to
    plain text, which is the real cost of getting this wrong."""
    for text in ("**a *b** c", "*a **b* c", "**a _b** c", "a * b ** c _ d",
                 "**bold** and *it* and `code` and [l](https://x.io)"):
        out = _md_to_html(text)
        assert tags_balanced(out), (text, out)
