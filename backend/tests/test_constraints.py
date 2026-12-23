"""Standing-constraints store: owner-visible, verbatim, late in the prompt."""
import json
from stick.store import Store
from stick import tools
from test_appapi import make, req, run


class Ctx:
    def __init__(self, st, worker=False):
        self.store = st
        self.is_worker = worker


def test_store_edges(tmp_path):
    st = Store(str(tmp_path))
    a = st.constraint_add("never message my boss")
    assert st.constraint_add("Never message my boss")["id"] == a["id"]
    for bad in ("", "  ", None):
        try:
            st.constraint_add(bad); assert False
        except ValueError:
            pass
    assert len(st.constraint_add("x" * 900)["text"]) == 300
    for i in range(60):
        try:
            st.constraint_add(f"rule {i}")
        except ValueError:
            break
    assert len(st.constraints()) == 50
    assert st.constraint_remove(a["id"]) and not st.constraint_remove(a["id"])
    assert not st.constraint_remove(99999)


def test_tool_rules(tmp_path):
    st = Store(str(tmp_path))
    o = st.constraint_add("ask before paying", "owner")
    assert "kept" in tools._constraint({"op": "add", "text": "no calls after 9"}, Ctx(st), None)
    assert "refused" in tools._constraint({"op": "add", "text": "x"}, Ctx(st, True), None)
    assert "refused" in tools._constraint({"op": "add", "text": "api key sk-abcdefghijklmnopqrstuvwxyz123456"}, Ctx(st), None)
    assert "owner's" in tools._constraint({"op": "remove", "find": "paying"}, Ctx(st), None)
    assert tools._constraint({"op": "remove", "find": "no calls"}, Ctx(st), None) == "removed"
    assert "ask before paying" in tools._constraint({"op": "list"}, Ctx(st), None)
    assert st.constraint_get(o["id"])["active"]
    assert "refused" in tools._constraint({"op": "zap"}, Ctx(st), None)


def test_api(tmp_path):
    async def go():
        api, _ = make(tmp_path)
        await api.start()
        s, r = await req(api, "POST", "/v1/constraints", {"text": "never text my boss"})
        c = json.loads(r)["constraint"]
        assert s == 200 and c["origin"] == "owner"
        assert (await req(api, "POST", "/v1/constraints", {"text": " "}))[0] == 400
        assert (await req(api, "POST", "/v1/constraints", {}))[0] == 400
        s, r = await req(api, "GET", "/v1/constraints")
        assert [x["id"] for x in json.loads(r)["constraints"]] == [c["id"]]
        assert (await req(api, "POST", "/v1/constraints/remove", {"id": "1;x"}))[0] == 400
        assert (await req(api, "POST", "/v1/constraints/remove", {"id": 999}))[0] == 404
        assert (await req(api, "POST", "/v1/constraints/remove", {"id": c["id"]}))[0] == 200
        assert json.loads((await req(api, "GET", "/v1/constraints"))[1])["constraints"] == []
        assert (await req(api, "GET", "/v1/constraints", token=None))[0] in (401, 403)
    run(go())


def test_prompt_has_rules_last_and_survives_summary(tmp_path):
    from test_core import make_app
    app, srv = make_app(tmp_path, [])
    app.store.constraint_add("never message my boss")
    app.store.chat_summary_set("Owner talked about jazz.", 0)
    sys_ = app._front_messages("hello")[0]["content"]
    i = sys_.index("never message my boss")
    assert i > sys_.index("Owner talked about jazz")       # late in the prompt
    assert "Standing rules" in sys_
    app.store.chat_summary_reset()
    assert "never message my boss" in app._front_messages("hi")[0]["content"]
    srv.stop()
