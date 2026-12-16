"""What he is told about a split file matches what happened.

Every failure of _split_for_channel came back as [] and the caller said "would
need more than 8 parts" - for a 51 MB file that needs two, and for a box with
nowhere to write them. The sentence named a cause the code never checked.
"""
import os

from test_file_delivery import NameTG, _unit_app, run


def _big(tmp_path, name, size):
    p = os.path.join(str(tmp_path), name)
    with open(p, "wb") as f:
        f.truncate(size)                 # sparse: the size is what matters
    return p


def test_a_file_that_needs_two_parts_says_nothing_about_eight(tmp_path):
    a, sent = _unit_app()                # no cfg: nowhere to put a part
    a.tg = NameTG()
    p = _big(tmp_path, "big.bin", 51 * 1024 * 1024)
    run(a._deliver_files([p], None))
    text = " ".join(sent)
    assert "more than 8 parts" not in text, text
    assert "nowhere on the box to put them" in text, text


def test_a_file_that_really_needs_too_many_parts_says_so(tmp_path):
    a, sent = _unit_app()
    a.tg = NameTG()
    p = _big(tmp_path, "huge.bin", 600 * 1024 * 1024)   # 13 parts
    run(a._deliver_files([p], None))
    text = " ".join(sent)
    assert "more than 8 parts" in text, text


def test_a_file_that_fits_is_never_talked_about_as_parts(tmp_path):
    a, sent = _unit_app()
    a.tg = tg = NameTG()
    p = tmp_path / "small.pdf"
    p.write_bytes(b"%PDF-1.4 tiny")
    run(a._deliver_files([str(p)], None))
    assert tg.docs and not sent, sent
