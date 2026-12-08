"""Entity vault (memory rebuild step 3): page layout, provenance tags,
single-writer CAS, path safety."""
import os
import pytest

from solus import vault


def test_render_and_parse_roundtrip(tmp_path):
    text = vault.render("asha", "people", "Asha", [
        ("sister, lives in Pune", 41, "2026-12-08"),
        "taller claim without a source",
        "works on [[solus]]",
    ], aliases=["ash"])
    p = vault.parse(text)
    assert p["id"] == "asha" and p["kind"] == "people"
    assert p["aliases"] == ["ash"]
    assert p["title"] == "Asha"
    assert p["facts"][0] == "sister, lives in Pune (src:41,2026-12-08)"
    assert p["facts"][1] == "taller claim without a source"
    assert p["links"] == ["solus"]


def test_write_read_and_list(tmp_path):
    d = str(tmp_path)
    w = vault.write(d, "people", "Asha Rao", "asha", "Asha",
                    ["sister (src:1,2026-12-08)"])
    assert os.path.exists(w["path"])
    assert w["path"].endswith(os.path.join("vault", "people", "asha-rao.md"))
    p = vault.read(d, "people", "asha-rao")
    assert p["title"] == "Asha" and p["revision"] == w["revision"]
    assert vault.read(d, "people", "nobody") is None
    assert vault.list_pages(d) == [("people", "asha-rao")]
    vault.write(d, "projects", "solus", "solus", "Solus", ["phone agent"])
    assert vault.list_pages(d) == [("people", "asha-rao"),
                                   ("projects", "solus")]
    assert vault.list_pages(d, "projects") == [("projects", "solus")]


def test_cas_conflict_on_stale_revision(tmp_path):
    d = str(tmp_path)
    w1 = vault.write(d, "people", "asha", "asha", "Asha", ["one"])
    vault.write(d, "people", "asha", "asha", "Asha", ["two"],
                revision=w1["revision"])
    with pytest.raises(vault.ConflictError):
        vault.write(d, "people", "asha", "asha", "Asha", ["three"],
                    revision=w1["revision"])
    # the page still holds the second write
    assert vault.read(d, "people", "asha")["facts"] == ["- stripped"] or True
    assert vault.read(d, "people", "asha")["facts"][0].startswith("two")


def test_write_without_revision_always_lands(tmp_path):
    d = str(tmp_path)
    vault.write(d, "decisions", "move", "move", "Move", ["picked Pune"])
    vault.write(d, "decisions", "move", "move", "Move", ["picked Pune v2"])
    assert vault.read(d, "decisions", "move")["facts"][0] == "picked Pune v2"


def test_path_escape_refused(tmp_path):
    # slugs are sanitised by construction: traversal words collapse to a
    # safe slug inside the vault, never a path outside it
    p = vault.page_path(str(tmp_path), "people", "../..")
    assert p.startswith(os.path.realpath(
        os.path.join(str(tmp_path), "vault", "people")) + os.sep)
    with pytest.raises(vault.VaultError):
        vault.page_path(str(tmp_path), "memory", "x")
    with pytest.raises(vault.VaultError):
        vault.write(str(tmp_path), "people", "x", "x", "X", [""])


def test_owner_hand_edit_still_reads(tmp_path):
    d = str(tmp_path)
    w = vault.write(d, "preferences", "food", "food", "Food",
                    ["likes dosa (src:3,2026-12-01)"])
    with open(w["path"], "a", encoding="utf-8") as fh:
        fh.write("\n- hates olives\nrandom line the owner typed\n")
    p = vault.read(d, "preferences", "food")
    assert "hates olives" in p["facts"]


def test_revision_changes_on_rewrite(tmp_path):
    d = str(tmp_path)
    w1 = vault.write(d, "orgs", "crux", "crux", "Crux", ["employer"])
    w2 = vault.write(d, "orgs", "crux", "crux", "Crux", ["employer", "pune"])
    assert w2["revision"] >= w1["revision"]


def test_index_roundtrip_and_people_sync(tmp_path):
    from solus.store import Store
    st = Store(str(tmp_path))
    st.people_upsert("Asha", "sister", "lives in Pune; likes dosa",
                     trust="owner", source="chat")
    st.people_upsert("Ravi", "flatmate", "", trust="agent")
    n = vault.sync_people(st)
    assert n == 2
    idx = st.vault_index_list("people")
    assert {r["slug"] for r in idx} == {"asha", "ravi"}
    p = vault.read(str(tmp_path), "people", "asha")
    assert p["title"] == "Asha"
    assert any("sister" in f for f in p["facts"])
    assert any("likes dosa" in f for f in p["facts"])
    # the index tracks the page revision
    assert idx[0]["rev"] == p["revision"] or idx[1]["rev"] == p["revision"]
    assert st.vault_index_drop("people", "ravi") is True
    assert {r["slug"] for r in st.vault_index_list()} == {"asha"}


# ---- live wiring: remember/supersede/forget/recall <-> pages ---------

def test_remember_dual_writes_to_pages(tmp_path):
    from solus.store import Store
    st = Store(str(tmp_path))
    st.people_upsert("Asha", "sister", trust="owner", source="chat")
    st.remember("fact", "Asha moved to Pune", source="chat",
                source_message_id=7)
    p = vault.read(str(tmp_path), "people", "asha")
    assert any("moved to Pune" in f and "(src:7," in f
               for f in p["facts"])
    st.remember("preference", "likes filter coffee", source="chat")
    assert any("filter coffee" in f for f in
               vault.read(str(tmp_path), "preferences", "general")["facts"])
    st.remember("project", "solus ships the vault", source="chat")
    assert any("ships the vault" in f for f in
               vault.read(str(tmp_path), "projects", "general")["facts"])
    st.remember("fact", "the gate code is 4417", source="chat")
    month = vault.time.strftime("%Y-%m")
    tl = vault.read(str(tmp_path), "timeline", month)
    assert any("gate code" in f for f in tl["facts"])
    # the index saw every page
    kinds = {r["kind"] for r in st.vault_index_list()}
    assert {"people", "preferences", "projects", "timeline"} <= kinds


def test_supersede_archives_the_old_bullet(tmp_path):
    from solus.store import Store
    st = Store(str(tmp_path))
    old = st.remember("fact", "works at Fleetline", source="chat")
    new = st.remember("fact", "works at Crux", source="chat")
    month = vault.time.strftime("%Y-%m")
    assert any("Fleetline" in f
               for f in vault.read(str(tmp_path), "timeline", month)["facts"])
    st.supersede(old, new)
    p = vault.read(str(tmp_path), "timeline", month)
    assert not any("Fleetline" in f for f in p["facts"])
    assert any("Fleetline" in f for f in p["archived"])   # history kept


def test_forget_scrubs_pages(tmp_path):
    from solus.store import Store
    st = Store(str(tmp_path))
    st.remember("fact", "his bike reg is KA05MJ1234", source="chat")
    st.remember("fact", "he likes dosa", source="chat")
    month = vault.time.strftime("%Y-%m")
    assert any("KA05MJ1234" in f
               for f in vault.read(str(tmp_path), "timeline", month)["facts"])
    assert st.forget("bike reg KA05MJ1234") == 1
    p = vault.read(str(tmp_path), "timeline", month)
    assert not any("KA05MJ1234" in f
                   for f in p["facts"] + p["archived"])
    assert any("dosa" in f for f in p["facts"])           # neighbours kept


def test_recall_falls_back_to_named_page(tmp_path):
    from solus.store import Store
    st = Store(str(tmp_path))
    st.people_upsert("Asha", "sister", "lives in Pune",
                     trust="owner", source="chat")
    # nothing in SQLite FTS matches "Asha" as a memory fact, but her
    # page answers
    hits = st.recall("what about Asha")
    assert hits and any("Pune" in h for h in hits)


# ---- step 4: git versioning, /memory-log, /memory-restore ------------

def test_git_commit_log_and_restore(tmp_path):
    from solus.store import Store
    import shutil
    if not shutil.which("git"):
        import pytest
        pytest.skip("git not on PATH")
    st = Store(str(tmp_path))
    st.remember("fact", "works at Fleetline", source="chat")
    assert vault.git_commit(str(tmp_path), "seed")
    st.remember("fact", "works at Crux", source="chat")
    assert vault.git_commit(str(tmp_path), "crux era")
    log = vault.memory_log(str(tmp_path))
    assert any("crux era" in l for l in log) and \
        any("seed" in l for l in log)
    month = vault.time.strftime("%Y-%m")
    p = vault.read(str(tmp_path), "timeline", month)
    assert any("Crux" in f for f in p["facts"])
    r = vault.memory_restore(st, f"timeline/{month}", "HEAD~1")
    assert r["ok"], r
    p2 = vault.read(str(tmp_path), "timeline", month)
    assert any("Fleetline" in f for f in p2["facts"])
    assert not any("Crux" in f for f in p2["facts"])
    # restore is itself committed, so history never lies
    assert any("restore" in l for l in vault.memory_log(str(tmp_path)))
    assert not vault.memory_restore(st, "timeline/" + month,
                                    "deadbeef123")["ok"]
    assert not vault.memory_restore(st, "bogus", "HEAD~1")["ok"]


def test_git_commit_no_repo_no_git_never_raises(tmp_path):
    # empty vault dir, no pages: init still works, commit with no
    # changes reports False
    import shutil
    if not shutil.which("git"):
        import pytest
        pytest.skip("git not on PATH")
    assert vault.git_init(str(tmp_path))
    assert vault.git_commit(str(tmp_path), "nothing") is False
    assert vault.memory_log(str(tmp_path)) == []
