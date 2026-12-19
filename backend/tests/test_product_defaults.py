"""THE PRODUCT'S DEFAULTS, PINNED (12-18).

tests/test_core.py's make_cfg supplies nine values the product computes:
max_workers 2 (product 4), burst_debounce 0.0 (5.0), chain_hold 0.0 (14.0),
ack_delay_s 0.05 (4.0), web_search_ddgs_enabled False (True), an empty
web_search_keenable_url (the keenable endpoint), worker_process_mode "off"
("auto"), reminder_poll 1 (20) and auto_memory False (True).

Each of those is a deliberate speed-up or isolation for the suite, and none
of them is wrong in a test. What was missing is anything that says what the
product's value is: the builder could drift from the product - or the product
from the builder - and no test would notice, because every behavioural test
reads the builder. Four of the nine are not timing at all: with memory off,
with the worker in-process, with both search flags disabled, the suite is
testing a different product, and that is a decision worth being able to see
in a diff rather than a value buried in a factory.

These assertions are about Config alone: no app, no model, no phone.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from solus.config import Config  # noqa: E402
from solus.llm import Provider  # noqa: E402
import pytest


@pytest.fixture(autouse=True)
def _provider_keys(monkeypatch):
    """The provider key this file names is set here, not inherited from
    the shell (tests/test_test_env_hygiene.py, 12-19)."""
    monkeypatch.setenv("K1", "x")


def _product_cfg(tmp_path):
    """A Config built the way the product builds one: only what a config file
    must supply, nothing the test suite would normally fill in."""
    return Config(telegram_token_env="X", allowed_users=[1],
                  providers=[Provider(name="p1", base_url="http://127.0.0.1:1",
                                      api_key_env="K1", model="m1")],
                  data_dir=str(tmp_path))


def test_the_product_starts_a_job_as_its_own_process(tmp_path):
    assert _product_cfg(tmp_path).worker_process_mode == "auto"


def test_the_product_indexes_durable_facts_from_his_messages(tmp_path):
    assert _product_cfg(tmp_path).auto_memory is True


def test_the_product_polls_reminders_every_twenty_seconds(tmp_path):
    assert _product_cfg(tmp_path).reminder_poll == 20


def test_the_product_searches_with_ddgs_and_falls_back_to_keenable(tmp_path):
    cfg = _product_cfg(tmp_path)
    assert cfg.web_search_ddgs_enabled is True
    assert cfg.web_search_keenable_url.startswith("https://api.keenable.ai/")


def test_the_product_stitches_a_burst_and_waits_for_the_start_line(tmp_path):
    cfg = _product_cfg(tmp_path)
    assert cfg.burst_debounce == 5.0
    assert cfg.chain_hold == 14.0
    assert cfg.ack_delay_s == 4.0


def test_the_product_caps_its_worker_pool_at_four(tmp_path):
    assert _product_cfg(tmp_path).max_workers == 4


def test_the_builder_and_the_product_disagree_on_nine_values():
    """The list itself, asserted, so that a change to either side has to be
    written down here rather than discovered by the next instrument."""
    from test_core import make_cfg
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        fixture = make_cfg(d, [Provider(name="p1", base_url="http://127.0.0.1:1",
                                        api_key_env="K1", model="m1")])
    product = _product_cfg(d)
    differs = {
        "max_workers": (fixture.max_workers, product.max_workers),
        "burst_debounce": (fixture.burst_debounce, product.burst_debounce),
        "chain_hold": (fixture.chain_hold, product.chain_hold),
        "ack_delay_s": (fixture.ack_delay_s, product.ack_delay_s),
        "web_search_ddgs_enabled": (fixture.web_search_ddgs_enabled,
                                    product.web_search_ddgs_enabled),
        "web_search_keenable_url": (fixture.web_search_keenable_url,
                                    product.web_search_keenable_url),
        "worker_process_mode": (fixture.worker_process_mode,
                                product.worker_process_mode),
        "reminder_poll": (fixture.reminder_poll, product.reminder_poll),
        "auto_memory": (fixture.auto_memory, product.auto_memory),
    }
    changed = {k: v for k, v in differs.items() if v[0] != v[1]}
    assert set(changed) == set(differs), (
        "the builder now matches the product on: "
        f"{sorted(set(differs) - set(changed))} - update the docstring above")
