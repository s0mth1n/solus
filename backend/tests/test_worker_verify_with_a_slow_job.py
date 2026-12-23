"""The worker-verify tests read what he was sent after the job ends, so a
slow job (a loaded runner) is still judged on its answer, not on the start
line that went out first."""
import asyncio

import test_worker_verify as wv
from test_core import make_app


def test_a_slow_job_is_judged_on_its_answer(tmp_path, monkeypatch):
    (tmp_path / "notes.txt").write_text("the lease runs to March\n")
    app, srv = make_app(tmp_path, wv._delegate_script([
        {"tool_calls": [("read_file", {"path": "notes.txt"})]},
        {"content": "I've saved the summary as lease.pdf."}]))
    from stick import tools
    real = tools.run_tool

    async def slow(name, *a, **k):
        if name == "read_file":
            await asyncio.sleep(6)  # the start line goes out meanwhile
        return await real(name, *a, **k)
    monkeypatch.setattr(tools, "run_tool", slow)
    try:
        texts = wv._front_door(app, "what does my lease say")
    finally:
        srv.stop()
    assert "lease.pdf" in " ".join(texts), texts
