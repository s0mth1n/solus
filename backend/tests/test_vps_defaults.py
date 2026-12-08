"""Chat-bot-only defaults (owner 12-09): no app API, no phone control."""
from solus.config import Config


def test_app_api_and_phone_are_off_by_default():
    c = Config(telegram_token_env="TG", allowed_users=[1], providers=[])
    assert c.app_api is False
    assert c.phone_enabled is False


def test_worker_cap_queues_extra_workers(tmp_path):
    import asyncio
    from tests.test_fixes import make_app, run
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    app.cfg.max_workers = 2
    live, peak = [0], [0]

    async def fake(self_task_id, *a, **k):
        live[0] += 1
        peak[0] = max(peak[0], live[0])
        await asyncio.sleep(0.2)
        live[0] -= 1
    app._worker_run_inner = fake

    async def go():
        await asyncio.gather(*[app._worker_run(i, "t", "b") for i in range(5)])
    run(asyncio.wait_for(go(), timeout=10))
    assert peak[0] == 2
    srv.stop()
