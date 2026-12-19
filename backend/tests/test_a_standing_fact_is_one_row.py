"""A standing fact about him - where he works, lives or studies - is one row.

Two pins, one on each side of the same cue (agent._STANDING_SELF):

- REG-612 (12-11): with the extractor answering NOTHING, his own sentence is
  the row. "i work at zepto as a backend engineer" had no path in once the
  floor asked for a when, an amount, a relationship or a place, and the cue
  exists for that door (the self-fallback).
- The same day the cue also reached the floor that runs BESIDE the extractor,
  so a job the extractor had already worded was stored a second time in his
  words; when he moved, the supersede retired one row and recall kept the old
  employer (test_fact_dedupe.py::test_write_time_supersede_replaces_old_job).

And the guards: a third party's job and a mood are still the extractor's call.
"""
from test_core import make_app, run


def _live(app):
    return [r["text"] for r in app.store.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL").fetchall()]


def _after(tmp_path, extract, *msgs):
    app, srv = make_app(tmp_path, {"front": []})

    async def call(text, one_thought=False):
        return {"content": extract(text)}

    app._auto_remember_call = call
    for i, m in enumerate(msgs, 1):
        run(app._auto_remember(m, i))
    srv.stop()
    return _live(app)


def test_with_nothing_extracted_where_he_lives_and_studies_is_kept(tmp_path):
    rows = _after(tmp_path, lambda t: "NOTHING",
                  "i live in pune with two flatmates",
                  "i study at the army institute of technology")
    assert "i live in pune with two flatmates" in rows, rows
    assert "i study at the army institute of technology" in rows, rows


def test_a_job_the_extractor_worded_is_not_stored_again_in_his_words(
        tmp_path):
    rows = _after(tmp_path, lambda t: "fact: works at Fleetline",
                  "I work at Fleetline as a designer")
    assert rows == ["works at Fleetline"], rows


def test_someone_elses_job_is_still_the_extractors_call(tmp_path):
    assert _after(tmp_path, lambda t: "NOTHING",
                  "sam works at zepto as a backend engineer") == []


def test_a_mood_is_still_not_a_fact(tmp_path):
    assert _after(tmp_path, lambda t: "NOTHING", "i'm heading out now",
                  "i feel great about it") == []
