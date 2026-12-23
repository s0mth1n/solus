"""Milestone 5.7: GET /v1/settings lists what he can change, each as a limit
or a preference (VISION rule 49), with the value in force read from its real
home. Read only: a change still goes through his words or its own page."""
import asyncio
import json

from stick import appapi, settings
from test_appapi import req
from test_core import make_app


def _get(tmp_path, method="GET"):
    app, srv = make_app(tmp_path, {"front": []})
    api = appapi.register(app)

    async def go():
        await api.start()
        try:
            return await req(api, method, "/v1/settings", None,
                             token=api.token)
        finally:
            await api.stop()
    try:
        return app, asyncio.run(go())
    finally:
        srv.stop()


def test_every_setting_is_listed_with_its_kind_and_value(tmp_path):
    app, (status, raw) = _get(tmp_path)
    assert status == 200, raw
    rows = json.loads(raw)["settings"]
    assert {r["key"] for r in rows} == set(settings.SPECS), rows
    assert all(r["kind"] in ("limit", "preference") for r in rows), rows
    quiet = next(r for r in rows if r["key"] == "quiet_hours")
    assert quiet["value"] == (f"{int(app.cfg.quiet_start):02d}:00 to "
                              f"{int(app.cfg.quiet_end):02d}:00"), quiet


def test_the_list_cannot_change_anything(tmp_path):
    _app, (status, _raw) = _get(tmp_path, method="POST")
    assert status == 405
