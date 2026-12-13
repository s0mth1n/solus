"""B3 semantic recall lane: the lane is optional, FTS is the fallback,
and the merge logic is exercised with a deterministic double."""
import math
import struct
import sys
import types

from solus import embedding as embed
from solus.store import Store


def setup_function(_):
    embed.set_model_dir(None)


def test_unavailable_without_model_or_runtime(tmp_path, monkeypatch):
    monkeypatch.delenv("SOLUS_EMBED_MODEL", raising=False)
    monkeypatch.setattr(embed, "_model_dir", lambda data_dir=None: None)
    assert not embed.available(str(tmp_path))
    assert embed.embed(["hello"], str(tmp_path)) is None
    st = Store(str(tmp_path))
    assert not st._vec_ready()


def test_fallback_recall_untouched(tmp_path, monkeypatch):
    # no lane: FTS recall behaves exactly as before (B3 adds, never
    # replaces)
    monkeypatch.setattr(embed, "_model_dir", lambda data_dir=None: None)
    st = Store(str(tmp_path))
    st.remember("fact", "dinner at Malaka Spice on Tuesday",
                source="chat", trust="owner")
    out = st.recall("Malaka Spice")
    assert any("Malaka Spice" in o for o in out)


def test_tokenizer_wordpiece(monkeypatch):
    monkeypatch.setattr(embed, "_vocab",
                        {"[CLS]": 101, "[SEP]": 102, "[UNK]": 100,
                         "dinner": 1000, "at": 1001, "mal": 2000,
                         "##aka": 2001, "spice": 1002, "unheard": 1})
    ids = embed._tokenize("Dinner at Malaka spice!")
    assert ids[0] == 101 and ids[-1] == 102
    assert 1000 in ids and 1001 in ids
    # greedy longest match: mal + ##aka
    assert 2000 in ids and 2001 in ids
    assert 1002 in ids


def test_cosine():
    assert abs(embed.cosine([1, 0], [1, 0]) - 1.0) < 1e-6
    assert abs(embed.cosine([1, 0], [0, 1])) < 1e-6


def _fake_lane(monkeypatch, vectors):
    """Deterministic embedding double + brute-force candidates over a
    plain table (sqlite-vec is not compiled into the test build)."""
    monkeypatch.setattr(embed, "available", lambda data_dir=None: True)
    monkeypatch.setattr(
        embed, "embed",
        lambda texts, data_dir=None: [vectors.get(t) for t in texts]
        if all(t in vectors for t in texts) else None)
    monkeypatch.setattr(Store, "_vec_ready", lambda self: True)

    def candidates(self, packed, k):
        return self.db.execute(
            "SELECT v.id, v.emb FROM memory_vec v JOIN memory m ON "
            "m.id=v.id WHERE m.superseded_by IS NULL LIMIT ?",
            (k,)).fetchall()

    monkeypatch.setattr(Store, "_vec_candidates", candidates)
    monkeypatch.setattr(Store, "_vec_table", lambda self: True)

    def vec_add(self, mid, text):
        v = vectors.get(text)
        if v is None:
            return
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS memory_vec (id INTEGER PRIMARY"
            " KEY, emb BLOB)")
        self.db.execute(
            "INSERT OR REPLACE INTO memory_vec(id, emb) VALUES (?,?)",
            (mid, struct.pack("<%df" % len(v), *v)))
        self.db.commit()

    monkeypatch.setattr(Store, "_vec_add", vec_add)


def _unit(n, dims=8):
    v = [0.0] * dims
    v[n] = 1.0
    return v


def test_semantic_lane_finds_paraphrase(tmp_path, monkeypatch):
    # the survey's example: 'where did we eat last week' must find
    # 'dinner at Malaka Spice on Tuesday' although they share no word.
    dinner = _unit(0)
    near_dinner = [0.92, 0.39] + [0.0] * 6
    vectors = {
        "dinner at Malaka Spice on Tuesday": dinner,
        "prefers aisle seats on flights": _unit(2),
        "where did we eat last week": near_dinner,
    }
    _fake_lane(monkeypatch, vectors)
    st = Store(str(tmp_path))
    st.remember("fact", "dinner at Malaka Spice on Tuesday",
                source="chat", trust="owner")
    # old ts: the recall time window for "last week" must not pull the
    # distractor in through the dated lane instead of the semantic one
    st.remember("fact", "prefers aisle seats on flights",
                source="chat", trust="owner", ts=1_000_000)
    out = st.recall("where did we eat last week")
    assert any("Malaka Spice" in o for o in out), out
    # far fact stays below the cosine floor
    assert not any("aisle" in o for o in out)


def test_semantic_lane_respects_supersede(tmp_path, monkeypatch):
    old = _unit(0)
    vectors = {
        "mom's flight lands at 6pm": old,
        "mom's flight is at 8pm": old,
        "when does mom land": [0.95, 0.31] + [0.0] * 6,
    }
    _fake_lane(monkeypatch, vectors)
    st = Store(str(tmp_path))
    st.remember("fact", "mom's flight lands at 6pm", source="chat",
                trust="owner")
    st.remember("fact", "mom's flight is at 8pm", source="chat",
                trust="owner")
    out = st.recall("when does mom land")
    assert any("8pm" in o for o in out)
    assert not any("6pm" in o for o in out)


def test_fts_hits_not_duplicated(tmp_path, monkeypatch):
    v = _unit(0)
    vectors = {"works at Crux as a designer": v,
               "works": [0.99, 0.14] + [0.0] * 6}
    _fake_lane(monkeypatch, vectors)
    st = Store(str(tmp_path))
    st.remember("fact", "works at Crux as a designer", source="chat",
                trust="owner")
    out = st.recall("works")
    assert sum(1 for o in out if "Crux" in o) == 1


def test_store_loads_the_sqlite_vec_extension(tmp_path, monkeypatch):
    """vec0 is a loadable extension, not a feature a sqlite build has
    compiled in: the `sqlite_vec` package hands it to a connection with
    sqlite_vec.load(db). Nothing ever made that call, so CREATE VIRTUAL
    TABLE ... vec0 raised on every install and the lane could never
    engage however well the model was set up (measured 12-13: model in
    place and sqlite_vec importable, _vec_ready() still False). The
    store must hand its own connection to the loader."""
    seen = []
    stub = types.SimpleNamespace(load=lambda db: seen.append(db))
    monkeypatch.setitem(sys.modules, "sqlite_vec", stub)
    monkeypatch.setattr(embed, "available", lambda data_dir=None: True)
    monkeypatch.setattr(Store, "_vec_table", lambda self: True)
    st = Store(str(tmp_path))
    assert st._vec_ready()
    assert seen == [st.db]


def test_no_sqlite_vec_package_leaves_the_lane_off(tmp_path, monkeypatch):
    """The package is optional: without it recall stays FTS-only and a
    boot never raises."""
    monkeypatch.setitem(sys.modules, "sqlite_vec", None)
    monkeypatch.setattr(embed, "available", lambda data_dir=None: True)
    monkeypatch.setattr(Store, "_vec_table", lambda self: True)
    st = Store(str(tmp_path))
    assert not st._vec_ready()
    st.remember("fact", "dinner at Malaka Spice on Tuesday", trust="owner")
    assert any("Malaka" in o for o in st.recall("Malaka Spice"))
