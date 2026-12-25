"""The watch ack carries a handle the owner can actually use (12-16).

The ack said "watch #1 set: ..." and it reaches him through the model's own
reply, which passes the outgoing id scrubber - so the "#1" was removed and he
was told a watch was running without ever seeing the id he needs to stop it.
The only route left was words, and watch_stop's word match is a filter with an
exclusion list a topic or a common-word action can fall through.

So the id is written in a form the scrubber leaves alone, and the stop path
says where the ids are when the words find nothing.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from stick import outgoing
from stick.tools import ToolContext, run_tool
from test_core import make_app, run


def _app(tmp_path):
    return make_app(tmp_path, {"front": [], "worker": []})


def test_the_id_in_the_ack_survives_the_outgoing_guard(tmp_path):
    app, srv = _app(tmp_path)
    try:
        ctx = ToolContext(app.cfg, app.store)
        out = run(run_tool("watch", {"mode": "topic",
                                     "topic": "stick agent release",
                                     "every_minutes": 30}, ctx, app=app))
        wid = app.store.watch_list()[0]["id"]
        seen, _changed = outgoing.apply(out)
        assert f"id {wid}" in seen, (out, seen)
        assert "#" not in seen, seen
    finally:
        srv.stop()


def test_a_topic_watch_is_stopped_by_its_own_words(tmp_path):
    app, srv = _app(tmp_path)
    try:
        ctx = ToolContext(app.cfg, app.store)
        run(run_tool("watch", {"mode": "topic", "topic": "stick agent release",
                               "every_minutes": 30}, ctx, app=app))
        out = run(run_tool("watch_stop",
                           {"query": "stop the stick agent release watch"},
                           ctx, app=app))
        assert out.startswith("watch stopped"), out
        assert app.store.watch_list() == []
    finally:
        srv.stop()


def test_a_stop_that_matches_nothing_says_where_the_ids_are(tmp_path):
    app, srv = _app(tmp_path)
    try:
        ctx = ToolContext(app.cfg, app.store)
        run(run_tool("watch", {"url": "https://example.com/p?x=1",
                               "mode": "changed", "every_minutes": 60},
                     ctx, app=app))
        out = run(run_tool("watch_stop", {"query": "stop the price watch"},
                           ctx, app=app))
        assert out.startswith("no active watch matches that"), out
        assert "/watches" in out, out
    finally:
        srv.stop()
