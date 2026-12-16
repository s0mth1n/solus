"""A sentence may claim only what the code measured.

On his box the installer printed "the shell is unusable until this is
fixed. Nothing else about this box is wrong." while the shell worked fine.
The first sentence was a check; the second was a verdict on the whole box
that the installer had not earned - it had tested one thing (main 12-16).

This is the same defect as a stall notice about a condition that had
already ended: a sentence asserting more than the code knows. The pins here
hold the two places a person reads as a summary.
"""

from pathlib import Path

from solus import boxreport

ROOT = Path(boxreport.__file__).resolve().parents[2]


def test_the_installer_does_not_claim_the_rest_of_the_box_is_well():
    src = (ROOT / "deploy" / "install.sh").read_text(encoding="utf-8")
    assert "Nothing else about this box is wrong" not in src
    # and it says what it does know: the one thing it could not prove
    assert "This is the one thing the install could not prove" in src


def test_the_box_report_names_its_scope():
    r = {"version": "1.2.3", "ok": True, "sections": [
        {"name": "disk", "ok": True, "line": "disk 40% used"}]}
    text = boxreport.render(r)
    assert "all fine" not in text, text
    assert "every check below is ok" in text, text
    bad = {"version": "1.2.3", "ok": False, "sections": [
        {"name": "disk", "ok": False, "line": "disk 99% used"}]}
    assert "something is wrong" in boxreport.render(bad)
