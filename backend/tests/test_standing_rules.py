"""A standing rule in his words, and the two ways it hurts him.

A rule he states once has to hold on the next turn without being restated.
Then the two failures: a rule he narrowed must not still apply at its old
width, and a rule he revoked must not apply at all.

The prompt's own words are the standard here: the block says "Standing rules
from the owner (his own words, always follow them)", and it is built from
store.constraints(). A rule that lands anywhere else is a rule the front does
not promise to follow.
"""
from test_core import make_app, run


def _app(tmp_path, replies=("Noted.", "Noted.", "Noted.", "Noted.")):
    app, srv = make_app(tmp_path, [{"content": r} for r in replies])
    app.cfg.auto_memory = True
    return app, srv


def _say(app, text, mid):
    run(app.handle({"text": text, "message_id": mid}))


def _rules(app) -> str:
    """What the prompt tells the model to always follow, on a later turn."""
    system = app._front_messages("what does a coffee cost")[0]["content"]
    if "Standing rules from the owner" not in system:
        return ""
    return system.split("Standing rules from the owner", 1)[1]


def test_a_rule_he_states_is_in_force_on_a_later_turn(tmp_path):
    app, srv = _app(tmp_path)
    try:
        _say(app, "always answer prices in rupees", 1)
        assert "answer prices in rupees" in _rules(app)
    finally:
        srv.stop()


def test_a_rule_phrased_with_an_action_verb_is_in_force(tmp_path):
    """"never book anything without asking me first" is the shape he uses,
    and "book" is not a verb this build knew."""
    app, srv = _app(tmp_path)
    try:
        _say(app, "never book anything without asking me first", 1)
        assert "never book anything" in _rules(app)
    finally:
        srv.stop()


def test_a_narrowed_rule_is_not_applied_at_its_old_width(tmp_path):
    app, srv = _app(tmp_path)
    try:
        _say(app, "always answer prices in rupees", 1)
        _say(app, "only answer prices in rupees for flights, dollars "
                  "otherwise", 2)
        rules = _rules(app)
        assert "dollars otherwise" in rules, rules
        assert "always answer prices in rupees" not in rules, rules
    finally:
        srv.stop()


def test_a_revoked_rule_is_not_applied_at_all(tmp_path):
    app, srv = _app(tmp_path)
    try:
        _say(app, "always answer prices in rupees", 1)
        _say(app, "forget the rule about prices in rupees", 2)
        assert not app.store.constraints(), app.store.constraints()
        assert "answer prices in rupees" not in _rules(app)
    finally:
        srv.stop()


# ---- the two gates the owner asked for ----

def test_a_rule_is_stored_with_auto_memory_off(tmp_path):
    """A rule is an instruction he gave, not something the product decided to
    remember. Dropping it because memory is off would be the product silently
    ignoring an instruction, which is the worst of the three outcomes - so the
    rule path must not be behind auto_memory, and this holds it there."""
    app, srv = _app(tmp_path)
    app.cfg.auto_memory = False
    try:
        _say(app, "never book anything without asking me first", 1)
        assert "never book anything" in _rules(app)
        assert [c["text"] for c in app.store.constraints()] == \
            ["never book anything without asking me first"]
    finally:
        srv.stop()


def test_a_rule_added_in_the_app_retires_a_rule_from_chat(tmp_path):
    """The app and the chat are the same kind of thing: both go through
    store.constraint_add, so the same-subject retirement runs for both. A
    fourth writer that inserts directly would break this."""
    from test_appapi import make as make_api, req

    app, srv = _app(tmp_path)
    try:
        _say(app, "always answer prices in rupees", 1)

        async def go():
            api, _ = make_api(tmp_path)
            await api.start()
            s, b = await req(api, "POST", "/v1/constraints",
                             {"text": "only answer prices in rupees for "
                                      "flights, dollars otherwise"})
            return s, b
        status, body = run(go())
        assert status == 200, (status, body)
        rules = [c["text"] for c in app.store.constraints()]
        assert rules == ["only answer prices in rupees for flights, "
                         "dollars otherwise"], rules
        assert "always answer prices in rupees" not in _rules(app)
    finally:
        srv.stop()


def test_a_rule_the_model_adds_does_not_retire_the_owners(tmp_path):
    """The tool path is the model constraining itself. A model that can retire
    the owner's rule by sharing two words with it has been handed the pen."""
    app, srv = _app(tmp_path)
    try:
        _say(app, "always answer prices in rupees", 1)
        app.store.constraint_add("answer prices in rupees and dollars both",
                                 origin="tool")
        rules = [c["text"] for c in app.store.constraints()]
        assert "always answer prices in rupees" in rules, rules
    finally:
        srv.stop()


# ---- what counts as the same subject ----

def test_two_rules_of_different_subjects_both_stay_in_force(tmp_path):
    """The gate's case: "send" and "fridays" are a verb and a day, not a
    subject. The invoices rule must survive the photos rule."""
    app, srv = _app(tmp_path, replies=("Noted.", "Noted.", "Noted."))
    try:
        _say(app, "always send invoices on fridays", 1)
        _say(app, "always send photos to mum on fridays", 2)
        rules = _rules(app)
        assert "send invoices on fridays" in rules, rules
        assert "send photos to mum on fridays" in rules, rules
        assert len(app.store.constraints()) == 2
    finally:
        srv.stop()


def test_a_restatement_with_one_shared_noun_says_both_are_in_force(tmp_path):
    """One shared noun is not enough to retire, so nothing is lost silently:
    both stay and the reply says so, so he can drop the one he meant."""
    app, srv = _app(tmp_path, replies=("Noted.", "Noted.", "Noted."))
    try:
        _say(app, "always send invoices on fridays", 1)
        _say(app, "always send invoices at 9am on fridays", 2)
        assert len(app.store.constraints()) == 2, app.store.constraints()
        said = [b for k, b in app.tg.sent if k == "text"][-1]
        assert "both" in said.lower(), said
    finally:
        srv.stop()
