"""A hyphenated organisation name is not a person in recall (12-19).

"E-Cell" was read as the person "Cell": the name pattern was
\\b[A-Z][a-z]{2,}\\b, and the hyphen is a word boundary, so the tail of the
organisation matched on its own. Two things followed. The person hop fetched
every fact LIKE '%Cell%', so "my cell phone screen is cracked" padded a
question about the pitch night. And the shared-capital merge folded the two
E-Cell facts into one line headed "Cell: ...", a person nobody has.

A real name still expands and still merges: those paths are pinned in
test_recall_padding.py, and the last test here pins the merge itself.
"""
from stick.store import Store
from test_core import make_cfg


def _store(tmp_path, facts):
    cfg = make_cfg(tmp_path, [])
    st = Store(cfg.data_dir)
    for t in facts:
        st.remember("fact", t, source="chat", trust="owner")
    return st


ECELL = ["I am Joint Secretary of the E-Cell at AIT",
         "the E-Cell pitch night is on Friday in the seminar hall",
         "my cell phone screen is cracked"]


def test_a_hyphenated_org_is_not_merged_under_a_fake_person(tmp_path):
    st = _store(tmp_path, ECELL)
    try:
        for q in ("E-Cell", "pitch night", "what do I do at the E-Cell"):
            texts = [str(r) for r in st.recall(q)]
            assert not any(t.startswith("Cell:") for t in texts), (q, texts)
    finally:
        st.close()


def test_the_org_tail_does_not_pull_in_unrelated_facts(tmp_path):
    st = _store(tmp_path, ECELL)
    try:
        texts = [str(r) for r in st.recall("pitch night")]
        assert any("pitch night" in t for t in texts), texts
        assert not any("phone screen" in t for t in texts), texts
    finally:
        st.close()


def test_a_real_name_shared_by_two_facts_still_merges(tmp_path):
    st = _store(tmp_path, ["Meera is my sister and she lives in Pune",
                           "Meera's birthday is on the 3rd of March"])
    try:
        texts = [str(r) for r in st.recall("Meera")]
        assert any(t.startswith("Meera:") and "Pune" in t and "birthday" in t
                   for t in texts), texts
    finally:
        st.close()


def test_an_org_kind_word_on_its_own_is_not_a_person(tmp_path):
    """No hyphen to go by: "Cell" in "the Anti-Ragging Cell" and "the
    Placement Cell" is the kind of body, not a shared person."""
    st = _store(tmp_path, ["I volunteer with the Anti-Ragging Cell on campus",
                           "the Placement Cell drive is on Monday",
                           "my cell phone screen is cracked"])
    try:
        for q in ("placement drive", "anti-ragging volunteering"):
            texts = [str(r) for r in st.recall(q)]
            assert not any(t.startswith("Cell:") for t in texts), (q, texts)
            assert not any("phone screen" in t for t in texts), (q, texts)
    finally:
        st.close()
