"""The card path end to end: the watch a card creates can be stopped (12-16).

A watch with an action is created behind an approval card - _watch_add raises
it, and on a yes the row is written. The defect row 42 records is that a watch
created that way could not be found by watch_stop. The cause was the handle,
not the creation: the ack said "watch #1 set: ...", the reply passes the
outgoing id scrubber, and the "#1" was removed, so the card gave him no id to
stop it by. The words path was the only visible one, and a watch whose url,
pattern, action and topic share no word with what he says falls through it.

This walks the path a person walks: create with the card approved, read what
he is told, take the id out of it, stop by that id.
"""
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from solus import outgoing
from solus.tools import ToolContext, run_tool
from test_core import make_app, run


def _app(tmp_path):
    return make_app(tmp_path, {"front": [], "worker": []})


def _card_approved(app):
    async def granted(cmd, action_key="", **kw):
        return True
    app._ask_request = granted


def test_a_card_created_watch_gives_him_an_id_he_can_stop_it_with(tmp_path):
    app, srv = _app(tmp_path)
    try:
        _card_approved(app)
        ctx = ToolContext(app.cfg, app.store)
        ack = run(run_tool("watch", {"url": "https://example.com/p?x=1",
                                     "mode": "changed",
                                     "action": "run the task and tell him",
                                     "every_minutes": 60}, ctx, app=app))
        # what leaves for him, not what the tool returned
        seen, _changed = outgoing.apply(ack)
        m = re.search(r"id (\d+)", seen)
        assert m, seen
        wid = int(m.group(1))
        # the listing agrees with the ack
        assert [w["id"] for w in app.store.watch_list()] == [wid]
        # and the id the ack gave him is the id the stop takes
        out = run(run_tool("watch_stop", {"watch_id": wid}, ctx, app=app))
        assert out.startswith("watch stopped"), out
        assert app.store.watch_list() == []
    finally:
        srv.stop()


def test_the_card_names_what_it_is_arming(tmp_path):
    """The card is what he approves, so it has to say what will run."""
    app, srv = _app(tmp_path)
    try:
        asked = []

        async def granted(cmd, action_key="", **kw):
            asked.append(cmd)
            return True
        app._ask_request = granted
        ctx = ToolContext(app.cfg, app.store)
        run(run_tool("watch", {"url": "https://example.com/p?x=1",
                               "mode": "changed",
                               "action": "run the task and tell him",
                               "every_minutes": 60}, ctx, app=app))
        assert asked and "run the task and tell him" in asked[0], asked
    finally:
        srv.stop()


def test_the_words_path_finds_a_card_created_watch(tmp_path):
    """The second way to stop it: the words on the card. A card-created
    watch has a url, a pattern, an action and a topic, and watch_stop matches
    any of them - so the url the card showed him is enough to find it without
    the id. This is the route the file's own docstring says can fall through,
    pinned so it stays."""
    app, srv = _app(tmp_path)
    try:
        _card_approved(app)
        ctx = ToolContext(app.cfg, app.store)
        run(run_tool("watch", {"url": "https://example.com/p?x=1",
                               "mode": "changed",
                               "action": "run the task and tell him",
                               "every_minutes": 60}, ctx, app=app))
        out = run(run_tool("watch_stop", {"query": "stop the example watch"},
                           ctx, app=app))
        assert out.startswith("watch stopped"), out
        assert app.store.watch_list() == []
    finally:
        srv.stop()
