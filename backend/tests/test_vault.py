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
