"""Row 42 past a single hash: noise that is not news, conditions judged by
rule, one part of a page, and an alert that says what changed (12-19).

Every fetch here is a fake (egress.guarded_get is replaced), so no socket is
opened and the page is whatever the test says it is. The clock is moved by
hand through `_check_watch(w, now=...)`.

What was measured on main before this change:
  - a page whose only change was "Last updated ... 14:05:11" and "1,234
    people are viewing this" fired "page content changed", every check
  - "tell me when it drops below 2000" went to the light model every check;
    with the model down it never fired at all, though the page said 1,999
  - a table without full stops was one "sentence", so the alert quoted the
    first 90 characters of the whole page instead of the row that moved
  - there was no way to ignore a line or watch only one part of a page
"""
import hashlib
import time

import pytest

from solus import egress
from solus.agent import _watch_diff
from test_core import make_app, run


class Resp:
    def __init__(self, text, status=200):
        self.text = text
        self.status_code = status
        self.headers = {}


class Page:
    """The one page every fetch in a test reads."""

    def __init__(self, text, status=200):
        self.text, self.status, self.fetches = text, status, 0

    async def get(self, url, **kw):
        self.fetches += 1
        return Resp(self.text, self.status)


@pytest.fixture
def page(monkeypatch):
    p = Page("")
    monkeypatch.setattr(egress, "guarded_get", p.get)
    return p


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": []})
    srv.stop()
    # NOT HIS NIGHT, AND NOT THE RUNNER'S EITHER (12-20). The condition tests
    # below assert that a watch fire was SENT, and a fire is an autonomous
    # line: inside his quiet hours (cfg default 23:00-07:00, Asia/Calcutta)
    # _autonomous_say holds it and the channel gets nothing, so this file was
    # green by day and red at night. Measured, not guessed: run 50651974739
    # passed these four in attempt 1 (tests 16:43-17:06Z) and red them in
    # attempt 2 (17:08-17:31Z, crossing 23:00 IST at 17:30:00Z), on a branch
    # whose only change is a list of test names. tests/test_fixes.py carries
    # the same guard for the same reason.
    app.cfg.quiet_start = app.cfg.quiet_end = 0

    async def no_model(*a, **k):
        app.model_calls = getattr(app, "model_calls", 0) + 1
        raise RuntimeError("the light model is down")
    app.llm.chat = no_model
    return app


def _arm(app, args):
    """The watch tool itself, as the front turn calls it."""
    from solus import tools
    ctx = type("Ctx", (), {"store": app.store})()
    return run(tools._watch_add(args, ctx, app))


def _check(app, now):
    w = app.store.watch_list()[0]
    run(app._check_watch(w, now=now))
    rows = app.store.watch_list()
    return rows[0] if rows else None


def _alerts(app):
    return [b for k, b in app.tg.sent if k == "text" and "Watch" in b]


SHOP = ("<html><body><h1>Blue kettle</h1>"
        "<p>Price: Rs. {price}</p>"
        "<p>Last updated: 19 Dec 2026 {clock}</p>"
        "<div>{viewers} people are viewing this</div>"
        "<p>Posted 5 minutes ago</p>"
        "<footer>(c) 2026 Kettles Ltd</footer></body></html>")


def _shop(price="2,499", clock="14:05:11", viewers="1,234"):
    return SHOP.format(price=price, clock=clock, viewers=viewers)


# ---- noise is not news ----

def test_a_timestamp_and_a_visitor_counter_alone_do_not_fire(tmp_path, page):
    app = _app(tmp_path)
    page.text = _shop()
    out = _arm(app, {"url": "https://shop.example/kettle", "mode": "changed"})
    assert "baseline" in out
    t = time.time() + 1800
    page.text = _shop(clock="14:35:52", viewers="987")
    _check(app, t)
    page.text = _shop(clock="15:05:02", viewers="1,502")
    _check(app, t + 1800)
    assert _alerts(app) == []
    # a real change still fires, and the alert names the price, not the clock
    page.text = _shop(price="1,999", clock="15:35:40", viewers="77")
    _check(app, t + 3600)
    alerts = _alerts(app)
    assert len(alerts) == 1, alerts
    assert "1,999" in alerts[0] and "2,499" in alerts[0]
    assert "15:35" not in alerts[0] and "viewing" not in alerts[0]


def test_a_noise_free_page_keeps_the_hash_an_older_build_stored(tmp_path,
                                                                 page):
    """No refire on upgrade: a page with nothing volatile in it hashes the
    same text the old build hashed, so a running watch stays quiet."""
    app = _app(tmp_path)
    page.text = "<p>price 100 rupees</p>"
    _arm(app, {"url": "https://shop.example/a", "mode": "changed"})
    assert app.store.watch_list()[0]["state"] == hashlib.sha256(
        b"price 100 rupees").hexdigest()[:16]


def test_an_older_row_whose_page_has_a_clock_does_not_refire(tmp_path, page):
    """A row written by the old build holds the hash of the raw text. The
    first check after the upgrade must read the same page as the same."""
    app = _app(tmp_path)
    from solus.agent import _page_text
    body = _shop()
    raw = _page_text(body)
    wid = app.store.watch_add("https://shop.example/k", "changed", None,
                              1800, 0)
    app.store.watch_update(wid, state=hashlib.sha256(
        raw.encode()).hexdigest()[:16], last_text=raw, last_status=200)
    page.text = body
    _check(app, time.time() + 1800)
    page.text = _shop(clock="16:00:00", viewers="5")   # noise moved since
    _check(app, time.time() + 3600)
    assert _alerts(app) == []


def test_ignored_phrases_and_a_focus_phrase(tmp_path, page):
    app = _app(tmp_path)
    body = ("<h1>Flat 4B</h1><div>Sponsored: {ad}</div>"
            "<div>Rent</div><div>{rent} per month</div>"
            "<p>Neighbourhood news: {news}</p>")
    page.text = body.format(ad="sofas", rent="30,000", news="fair")
    out = _arm(app, {"url": "https://flats.example/4b", "mode": "changed",
                     "ignore": "Sponsored", "focus": "Rent"})
    assert "error" not in out
    t = time.time() + 1800
    page.text = body.format(ad="beds", rent="30,000", news="market")
    _check(app, t)
    assert _alerts(app) == []          # an ignored line and an unwatched part
    page.text = body.format(ad="lamps", rent="28,500", news="parade")
    _check(app, t + 1800)
    alerts = _alerts(app)
    assert len(alerts) == 1 and "28,500" in alerts[0], alerts
    assert "parade" not in alerts[0] and "lamps" not in alerts[0]


def test_the_focused_part_vanishing_is_said_plainly(tmp_path, page):
    app = _app(tmp_path)
    page.text = "<p>Tickets</p><p>Tickets from 900</p><p>Venue map</p>"
    _arm(app, {"url": "https://gig.example/", "mode": "changed",
               "focus": "Tickets"})
    page.text = "<p>Venue map</p><p>Event cancelled</p>"
    _check(app, time.time() + 1800)
    alerts = _alerts(app)
    assert len(alerts) == 1 and "Tickets" in alerts[0]
    assert "no longer" in alerts[0]


# ---- what changed, in the alert ----

def test_a_row_in_a_table_without_full_stops_is_named(tmp_path, page):
    app = _app(tmp_path)
    table = ("<table><tr><td>Model</td><td>Price</td></tr>"
             "<tr><td>A1</td><td>4,999</td></tr>"
             "<tr><td>A2</td><td>{a2}</td></tr>"
             "<tr><td>A3</td><td>8,999</td></tr></table>")
    page.text = table.format(a2="6,499")
    _arm(app, {"url": "https://shop.example/t", "mode": "changed"})
    page.text = table.format(a2="5,999")
    _check(app, time.time() + 1800)
    alerts = _alerts(app)
    assert len(alerts) == 1
    assert "A2 5,999" in alerts[0] and "A2 6,499" in alerts[0], alerts
    assert "A1" not in alerts[0] and "A3" not in alerts[0], alerts


def test_the_diff_reads_a_moved_number_as_one_change():
    said = _watch_diff("Model\nA1 4,999\nA2 6,499", "Model\nA1 4,999\nA2 5,999")
    assert "A2 6,499" in said and "A2 5,999" in said and "A1" not in said
    # a line whose only difference is a clock is not reported
    assert _watch_diff("Price 10\nUpdated at 10:00:01",
                       "Price 10\nUpdated at 11:00:01") == ""


def test_a_back_and_forth_page_says_each_move(tmp_path, page):
    app = _app(tmp_path)
    page.text = "<p>Status: open</p>"
    _arm(app, {"url": "https://desk.example/", "mode": "changed"})
    t = time.time() + 1800
    page.text = "<p>Status: closed</p>"
    _check(app, t)
    page.text = "<p>Status: open</p>"
    _check(app, t + 1800)
    alerts = _alerts(app)
    assert len(alerts) == 2
    assert "closed" in alerts[0] and "open" in alerts[1]


def test_a_404_keeps_the_baseline_and_coming_back_is_said(tmp_path, page):
    app = _app(tmp_path)
    page.text = "<p>Stock: 4 left</p>"
    _arm(app, {"url": "https://shop.example/s", "mode": "changed"})
    t = time.time() + 1800
    page.status = 404
    for i in range(3):
        row = _check(app, t + i * 100000)
    assert row["failures"] == 3
    assert any("keeps failing" in a for a in _alerts(app))
    page.status = 200
    page.text = "<p>Stock: 1 left</p>"
    row = _check(app, t + 400000)
    alerts = _alerts(app)
    assert row["failures"] == 0
    assert any("reachable again" in a for a in alerts), alerts
    # the change is measured against the page before the outage
    assert any("1 left" in a and "4 left" in a for a in alerts), alerts


# ---- conditions from his words, judged by rule ----

def _cond(app, page, pattern, body, **kw):
    page.text = body
    out = _arm(app, {"url": "https://shop.example/c", "mode": "condition",
                     "pattern": pattern, **kw})
    assert "error" not in out, out
    return out


def test_a_price_drop_below_a_number_fires_once_without_a_model(tmp_path,
                                                                 page):
    app = _app(tmp_path)
    out = _cond(app, page, "tell me when it drops below 2000",
                _shop(price="2,499"))
    assert "2000" in out and "rule" in out
    t = time.time() + 1800
    _check(app, t)
    assert _alerts(app) == []
    page.text = _shop(price="1,999", clock="10:00:01")
    _check(app, t + 1800)
    page.text = _shop(price="1,899", clock="10:30:01")
    _check(app, t + 3600)                   # still below: no second alert
    alerts = _alerts(app)
    assert len(alerts) == 1, alerts
    assert "1,999" in alerts[0] and "2,499" in alerts[0]
    assert getattr(app, "model_calls", 0) == 0


def test_a_named_number_above_a_threshold(tmp_path, page):
    app = _app(tmp_path)
    body = "<p>Temperature 31 C</p><p>Humidity 70%</p><p>Wind 12 km/h</p>"
    _cond(app, page, "temperature above 35", body)
    _check(app, time.time() + 1800)
    page.text = body.replace("31", "36")
    _check(app, time.time() + 3600)
    alerts = _alerts(app)
    assert len(alerts) == 1 and "36" in alerts[0]
    assert getattr(app, "model_calls", 0) == 0


def test_text_disappearing_fires_when_it_goes(tmp_path, page):
    app = _app(tmp_path)
    _cond(app, page, 'when "Sold out" disappears',
          "<p>Blue kettle</p><p>Sold out</p>")
    _check(app, time.time() + 1800)
    assert _alerts(app) == []
    page.text = "<p>Blue kettle</p><p>Add to cart</p>"
    _check(app, time.time() + 3600)
    assert len(_alerts(app)) == 1
    assert getattr(app, "model_calls", 0) == 0


def test_text_appearing_fires_when_it_comes(tmp_path, page):
    app = _app(tmp_path)
    _cond(app, page, "the page says registration open",
          "<p>Registration closed</p>")
    _check(app, time.time() + 1800)
    page.text = "<p>Registration open</p>"
    _check(app, time.time() + 3600)
    assert len(_alerts(app)) == 1
    assert getattr(app, "model_calls", 0) == 0


def test_a_watch_fire_is_sent_at_three_in_the_morning_too(tmp_path, page):
    """The hour that broke CI, pinned so the runner's clock cannot decide it.

    A watch fire is an autonomous line, so inside his quiet hours
    (23:00-07:00, Asia/Calcutta) the app holds it and the channel gets
    nothing. The four condition tests above assert a fire was SENT, which is
    only true outside that window - run 50651974739 passed them in attempt 1
    (tests 16:43-17:06Z) and red them in attempt 2 (17:08-17:31Z, crossing
    23:00 IST at 17:30:00Z), on a branch whose only change is a list of test
    names. This fires a condition at 03:00 and asks the channel, so it fails
    without _app's quiet-window line at any hour of the day.
    """
    from datetime import datetime
    from zoneinfo import ZoneInfo
    app = _app(tmp_path)
    app._local_now = lambda now=None: datetime(
        2026, 12, 19, 3, 0, tzinfo=ZoneInfo("Asia/Calcutta"))
    _cond(app, page, "temperature above 35", "<p>Temperature 31 C</p>")
    _check(app, time.time() + 1800)
    page.text = "<p>Temperature 36 C</p>"
    _check(app, time.time() + 3600)
    assert len(_alerts(app)) == 1, _alerts(app)


def test_two_prices_on_the_page_go_to_the_model_not_a_guess(tmp_path, page):
    app = _app(tmp_path)
    _cond(app, page, "it drops below 2000",
          "<p>Was Rs. 2,999</p><p>Now Rs. 2,499</p>")
    row = _check(app, time.time() + 1800)
    assert getattr(app, "model_calls", 0) == 1      # asked, not guessed
    assert row["failures"] == 1                     # model down: a retry
    assert _alerts(app) == []


def test_words_the_rule_cannot_read_still_go_to_the_model(tmp_path, page):
    app = _app(tmp_path)
    out = _cond(app, page, "the tickets are on sale", "<p>Coming soon</p>")
    assert "rule" not in out
    _check(app, time.time() + 1800)
    assert getattr(app, "model_calls", 0) == 1


def test_ignore_and_focus_are_bounded(tmp_path, page):
    app = _app(tmp_path)
    page.text = "<p>x</p>"
    _arm(app, {"url": "https://a.example/", "mode": "changed",
               "ignore": ";".join(["p" * 300] * 40), "focus": "f" * 500})
    w = app.store.watch_list()[0]
    assert len(w["ignore_text"] or "") <= 600
    assert len(w["focus_text"] or "") <= 120


# ---- the rules on strings ----

def test_news_that_looks_like_noise_is_kept():
    """A departure time, an event date and a stock count are news; only the
    page's own stamp, a clock with seconds, 'ago' and viewers are masked."""
    from solus import pagewatch as P
    for kept in ("Departs 14:05", "Concert moved to 5 Jan 2027",
                 "Only 2 left in stock", "Price Rs. 1,999"):
        assert P.mask(kept) == kept, kept
    for gone in ("Last updated: 19 Dec 2026 14:05", "as of 10:31 am",
                 "posted 3 hours ago", "12:00:59", "1,234 people are viewing",
                 "Views: 5,120", "(c) 2026"):
        assert "\u2026" in P.mask(gone), gone


@pytest.mark.parametrize("words,want", [
    ("tell me when it drops below 2000", ("num", "<", 2000.0, "")),
    ("price is under 5000", ("num", "<", 5000.0, "price")),
    ("rent drops to 25,000", ("num", "<=", 25000.0, "rent")),
    ("rating goes over 4.5", ("num", ">", 4.5, "rating")),
    ("iphone under rs 60k", ("num", "<", 60000.0, "")),   # model no. not price
    ('when "Sold out" disappears', ("text", False, "sold out")),
    ("no longer says Out of stock", ("text", False, "out of stock")),
    ("back in stock appears", ("text", True, "back in stock")),
    ("the tickets are on sale", None),
    ("the sale has started", None),
])
def test_his_words_as_a_rule(words, want):
    from solus import pagewatch as P
    r = P.rule(words)
    if want is None:
        assert r is None
    elif want[0] == "num":
        assert (r["kind"], r["op"], r["limit"], r["subject"]) == want
    else:
        assert (r["kind"], r["want"], r["text"].lower()) == want


def test_a_model_number_is_not_read_as_the_price():
    from solus import pagewatch as P
    r = P.rule("iphone under rs 60k")
    assert P.judge(r, "iPhone 15 Pro\nRs. 59,999")["value"] == "59,999"
