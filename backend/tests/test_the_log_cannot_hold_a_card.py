"""A card number must not reach log.jsonl, whatever field carries it (main 12-16).

Acceptance found it on his live box: log.jsonl held
{"event": "stated_not_stored", "missing": "4111,1111"} - two four-digit groups
of a card number he typed. The store redacted correctly, the inbound row read
"save my card [redacted]", and zero rows across the tables held the digits. The
log file was the one place the secret survived.

Two things had to change, and both are held here:

  * the event whose whole job is to say "I did not store this" must not write
    the value down. It says how many went missing, never which; his own message
    row already says what he wrote.
  * the log writer applies one boundary to the whole line, so a card is hidden
    in any field and any type - a string, a field named something else, a dict,
    a list, an int - rather than in the one field anyone remembered.

The file already written is scrubbed by the same boundary, and a clean file is
not rewritten.

What this does not hold: the systemd journal (root-only, kept deliberately; see
the report), and a card split across two separate trace fields ("4111" in one,
"1111" in another), which is not a shape anything in the app produces.
"""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from test_fixes import make_app  # noqa: E402
from stick import redact  # noqa: E402
from stick.store import Store, gap_fields, gap_note  # noqa: E402

# his own shape: the first two groups of the card, as the gap check listed them
HIS = "4111,1111"

FORMS = [
    HIS,
    "4111 1111",
    "4111-1111",
    "4111 1111 1111 1111",
    "4111-1111-1111-1111",
    "4111,1111,1111,1111",
    "4111111111111111",
    "3782 822463 10005",
    "378282246310005",
]


def _app(tmp_path):
    return make_app(tmp_path, {"front": [], "quick": []})


def _log(app):
    with open(app._log_path, encoding="utf-8") as f:
        return f.read()


def _groups(form):
    """The card's own four-digit groups, and never a shorter tail.

    A 15-digit number leaves a three-digit remainder, and three digits are
    not a card: "005" is in any timestamp that happens to end in one. Two CI
    runs failed on exactly that - 50579363364 matched 1797741298.740005 and
    50581871824 matched 1797743005.2066064 - with the card itself already
    "[redacted]" in the line. The assertion is about what identifies the
    number, so it is made on the four-digit groups."""
    digits = "".join(ch for ch in form if ch.isdigit())
    groups = [digits[i:i + 4] for i in range(0, len(digits), 4)]
    return [g for g in groups if len(g) == 4]


def test_the_gap_event_says_how_many_and_never_which():
    """The live line carried the values. A count says the drop happened and
    nothing else; the audit row says the same, for the same reason."""
    gap = {"missing": [HIS, "6pm"]}
    assert gap_fields(gap) == {"missing_count": 2}
    assert "4111" not in json.dumps(gap_fields(gap))
    assert gap_note(gap) == "missing=2"
    assert "4111" not in gap_note(gap)


def test_the_turn_that_reports_a_gap_never_passes_the_values():
    """The helpers above are only worth what the call site does with them.

    The gap is reported in two places - the trace call and the audit row - and
    either one passing gap["missing"] puts the values back in the log and the
    audit table. This holds the call site itself: the event splats the fields
    helper, and the audit row is built by the note helper."""
    import ast
    path = os.path.join(os.path.dirname(__file__), "..", "stick", "agent.py")
    with open(path, encoding="utf-8") as f:
        src = f.read()
    seen = 0
    for node in ast.walk(ast.parse(src)):
        if not isinstance(node, ast.Call):
            continue
        name = getattr(node.func, "attr", "")
        consts = [a.value for a in node.args if isinstance(a, ast.Constant)]
        if name == "trace" and consts[:1] == ["stated_not_stated"]:
            continue
        if name == "trace" and consts[:1] == ["stated_not_stored"]:
            seen += 1
            assert any(kw.arg is None for kw in node.keywords), (
                "the gap event names its fields instead of using gap_fields")
        if name == "audit_add" and "stated_not_stored" in consts:
            seen += 1
            seg = ast.get_source_segment(src, node) or ""
            assert "gap_note" in seg, (
                "the audit row is built from the values, not the count")
            assert not any(isinstance(n, ast.Subscript) for n in ast.walk(node)), (
                "the audit row indexes the gap instead of counting it")
    assert seen == 2, f"expected the two gap writers, found {seen}"


def test_his_own_shape_does_not_reach_the_log(tmp_path):
    """The exact line acceptance found, and the field it arrived in."""
    app, srv = _app(tmp_path)
    try:
        app.trace("stated_not_stored", **gap_fields({"missing": [HIS]}))
        app.trace("stated_not_stored", missing=HIS)
        body = _log(app)
        assert "stated_not_stored" in body, "the event stopped being written"
        assert "4111" not in body
    finally:
        srv.stop()


@pytest.mark.parametrize("form", FORMS)
def test_no_card_form_reaches_the_log(tmp_path, form):
    """Two four-digit groups, the grouped forms, and the full numbers."""
    app, srv = _app(tmp_path)
    try:
        app.trace("probe", missing=form)
        # THE LINE THAT CARRIED IT, NOT THE WHOLE FILE (12-20): the other
        # lines are the boot's own and cannot hold the number, and their
        # timestamps do - a 4-digit group turned up inside "1797745131.5841112"
        # in run 50585791255's window, which is the clock, not the card.
        body = "\n".join(ln for ln in _log(app).splitlines()
                         if '"event": "probe"' in ln)
        assert body, "the probe line stopped being written"
        for group in _groups(form):
            assert group not in body, f"{group} survived from {form!r}"
    finally:
        srv.stop()


def test_the_card_is_hidden_whatever_field_or_type_carries_it(tmp_path):
    """Not the field anyone remembered: every value of the line."""
    app, srv = _app(tmp_path)
    try:
        app.trace("probe", note=HIS, payload={"inner": HIS},
                  rows=[HIS], pair=(HIS,), number=4111111111111111)
        body = _log(app)
        assert "4111" not in body
        assert "[redacted]" in body
    finally:
        srv.stop()


def test_the_stores_own_writer_hides_it_too(tmp_path):
    """The store writes the same file before the agent exists, and its writer
    had no boundary at all."""
    st = Store(str(tmp_path))
    st._log_line("stated_not_stored", missing=HIS)
    with open(os.path.join(st.data_dir, "log.jsonl"), encoding="utf-8") as f:
        body = f.read()
    assert "4111" not in body
    assert "stated_not_stored" in body


def test_a_gate_code_a_time_and_a_year_pair_still_read(tmp_path):
    """The boundary is for cards. A four-digit gate code is a fact about a
    place, a time is a time, and 2024,2025 is a year pair, not a card."""
    app, srv = _app(tmp_path)
    try:
        app.trace("probe", when="mom lands 6pm sunday", gate="4829",
                  years="2024,2025")
        body = _log(app)
        assert "6pm sunday" in body
        assert "4829" in body
        assert "2024,2025" in body
    finally:
        srv.stop()


def test_a_log_already_written_is_scrubbed_where_it_sits(tmp_path):
    """A fix only changes what is written next. The line on disk is rewritten
    in place, atomically, and every other line keeps its exact bytes."""
    path = tmp_path / "log.jsonl"
    good = json.dumps({"ts": 1.0, "event": "boot"})
    bad = json.dumps({"ts": 2.0, "event": "stated_not_stored", "missing": HIS})
    path.write_text(good + "\n" + bad + "\n")
    assert redact.scrub_log_file(str(path)) == 1
    text = path.read_text()
    assert "4111" not in text
    lines = text.splitlines()
    assert len(lines) == 2, "a scrub is not allowed to drop a line"
    assert lines[0] == good
    assert json.loads(lines[1])["event"] == "stated_not_stored"


def test_a_clean_log_is_not_rewritten(tmp_path):
    path = tmp_path / "log.jsonl"
    body = json.dumps({"ts": 1.0, "event": "boot"}) + "\n"
    path.write_text(body)
    before = path.stat().st_mtime_ns
    assert redact.scrub_log_file(str(path)) == 0
    assert path.read_text() == body
    assert path.stat().st_mtime_ns == before


def test_a_boot_scrubs_the_log_and_its_rotation(tmp_path):
    """The rotation holds the same lines under another name, and the app's
    rotation renames rather than deletes, so a scrub that skipped it would
    leave the copy on the box."""
    (tmp_path / "log.jsonl").write_text(
        json.dumps({"event": "stated_not_stored", "missing": HIS}) + "\n")
    (tmp_path / "log.jsonl.1").write_text(
        json.dumps({"event": "stated_not_stored", "missing": HIS}) + "\n")
    app, srv = _app(tmp_path)
    try:
        for name in ("log.jsonl", "log.jsonl.1"):
            with open(tmp_path / name, encoding="utf-8") as f:
                assert "4111" not in f.read(), name
    finally:
        srv.stop()


# ---- one card rule for both types (main 12-17) ----
# The gate's catch: the string side hid any 13-19 digit run while the int side
# asked Luhn, so the same number was hidden as "4111111111111111" and kept as
# 4111111111111111, and a reader of the log could not tell why. Every number
# below is checked both ways, and against the wide boundary the store uses.
CARD_RULE = {
    "4111111111111111": True,      # 16 digits, Luhn
    "378282246310005": True,       # amex, 15, Luhn
    "5500005555555559": True,      # 16, Luhn
    "1234567890123": False,        # 13, checksum fails: an id
    "1234567890123456": False,     # 16, checksum fails
    "4111111111111112": False,     # 16, one digit off a card
    "1796944879798": False,        # a millisecond epoch
    "123456789012345678": False,   # 18, checksum fails
}


@pytest.mark.parametrize("digits,is_card", sorted(CARD_RULE.items()))
def test_a_string_and_an_int_obey_the_same_card_rule(digits, is_card):
    """The same number, the same answer, whichever type carries it."""
    as_str = redact.log_text(digits)
    as_int, _ = redact.scrub_log_obj(int(digits))
    assert ("[redacted]" in as_str) is is_card, as_str
    assert (as_int == "[redacted]") is is_card, as_int
    wide = redact.redact(digits)
    assert ("[redacted]" in wide) is is_card, wide


@pytest.mark.parametrize("form", [
    "4111 1111 1111 1111",
    "4111-1111-1111-1111",
    "4111,1111,1111,1111",
    "3782 822463 10005",
])
def test_a_grouped_card_is_judged_by_its_digits_not_its_separators(form):
    """Separators are the only difference; the checksum sees the digits."""
    assert "[redacted]" in redact.log_text(form), form


def test_a_card_fragment_is_hidden_and_the_same_short_int_is_not():
    """The one asymmetry left, and it is deliberate. A split card
    ("4111,1111") is too short to carry a checksum, so the shape hides it - his
    own line held exactly that fragment. The same digits as an int are a gate
    code or an order number, and a gate code is a fact about a place, not a
    credential, so the int stays readable."""
    assert "[redacted]" in redact.log_text(HIS)
    assert redact.scrub_log_obj(41111111) == (41111111, 0)
