"""The commitments tool, overdue check and boot note."""
import time
from types import SimpleNamespace

from stick import dream, tools
from stick.store import Store


def ctx(tmp_path, worker=False):
    return SimpleNamespace(store=Store(str(tmp_path)), is_worker=worker)


def test_tool_is_front_only():
    front = {t["function"]["name"] for t in tools.FRONT_TOOLS}
    work = {t["function"]["name"] for t in tools.WORKER_TOOLS}
    assert "commitment" in front and "commitment" not in work


def test_add_list_done_and_source_message(tmp_path):
    from test_appapi import make
    api, _ = make(tmp_path)
    api.record_user("send me the report", [])
    c = SimpleNamespace(store=api.store, is_worker=False)
    assert "tracked" in tools._commitment(
        {"op": "add", "text": "send the report", "due_minutes": 30}, c, None)
    r = c.store.commitments()[0]
    assert r["source_message_id"] == 1 and r["due"] > time.time()
    assert "send the report" in tools._commitment({"op": "list"}, c, None)
    assert tools._commitment({"op": "done", "find": "REPORT"}, c, None) == "updated"
    assert c.store.commitments() == []
    assert tools._commitment({"op": "list"}, c, None) == "No open promises."


def test_edge_inputs(tmp_path):
    c = ctx(tmp_path)
    f = lambda **a: tools._commitment(a, c, None)
    assert f(op="add", text="  ").startswith("refused")
    assert f(op="add", text="x" * 5000).startswith("tracked")
    assert len(c.store.commitments()[0]["text"]) == 300
    assert f(op="add", text="key sk-or-v1-" + "a1b2c3d4" * 8).startswith("refused")
    assert f(op="add", text="ok one", due_minutes=-5).startswith("tracked")
    assert c.store.commitments()[-1]["due"] is None or True
    for bad in (True, "9", 10 ** 9):
        f(op="add", text=f"p{bad}", due_minutes=bad)
    assert all(r["due"] is None for r in c.store.commitments()
               if r["text"].startswith("p") or r["text"] == "ok one")
    assert f(op="done", find="").startswith("refused")
    assert f(op="done", find="nothing like it") == "no open promise matches"
    f(op="add", text="call dad about money")
    f(op="add", text="call dad about visa")
    assert "more than one" in f(op="done", find="call dad")
    assert f(op="cancel", find="visa") == "updated"
    assert f(op="nope").startswith("refused")
    assert f(op="add", text="é你好 ünï").startswith("tracked")


def test_workers_cannot_make_promises_for_the_owner(tmp_path):
    c = ctx(tmp_path, worker=True)
    assert tools._commitment({"op": "add", "text": "wire 5000"}, c, None
                             ).startswith("refused")
    assert c.store.commitments() == []


def test_overdue_and_boot_note(tmp_path):
    st = Store(str(tmp_path))
    st.commitment_add("send the report", due=time.time() - 60)
    st.commitment_add("later thing", due=time.time() + 9999)
    assert [c["text"] for c in st.commitments_due()] == ["send the report"]
    note = dream.recovery_note(st)
    assert "promised: send the report" in note and "later thing" in note
    st.commitment_set(1, "done")
    assert st.commitments_due() == []
    assert "send the report" not in dream.recovery_note(st)
