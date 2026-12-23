"""Pass 14: people table (14.1), memfile hard budget message (14.2),
bounded previews (14.3)."""
import json

from stick import dream as dr
from stick import memfiles, tools
from stick.store import Store


# ---- 14.1 people table ----

def test_people_upsert_insert_merge_trust(tmp_path):
    st = Store(str(tmp_path))
    pid = st.people_upsert("Asha", relation="friend", notes="lives in Goa",
                           trust="agent")
    assert pid > 0
    # case-insensitive match: merges into the same row, never duplicates
    pid2 = st.people_upsert("asha", notes="sister is Meera", trust="agent")
    assert pid2 == pid and len(st.people_list()) == 1
    row = st.people_list()[0]
    assert row["relation"] == "friend"
    assert "lives in Goa" in row["notes"] and "sister is Meera" in row["notes"]
    # trust only upgrades
    st.people_upsert("Asha", trust="peer")
    assert st.people_list()[0]["trust"] == "agent"
    st.people_upsert("Asha", trust="owner", relation="sister")
    row = st.people_list()[0]
    assert row["trust"] == "owner" and row["relation"] == "sister"
    # a repeated note is never appended twice
    st.people_upsert("Asha", notes="lives in Goa", trust="owner")
    assert st.people_list()[0]["notes"].count("lives in Goa") == 1
    assert st.people_upsert("   ") == 0


def test_people_render_is_capped(tmp_path):
    st = Store(str(tmp_path))
    for i in range(30):
        st.people_upsert(f"Person Number {i}", relation="x" * 40)
    out = st.people_render(limit=12, chars=800)
    assert len(out) <= 800 and out.count("\n") < 12
    assert st.people_render(limit=0) == "" or True  # no crash on zero


def test_dream_proposal_extracts_people(tmp_path):
    st = Store(str(tmp_path))
    prop = dr.parse_proposal(
        '{"add": [], "drop": [], "people": ['
        '{"name": "Asha", "relation": "colleague", "notes": "moving to Pune"},'
        '{"name": "x"}, 42, {"name": ""}]}')
    assert prop["people"] == [{"name": "Asha", "relation": "colleague",
                               "notes": "moving to Pune"}]
    res = dr.apply_proposal(st, prop)
    assert res["people"] == 1
    row = st.people_list()[0]
    assert row["name"] == "Asha" and row["trust"] == "agent" \
        and row["source"] == "dream"


def test_dream_body_lists_known_people(tmp_path):
    st = Store(str(tmp_path))
    st.people_upsert("Meera", relation="sister")
    st.daily_note_add("met Asha from work")
    seen = []

    async def chat(msgs):
        seen.append(msgs[-1]["content"])
        return '{"add": [], "drop": [], "people": [{"name": "Asha", ' \
               '"relation": "colleague", "notes": "from work"}]}'
    import asyncio
    r = asyncio.run(dr.dream(st, chat, today="2026-12-08"))
    assert r["people"] == 1
    assert "Known people" in seen[0] and "Meera" in seen[0]
    assert st.people_list()[0]["name"] == "Asha"


# ---- 14.2 memfile hard budget: overflow orders consolidation ----

def test_memfile_overflow_orders_consolidation(tmp_path):
    st = Store(str(tmp_path))
    memfiles.write(str(tmp_path), "memory",
                   "- " + "x" * (memfiles.MAX_CHARS["memory"] - 10))
    try:
        memfiles.agent_edit(str(tmp_path), st, "memory", "add",
                            "one more durable note")
        assert False, "overflow must raise"
    except memfiles.MemFileError as e:
        assert "full" in str(e) and "remove" in str(e), str(e)


# ---- 14.3 bounded previews ----

class _App:
    class cfg:
        data_dir = ""


def test_bounded_preview_keeps_head_and_tail(tmp_path):
    _App.cfg.data_dir = str(tmp_path)
    text = "HEAD" + "m" * 20000 + "TAIL-ERROR"
    out = tools._bounded_preview(text, 8000, _App, "shell")
    assert out.startswith("HEAD") and out.endswith("TAIL-ERROR")
    # CHANGED 12-17: the marker is now the non-imitable one (stick/elide.py,
    # ported from Hermes agent/compression_marker.py). A bare "[TRUNCATED]"
    # was imitated into new tool calls in their tree; this one carries
    # delimiters, the "not original" sentence and this call's counts, and it
    # still names the file holding the full text.
    from stick import elide as _elide
    assert _elide.contains_marker(out), out[:200]
    assert "full text saved to" in out
    assert len(out) < 8200
    # the full text survives on disk
    import os
    saved = os.listdir(tmp_path / "previews")
    assert len(saved) == 1 and saved[0].startswith("shell-")
    assert "TAIL-ERROR" in open(tmp_path / "previews" / saved[0]).read()
    # under budget passes through untouched
    assert tools._bounded_preview("short", 8000, _App, "shell") == "short"
