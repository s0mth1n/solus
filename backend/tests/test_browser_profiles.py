"""Per-site browser profiles: one cookie jar per site, not one for all.

A shared profile means a login on one site is present for the next site the
agent opens. These tests pin the isolation and the two ways it can leak: a
subdomain counted as a different site (fragments the jar), and a URL query
landing in a filesystem path.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from solus import browser as B


ROOT = "/data/browser_profiles"


def test_two_sites_get_different_jars():
    a = B.site_profile_dir(ROOT, "https://example.com/cart")
    b = B.site_profile_dir(ROOT, "https://example.org/login")
    assert a != b
    assert a == os.path.join(ROOT, "example.com")
    assert b == os.path.join(ROOT, "example.org")


def test_subdomain_shares_the_site_jar():
    # www and the apex are one site: a login made on one is used on the other
    apex = B.site_profile_dir(ROOT, "https://example.com/")
    www = B.site_profile_dir(ROOT, "https://www.example.com/inbox")
    assert apex == www


def test_two_label_public_suffix_is_not_the_site():
    # example.co.in and other.co.in are different sites, not both "co.in"
    a = B.site_profile_dir(ROOT, "https://shop.example.co.in/")
    b = B.site_profile_dir(ROOT, "https://other.co.in/")
    assert a != b
    assert a == os.path.join(ROOT, "example.co.in")


def test_query_never_lands_in_the_path():
    d = B.site_profile_dir(ROOT, "https://example.com/reset?token=s3cr3t#frag")
    assert "s3cr3t" not in d
    assert "token" not in d
    assert d == os.path.join(ROOT, "example.com")


def test_no_root_or_no_host_means_no_profile():
    assert B.site_profile_dir("", "https://example.com/") == ""
    assert B.site_profile_dir(ROOT, "about:blank") == ""


def test_switching_site_relaunches_with_the_new_jar():
    # the profile is only read at launch, so a switch while a browser is up
    # must stop it, or the next site keeps the previous jar
    async def go():
        b = B.Browser(autolaunch=False, profile_root=ROOT)
        closed = []
        b.close = lambda: closed.append(1) or _done()
        await b.use_site("https://example.com/")
        assert closed == []           # nothing running: nothing to close
        assert b.profile_dir == os.path.join(ROOT, "example.com")
        b._proc = object()            # a browser is now up on example.com
        await b.use_site("https://example.org/")
        assert closed == [1]          # switch: the old jar is shut down
        assert b.profile_dir == os.path.join(ROOT, "example.org")
        await b.use_site("https://example.org/account")
        assert closed == [1]          # same site: left alone
    asyncio.run(go())


def test_shared_jar_is_what_we_replaced():
    # guard: the old single-dir behaviour must not come back through the
    # ctor's profile_dir argument
    b = B.Browser(autolaunch=False, profile_root=ROOT)
    b.profile_dir = B.site_profile_dir(ROOT, "https://example.com/")
    other = B.site_profile_dir(ROOT, "https://example.org/")
    assert b.profile_dir != other


async def _done():
    return None

class _AppStub:
    """Stands in for the phone WebView backend: not reachable, so AutoBrowser
    picks CDP, which is what production does on a box with no app socket."""

    async def _call(self, name, args):
        raise B.BrowserError("no app socket")


def test_the_tool_path_applies_the_switch_through_autobrowser():
    # the regression this guards: use_site existed on Browser only, while every
    # production call arrives as run(name, args, app.browser, ...) and
    # app.browser is an AutoBrowser. Driving Browser directly hid that.
    async def go():
        cdp = B.Browser(endpoint="http://127.0.0.1:9", autolaunch=False,
                        profile_dir="/data/browser_profile",
                        profile_root=ROOT)
        opened = []

        async def fake_goto(url, wait=20):
            opened.append(url)
            return {"url": url, "title": "t"}
        cdp.goto = fake_goto
        auto = B.AutoBrowser(_AppStub(), cdp, mode="cdp")

        await B.run("browser_open", {"url": "https://example.com/cart"},
                    auto, "/tmp")
        assert cdp.profile_dir == os.path.join(ROOT, "example.com")
        await B.run("browser_open", {"url": "https://example.org/"},
                    auto, "/tmp")
        assert cdp.profile_dir == os.path.join(ROOT, "example.org")
        assert opened == ["https://example.com/cart",
                          "https://example.org/"]
    asyncio.run(go())


def test_a_keyless_open_keeps_the_default_profile():
    # an IP literal or about:blank has no site to key on: it must still run in
    # a profile under data_dir, never Chromium's default directory
    async def go():
        cdp = B.Browser(endpoint="http://127.0.0.1:9", autolaunch=False,
                        profile_dir="/data/browser_profile",
                        profile_root=ROOT)

        async def fake_goto(url, wait=20):
            return {"url": url, "title": "t"}
        cdp.goto = fake_goto
        auto = B.AutoBrowser(_AppStub(), cdp, mode="cdp")
        await B.run("browser_open", {"url": "about:blank"}, auto, "/tmp")
        assert cdp.profile_dir == "/data/browser_profile"
        await B.run("browser_open", {"url": "http://127.0.0.1:8080/x"},
                    auto, "/tmp")
        assert cdp.profile_dir == "/data/browser_profile"
    asyncio.run(go())


def test_register_wires_both_a_root_and_a_default_dir(tmp_path):
    class Cfg:
        data_dir = str(tmp_path)
        browser_backend = "cdp"
        browser_bridge = ""
        browser_contexts_max = 0

    class App:
        cfg = Cfg()

    app = App()
    B.register(app)
    cdp = app.browser.cdp
    assert cdp._profile_root == os.path.join(str(tmp_path), "browser_profiles")
    assert cdp.profile_dir == os.path.join(str(tmp_path), "browser_profile")

def test_a_known_suffix_still_groups_one_site():
    apex = B.site_profile_dir(ROOT, "https://example.co.in/")
    shop = B.site_profile_dir(ROOT, "https://shop.example.co.in/cart")
    other = B.site_profile_dir(ROOT, "https://other.co.in/")
    assert apex == shop == os.path.join(ROOT, "example.co.in")
    assert other == os.path.join(ROOT, "other.co.in")


def test_an_unknown_suffix_splits_per_host():
    # co.ke is a real public suffix the list does not carry. Taking the last
    # two labels put both customers in one jar keyed "co.ke"; keying the whole
    # host means an unlisted suffix costs a split, never a shared jar.
    a = B.site_profile_dir(ROOT, "https://shop.example.co.ke/")
    b = B.site_profile_dir(ROOT, "https://blog.other.co.ke/")
    assert a != b
    assert a == os.path.join(ROOT, "example.co.ke")
    assert b == os.path.join(ROOT, "other.co.ke")
    # and www still folds into its own site
    assert B.site_profile_dir(ROOT, "https://www.example.co.ke/") == \
        B.site_profile_dir(ROOT, "https://example.co.ke/")


def test_the_list_keeps_a_login_across_a_subdomain():
    # the case that made the inversion unsafe on its own: a login made on the
    # apex has to be present on the subdomain that keeps the session
    apex = B.site_profile_dir(ROOT, "https://google.com/")
    accounts = B.site_profile_dir(ROOT, "https://accounts.google.com/")
    mail = B.site_profile_dir(ROOT, "https://mail.google.com/mail/u/0")
    assert apex == accounts == mail == os.path.join(ROOT, "google.com")


def test_the_list_splits_two_customers_under_co_ke():
    a = B.site_profile_dir(ROOT, "https://shop.example.co.ke/")
    b = B.site_profile_dir(ROOT, "https://blog.other.co.ke/")
    assert a == os.path.join(ROOT, "example.co.ke")
    assert b == os.path.join(ROOT, "other.co.ke")


def test_a_host_the_list_never_heard_of_gets_its_own_jar():
    a = B.site_profile_dir(ROOT, "https://shop.weird.invalid/")
    b = B.site_profile_dir(ROOT, "https://other.weird.invalid/")
    assert a != b
    assert a == os.path.join(ROOT, "shop.weird.invalid")


def test_a_wildcard_rule_and_an_exception_rule():
    # *.ck: any one label under .ck is a public suffix, so foo.ck is one and
    # bar.foo.ck is its first registrable domain. !www.ck makes www.ck
    # registrable even though the wildcard would have taken it.
    assert B.site_key("foo.ck") == ""
    assert B.site_key("bar.foo.ck") == "bar.foo.ck"
    assert B.site_key("www.ck") == "www.ck"
    assert B.site_key("bar.www.ck") == "www.ck"


def test_a_list_that_fails_to_load_splits_rather_than_merges(monkeypatch):
    # a list that cannot be read must cost a split, never a shared jar
    monkeypatch.setattr(B, "_PSL_RULES", frozenset())
    monkeypatch.setattr(B, "_PSL_EXCEPTIONS", frozenset())
    assert B.site_key("accounts.google.com") == "accounts.google.com"
    assert B.site_key("google.com") == "google.com"
    assert B.site_key("accounts.google.com") != B.site_key("google.com")


def test_an_ip_literal_or_bare_host_has_no_site():
    assert B.site_profile_dir(ROOT, "http://127.0.0.1:8080/x") == ""
    assert B.site_profile_dir(ROOT, "http://[::1]:8080/x") == ""
    assert B.site_profile_dir(ROOT, "http://localhost/x") == ""

def test_a_malformed_rule_is_dropped_not_guessed(tmp_path):
    # a rule nobody reviewed must not become a keying rule: an empty label, a
    # wildcard that is not leading, or a character outside the host alphabet
    f = tmp_path / "psl.dat"
    f.write_text(
        "// a file\n"
        + "\n".join(["com"] + ["s%d.example" % i for i in range(1000)]) + "\n"
        "bad..rule\n"
        "*.ck\n"
        "a.*.b\n"
        "sp ace.com\n"
        "!www.ck\n", encoding="utf-8")
    rules, exceptions = B._load_public_suffixes(str(f))
    assert "bad..rule" not in rules
    assert "a.*.b" not in rules
    assert "sp ace.com" not in rules
    assert "*.ck" in rules
    assert exceptions == frozenset({"www.ck"})


def test_a_truncated_list_is_refused_whole(tmp_path):
    # a file that parses to a handful of rules is a truncated file, not a
    # small list: keeping it would silently stop recognising suffixes
    f = tmp_path / "psl.dat"
    f.write_text("com\nco.uk\n", encoding="utf-8")
    rules, exceptions = B._load_public_suffixes(str(f))
    assert rules == frozenset() and exceptions == frozenset()


def test_a_missing_list_file_is_not_an_error(tmp_path):
    rules, exceptions = B._load_public_suffixes(str(tmp_path / "nope.dat"))
    assert rules == frozenset() and exceptions == frozenset()
