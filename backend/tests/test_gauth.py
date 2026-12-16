"""The Google credential and call path behind the mail and calendar tools.

No network: a fake httpx client answers, so the refresh, the one-refresh-on-401
recovery, the bounded retries and the refusals are exercised as they run.
"""

import asyncio

import pytest

from solus import gauth, netpolicy, secrets


def run(c):
    return asyncio.run(c)


@pytest.fixture(autouse=True)
def _clean(tmp_path, monkeypatch):
    secrets.configure(str(tmp_path))
    gauth.reset()
    netpolicy.configure(None, None)
    yield
    gauth.reset()


def store_all(hosts=("oauth2.googleapis.com",)):
    secrets.save(gauth.CLIENT_ID, "client-abc", list(hosts))
    secrets.save(gauth.CLIENT_SECRET, "secret-xyz", list(hosts))
    secrets.save(gauth.REFRESH_TOKEN, "refresh-123", list(hosts))


class Resp:
    def __init__(self, status=200, payload=None, headers=None, text=None):
        self.status_code = status
        self._payload = payload
        self.headers = headers or {}
        self.reason_phrase = "OK" if status < 400 else "Error"
        self.content = b"x" if (payload is not None or text) else b""

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class FakeClient:
    """Answers with a queue of responses and counts every request."""

    calls: list = []
    queue: list = []

    def __init__(self, *a, **kw):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, data=None):
        FakeClient.calls.append(("POST", url, data))
        return FakeClient.queue.pop(0)

    async def request(self, method, url, params=None, json=None,
                      headers=None, content=None):
        # content= is what production passes (gauth.call sends a raw body for
        # uploads). This double did not accept it, so every test that reached
        # gauth.call died with TypeError before it could assert anything:
        # the 401 refresh and the 429 retry had not run since the argument
        # was added (main 12-16).
        FakeClient.calls.append((method, url, params, headers, content))
        return FakeClient.queue.pop(0)


@pytest.fixture
def fake(monkeypatch):
    FakeClient.calls = []
    FakeClient.queue = []
    monkeypatch.setattr(gauth.httpx, "AsyncClient", FakeClient)
    return FakeClient


def test_missing_names_the_three_secrets_in_setup_order():
    assert gauth.missing() == list(gauth.NAMES)
    assert not gauth.ready()
    hint = gauth.setup_hint()
    for name in gauth.NAMES:
        assert name in hint
    assert "oauth2.googleapis.com" in hint
    store_all()
    assert gauth.ready() and gauth.missing() == []
    assert gauth.setup_hint() == ""


def test_a_secret_saved_for_another_host_is_refused_with_the_host():
    store_all(hosts=("example.com",))
    with pytest.raises(gauth.GoogleError) as e:
        gauth._value(gauth.CLIENT_ID)
    assert "not allowed" in e.value.msg
    assert gauth.CLIENT_ID in e.value.msg
    assert "oauth2.googleapis.com" in e.value.msg


def test_the_token_is_exchanged_once_and_cached(fake):
    store_all()
    fake.queue = [Resp(payload={"access_token": "tok-1", "expires_in": 3600,
                                "scope": "a b"})]
    assert run(gauth.access_token()) == "tok-1"
    assert run(gauth.access_token()) == "tok-1"
    assert len([c for c in fake.calls if c[1] == gauth.TOKEN_URL]) == 1
    assert gauth.last_scope() == "a b"
    body = [c for c in fake.calls if c[1] == gauth.TOKEN_URL][0][2]
    assert body["grant_type"] == "refresh_token"
    assert body["refresh_token"] == "refresh-123"


def test_a_401_forces_one_refresh_then_the_call_succeeds(fake):
    store_all()
    fake.queue = [
        Resp(payload={"access_token": "old", "expires_in": 3600}),
        Resp(status=401, payload={"error": {"code": 401}}),
        Resp(payload={"access_token": "new", "expires_in": 3600}),
        Resp(payload={"ok": True}),
    ]
    out = run(gauth.call("GET", "https://gmail.googleapis.com/gmail/v1/x"))
    assert out == {"ok": True}
    # exactly one refresh, not a loop of them
    assert len([c for c in fake.calls if c[1] == gauth.TOKEN_URL]) == 2
    # and the retry carried the NEW token: a refresh that retries with the
    # old one is the same 401 forever
    api = [c for c in fake.calls if c[1] != gauth.TOKEN_URL]
    assert len(api) == 2, api
    assert api[0][3]["Authorization"] == "Bearer old", api[0]
    assert api[1][3]["Authorization"] == "Bearer new", api[1]


def test_a_429_is_retried_and_then_answers(fake, monkeypatch):
    # THE WAIT IS THE ASSERTION: a retry that ignores Retry-After hammers a
    # provider that asked for room, and the double used to raise before this
    # line was ever reached (main 12-16)
    store_all()
    slept = []

    async def _record(r, attempt):
        slept.append((r.status_code, r.headers.get("Retry-After"), attempt))

    monkeypatch.setattr(gauth, "_sleep_for", _record)
    fake.queue = [
        Resp(payload={"access_token": "t", "expires_in": 3600}),
        Resp(status=429, payload={"error": {"code": 429}},
             headers={"Retry-After": "7"}),
        Resp(payload={"items": []}),
    ]
    assert run(gauth.call("GET", "https://gmail.googleapis.com/x")) == {
        "items": []}
    assert slept == [(429, "7", 0)], slept
    api = [c for c in fake.calls if c[1] != gauth.TOKEN_URL]
    assert len(api) == 2, api          # one retry, not a spin


async def _no_sleep(*a, **kw):
    return None


def test_a_blocked_host_is_never_called(fake):
    store_all()
    netpolicy.configure(None, ["googleapis.com"])
    with pytest.raises(gauth.GoogleError) as e:
        run(gauth.call("GET", "https://gmail.googleapis.com/x"))
    assert "not called" in e.value.msg
    assert fake.calls == []


def test_invalid_grant_names_the_fix(fake):
    store_all()
    fake.queue = [Resp(status=400, payload={"error": "invalid_grant"})]
    with pytest.raises(gauth.GoogleError) as e:
        run(gauth.access_token())
    assert "invalid_grant" in e.value.msg
    assert gauth.REFRESH_TOKEN in e.value.msg


def test_a_403_scope_refusal_names_the_scopes():
    r = Resp(status=403, payload={"error": {
        "code": 403, "status": "PERMISSION_DENIED",
        "message": "Request had insufficient authentication scopes."}})
    text = gauth._refusal(r)
    assert "403" in text and "gmail.modify" in text


def test_a_404_and_a_429_read_plainly():
    assert "no such item" in gauth._refusal(
        Resp(status=404, payload={"error": {"code": 404,
                                            "message": "Not Found"}}))
    assert "rate limiting" in gauth._refusal(
        Resp(status=429, payload={"error": {"code": 429}}))
