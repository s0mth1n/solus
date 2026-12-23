import json
from stick.store import Store
from stick import audit, memfiles
from test_appapi import make, req, run

KEY = "sk-or-v1-" + "0123456789abcdef" * 4


def _plant(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", f"openrouter key is {KEY}")
    st.remember("fact", "likes tea")
    # a RAW row, the way one written before store-redact-messages landed
    # looks: add_message redacts on the way in now, so a planted message would
    # never carry the key and the audit's read-time sweep for old rows would
    # go unpinned
    st.db.execute("INSERT INTO messages (session, role, content, ts) "
                  "VALUES (?,?,?,?)",
                  ("chat", "user", f"here {KEY}", 1.0))
    st.db.commit()
    # plant a raw legacy summary: chat_summary_set redacts at
    # write time now, so go straight to kv like an old roll
    import json as _json
    st.kv_set("chat_summary", _json.dumps(
        {"text": f"Owner shared {KEY}.", "upto": 1}))
    memfiles.write(str(tmp_path), "memory", f"- key {KEY}")
    return st


def test_report_only_then_scrub(tmp_path):
    st = _plant(tmp_path)
    # and a message written now is scrubbed before it is stored
    st.add_message("chat", "user", f"a new one {KEY}")
    stored = [r0["content"] for r0 in st.db.execute(
        "SELECT content FROM messages WHERE content LIKE '%a new one%'")]
    assert stored and KEY not in stored[0], stored
    r = audit.secret_audit(st)
    assert not r["clean"] and r["scrubbed"] == 0
    assert {"memory", "messages", "summary", "memory_files"} <= set(r["found"])
    assert KEY not in json.dumps(r)                       # never echoes values
    r2 = audit.secret_audit(st, scrub=True)
    assert r2["scrubbed"] >= 3
    r3 = audit.secret_audit(st)
    assert set(r3["found"]) == {"messages"}               # history reported, not edited
    assert KEY not in st.chat_summary("chat")["text"]
    assert st.recall("openrouter key") == [] or KEY not in " ".join(st.recall("openrouter key"))
    assert KEY not in memfiles.read(str(tmp_path), "memory")


def test_empty_store_clean(tmp_path):
    assert audit.secret_audit(Store(str(tmp_path)))["clean"]


def test_api(tmp_path):
    async def go():
        api, _ = make(tmp_path)
        api.store.remember("fact", f"k {KEY}")
        await api.start()
        s, r = await req(api, "POST", "/v1/audit/secrets", {})
        d = json.loads(r)
        assert s == 200 and d["found"] == {"memory": 1} and KEY.encode() not in r
        assert (await req(api, "POST", "/v1/audit/secrets", {"scrub": "yes"}))[0] == 400
        s, r = await req(api, "POST", "/v1/audit/secrets", {"scrub": True})
        assert json.loads(r)["scrubbed"] == 1
        assert json.loads((await req(api, "POST", "/v1/audit/secrets", {}))[1])["clean"]
    run(go())
