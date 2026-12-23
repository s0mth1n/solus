import json
import pytest

from stick import netpolicy, secrets
from stick import browser as B
from stick.redact import redact


@pytest.fixture(autouse=True)
def _reset(tmp_path):
    netpolicy.configure([], [])
    secrets.configure(str(tmp_path))
    yield
    netpolicy.configure([], [])
    secrets.configure(str(tmp_path / "none"))


def test_deny_wins_and_covers_subdomains():
    netpolicy.configure(["example.com"], ["bad.example.com"])
    assert netpolicy.blocked("https://www.example.com/x") == ""
    assert "blocked" in netpolicy.blocked("https://bad.example.com/")
    assert "not on the allowed" in netpolicy.blocked("https://other.org/")
    netpolicy.configure([], ["ads.net"])
    assert netpolicy.blocked("https://cdn.ads.net/a") != ""
    assert netpolicy.blocked("https://fine.org/") == ""


def test_browser_check_url_applies_policy():
    netpolicy.configure([], ["blocked.example"])
    with pytest.raises(B.BrowserError):
        B.check_url("https://blocked.example/")


def _store(tmp_path, hosts=("shop.example",)):
    (tmp_path / "secrets.json").write_text(json.dumps(
        {"SHOP_PW": {"value": "hunter2-xyz", "hosts": list(hosts)}}))
    secrets.configure(str(tmp_path))


def test_secret_fills_only_on_its_host_and_never_shows(tmp_path):
    _store(tmp_path)
    assert secrets.resolve("{{secret:SHOP_PW}}", "https://shop.example/login") \
        == "hunter2-xyz"
    with pytest.raises(secrets.SecretError) as e:
        secrets.resolve("{{secret:SHOP_PW}}", "https://evil.example/login")
    assert "hunter2" not in str(e.value)
    with pytest.raises(secrets.SecretError):
        secrets.resolve("{{secret:NOPE}}", "https://shop.example/")
    assert secrets.resolve("plain text", "https://x.org") == "plain text"
    assert "hunter2-xyz" not in redact("page says hunter2-xyz here")
    assert secrets.names() == ["SHOP_PW"]


def test_browser_fill_swaps_secret_in_code(tmp_path):
    import asyncio
    _store(tmp_path)

    class FakeB:
        filled = None

        async def info(self):
            return {"url": "https://shop.example/login", "title": "t"}

        async def fill(self, fields, submit=False, origin=""):
            FakeB.filled = fields
            return [{"ok": True, "k": "password"}]
    out = asyncio.run(B.run("browser_fill", {"fields": [
        {"label": "Password", "value": "{{secret:SHOP_PW}}"}]}, FakeB()))
    assert FakeB.filled[0]["value"] == "hunter2-xyz"
    assert "hunter2" not in str(out)

    class OtherSite(FakeB):
        async def info(self):
            return {"url": "https://evil.example/", "title": "t"}
    FakeB.filled = None
    out = asyncio.run(B.run("browser_fill", {"fields": [
        {"label": "Password", "value": "{{secret:SHOP_PW}}"}]}, OtherSite()))
    assert FakeB.filled is None and str(out).startswith("error")


def test_secret_store_is_write_only_and_private(tmp_path):
    import os
    secrets.configure(str(tmp_path))
    secrets.save("BANK_PW", "s3cret-value", ["bank.example"])
    assert os.stat(tmp_path / "secrets.json").st_mode & 0o777 == 0o600
    assert secrets.listing() == [{"name": "BANK_PW", "hosts": ["bank.example"]}]
    assert "s3cret-value" not in json.dumps(secrets.listing())
    with pytest.raises(secrets.SecretError):
        secrets.save("X", "v", [])
    assert secrets.delete("BANK_PW") and not secrets.delete("BANK_PW")
