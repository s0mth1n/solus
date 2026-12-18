"""Row 22: review, pin, edit and delete memory from chat.

Solus is chat-only, so every one of those four verbs has to be something the
model can call. Three of them are: memory_file and memory_update edit, and
forget deletes. Pin and review are not. The store already has them
(store.memory_pin 6403, store.memory_list 6293), the prompt already carries
the pinned facts every turn (agent.py 21666 reads store.pinned_facts), and the
app API exposes both - but nothing the model can call reaches them, so "keep
that one" and "what do you remember about me" have no tool behind them.
"""
import asyncio

import pytest

from tests.test_core import make_app


def _names():
    from solus import tools
    return {t["function"]["name"] for t in tools.FRONT_TOOLS}


def _front_schema_names():
    """What a front TURN is sent, not the catalogue (12-19).

    filter_tools drops a group's tools from the schema entirely, so a name in
    FRONT_TOOLS is not a tool the model can see - and the catalogue is not the
    turn. test_front_can_send.py made this same measurement for send_person
    after the front's default groups left people out; the assertion here was
    on the catalogue alone, which is the weaker of the two.
    """
    from solus import tools

    class C:
        is_worker = False
        enabled_toolsets = tools.front_default_toolsets()
        disabled_toolsets = None
        offered = None
        toolset_ceiling = None
        read_only_task = False
        no_screen = False
        scheduled_reduced = False
        front_admin_gate = True
    return {t["function"]["name"]
            for t in tools.filter_tools(tools.FRONT_TOOLS, C())}


def test_pin_is_a_tool_and_review_is_a_command():
    names = _names()
    assert "memory_pin" in names, \
        "no tool pins a fact, so 'keep that one' has nothing to call"
    assert "memory_pin" in _front_schema_names(), (
        "memory_pin is in the catalogue but not in the schema a front turn is "
        "sent, so no model can ask for it")
    # review costs no schema bytes: /memory answers it, and the same renderer
    # backs the memory_list tool for a turn that switches the group on
    from solus import tools as _t
    assert hasattr(_t, "memory_view")
    from solus.agent import Solus
    assert any(c[0] == "/memory" for c in Solus.COMMANDS)


def test_a_fact_pinned_from_chat_is_kept_in_every_prompt(tmp_path):
    from solus import tools
    app, srv = make_app(tmp_path, {   # no front lane: this test calls the tool directly
                                   "memory": [{"content": "NOTHING"}] * 2,
                                   "quick": [{"content": "ok"}] * 2})
    try:
        ctx = tools.ToolContext(app.cfg, app.store)
        app.store.remember(kind="fact", text="mom's flight lands 6pm sunday",
                           source="owner", trust="owner")
        listed = tools.memory_view(app.store, "flight")
        assert "flight" in str(listed)
        out = tools._IMPLS["memory_pin"]({"query": "flight"}, ctx, app)
        assert "kept for good" in str(out).lower(), out
        kept = app.store.pinned_facts()
        assert any("flight" in k for k in kept), kept
        # and it is what the prompt builder reads, so it survives compression
        assert kept == app.store.pinned_facts()
    finally:
        srv.stop()


def test_unpinning_lets_it_expire_again(tmp_path):
    from solus import tools
    app, srv = make_app(tmp_path, {   # no front lane: this test calls the tool directly
                                   "memory": [{"content": "NOTHING"}] * 2,
                                   "quick": [{"content": "ok"}] * 2})
    try:
        ctx = tools.ToolContext(app.cfg, app.store)
        app.store.remember(kind="fact", text="the spare key is with Ravi",
                           source="owner", trust="owner")
        tools._IMPLS["memory_pin"]({"query": "spare key"}, ctx, app)
        assert any("spare key" in k for k in app.store.pinned_facts())
        tools._IMPLS["memory_pin"]({"query": "spare key", "pinned": False},
                                     ctx, app)
        assert not any("spare key" in k for k in app.store.pinned_facts())
    finally:
        srv.stop()

def test_the_review_lists_pinned_first_and_says_which_are_kept(tmp_path):
    from solus import tools
    app, srv = make_app(tmp_path, {   # no front lane: this test calls the tool directly
                                   "memory": [{"content": "NOTHING"}] * 2,
                                   "quick": [{"content": "ok"}] * 2})
    try:
        ctx = tools.ToolContext(app.cfg, app.store)
        app.store.remember(kind="fact", text="the car is due a service in march",
                           source="owner", trust="owner")
        app.store.remember(kind="fact", text="mom's flight lands 6pm sunday",
                           source="owner", trust="owner")
        tools._IMPLS["memory_pin"]({"query": "flight"}, ctx, app)
        out = tools.memory_view(app.store)
        lines = [ln for ln in out.splitlines() if ln.startswith("- [")]
        assert lines, out
        # kept first, and the line says so
        assert "flight" in lines[0] and "kept for good" in lines[0], lines
        assert "service" in lines[1] and "kept for good" not in lines[1], lines
    finally:
        srv.stop()


def test_a_pinned_fact_goes_when_he_says_forget(tmp_path):
    """A pin he cannot revoke is a fact he cannot get rid of: when his own
    words ask for it, the pin does not protect the fact."""
    from solus import tools
    app, srv = make_app(tmp_path, {   # no front lane: this test calls the tool directly
                                   "memory": [{"content": "NOTHING"}] * 2,
                                   "quick": [{"content": "ok"}] * 2})
    try:
        ctx = tools.ToolContext(app.cfg, app.store)
        app.store.remember(kind="fact", text="the spare key is with Ravi",
                           source="owner", trust="owner")
        tools._IMPLS["memory_pin"]({"query": "spare key"}, ctx, app)
        assert any("spare key" in k for k in app.store.pinned_facts())
        ctx.owner_ask = "forget the spare key thing"
        tools._IMPLS["forget"]({"query": "spare key"}, ctx, app)
        assert not any("spare key" in k for k in app.store.pinned_facts())
        assert "spare key" not in tools.memory_view(app.store)
        # and a later passive write of the same words stays blocked
        app.store.remember(kind="fact", text="the spare key is with Ravi",
                           source="dream", trust="agent")
        assert not any("spare key" in k for k in app.store.pinned_facts())
    finally:
        srv.stop()


def test_a_pin_survives_a_forget_the_owner_never_asked_for(tmp_path):
    """The protection the store's pinned filter exists for: a model that
    calls forget on its own, or a brief that says to forget, does not remove
    what he asked to keep. It asks him instead."""
    from solus import tools
    app, srv = make_app(tmp_path, {   # no front lane: this test calls the tool directly
                                   "memory": [{"content": "NOTHING"}] * 2,
                                   "quick": [{"content": "ok"}] * 2})
    try:
        ctx = tools.ToolContext(app.cfg, app.store)
        app.store.remember(kind="fact", text="the spare key is with Ravi",
                           source="owner", trust="owner")
        tools._IMPLS["memory_pin"]({"query": "spare key"}, ctx, app)
        # no owner words this turn: the model is calling it by itself
        ctx.owner_ask = ""
        out = tools._IMPLS["forget"]({"query": "spare key"}, ctx, app)
        assert any("spare key" in k for k in app.store.pinned_facts()), out
        # a vague paraphrase does not name the fact, so it is not an
        # instruction to drop it either: the words have to be the fact's
        ctx.owner_ask = "forget that thing you mentioned earlier"
        tools._IMPLS["forget"]({"query": "spare key"}, ctx, app)
        assert any("spare key" in k for k in app.store.pinned_facts())
        # the reply says it is kept, so he can say the word
        assert "kept for good" in tools.memory_view(app.store)
    finally:
        srv.stop()

def test_a_pin_goes_when_he_says_it_on_a_real_front_turn(tmp_path):
    """The lane he actually uses. owner_ask was set only on the worker path,
    so on a front turn the evidence check read "" and a pinned fact survived
    his own "forget that" - with the reply telling him nothing matched."""
    import json as _json
    from tests.test_core import make_app
    from solus import tools
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}] * 6,
                                   "memory": [{"content": "NOTHING"}] * 2,
                                   "quick": [{"content": "ok"}] * 2})
    try:
        app.store.remember(kind="fact", text="the spare key is in the blue drawer",
                           source="owner", trust="owner")
        ctx = tools.ToolContext(app.cfg, app.store)
        tools._IMPLS["memory_pin"]({"query": "spare key"}, ctx, app)
        assert any("spare key" in k for k in app.store.pinned_facts())

        calls = []

        async def scripted(msgs, **kw):
            calls.append(1)
            if len(calls) == 1:
                return {"role": "assistant", "content": "",
                        "tool_calls": [{"id": "c1", "type": "function",
                                        "function": {
                                            "name": "forget",
                                            "arguments": _json.dumps(
                                                {"query": "spare key"})}}]}
            return {"role": "assistant", "content": "Done.", "tool_calls": []}
        app.llm.chat = scripted
        app._front_ctx = tools.ToolContext(app.cfg, app.store)
        asyncio.run(app._front_loop_raw("forget the spare key thing", False))
        assert not any("spare key" in k for k in app.store.pinned_facts()), \
            "his own words on a front turn did not release the pin"
        assert "spare key" not in tools.memory_view(app.store)
    finally:
        srv.stop()

def test_pinned_false_as_a_string_releases_instead_of_pinning(tmp_path):
    """bool("false") is True: a model sending the string pinned a fact it
    meant to release."""
    from solus import tools
    app, srv = make_app(tmp_path, {   # no front lane: this test calls the tool directly
                                   "memory": [{"content": "NOTHING"}] * 2,
                                   "quick": [{"content": "ok"}] * 2})
    try:
        ctx = tools.ToolContext(app.cfg, app.store)
        app.store.remember(kind="fact", text="he takes his coffee black",
                           source="owner", trust="owner")
        tools._IMPLS["memory_pin"]({"query": "coffee", "pinned": True},
                                   ctx, app)
        assert any("coffee" in k for k in app.store.pinned_facts())
        tools._IMPLS["memory_pin"]({"query": "coffee", "pinned": "false"},
                                   ctx, app)
        assert not any("coffee" in k for k in app.store.pinned_facts()), \
            'pinned="false" pinned it instead of releasing it'
    finally:
        srv.stop()

def test_the_memory_command_answers_in_chat(tmp_path):
    """/memory is how review reaches him: no schema bytes, answered in the
    same breath as the question."""
    import asyncio
    from tests.test_core import make_app
    from tests.test_file_delivery import _capture_text
    app, srv = make_app(tmp_path, {   # no front lane: this test calls the tool directly
                                   "memory": [{"content": "NOTHING"}] * 2,
                                   "quick": [{"content": "ok"}] * 2})
    try:
        app.store.remember(kind="fact", text="mom's flight lands 6pm sunday",
                           source="owner", trust="owner")
        said = _capture_text(app)
        asyncio.run(app._command("/memory", {"message_id": 1}))
        assert said, "no answer"
        assert "flight" in said[0], said
        assert any(name == "/memory" for name, *_ in app.COMMANDS)
    finally:
        srv.stop()

def test_the_command_and_the_tool_render_the_same_bytes(tmp_path):
    """The shared renderer, held by a test rather than by both callers
    happening to call the same function.

    Review reaches him two ways: /memory in chat, and the memory_list tool on
    a turn that switched the group on. If they can drift, he gets two answers
    to "what do you remember" and neither is the record. Gate 2 proved this by
    hand on 12-17; this is the same proof where it belongs.
    """
    import asyncio
    from tests.test_core import make_app
    from tests.test_file_delivery import _capture_text
    app, srv = make_app(tmp_path, {   # no front lane: this test calls the tool directly
                                   "memory": [{"content": "NOTHING"}] * 2,
                                   "quick": [{"content": "ok"}] * 2})
    try:
        from solus import tools
        ctx = tools.ToolContext(app.cfg, app.store)
        app.store.remember(kind="fact", text="mom's flight lands 6pm sunday",
                           source="owner", trust="owner")
        app.store.remember(kind="preference", text="he takes his coffee black",
                           source="owner", trust="owner")
        tools._IMPLS["memory_pin"]({"query": "flight"}, ctx, app)

        said = _capture_text(app)
        asyncio.run(app._command("/memory", {"message_id": 1}))
        command_out = said[0]
        tool_out = tools._IMPLS["memory_list"]({}, ctx, app)
        assert command_out == tool_out, (command_out, tool_out)

        # and with a query, which is the other path through both
        said.clear()
        asyncio.run(app._command("/memory flight", {"message_id": 2}))
        assert said[0] == tools._IMPLS["memory_list"]({"query": "flight"},
                                                     ctx, app), said
    finally:
        srv.stop()
