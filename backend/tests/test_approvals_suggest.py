"""Proposals from approval history: ranked, read-only, and never a grant.

THE ONE THING THAT MUST HOLD (mechanism find 3): this reads what the owner
already decided and says nothing else. A denied card never contributes, a key
he already granted is not proposed again, and the store is not written to - a
proposal that quietly granted itself would be the whole feature inverted.
"""
import os
import sys

# THE PACKAGE ROOT, NOT THE PACKAGE DIRECTORY (12-20, #266). This line used
# to put backend/stick itself on sys.path, which makes every module in the
# package importable as a top-level module for the rest of the session:
# stick/secrets.py answers `import secrets`, and a child that imports the
# stdlib one gets the project file and an ImportError about a relative
# import with no known parent. backend is what `from solus import ...`
# needs, and all it needs.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stick import approvals_suggest as sug
from stick.store import Store


def _card(key, text="git status"):
    return {"kind": "shell", "text": text, "action_key": key}


def _approved(store, aid, key, text="git status"):
    store.approval_open(aid, 1, _card(key, text))
    assert store.approval_answer(aid, True)


def _denied(store, aid, key, text="rm -rf /"):
    store.approval_open(aid, 1, _card(key, text))
    assert store.approval_answer(aid, False)


def test_a_key_he_approved_twice_is_proposed_with_its_count(tmp_path):
    s = Store(str(tmp_path))
    _approved(s, "a1", "shell:git status")
    _approved(s, "a2", "shell:git status")
    got = sug.propose(s)
    assert [p["key"] for p in got] == ["shell:git status"]
    assert got[0]["count"] == 2
    assert got[0]["sample"] == "git status"


def test_one_approval_is_not_enough_to_propose(tmp_path):
    s = Store(str(tmp_path))
    _approved(s, "a1", "shell:git status")
    assert sug.propose(s) == []


def test_a_denied_card_never_contributes(tmp_path):
    s = Store(str(tmp_path))
    _denied(s, "d1", "shell:rm -rf /")
    _denied(s, "d2", "shell:rm -rf /")
    assert sug.propose(s) == []


def test_a_key_he_already_granted_is_not_proposed_again(tmp_path):
    s = Store(str(tmp_path))
    _approved(s, "a1", "shell:git status")
    _approved(s, "a2", "shell:git status")
    s.rule_grant("shell:git status")
    assert sug.propose(s) == []


def test_it_writes_nothing(tmp_path):
    s = Store(str(tmp_path))
    _approved(s, "a1", "shell:git status")
    _approved(s, "a2", "shell:git status")
    before_rules = list(s.rules())
    before_rows = s.db.execute("SELECT count(*) FROM approvals").fetchone()[0]
    sug.propose(s)
    assert list(s.rules()) == before_rules
    assert s.db.execute("SELECT count(*) FROM approvals").fetchone()[0] == before_rows


def test_the_ranking_is_by_count_then_key(tmp_path):
    s = Store(str(tmp_path))
    for aid in ("a1", "a2", "a3"):
        _approved(s, aid, "shell:git log")
    _approved(s, "b1", "shell:git status")
    _approved(s, "b2", "shell:git status")
    got = sug.propose(s)
    assert [p["key"] for p in got] == ["shell:git log", "shell:git status"]


def test_the_sentence_says_nothing_was_granted(tmp_path):
    s = Store(str(tmp_path))
    _approved(s, "a1", "shell:git status")
    _approved(s, "a2", "shell:git status")
    text = sug.render(sug.propose(s))
    assert "Nothing has been granted" in text
    assert "Nothing to propose" in sug.render([])
