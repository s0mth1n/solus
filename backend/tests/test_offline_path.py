"""When every provider is down, Stick still answers what it can (12-16).

He runs on free tiers, so an outage is normal. These tests put every
provider in cooldown and drive the real front door: the local asks are
answered from his own state, the model asks get one honest line and are
held, a configured local model is tried instead, the outage is detected
once, and the held asks are listed once when a model is back.
"""
import json
import os
import time

# THE KEY THIS FILE NAMES (12-17): it builds a keyless local provider with
# api_key_env="OLLAMA", so a machine that happens to carry OLLAMA changed what
# the test measured. Set here so the test reads the same everywhere.
os.environ.setdefault("OLLAMA", "local-test-key")

from tests.test_fixes import make_app, run
from stick import offline


def _down(tmp_path, script=None):
    """An app whose one provider is cooling off for ten minutes."""
    app, srv = make_app(tmp_path, script or [])
    for p in app.cfg.providers:
        app.llm._down_until[p.name] = time.time() + 600
    return app, srv


def _say(app):
    said = []

    async def say(text, reply_to=None, **kw):
        said.append(text)
        return True
    app._say = say
    return said


def _ask(app, text):
    run(app.handle({"text": text, "message_id": 1}))


# ---- the local asks are answered with no model at all -------------------

def test_the_time_is_answered_locally(tmp_path):
    app, srv = _down(tmp_path)
    said = _say(app)
    _ask(app, "what time is it?")
    srv.stop()
    assert len(said) == 1 and said[0].startswith("It is ")
    assert srv.requests == []                 # no model was called


def test_his_schedules_are_answered_locally(tmp_path):
    app, srv = _down(tmp_path)
    app.store.schedule_add(3600, time.time() + 3600, "check the water filter")
    said = _say(app)
    _ask(app, "what's on today?")
    srv.stop()
    assert "check the water filter" in said[0] and srv.requests == []


def test_what_is_waiting_on_him_is_answered_locally(tmp_path):
    app, srv = _down(tmp_path)
    try:
        app.store.commitment_add("send the signed lease to Meera")
    except Exception:
        app.store.commitment_add("send the lease", "Meera")
    said = _say(app)
    _ask(app, "what's waiting on me?")
    srv.stop()
    assert "Waiting on you" in said[0] and "lease" in said[0]
    assert srv.requests == []


def test_what_it_did_today_is_answered_locally(tmp_path):
    app, srv = _down(tmp_path)
    said = _say(app)
    _ask(app, "what did you do today?")
    srv.stop()
    assert said[0].startswith("Last 1 days") or "turns" in said[0]
    assert srv.requests == []


def test_a_file_it_already_has_is_named_not_pathed(tmp_path):
    app, srv = _down(tmp_path)
    app.store.task_create("Build the Goa itinerary", "brief")
    tid = app.store.tasks()[0]["id"]
    app.store.db.execute("UPDATE tasks SET files=? WHERE id=?",
                         (json.dumps(["/data/out/Goa-itinerary.pdf"]), tid))
    app.store.db.commit()
    said = _say(app)
    _ask(app, "send me the Goa file")
    srv.stop()
    assert "Goa-itinerary.pdf" in said[0] and "/data/out" not in said[0]


def test_a_stored_fact_is_answered_locally(tmp_path):
    app, srv = _down(tmp_path)
    app.store.remember("preference", "he likes teal", status="confirmed")
    said = _say(app)
    _ask(app, "what do you remember about what I like?")
    srv.stop()
    assert "teal" in said[0]


# ---- a model ask: one honest line, held once ----------------------------

def test_an_ask_that_needs_a_model_gets_one_line_and_is_held(tmp_path):
    app, srv = _down(tmp_path)
    said = _say(app)
    _ask(app, "compare three laptops under 60000 and pick one")
    srv.stop()
    assert len(said) == 1
    assert "No model is reachable" in said[0] and "holding it" in said[0]
    assert srv.requests == []                  # no retry loop at all
    assert offline.deferred(app.store) == [
        "compare three laptops under 60000 and pick one"]


def test_the_same_ask_is_held_once_not_twice(tmp_path):
    app, srv = _down(tmp_path)
    said = _say(app)
    _ask(app, "compare three laptops")
    _ask(app, "compare three laptops")
    srv.stop()
    assert len(offline.deferred(app.store)) == 1
    assert "1 earlier ask" not in said[-1]


def test_a_model_coming_back_lists_the_held_asks_once(tmp_path):
    app, srv = _down(tmp_path, {"front": [{"content": "back"}], "worker": []})
    _say(app)
    _ask(app, "compare three laptops")
    assert offline.deferred(app.store)                 # held
    app.llm._down_until.clear()                        # the provider is back
    said = _say(app)
    _ask(app, "hello there")
    srv.stop()
    assert any("A model is back" in s and "compare three laptops" in s
               for s in said)
    assert offline.deferred(app.store) == []           # listed once, cleared


def test_a_configured_local_model_is_tried_before_any_refusal(tmp_path):
    from stick.config import Provider
    app, srv = _down(tmp_path, {"front": [{"content": "local answer"}],
                                "worker": []})
    app.cfg.providers.append(Provider(
        name="ollama", base_url="http://127.0.0.1:11434/v1",
        api_key_env="OLLAMA", model="llama3", keyless=True))
    assert offline.local_providers(app.cfg)
    assert offline.every_provider_down(app) is False   # the chain gets a go
    said = _say(app)
    _ask(app, "compare three laptops")
    srv.stop()
    # the chain got its attempt at the local entry instead of an offline
    # refusal; nothing listening on 11434 here, so that attempt fails
    assert not any("No model is reachable" in s for s in said)


# ---- detection is once, not a tight loop --------------------------------

def test_the_outage_is_detected_once_per_ask(tmp_path):
    app, srv = _down(tmp_path)
    said = _say(app)
    calls = []
    app.trace = lambda ev, **kw: calls.append(ev)
    _ask(app, "write me a poem about the sea")
    srv.stop()
    assert calls.count("offline_turn") == 1
    assert "front_all_down_retry" not in calls      # no retry inside the turn


def test_commands_still_work_while_offline(tmp_path):
    """The readout answers with no model, which is the only door left while
    the model is down: F took the command off the chat path, and the plain
    words reach the same readout through the model. Filed with #477."""
    app, srv = _down(tmp_path)
    said = _say(app)
    run(app._command("/schedules", {"message_id": 1}))
    srv.stop()
    assert said and "No schedules." in said[0]
    assert not any("No model is reachable" in s for s in said)
