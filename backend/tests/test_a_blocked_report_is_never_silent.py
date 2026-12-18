"""A worker that is blocked and cannot say so is the worst shape of failure.

Live 12-18: a worker on the owner's box came back blocked, the turn worked (he
got the acknowledgement, the worker ran), and the report went nowhere. The
journal held "blocked_report_not_said" and "react_stacked_refused" for the
same task, which is two refusals and no delivery: the reply route returned
nothing, and the reaction that would have carried the meaning was refused
because one reaction per message is the rule. Nothing reached him.

So a blocked report has to arrive as words whatever the reaction does, and a
reaction that is refused is not a delivery. The words also have to survive a
report that is nothing but its status line, which is the other way this branch
went quiet.
"""
from test_core import make_app, run

REPORT = ("The outline is ready, but the archive is offline.\n"
          "need_access: the archive login\nSTATUS: BLOCKED")


def _blocked_task(app, report=REPORT, origin_msg=None):
    tid = app.store.task_create("Archive outline", "Outline the archive",
                                origin_msg=origin_msg)
    app.store.task_finish(tid, "blocked", report, [])
    return tid, {"task_id": tid, "ok": False, "text": report, "files": []}


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def test_a_blocked_report_survives_a_reply_route_that_refuses(tmp_path):
    """The transport that answers the turn returns nothing - the shape on the
    live box. The report still has to reach him, as words, on the route a
    notice takes."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        real = app.tg.send

        async def flaky(text, reply_to=None, buttons=None, chat_id=None):
            if chat_id is None:
                return 0                     # the reply route refuses
            return await real(text, reply_to=reply_to, buttons=buttons,
                              chat_id=chat_id)

        app.tg.send = flaky
        tid, payload = _blocked_task(app)
        run(app._deliver(payload))
        said = " ".join(_texts(app))
        assert "archive is offline" in said, app.tg.sent
        row = app.store.task_get(tid)
        assert row["delivered"], "the task was not marked delivered"
    finally:
        srv.stop()


def test_a_refused_reaction_is_not_a_delivery(tmp_path):
    """One reaction per message is the rule, so a failure reaction on a
    message that already got its receipt is refused. That refusal says
    nothing about the words: they go out anyway."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid, payload = _blocked_task(app, origin_msg=77)
        app._reacted_ids = {77}              # this message already has a react
        run(app._deliver(payload))
        said = " ".join(_texts(app))
        assert "archive is offline" in said, app.tg.sent
        assert not app.tg.reacts, "a second reaction was sent anyway"
    finally:
        srv.stop()


def test_a_report_that_is_only_its_status_line_is_still_said(tmp_path):
    """Take the status line off a report and there is nothing left. That is
    not a reason to say nothing: he is still the one who has to unblock it."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid, payload = _blocked_task(app, report="STATUS: BLOCKED")
        run(app._deliver(payload))
        said = " ".join(_texts(app)).strip()
        assert said, "a blocked report with no words left said nothing"
        assert "Archive outline" in said or "blocked" in said.lower(), said
        assert app.store.task_get(tid)["delivered"]
    finally:
        srv.stop()


def test_two_blocked_reports_in_one_turn_are_both_said(tmp_path):
    """The single-report path must not become a path where the second one
    goes quiet: two workers blocked at once is two things he has to fix."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        t1, p1 = _blocked_task(app, report="first: the login\nSTATUS: BLOCKED",
                               origin_msg=55)
        t2, p2 = _blocked_task(app, report="second: the archive\n"
                               "STATUS: BLOCKED", origin_msg=55)
        run(app._deliver(p1))
        run(app._deliver(p2))
        said = " ".join(_texts(app))
        assert "first: the login" in said, app.tg.sent
        assert "second: the archive" in said, app.tg.sent
    finally:
        srv.stop()


def test_an_app_only_transport_is_not_a_failed_send(tmp_path):
    """A transport with no message ids answers 0 for a line the app took.
    Reading that 0 as "nothing went" left the report unsaid in the record
    and the task undelivered, so the sweep would speak for it later."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        app.tg.has_message_ids = False

        async def app_only(text, reply_to=None, buttons=None, chat_id=None):
            app.tg.sent.append(("text", text))      # the app mirror took it
            return 0

        app.tg.send = app_only
        tid, payload = _blocked_task(app)
        run(app._deliver(payload))
        assert app.store.task_get(tid)["delivered"], "0 from an id-less send"
    finally:
        srv.stop()
