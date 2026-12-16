"""What he can ask about his own standing instructions, and what he can stop.

Three doors, all his own words: what am I holding, what have I got set, and
stop doing that. Each is answered from the store rather than by the model's
memory of the conversation, because a question about his own settings answered
with a story is worse than a short answer.
"""
from test_core import make_app, run

RULE = "always send invoices on fridays"


def _app(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "SCRIPTED"} for _ in range(20)])
    app.cfg.auto_memory = True
    return app, srv


def _say(app, text, mid):
    run(app.handle({"text": text, "message_id": mid}))


def _said(app):
    return [b for k, b in app.tg.sent if k == "text"][-1]


def test_what_have_i_told_you_to_always_do_lists_the_rules(tmp_path):
    app, srv = _app(tmp_path)
    try:
        _say(app, RULE, 1)
        _say(app, "what have I told you to always do", 2)
        said = _said(app)
        assert "send invoices on fridays" in said, said
        assert "Nothing is in force" not in said, said
    finally:
        srv.stop()


def test_the_count_and_the_list_are_the_same_set(tmp_path):
    """The line's number comes from the store's own in-force set, so a list of
    two can never be headed by "nothing"."""
    app, srv = _app(tmp_path)
    try:
        _say(app, RULE, 1)
        _say(app, "never book anything without asking me first", 2)
        assert app.store.instructions(count_only=True)["count"] == 2
        assert len(app.store.instructions()) == 2
        _say(app, "what have I told you to always do", 3)
        said = _said(app)
        assert "send invoices on fridays" in said, said
        assert "book anything without asking" in said, said
    finally:
        srv.stop()


def test_stop_doing_x_revokes_the_rule_it_names(tmp_path):
    """"stop sending me invoices on fridays" is a revocation, not a new rule
    that says stop. It used to be stored as a rule of its own and leave the
    original in force."""
    app, srv = _app(tmp_path)
    try:
        _say(app, RULE, 1)
        _say(app, "stop sending me invoices on fridays", 2)
        assert app.store.constraints() == [], app.store.constraints()
        said = _said(app)
        assert "stop" in said.lower() or "no longer" in said.lower(), said
        assert "invoices" in said, said
    finally:
        srv.stop()


def test_a_stop_about_something_that_is_not_a_rule_still_works(tmp_path):
    """The guard must not swallow an ordinary stop: with no matching rule the
    message goes on to the turn as it did before."""
    app, srv = _app(tmp_path)
    try:
        _say(app, "stop the washing machine", 1)
        # not a rule, and not a revocation: it goes to the turn as a command
        assert app.store.constraints() == [], app.store.constraints()
    finally:
        srv.stop()


def test_what_have_i_got_set_says_what_else_is_in_force(tmp_path):
    """"Nothing is set." was true of jobs and false to him: two rules were in
    force. The answer now covers what it was silent about."""
    app, srv = _app(tmp_path)
    try:
        _say(app, RULE, 1)
        _say(app, "what have I got set", 2)
        said = _said(app)
        assert "in force" in said, said
        assert "send invoices on fridays" in said, said
        assert said.strip() != "Nothing is set.", said
    finally:
        srv.stop()


def test_the_set_answer_still_says_nothing_when_nothing_is(tmp_path):
    app, srv = _app(tmp_path)
    try:
        _say(app, "what have I got set", 1)
        assert _said(app) == "Nothing is set.", _said(app)
    finally:
        srv.stop()
