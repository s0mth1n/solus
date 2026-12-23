"""A skill run leaves a row that survives: which skill, when, and why.

The curator already counts uses in a JSON file beside the skills, but a
rewrite of that file loses the count and nothing else can query it. The row in
the store is the durable record, and it is what the usage view reads.
"""
import asyncio
import os

from stick import tools
from test_core import make_app

SKILL = ("---\nname: pdf-fill\ndescription: Fill a PDF form step by step\n"
         "tags: [docs]\n---\n1. open the form\n2. fill the fields\n")


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok."}]})
    d = os.path.join(str(tmp_path), "skills", "learned")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "pdf-fill.md"), "w", encoding="utf-8") as f:
        f.write(SKILL)
    return app, srv


def _read(app, name="pdf-fill"):
    ctx = tools.ToolContext(app.cfg, app.store)

    async def go():
        return await tools.run_tool("skill_read", {"name": name}, ctx, app)
    return asyncio.run(asyncio.wait_for(go(), 30))


def test_a_skill_run_writes_a_row_and_the_row_is_readable(tmp_path):
    app, srv = _app(tmp_path)
    try:
        body = _read(app)
        assert "open the form" in body            # the skill was really read
        rows = app.store.skill_usage_rows()
        assert len(rows) == 1
        assert rows[0]["name"] == "pdf-fill"
        assert rows[0]["source"] == "read"
        assert rows[0]["ts"] > 0
        assert app.store.skill_usage_rows("pdf-fill")[0]["id"] == rows[0]["id"]
        assert app.store.skill_usage_rows("nothing-else") == []
    finally:
        srv.stop()


def test_the_summary_counts_each_skill_once_per_use(tmp_path):
    app, srv = _app(tmp_path)
    try:
        _read(app)
        _read(app)
        app.store.skill_used("csv-tidy", "read")
        summary = {r["name"]: r for r in app.store.skill_usage_summary()}
        assert summary["pdf-fill"]["uses"] == 2
        assert summary["csv-tidy"]["uses"] == 1
        assert summary["csv-tidy"]["last_used"] >= summary["pdf-fill"]["last_used"]
        assert app.store.skill_usage_summary()[0]["name"] == "pdf-fill"
    finally:
        srv.stop()


def test_a_skill_that_is_not_there_writes_nothing(tmp_path):
    app, srv = _app(tmp_path)
    try:
        got = _read(app, "no-such-skill")
        assert "no such skill" in got
        assert app.store.skill_usage_rows() == []
    finally:
        srv.stop()


def test_an_empty_name_never_becomes_a_row(tmp_path):
    app, srv = _app(tmp_path)
    try:
        assert app.store.skill_used("") == 0
        assert app.store.skill_used("   ") == 0
        assert app.store.skill_usage_rows() == []
    finally:
        srv.stop()
