"""Three facts that were answered from the model's head, and are now code.

Row 62 of docs/COMPARISON.md is tool count and breadth, and the row was
rewritten on 12-16 because the gap it described had already been built. What
was left was breadth in areas nothing had built: the weather, a conversion,
and date arithmetic - the last one being where "next Monday" came out wrong
(row 10), because a model estimating a weekday is a model guessing.

What is pinned here:
- each new name is offered in the chat turn, sits in its own toolset group,
  and has a handler run_tool can reach, so the count is a count of tools and
  not of schemas;
- the arithmetic and the unit table are exact, and an unknown unit is a
  refusal that lists what would have worked rather than a guess;
- a forecast or a rate that cannot be read says so, and never answers from
  memory;
- no test opens a socket: the two fetchers are replaced.
"""

import asyncio
import json

import re

import pytest

from solus import tools as T
from solus import world

NEW = ("weather", "convert", "date_math")
# maps lives in the world group too and has its own file (tests/test_maps_tool.py);
# it is not in NEW because its fetcher is stubbed differently.


class _Resp:
    """The little of an httpx response the handlers touch."""

    def __init__(self, payload, status=200):
        self.status_code = status
        self.text = payload if isinstance(payload, str) else json.dumps(payload)


# ---------- offered, grouped, reachable ----------

@pytest.mark.parametrize("name", NEW)
def test_new_tools_are_offered_grouped_and_handled(name):
    offered = {t["function"]["name"] for t in T.FRONT_TOOLS}
    assert name in offered, "%s is not offered in a chat turn" % name
    assert name in T.TOOLSETS.get("world", set()), \
        "%s is not in a toolset group, so a pin cannot carry it" % name
    assert name in T._IMPLS, "%s has no handler in _IMPLS" % name
    assert T._REQUIRED.get(name) is not None


def test_the_world_group_is_only_these():
    """Four since 12-17: maps joined weather, convert and date_math."""
    assert sorted(T.TOOLSETS["world"]) == ["convert", "date_math", "maps",
                                           "weather"]


# ---------- dates ----------

def test_weekday_of_a_date_and_how_far_off_it_is():
    today = world._dt.date(2026, 12, 17)
    assert world.date_math("weekday", "2027-02-03", today=today) == \
        "2027-02-03 is a Wednesday (in 48 days)."
    assert world.date_math("weekday", "2026-12-17", today=today).endswith(
        "(today).")
    assert world.date_math("weekday", "2026-12-18", today=today).endswith(
        "(tomorrow).")


def test_days_between_two_dates():
    assert world.date_math("between", "2026-12-17", "2027-02-03") == \
        "2026-12-17 to 2027-02-03 is 48 days."
    assert world.date_math("between", "2027-01-01", "2027-01-02") == \
        "2027-01-01 to 2027-01-02 is 1 day."
    assert world.date_math("between", "2027-01-01", "2027-01-01") == \
        "2027-01-01 and 2027-01-01 are the same day."


def test_add_days_crosses_a_month_end():
    out = world.date_math("add", "2026-12-31", days=1)
    assert out == "2026-12-31 plus 1 days is 2027-01-01, a Friday."


def test_an_unreadable_date_is_an_error_that_teaches_the_shape():
    out = world.date_math("weekday", "next tuesday")
    assert out.startswith("error:")
    assert "2027-02-03" in out


def test_an_unknown_operation_names_the_ones_that_work():
    out = world.date_math("guess", "2027-02-03")
    assert out.startswith("error:")
    assert "weekday" in out and "between" in out and "add" in out


# ---------- conversion ----------

def test_units_convert_exactly():
    assert world.convert(12, "km", "mi") == "12 km is 7.4565 mi"
    assert world.convert(1, "mi", "km") == "1 mi is 1.6093 km"
    assert world.convert(1, "kg", "lb") == "1 kg is 2.2046 lb"
    assert world.convert(1, "GB", "MB") == "1 gb is 1000 mb"


def test_temperature_uses_an_offset_not_a_factor():
    assert world.convert(30, "C", "F") == "30 C is 86 F"
    assert world.convert(212, "F", "C") == "212 F is 100 C"
    assert world.convert(0, "C", "K") == "0 C is 273.15 K"


def test_an_unknown_unit_refuses_and_lists_what_works():
    out = world.convert(2, "furlong", "mi")
    assert out.startswith("error:")
    assert "I do not know furlong" in out
    assert "length" in out and "currency" in out


def test_currency_never_uses_a_rate_this_module_invented():
    # convert() has no rate, so a currency pair cannot come out of it: the
    # handler fetches and calls convert_with_rate instead.
    out = world.convert(20, "usd", "inr")
    assert out.startswith("error:")


def test_currency_with_a_fetched_rate_says_when_it_was_published():
    out = world.convert_with_rate(20, "USD", "INR", 88.5,
                                  "Sun, 14 Dec 2026 00:02:31 +0000")
    assert out.startswith("20 USD is 1770 INR")
    assert "published Sun, 14 Dec 2026" in out


# ---------- weather wording ----------

def test_weather_line_reads_current_and_daily():
    payload = {
        "current": {"temperature_2m": 24.4, "apparent_temperature": 26.1,
                    "weather_code": 3, "wind_speed_10m": 8.2},
        "daily": {"time": ["2026-12-17", "2026-12-18"],
                  "weather_code": [3, 61],
                  "temperature_2m_max": [29.2, 27.0],
                  "temperature_2m_min": [18.1, 17.4],
                  "precipitation_probability_max": [10, 80]},
    }
    out = world.weather_line("Pune (MH, IN)", payload, days=2)
    assert out.startswith("now in Pune (MH, IN): 24.4C, feels 26.1C, "
                          "overcast, wind 8.2 km/h")
    assert "today 18.1 to 29.2C, overcast, rain 10%" in out
    assert "Friday 17.4 to 27C, light rain, rain 80%" in out


def test_an_empty_forecast_is_an_error_not_an_empty_answer():
    out = world.weather_line("Pune", {})
    assert out.startswith("error:")
    assert "Nothing was read" in out


def test_an_unlisted_weather_code_says_so():
    assert world.weather_words(1234) == "an unlisted condition (1234)"


# ---------- the handlers, through run_tool ----------

def _ctx(tmp_path):
    from test_core import make_app
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    return app, srv, T.ToolContext(app.cfg, app.store)


def test_weather_without_a_place_refuses_instead_of_guessing(tmp_path):
    app, srv, ctx = _ctx(tmp_path)

    async def go():
        out = await T.run_tool("weather", {}, ctx, app)
        assert out.startswith("error:")
        assert "which place" in out
        assert "do not guess where you are" in out

    try:
        asyncio.run(go())
    finally:
        srv.stop()


def test_weather_fetches_the_place_then_the_forecast(tmp_path, monkeypatch):
    app, srv, ctx = _ctx(tmp_path)
    seen = []

    async def fake_get(url, timeout=15):
        seen.append(url)
        if "geocoding" in url:
            return _Resp({"results": [{"name": "Pune", "admin1": "MH",
                                       "country_code": "IN",
                                       "latitude": 18.52,
                                       "longitude": 73.85}]})
        return _Resp({"current": {"temperature_2m": 24, "weather_code": 0},
                      "daily": {"time": ["2026-12-17"], "weather_code": [0],
                                "temperature_2m_max": [29],
                                "temperature_2m_min": [18],
                                "precipitation_probability_max": [0]}})

    monkeypatch.setattr(T, "_get_with_retry", fake_get)

    async def go():
        return await T.run_tool("weather", {"place": "Pune"}, ctx, app)

    try:
        out = asyncio.run(go())
    finally:
        srv.stop()
    # THE TOOL'S LINE IS WRAPPED AS THE SERVICE'S DATA (12-17): the label
    # inside it is the geocoder's own field, so a place name carrying a
    # sentence came through verbatim. weather_line itself is unchanged, which
    # is why the direct call above still starts with "now in".
    assert re.match(r'<untrusted\b[^>]*source="weather for Pune"', out), out
    assert "now in Pune (MH, IN)" in out
    assert len(seen) == 2 and "geocoding" in seen[0] and "forecast" in seen[1]


def test_a_weather_service_that_cannot_be_reached_says_nothing_was_read(
        tmp_path, monkeypatch):
    app, srv, ctx = _ctx(tmp_path)

    async def fake_get(url, timeout=15):
        raise OSError("connection refused")

    monkeypatch.setattr(T, "_get_with_retry", fake_get)

    async def go():
        return await T.run_tool("weather", {"lat": 18.5, "lon": 73.8}, ctx, app)

    try:
        out = asyncio.run(go())
    finally:
        srv.stop()
    assert out.startswith("error:")
    assert "Nothing was read" in out


def test_convert_currency_through_the_tool(tmp_path, monkeypatch):
    app, srv, ctx = _ctx(tmp_path)

    async def fake_get(url, timeout=15):
        assert url.endswith("/USD")
        return _Resp({"result": "success",
                      "time_last_update_utc": "Sun, 14 Dec 2026 00:02:31 +0000",
                      "rates": {"INR": 88.5}})

    monkeypatch.setattr(T, "_get_with_retry", fake_get)

    async def go():
        return await T.run_tool("convert", {"value": 20, "from": "usd",
                                            "to": "inr"}, ctx, app)

    try:
        out = asyncio.run(go())
    finally:
        srv.stop()
    assert out.startswith("20 USD is 1770 INR")
    assert "published Sun, 14 Dec 2026" in out


def test_convert_units_needs_no_network(tmp_path, monkeypatch):
    app, srv, ctx = _ctx(tmp_path)

    async def boom(url, timeout=15):
        raise AssertionError("a unit conversion must not fetch anything")

    monkeypatch.setattr(T, "_get_with_retry", boom)

    async def go():
        return await T.run_tool("convert", {"value": 12, "from": "km",
                                            "to": "mi"}, ctx, app)

    try:
        out = asyncio.run(go())
    finally:
        srv.stop()
    assert out == "12 km is 7.4565 mi"


def test_date_math_through_the_tool(tmp_path):
    app, srv, ctx = _ctx(tmp_path)

    async def go():
        return await T.run_tool("date_math", {"op": "weekday",
                                              "date": "2027-02-03"}, ctx, app)

    try:
        out = asyncio.run(go())
    finally:
        srv.stop()
    assert "2027-02-03 is a Wednesday" in out
