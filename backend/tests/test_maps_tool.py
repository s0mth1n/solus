"""Where a place is, and how far two places are, from keyless services (12-17).

Row 62 of docs/COMPARISON.md is tool count and breadth. What was left after the
12-16 rewrite was breadth in areas nothing had built, and this is one of them:
the agent could search the web for "how far is Pune from Mumbai" but had no
tool that answers it, and a distance invented by a model is a number he plans a
trip around.

Two services, both keyless: Nominatim turns a name into one point (a name that
matches several is answered with the point it picked, coordinates in brackets),
and OSRM gives the road route. The straight-line figure is computed here, so a
distance still answers when the router cannot be read - and the line says which
half is missing instead of filling it in.

What is pinned here:
- the tool is offered in a chat turn, sits in the world group, and has a
  handler, so the count counts a tool and not a schema;
- the arithmetic is exact (haversine, and the minutes-to-hours wording);
- a straight line is never presented as a road distance, and a missing route
  is said out loud;
- nothing guesses a place: no name is a question back;
- no test opens a socket: the fetcher is replaced.
"""

import asyncio
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))

from solus import tools as T  # noqa: E402
from solus import world  # noqa: E402


class _Resp:
    """The little of an httpx response the handler touches."""

    def __init__(self, payload, status=200):
        self.status_code = status
        self.text = payload if isinstance(payload, str) else json.dumps(payload)


PUNE = {"display_name": "Pune, Maharashtra, India", "lat": "18.5204",
        "lon": "73.8567"}
MUMBAI = {"display_name": "Mumbai, Maharashtra, India", "lat": "19.0760",
          "lon": "72.8777"}


def _ctx(tmp_path):
    from test_fixes import make_app
    app, srv = make_app(tmp_path, [])
    return app, srv, T.ToolContext(app.cfg, app.store)


def _fake_get(route=None, places=None, boom=None):
    """A fetcher that answers the two hosts without a socket."""
    seen = []

    async def fake(url, timeout=15, headers=None):
        seen.append(url)
        if boom and boom in url:
            raise OSError("network is down")
        if "nominatim" in url:
            asked = url.split("q=")[1].split("&")[0]
            table = places or {"Pune": PUNE, "Mumbai": MUMBAI}
            hit = table.get(asked.replace("+", " "))
            return _Resp([hit] if hit else [])
        if "osrm" in url:
            if route is None:
                return _Resp({"code": "NoRoute", "routes": []})
            return _Resp({"code": "Ok", "routes": [route]})
        return _Resp({}, status=404)

    return fake, seen


# ---------- offered, grouped, handled ----------

def test_the_maps_tool_is_offered_grouped_and_handled():
    offered = {t["function"]["name"] for t in T.FRONT_TOOLS}
    assert "maps" in offered
    assert "maps" in T.TOOLSETS.get("world", set())
    assert "maps" in T._IMPLS


# ---------- the arithmetic ----------

def test_the_straight_line_between_pune_and_mumbai():
    km = world.haversine_km(18.5204, 73.8567, 19.0760, 72.8777)
    assert round(km, 1) == 120.2


def test_a_road_distance_is_said_apart_from_the_straight_line():
    line = world.distance_line("Pune", "Mumbai", 120.15,
                              {"distance": 148600, "duration": 9600})
    assert "120.2 km as the crow flies" in line
    assert "148.6 km by road" in line
    assert "2 h 40 min" in line


def test_a_missing_route_is_said_out_loud_not_left_blank():
    line = world.distance_line("Pune", "Mumbai", 120.15, None)
    assert "as the crow flies" in line
    assert "could not be read" in line
    assert "by road" not in line


@pytest.mark.parametrize("secs,said", [
    (300, "5 min"),
    (3600, "1 h"),
    (5460, "1 h 31 min"),
    (9600, "2 h 40 min"),
    (200000, "2 d 7 h"),
])
def test_the_duration_wording(secs, said):
    assert world._duration(secs) == said


def test_a_full_geocoder_label_is_shortened_for_the_distance_line():
    """Measured live: the full labels made the sentence 240 characters."""
    full = ("Pune, Pune City Subdistrict, Pune, Maharashtra, 411001, India "
            "(18.5, 73.9)")
    assert world._short(full) == "Pune (18.5, 73.9)"
    assert world._short("Pune") == "Pune"


def test_a_place_label_carries_the_point_it_picked():
    assert world.place_label(PUNE, "pune") == \
        "Pune, Maharashtra, India (18.5, 73.9)"
    assert world.place_label({"display_name": "Nowhere"}, "x") == "Nowhere"


# ---------- the tool ----------

def test_geocode_answers_with_the_services_own_label(tmp_path, monkeypatch):
    app, srv, ctx = _ctx(tmp_path)
    fake, seen = _fake_get()
    monkeypatch.setattr(T, "_get_with_retry", fake)

    async def go():
        return await T.run_tool("maps", {"op": "geocode", "place": "Pune"},
                                ctx, app)

    try:
        out = asyncio.run(go())
    finally:
        srv.stop()
    assert "Pune, Maharashtra, India" in out
    assert len(seen) == 1 and "nominatim" in seen[0]
    # the label is the service's field, so it is wrapped as data
    assert out.startswith("<untrusted")


def test_a_distance_gives_both_figures(tmp_path, monkeypatch):
    app, srv, ctx = _ctx(tmp_path)
    fake, seen = _fake_get(route={"distance": 148600.0, "duration": 9600.0})
    monkeypatch.setattr(T, "_get_with_retry", fake)

    async def go():
        return await T.run_tool("maps", {"from": "Pune", "to": "Mumbai"},
                                ctx, app)

    try:
        out = asyncio.run(go())
    finally:
        srv.stop()
    assert "as the crow flies" in out
    assert "148.6 km by road" in out
    assert any("nominatim" in u for u in seen) and any("osrm" in u for u in seen)


def test_a_router_that_answers_with_no_route_still_gives_the_straight_line(
        tmp_path, monkeypatch):
    app, srv, ctx = _ctx(tmp_path)
    fake, _seen = _fake_get(route=None)
    monkeypatch.setattr(T, "_get_with_retry", fake)

    async def go():
        return await T.run_tool("maps", {"from": "Pune", "to": "Mumbai"},
                                ctx, app)

    try:
        out = asyncio.run(go())
    finally:
        srv.stop()
    assert "as the crow flies" in out
    assert "could not be read" in out


def test_a_place_that_cannot_be_found_says_nothing_was_read(tmp_path,
                                                            monkeypatch):
    app, srv, ctx = _ctx(tmp_path)
    fake, _seen = _fake_get()
    monkeypatch.setattr(T, "_get_with_retry", fake)

    async def go():
        return await T.run_tool("maps", {"op": "geocode", "place": "Nowhere"},
                                ctx, app)

    try:
        out = asyncio.run(go())
    finally:
        srv.stop()
    assert out.startswith("error:")
    assert "could not find a place" in out
    assert "Nothing was read" in out


def test_no_place_is_a_question_not_a_guess(tmp_path):
    app, srv, ctx = _ctx(tmp_path)

    async def go():
        return await T.run_tool("maps", {"op": "geocode"}, ctx, app)

    try:
        out = asyncio.run(go())
    finally:
        srv.stop()
    assert out.startswith("error:")
    assert "which place" in out


def test_a_network_that_is_down_is_a_line_not_a_crash(tmp_path, monkeypatch):
    app, srv, ctx = _ctx(tmp_path)
    fake, _seen = _fake_get(boom="nominatim")
    monkeypatch.setattr(T, "_get_with_retry", fake)

    async def go():
        return await T.run_tool("maps", {"op": "geocode", "place": "Pune"},
                                ctx, app)

    try:
        out = asyncio.run(go())
    finally:
        srv.stop()
    assert out.startswith("error:")
    assert "Nothing was read" in out
