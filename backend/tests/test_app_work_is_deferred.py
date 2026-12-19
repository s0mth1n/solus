"""The Android app stays in scope but waits until the rest is built."""

from pathlib import Path


def test_app_work_is_last_and_the_owner_kept_it_in_scope():
    backlog = (
        Path(__file__).resolve().parents[2] / "docs" / "BACKLOG.md"
    ).read_text()
    marker = "## App (after everything else)"
    assert marker in backlog
    deferred = backlog.split(marker, 1)[1]

    assert "The app is in scope" in deferred
    assert (
        "Keep the app but at the last priority after all is implemented then "
        "work on it should be done."
    ) in deferred
    assert "until every other backlog and VISION item is built" in deferred

    rows = [line for line in deferred.splitlines() if line.startswith("- ")]
    assert len(rows) == 3
    for issue in ("#79", "#87", "#88"):
        assert sum(issue in row for row in rows) == 1

    # The app section must be the final ranked block, not an interleaved one.
    assert "\n## " not in deferred
