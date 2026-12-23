"""Entity links beyond one hop (COMPARISON row 29).

Our vault search follows one hop of a hit page's [[links]]. zeroclaw's
knowledge graph answers the same question at any depth: get_subgraph in
crates/zeroclaw-memory/src/knowledge_graph.rs (c8c2921d) walks a recursive
CTE bidirectionally from a root, deduplicated by UNION and capped at a
maximum depth. This is that traversal over our pages instead of a second
edges table - one owner, one store, no new backend.
"""

from stick import vault


def _chain(tmp_path):
    d = str(tmp_path)
    vault.write(d, "people", "Asha", "asha", "Asha",
                ["sister, lives in Pune", "works on [[solus]]"])
    vault.write(d, "projects", "Solus", "solus", "Solus",
                ["the phone agent", "depends on [[store]]"])
    vault.write(d, "projects", "Store", "store", "Store",
                ["sqlite, one file"])
    return d


def test_one_hop_stops_where_the_old_search_stopped(tmp_path):
    d = _chain(tmp_path)
    got = vault.subgraph(d, "asha", depth=1)
    assert [s for s, _k, _h in got] == ["asha", "solus"], got


def test_two_hops_reach_the_page_a_link_points_at(tmp_path):
    d = _chain(tmp_path)
    got = {s: h for s, _k, h in vault.subgraph(d, "asha", depth=2)}
    assert got == {"asha": 0, "solus": 1, "store": 2}, got


def test_the_walk_is_bidirectional(tmp_path):
    d = _chain(tmp_path)
    got = {s: h for s, _k, h in vault.subgraph(d, "store", depth=2)}
    assert got == {"store": 0, "solus": 1, "asha": 2}, got
    one_way = {s for s, _k, _h in vault.subgraph(d, "store", depth=2,
                                                 bidirectional=False)}
    assert one_way == {"store"}, one_way


def test_a_cycle_terminates_and_depth_is_capped(tmp_path):
    d = str(tmp_path)
    vault.write(d, "people", "A", "a", "A", ["knows [[b]]"])
    vault.write(d, "people", "B", "b", "B", ["knows [[a]]"])
    got = {s: h for s, _k, h in vault.subgraph(d, "a", depth=50)}
    assert got == {"a": 0, "b": 1}, got
    assert vault.subgraph(d, "a", depth=0) == []


def test_search_reaches_the_second_hop(tmp_path):
    """The wiring, not just the walk: a query that names one page answers
    with a fact from the page two links away."""
    d = _chain(tmp_path)

    class _S:
        data_dir = d

        def vault_fts_search(self, q, limit=12):
            return []

        def vault_index_list(self):
            return [{"kind": k, "slug": s, "title": s, "rev": 1, "updated": ""}
                    for k, s in vault.list_pages(d)]

    got = vault.search(_S(), "asha", char_cap=2400)
    text = "\n".join(got)
    assert "sqlite, one file" in text, got
