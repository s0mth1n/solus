"""Every limit written down about the day-fact path is asserted against it.

A row in docs/CLOSED-GAPS.md is a claim about what the running code does. One
of them was wrong: it said "not sure but the shoot is on friday" stores
nothing, and the path stores a tentative row (the hedge branch strips the cue
before the negation guard reads the subject). The doc was the only place that
sentence existed, so nothing could catch it.

So each row in the Known limits table must name the test that proves it, and
that test must drive the real path. A row written without one fails here, and
a behaviour change turns the named test red, which is the point: the doc
cannot drift from the code without something going red.
"""
import os
import re

import pytest

from test_core import make_app, run
import asyncio

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
DOC = os.path.join(ROOT, "docs", "CLOSED-GAPS.md")
HERE = "tests/test_documented_day_claims.py"


def known_limit_rows() -> list[str]:
    """The rows of the Known limits table, as raw lines."""
    text = open(DOC, encoding="utf-8").read()
    m = re.search(r"(?ms)^## Known limits\s*$(.*?)(?=^## |\Z)", text)
    if not m:
        return []
    rows = []
    for line in m.group(1).splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if not cells or cells[0].lower() == "row" or set(cells[0]) <= set("-: "):
            continue
        rows.append(line)
    return rows


def test_every_known_limit_names_the_test_that_proves_it():
    rows = known_limit_rows()
    assert rows, "the Known limits table is gone or empty"
    missing = [r[:80] for r in rows if HERE not in r]
    assert not missing, (
        "these rows claim a limit with no test behind them, so nothing can "
        "catch the code drifting from the words: %s" % missing)


def test_every_named_test_exists():
    named = set()
    for row in known_limit_rows():
        named |= set(re.findall(r"tests/test_documented_day_claims\.py::"
                                r"(test_\w+)", row))
    src = open(os.path.abspath(__file__), encoding="utf-8").read()
    for name in sorted(named):
        assert ("def %s(" % name) in src, (
            "a row names %s and this file does not define it" % name)


def day_claims() -> list[tuple[str, str]]:
    """The sentences the doc says the path handles, and what it does."""
    text = open(DOC, encoding="utf-8").read()
    m = re.search(r"(?ms)<!--\s*day-claims(.*?)-->", text)
    if not m:
        return []
    out = []
    for line in m.group(1).splitlines():
        line = line.strip()
        if not line or "->" not in line:
            continue
        said, want = line.rsplit("->", 1)
        out.append((said.strip().strip('"'), want.strip()))
    return out


def _send(tmp_path, texts):
    app, srv = make_app(str(tmp_path),
                        {"front": [{"content": "MODEL ANSWER"}] * 20,
                         "memory": [{"content": "NOTHING"}] * 8,
                         "quick": [{"content": "ok"}] * 6})

    async def go():
        for i, t in enumerate(texts, 1):
            await app.handle({"text": t, "message_id": i, "chat_id": 555})
            await asyncio.sleep(0.2)
    run(go())
    rows = [(r["text"], r["status"]) for r in app.store.db.execute(
        "SELECT text, status FROM memory ORDER BY id")]
    srv.stop()
    return rows


def test_every_sentence_in_the_doc_behaves_as_the_doc_says(tmp_path):
    """The rows are executed, not read: a sentence whose outcome changed goes
    red here, which is how the wrong row about "not sure but" would have been
    caught the day it was written."""
    claims = day_claims()
    assert claims, "the day-claims block is gone"
    for i, (said, want) in enumerate(claims):
        sub = tmp_path / ("claim%d" % i)      # one app per sentence
        sub.mkdir()
        rows = _send(sub, [said])
        if want == "none":
            assert rows == [], "%r was expected to store nothing, got %s" % (
                said, rows)
            continue
        assert len(rows) == 1, "%r stored %s" % (said, rows)
        assert rows[0][1] == want, "%r stored %s, doc says %s" % (
            said, rows[0][1], want)


def test_a_hedge_and_its_confirmation_in_one_message_stays_tentative(tmp_path):
    """Row 1: the hedge is read from the message, not from its clause."""
    rows = _send(tmp_path, ["maybe the shoot is on friday, actually the shoot "
                            "is on friday"])
    assert len(rows) == 1, rows
    assert rows[0][1] == "tentative", rows


def test_saying_it_again_without_the_hedge_confirms_the_row(tmp_path):
    """Row 1, second half: the ordinary path out of tentative."""
    rows = _send(tmp_path, ["maybe the dinner is on friday",
                            "the dinner is on friday"])
    live = [r for r in rows]
    assert live and live[-1][1] == "confirmed", live


def test_not_sure_but_is_stored_tentative_not_refused(tmp_path):
    """Row 2 as the code behaves, measured 12-16.

    The doc said this stores nothing. It stores a tentative row: the hedge
    branch strips "not sure but" as a cue before the subject guard reads the
    word "not".
    """
    rows = _send(tmp_path, ["not sure but the shoot is on friday"])
    assert len(rows) == 1, rows
    assert rows[0][1] == "tentative", rows
    assert "not sure" not in rows[0][0].lower(), rows[0][0]


def test_a_bare_not_sure_stores_nothing(tmp_path):
    """Row 2, the ruling it rests on: absence of information, not a maybe."""
    rows = _send(tmp_path, ["not sure the shoot is on friday"])
    assert rows == [], rows


def test_a_negated_day_statement_stores_nothing(tmp_path):
    """The words that make the sentence say the opposite of the row."""
    rows = _send(tmp_path, ["the shoot is not on friday"])
    assert rows == [], rows
