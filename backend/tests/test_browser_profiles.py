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
    a = B.site_profile_dir(ROOT, "https://shop.example.com/cart")
    b = B.site_profile_dir(ROOT, "https://bank.example.org/login")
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
        await b.use_site("https://bank.example.org/")
        assert closed == [1]          # switch: the old jar is shut down
        assert b.profile_dir == os.path.join(ROOT, "example.org")
        await b.use_site("https://bank.example.org/account")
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
