"""Every ranked mechanism find has a structured, evidence-backed status."""

import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
TABLE_HEADING = "| Rank | Find | Source (bot, file) |"
STATUS_VALUES = ("Built:", "Not built:", "Skipped:")


def _cells(line):
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", line.strip())[1:-1]]


def test_every_ranked_mechanism_find_has_a_status_and_evidence():
    lines = (ROOT / "docs" / "COMPARISON.md").read_text(encoding="utf-8").splitlines()
    header_index = next(i for i, line in enumerate(lines)
                        if line.startswith(TABLE_HEADING))
    headers = _cells(lines[header_index])
    assert headers[-1] == "Status", headers

    rows = []
    for line in lines[header_index + 1:]:
        if not line.startswith("|"):
            if rows:
                break
            continue
        if re.match(r"^\|\s*-", line):
            continue
        cells = _cells(line)
        if not cells or not cells[0].isdigit():
            continue
        assert len(cells) == len(headers), (cells[0], len(cells), headers)
        rows.append(cells)

    assert [int(row[0]) for row in rows] == list(range(1, 42))
    for row in rows:
        status = row[-1]
        assert status.startswith(STATUS_VALUES), (row[0], status)
        if status.startswith("Built:"):
            assert "code=" in status and "test=" in status, (row[0], status)
        else:
            assert status[len(status.split(":", 1)[0]) + 1:].strip(), (row[0], status)
