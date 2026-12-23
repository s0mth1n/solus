"""A fence is code, not markup.

The answer that exposed this (12-16) was a real one: a Python class with
`**kwargs` and `__init__`, a `#` comment at column zero, and a `**` glob.
Every one of them was rewritten on the way to him - `def __init__(self,
**kwargs)` reached storage as `def __init__(self, kwargs)`, `2**8` as `28`,
`__init__` as `_init_` on WhatsApp and `init` on Telegram's plain fallback.
The rules that strip emphasis are right for prose and wrong inside a fence,
so they now skip it, in one helper used by all three sites.
"""

import asyncio

import pytest

from stick import msgshape
from stick.agent import _clean_visible
from stick.msgshape import for_plain, for_whatsapp, split
from stick.style import clean_reply
from stick.telegram import _plain

CODE = (
    "Fixed it. **bold** prose still loses its markers.\n"
    "```python\n"
    "class Box:\n"
    "    def __init__(self, **kwargs):\n"
    "        self.opts = kwargs\n"
    "# comment at column zero\n"
    'if __name__ == "__main__":\n'
    "    print(Box(x=1).opts)\n"
    "```\n"
    "Then run:\n"
    "```sh\n"
    "ls src/**/*.py && echo 2**8\n"
    "```\n"
)

KEEP = ("def __init__(self, **kwargs):", "        self.opts = kwargs",
        "# comment at column zero", 'if __name__ == "__main__":',
        "src/**/*.py", "2**8")


@pytest.mark.parametrize("name,fn", [
    ("clean_visible", _clean_visible),
    ("for_whatsapp", for_whatsapp),
    ("for_plain", for_plain),
    ("_plain", _plain),
])
def test_every_rewrite_leaves_a_fence_exactly_as_written(name, fn):
    out = fn(CODE)
    for line in KEEP:
        assert line in out, (name, line, out)
    # the rule each one exists for still works on prose
    assert "**bold**" not in out, (name, out)


def test_the_fence_lines_and_order_are_kept():
    for fn in (_clean_visible, for_whatsapp, for_plain, _plain):
        out = fn(CODE)
        assert out.count("```") == CODE.count("```"), out
        assert out.index("class Box:") < out.index("ls src/**/*.py"), out


def test_a_long_url_survives_the_split_whole():
    url = "https://example.com/" + "a" * 3000
    parts = split("See " + url + " for the numbers.", 1000)
    assert any(url in p for p in parts), [len(p) for p in parts]


def test_the_guard_sees_a_line_lost_inside_a_fence_but_not_reflowed_prose():
    """The check that no part lost anything compares prose with its
    whitespace dropped (reflow is not loss) and a fence line by line: code
    joined onto one line has lost its shape with every character intact."""
    assert msgshape._flat("one two\nthree") == msgshape._flat("one two three")
    assert msgshape._flat("```\nx = 1\ny = 2\n```") != msgshape._flat(
        "```\nx = 1 y = 2\n```")


def test_the_stored_row_and_every_door_carry_the_code_as_written(tmp_path,
                                                                monkeypatch):
    """End to end, through the real front turn: the row he reads later and
    the text each channel sends keep the fence character for character.
    Only the prose markers come off, which is the rule they exist for."""
    from test_core import make_app, run
    from test_newline_integrity import wire
    from test_whatsapp import FakeGraph, OWNER
    import test_message_shape as shape

    app, srv = make_app(tmp_path, {"front": [{"content": CODE}] * 2})
    prose_stripped = CODE.replace("**bold**", "bold")

    async def go():
        graph = await FakeGraph().start()
        tg, ch, api = wire(app, monkeypatch, graph)
        try:
            await app.handle({"text": "send me the wrapper", "message_id": 1})
            await ch._dispatch(ch.item_for(
                {"id": "wamid.code", "type": "text",
                 "text": {"body": "and the same for whatsapp?"}}, OWNER))
            for _ in range(200):
                if tg.payloads and api.events:
                    break
                await asyncio.sleep(0.02)
            await asyncio.sleep(0.1)
            stored = [str(r["content"]) for r in app.store.history("chat", 10)
                      if r["role"] == "assistant"][0]
            assert stored.rstrip() == prose_stripped.rstrip(), stored
            for door in (" ".join(shape.strip_html(p) for p in tg.texts()),
                         " ".join(shape.wa_bodies(graph))):
                for line in KEEP:
                    assert line in door, (line, door[:300])
        finally:
            await ch.close()
            await graph.stop()
            srv.stop()

    run(go())


INLINE = ("Run `ls src/**/*.py` and `def f(**kwargs)` now, **bold** off.")


def test_a_span_in_backticks_is_code_too():
    """A glob in backticks is the same bug as a glob in a fence: the rule
    that strips emphasis must not reach inside the span."""
    out = _clean_visible(INLINE)
    assert "`ls src/**/*.py`" in out and "`def f(**kwargs)`" in out, out
    assert "**bold**" not in out, out
    wa = for_whatsapp(INLINE)
    assert "`ls src/**/*.py`" in wa and "*bold*" in wa, wa
    for fn in (for_plain, _plain):
        t = fn(INLINE)
        assert "ls src/**/*.py" in t and "def f(**kwargs)" in t, (fn, t)
        assert "`" not in t and "**bold**" not in t, (fn, t)


def test_an_emoji_a_snippet_prints_is_not_tone():
    code = "```python\nprint('\U0001F642')\n```"
    assert "\U0001F642" in clean_reply(code, "hi")
    assert "\U0001F642" not in clean_reply("Done \U0001F642", "hi")
