"""A watch whose baseline fetch is refused tells him WHY in words (main 12-19).

_watch_add put the refusal's one-word type into the line he reads ("I will
not fetch URL: address."), not the sentence egress wrote for him. These pin
the property, not the wording: the refusal's own sentence reaches the
result, the bare type alone does not stand in for it, and nothing is armed.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from stick import egress, tools
from test_core import make_app, run

SENTENCE = ("I did not connect: watched.example resolves to 10.1.2.3, a "
            "private address, and this call did not declare it.")


def test_the_refusal_sentence_reaches_him_not_its_type(tmp_path, monkeypatch):
    async def refuse(url, **kw):
        raise egress.EgressRefused(SENTENCE, "address")
    monkeypatch.setattr(egress, "guarded_get", refuse)
    app, srv = make_app(tmp_path, [])
    ctx = tools.ToolContext(app.cfg, app.store)
    try:
        out = run(tools.run_tool("watch", {"url": "https://watched.example/p",
                                           "mode": "changed"}, ctx, app))
        assert out.startswith("error:"), out
        # the human sentence, whole (its trailing stop may be folded in)
        assert SENTENCE.rstrip(".") in out, out
        # the label is not where the reason should be
        assert ": address." not in out, out
        assert "The watch was not set" in out, out
        assert app.store.watch_list() == [], app.store.watch_list()
    finally:
        srv.stop()


def test_a_real_private_address_refusal_names_the_reason(tmp_path):
    # the real guard, no stub: loopback is refused before any socket opens
    app, srv = make_app(tmp_path, [])
    ctx = tools.ToolContext(app.cfg, app.store)
    try:
        out = run(tools.run_tool("watch", {"url": "http://127.0.0.1:9/p",
                                           "mode": "changed"}, ctx, app))
        assert "The watch was not set" in out, out
        assert "private address" in out, out
        assert app.store.watch_list() == []
    finally:
        srv.stop()
