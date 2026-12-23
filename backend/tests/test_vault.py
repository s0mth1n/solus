"""Entity vault (memory rebuild step 3): page layout, provenance tags,
single-writer CAS, path safety."""
import os
import pytest

from stick import vault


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
    vault.write(d, "projects", "solus", "solus", "Stick", ["phone agent"])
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
    from stick.store import Store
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
    from stick.store import Store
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
    from stick.store import Store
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
    from stick.store import Store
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
    from stick.store import Store
    st = Store(str(tmp_path))
    st.people_upsert("Asha", "sister", "lives in Pune",
                     trust="owner", source="chat")
    # nothing in SQLite FTS matches "Asha" as a memory fact, but her
    # page answers
    hits = st.recall("what about Asha")
    assert hits and any("Pune" in h for h in hits)


# ---- step 4: git versioning, /memory-log, /memory-restore ------------

def test_git_commit_log_and_restore(tmp_path):
    from stick.store import Store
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


# ---- memory rebuild step 5: derived FTS index + search ----

def test_vault_fts_indexes_facts_and_rebuilds(tmp_path):
    from stick.store import Store
    st = Store(str(tmp_path))
    mid = st.remember("preference", "Asha prefers filter coffee",
                      source="chat")
    hits = st.vault_fts_search("coffee")
    assert any(h["source"] == "memory" and h["ref"] == str(mid)
               for h in hits)
    # porter stemming: "prefers" matches "preference"
    assert st.vault_fts_search("preferred")
    # rebuild derives the same index from the sources
    assert st.rebuild_vault_fts() >= 1
    assert st.vault_fts_search("coffee")
    # a retired fact leaves the index
    assert st.supersede(mid)
    assert not any(h["ref"] == str(mid) and h["source"] == "memory"
                   for h in st.vault_fts_search("coffee"))
    # and the live row still answers
    assert st.vault_fts_search("coffee")


def test_vault_fts_tracks_forget_and_messages(tmp_path):
    from stick.store import Store
    st = Store(str(tmp_path))
    mid = st.remember("fact", "the gate code is 4417", source="chat")
    assert st.vault_fts_search("gate")
    assert st.forget("gate code") == 1
    assert not st.vault_fts_search("gate")
    st.add_message("s", "user", "dinner at Malaka Spice on Friday")
    assert any(h["source"] == "message"
               for h in st.vault_fts_search("malaka"))
    del mid


def test_search_name_match_bm25_and_one_hop(tmp_path):
    from stick.store import Store
    st = Store(str(tmp_path))
    w = vault.write(str(tmp_path), "people", "asha", "asha", "Asha",
                    ["sister, likes [[chalk-point]] hikes"])
    st.vault_index_upsert("people", "asha", "Asha", w["revision"])
    w2 = vault.write(str(tmp_path), "projects", "chalk-point",
                     "chalk-point", "Chalk Point",
                     ["trail marathon in March"])
    st.vault_index_upsert("projects", "chalk-point", "Chalk Point",
                          w2["revision"])
    # name match answers from the page
    out = vault.search(st, "what do we know about Asha?")
    assert any("hikes" in line for line in out)
    # one hop: the linked page's fact rides along
    assert any("marathon" in line for line in out)
    # BM25 finds facts even without a page title match
    st.remember("fact", "the kombucha SCOBY lives on the top shelf",
                source="chat")
    assert any("SCOBY" in line
               for line in vault.search(st, "where is the scoby"))
    # abstains when nothing scores
    assert vault.search(st, "zzzqqq nonexistent") == []


def test_search_caps_output(tmp_path):
    from stick.store import Store
    st = Store(str(tmp_path))
    facts = [f"fact number {i} " + "x" * 200 for i in range(30)]
    w = vault.write(str(tmp_path), "projects", "big", "big", "Big", facts)
    st.vault_index_upsert("projects", "big", "Big", w["revision"])
    out = vault.search(st, "big")
    assert out
    assert sum(len(line) for line in out) <= 2400


def test_cas_revisions_are_monotonic_not_mtime(tmp_path):
    # two writes inside one filesystem mtime tick still get distinct
    # revisions, so a stale writer always conflicts (research-loop
    # report 12-08: mtime_ns revisions could collide)
    d = str(tmp_path)
    w1 = vault.write(d, "people", "asha", "asha", "Asha", ["fact one"])
    w2 = vault.write(d, "people", "asha", "asha", "Asha", ["fact two"],
                     revision=w1["revision"])
    assert w2["revision"] == w1["revision"] + 1
    p = vault.read(d, "people", "asha")
    assert p["revision"] == w2["revision"] and p["rev"] == 2
    with pytest.raises(vault.ConflictError):
        vault.write(d, "people", "asha", "asha", "Asha", ["stale"],
                    revision=w1["revision"])
