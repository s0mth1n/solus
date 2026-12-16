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
