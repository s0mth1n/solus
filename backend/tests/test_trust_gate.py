"""An action resting on a tentative fact always goes to the owner."""
import json
from stick import tools as T
from stick.store import Store
from tests.test_core import make_app, run


def _go(tmp_path, name, args, tentative, answer):
    app, srv = make_app(tmp_path, [])
    asked, ran = [], []

    async def ask(task_id, card, key, **k):
        asked.append((card, key))
        return answer

    async def fake_run(n, a, out_dir="."):
        ran.append(n)
        return "ok"
    app._ask_approval = ask
    app.browser_run = fake_run
    ctx = T.ToolContext(app.cfg, app.store)
    if tentative:
        ctx.tentative_facts = ["Asha's number is 98765 (tentative)"]
    call = {"id": "c", "function": {"name": name,
                                    "arguments": json.dumps(args)}}
    out = run(app._worker_tool_inner(call, ctx, 1))
    srv.stop()
    return out, asked, ran, ctx


def test_shell_write_on_tentative_asks_and_denies(tmp_path):
    out, asked, _, ctx = _go(tmp_path, "shell",
                             {"command": "echo hi > out/a.txt"}, True, False)
    assert asked and "only guessed" in asked[0][0] and asked[0][1] == ""
    assert out.startswith("denied")


def test_no_tentative_no_extra_ask(tmp_path):
    out, asked, _, _ = _go(tmp_path, "shell", {"command": "ls"}, False, False)
    assert not any("only guessed" in a[0] for a in asked)


def test_read_only_on_tentative_not_asked(tmp_path):
    out, asked, _, _ = _go(tmp_path, "shell", {"command": "ls"}, True, False)
    assert not any("only guessed" in a[0] for a in asked)


def test_browser_send_on_tentative_asks_even_when_granted_then_clears(tmp_path):
    out, asked, ran, ctx = _go(tmp_path, "browser_click",
                               {"text": "Send"}, True, True)
    assert any("only guessed" in a[0] for a in asked)
    assert ctx.tentative_facts == []


def test_recall_marks_tentative(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "Asha lives in Goa", status="tentative", source="dream")
    ctx = T.ToolContext(type("C", (), {"data_dir": str(tmp_path)})(), st)
    T._recall({"query": "Asha lives"}, ctx, None)
    assert ctx.tentative_facts and "tentative" in ctx.tentative_facts[0]
    st.remember("fact", "Ravi plays chess")
    ctx2 = T.ToolContext(type("C", (), {"data_dir": str(tmp_path)})(), st)
    T._recall({"query": "Ravi chess"}, ctx2, None)
    assert not getattr(ctx2, "tentative_facts", None)


def test_dream_never_retags_or_retires_confirmed(tmp_path):
    st = Store(str(tmp_path))
    mid = st.remember("fact", "owner is vegetarian", trust="owner")
    assert st.remember("fact", "Owner is vegetarian", status="tentative",
                       source="dream", trust="agent") is None   # no merge
    r = st.db.execute("SELECT status, trust FROM memory WHERE id=?", (mid,)).fetchone()
    assert (r["status"], r["trust"]) == ("confirmed", "owner")
    from stick import dream
    assert mid not in [x["id"] for x in dream._tentative(st)]
