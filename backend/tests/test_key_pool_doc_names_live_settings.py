"""Every setting docs/KEY-POOL.md names is one the code reads (#190).

The doc told him to set key_setaside_minutes, a Config field nothing read: he
could follow the doc exactly and change nothing. This holds the doc to the
code: a Config field named in it must be read somewhere in solus/ besides
config.py.
"""

import dataclasses
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from stick.config import Config  # noqa: E402

BACKEND = Path(__file__).resolve().parents[1]
DOC = BACKEND.parent / "docs" / "KEY-POOL.md"


def test_each_config_field_the_key_pool_doc_names_is_read():
    fields = {f.name for f in dataclasses.fields(Config)}
    named = set(re.findall(r"`([a-z][a-z0-9_]+)`", DOC.read_text("utf-8")))
    settings = sorted(named & fields)
    assert "key_setaside_after" in settings     # the doc still names one
    code = "\n".join(p.read_text("utf-8")
                     for p in (BACKEND / "stick").glob("*.py")
                     if p.name != "config.py")
    unread = [n for n in settings if not re.search(rf"\b{n}\b", code)]
    assert unread == [], f"KEY-POOL.md names settings nothing reads: {unread}"
