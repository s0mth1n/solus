"""What he is running and what changed: a release number with the build hash
beside it, a changelog written for him, answers from those records rather
than from git, and a release command that refuses a version with no entry.
"""
import os
import shutil
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from stick import releases as R

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))


def test_the_version_has_a_number_and_a_build():
    i = R.info()
    assert i["version"] and i["version"] != R.FALLBACK
    assert len(i["build"]) >= 7          # a short sha, or the BUILD stamp
    # the number is a number, not a hash
    assert all(p.isdigit() for p in i["version"].split("."))


def test_the_changelog_has_an_entry_for_the_current_version():
    v = R.version()
    e = R.entry(v)
    assert e is not None, f"no changelog entry for {v}"
    assert e["date"]
    for section in ("what changed", "what it means for him",
                    "what he has to do"):
        assert e["sections"].get(section), f"{v} has no {section}"
    # written for him, not as commit titles: full sentences with a verb
    bullets = e["sections"]["what changed"]
    assert len(bullets) >= 3
    assert all(len(b) > 40 for b in bullets)


class Store:
    def __init__(self):
        self.kv = {}

    def kv_get(self, k, default=""):
        return self.kv.get(k, default)

    def kv_set(self, k, v):
        self.kv[k] = v


def test_whats_new_says_everything_the_first_time_then_nothing():
    s = Store()
    first = R.whats_new_text(s, mark=True)
    assert R.version() in first
    assert "new since 0.0.0" in first
    assert "what changed" in first
    again = R.whats_new_text(s, mark=True)
    assert "nothing new since" in again


def test_whats_new_lists_only_what_is_newer_than_he_saw():
    s = Store()
    R.mark_seen(s, R.version())
    assert R.whats_new(s)["entries"] == []
    # an older mark sees the current entry again
    R.mark_seen(s, "0.9.0")
    assert [e["version"] for e in R.whats_new(s)["entries"]] == [R.version()]


def test_version_order_is_numeric_not_textual():
    assert R._key("1.10.0") > R._key("1.9.0")
    assert R._key("2.0.0") > R._key("1.99.99")
    assert R._key("") == (0,)


def test_the_upgrade_notice_says_what_will_happen_to_his_data():
    class M:
        def __init__(self, v, data, what):
            self.version, self.data, self.what = v, data, what

    assert R.upgrade_notice([]) == ""
    line = R.upgrade_notice([M(2, True, "mark tasks delivered"),
                             M(3, False, "nothing")])
    assert line.startswith("upgrade: the store needs schema migration 2, 3")
    assert "mark tasks delivered" in line
    assert "verified backup is taken first" in line


def test_the_release_command_refuses_a_version_with_no_entry(tmp_path):
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    import release

    good = release.problems(R.version(), release.read_changelog())
    assert good == []
    assert release.entry_for(release.read_changelog(), "9.9.9") == ""
    bad = release.problems("9.9.9", release.read_changelog())
    assert bad and "no entry for 9.9.9" in bad[0]
    # and an entry missing a required section is not enough either
    text = release.read_changelog() + (
        "\n## 9.9.9 - 2026-12-16\n\n**What changed**\n\n- something\n")
    bad = release.problems("9.9.9", text)
    assert bad and "missing" in bad[0]


def test_the_release_command_bumps_and_reports():
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    import release

    assert release.next_version("1.0.0") == "1.0.1"
    assert release.next_version("1.9.9") == "1.9.10"
    assert release.next_version("") == "0.0.1"
    assert release.main(["--check"]) == 0
    assert release.main(["9.9.9"]) == 1          # no entry, no release
    assert release.read_version() == R.version()  # and VERSION is untouched


def test_health_and_status_carry_the_version(tmp_path):
    from stick import health
    from stick.store import Store as RealStore

    data = tmp_path / "data"
    os.makedirs(data / "backups")
    cfg = tmp_path / "config.yaml"
    cfg.write_text(f"""\
deployment: "test"
telegram:
  enabled: false
services:
  app_api: true
paths:
  data: {data}
providers:
  - name: p1
    base_url: http://127.0.0.1:9/v1
    api_key_env: RELEASES_TEST_KEY
    model: m1
    keyless: true
""")
    h = health.health(str(cfg), probe_telegram=False)
    assert h["version"] == R.version()
    assert h["build"] == R.info()["build"]
    assert R.version() in health.render(h)
    store = RealStore(str(data))
    try:
        # a brand-new store needs no upgrade notice: nothing of his in it
        assert store.upgrade_notice == ""
    finally:
        store.close()


def test_the_web_page_header_carries_the_version():
    from stick import appapi
    page = appapi._consent_page("Approve", "<p>body</p>").decode()
    assert f"solus {R.version()}" in page
    assert page.index(f"solus {R.version()}") < page.index("body</p>")
    assert page.index("solus ") > page.index("<h1>")
