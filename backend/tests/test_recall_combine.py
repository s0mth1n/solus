"""Two facts about one person come back as one line (register C3).

The question that needs both shares its words with only one of them, so the
second was never retrieved and the answer could never join them. One hop
brings the other facts about a person the question reached, and the join
puts them in one line.
"""

from solus.store import Store


def _st(tmp_path):
    return Store(str(tmp_path))


def test_the_register_case_combines_two_facts(tmp_path):
    st = _st(tmp_path)
    st.remember("fact", "Priya handles invoices", source="chat",
                trust="owner")
    st.remember("fact", "Priya is on leave until the 20th", source="chat",
                trust="owner")
    got = st.recall("who do I chase about the invoice before the 20th")
    assert len(got) == 1, got
    line = got[0]
    assert line.startswith("Priya: "), line
    assert "handles invoices" in line and "on leave until the 20th" in line
    assert line.count("Priya") == 1            # the name leads once


def test_a_second_fact_that_never_names_the_person_is_not_joined(tmp_path):
    # the join is evidence-based: both facts have to name the person. A fact
    # that never says who it is about is left alone rather than guessed at.
    st = _st(tmp_path)
    st.remember("fact", "Priya signs off the invoice run", source="chat",
                trust="owner")
    st.remember("fact", "the invoice run is on Friday", source="chat",
                trust="owner")
    got = st.recall("who signs off the invoice run")
    assert len(got) == 2, got
    assert not any(g.startswith("Priya: ") for g in got), got


def test_two_people_are_not_merged(tmp_path):
    st = _st(tmp_path)
    st.remember("fact", "Priya handles invoices", source="chat",
                trust="owner")
    st.remember("fact", "Rahul handles the bank reconciliation", source="chat",
                trust="owner")
    got = st.recall("who handles invoices and reconciliation")
    assert len([g for g in got if g.startswith("Priya: ")]) <= 1
    assert not any("Rahul" in g and "Priya" in g for g in got), got


def test_a_single_fact_query_is_unchanged(tmp_path):
    st = _st(tmp_path)
    st.remember("fact", "the car service is due in March", source="chat",
                trust="owner")
    got = st.recall("car service")
    assert len(got) == 1 and "the car service is due in March" in got[0]


def test_the_hop_is_bounded(tmp_path):
    st = _st(tmp_path)
    st.remember("fact", "Priya handles invoices", source="chat",
                trust="owner")
    for i in range(8):
        st.remember("fact", f"Priya fact number {i} about the ledger",
                    source="chat", trust="owner")
    got = st.recall("Priya invoices")
    assert len(got) <= 6, got


def test_a_corrected_fact_is_not_resurrected_by_the_join(tmp_path):
    st = _st(tmp_path)
    old = st.remember("fact", "Priya's extension is 2200", source="chat",
                      trust="owner")
    new = st.remember("fact", "Priya's extension is 2400", source="chat",
                      trust="owner")
    st.db.execute("UPDATE memory SET superseded_by=?, valid_to=? WHERE id=?",
                  (new, 2.0, old))
    st.db.commit()
    st.remember("fact", "Priya handles invoices", source="chat",
                trust="owner")
    got = " ".join(st.recall("Priya extension invoices"))
    assert "2400" in got
    assert "2200" not in got
