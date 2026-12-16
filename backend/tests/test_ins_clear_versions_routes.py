"""Clear drops the cleared chat's saved summary versions, through the routes.

APP_INTERFACE: /v1/chat/clear "wipes the stored chat history". Its summary
went with the messages and its saved versions did not, so /v1/summary/versions
still listed summaries of a wiped chat and /v1/summary/restore could put one
back. These drive the three clear routes through the app control path, and the
new-topic route as the guard that it keeps its versions.
"""

from solus.appapi import AppAPI
from test_appapi import req
from test_core import make_app, run

CLEAR_ROUTES = (("POST", "/v1/clear"), ("DELETE", "/v1/clear"),
                ("POST", "/v1/chat/clear"))


def _rolled(app):
    st = app.store
    st.add_message("chat", "user", "what did we decide about the flat")
    st.add_message("chat", "assistant", "to take the one near the park")
    st.chat_summary_set("Chat about the flat near the park.", 2)
    st.chat_summary_set("Chat about the flat, the park and the deposit.", 2)
    st.chat_summary_set("Side chat summary.", 1, session="side:s1")


def _versions(st, session="chat"):
    return st.db.execute(
        "SELECT count(*) FROM summary_versions WHERE session=?",
        (session,)).fetchone()[0]


def _route(app, data_dir, method, path):
    async def go():
        api = AppAPI(app.store, str(data_dir), token="tok", port=0,
                     on_message=lambda i: None, on_control=app._app_control)
        await api.start()
        try:
            status, _body = await req(api, method, path)
        finally:
            await api.stop()
        return status
    return run(go())


def test_every_clear_route_drops_exactly_the_cleared_chat_versions(tmp_path):
    for i, (method, path) in enumerate(CLEAR_ROUTES):
        app, srv = make_app(tmp_path / f"case{i}", [])
        try:
            _rolled(app)
            assert _versions(app.store) == 2
            assert _route(app, tmp_path / f"case{i}", method, path) == 200
            assert app.store.summary_versions() == [], (method, path)
            assert _versions(app.store, "side:s1") == 1, (method, path)
        finally:
            srv.stop()


def test_a_new_topic_keeps_its_versions(tmp_path):
    app, srv = make_app(tmp_path, [])
    try:
        _rolled(app)
        assert _route(app, tmp_path, "POST", "/v1/session/new") == 200
        assert _versions(app.store) == 2
        assert _versions(app.store, "side:s1") == 1
    finally:
        srv.stop()
