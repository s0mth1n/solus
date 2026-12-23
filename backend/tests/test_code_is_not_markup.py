"""A fence and a span in backticks are code, not markup.

The reply cleaner strips emphasis for a channel with no renderer, and it
ran over fenced code too: `def __init__(self, **kwargs)` reached the owner
as `def __init__(self, kwargs)` and "2**8 = 256" as "28 = 256" on every
channel, and the plain fallback turned `__init__` into `init` (12-16).
"""

from stick.agent import _clean_visible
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


def test_the_reply_cleaner_leaves_a_fence_exactly_as_written():
    out = _clean_visible(CODE)
    for line in KEEP:
        assert line in out, (line, out)
    assert "**bold**" not in out, out          # the rule still works on prose


def test_the_plain_fallback_leaves_a_fence_exactly_as_written():
    out = _plain(CODE)
    for line in KEEP:
        assert line in out, (line, out)
    assert "**bold**" not in out, out


def test_a_span_in_backticks_is_code_too():
    src = "Run `ls src/**/*.py` and `def f(**kwargs)` now, **bold** off."
    kept = _clean_visible(src)
    assert "`ls src/**/*.py`" in kept and "`def f(**kwargs)`" in kept, kept
    assert "**bold**" not in kept, kept
    plain = _plain(src)
    assert "ls src/**/*.py" in plain and "def f(**kwargs)" in plain, plain
    assert "`" not in plain and "**bold**" not in plain, plain
