"""S1/S3: a worker names exactly the access it lacks, the report says
what is missing, ready, the grant path and the alternative; a grant from
the owner resumes the task at once."""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from test_fixes import make_app, run  # noqa: E402
from solus.store import Store  # noqa: E402


def test_manifest_roundtrip(tmp_path):
    st = Store(str(tmp_path))
    st.access_missing(5, "login", "GitHub (srinivasr)",
                      scope="public_repo", why="submit the PR")
    st.access_missing(5, "key", "OpenRouter")
    man = st.access_manifest(5)
    assert [n["label"] for n in man["needs"]] == \
        ["GitHub (srinivasr)", "OpenRouter"]
    assert st.access_grant(5, "granted github")
    man = st.access_manifest(5)
    assert man["needs"][0]["status"] == "granted"
    assert man["needs"][1]["status"] == "missing"


def test_blocked_worker_reports_missing_access_and_resumes(tmp_path):
    script = {"front": [
                  {"tool_calls": [("delegate_task", {
                      "title": "push branch",
                      "brief": "push the branch and open a PR"})]},
                  {"content": "on it"}],
              "worker": [
                  {"tool_calls": [("need_access", {
                      "kind": "login", "label": "github",
                      "scope": "public_repo", "why": "push the branch"})]},
                  {"content": "I am stuck without the login.\n"
                              "STATUS: BLOCKED"},
                  {"content": "pushed, PR is up"}]}
    app, srv = make_app(tmp_path, script)

    async def go():
        d = asyncio.ensure_future(app._delivery_loop())
        try:
            await app.handle({"text": "push the branch and open a PR",
                              "message_id": 1})
            for _ in range(200):
                r = app.store.db.execute(
                    "SELECT status FROM tasks WHERE id=1").fetchone()
                if r and r["status"] in ("done", "failed", "blocked"):
                    break
                await asyncio.sleep(0.05)
            for _ in range(100):
                if any("Blocked: I need" in b
                       for k, b in app.tg.sent if k == "text"):
                    break
                await asyncio.sleep(0.05)
        finally:
            d.cancel()
        return app.store.db.execute(
            "SELECT status FROM tasks WHERE id=1").fetchone()["status"]
    status = run(asyncio.wait_for(go(), timeout=60))
    assert status == "blocked"
    texts = [b for k, b in app.tg.sent if k == "text"]
    assert any("Blocked: I need github" in t and "public_repo" in t
               and "granted github" in t and "Never paste" in t
               for t in texts), texts
    # S3: the grant resumes the whole task, announced
    run(asyncio.wait_for(
        app.handle({"text": "granted github", "message_id": 2}), 30))
    texts = [b for k, b in app.tg.sent if k == "text"]
    assert any(t.startswith("Resumed:") and "github" in t for t in texts), texts
    assert app.store.access_manifest(1)["needs"][0]["status"] == "granted"
    srv.stop()
