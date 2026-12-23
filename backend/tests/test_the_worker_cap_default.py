"""Which of the three places decides the delegate_task cap (row 31, w2).

The board carried this row twice with different answers, because three places
say three things:

    config.py:171   max_workers: int = 4     # "default cap 4; 0 = no cap"
    config.py:642   int(limits.get("workers", 4))     # the YAML path
    agent.py:721    the docstring said "0 means no fixed cap (the default)"

Two of the three run and the third is prose. This test names the one that
decides - both of them, on their own paths - and pins the prose to it, so the
row cannot be re-opened by quoting a docstring again.
"""
import os

from stick import config as cfgmod
from stick.agent import effective_workers


def _providers():
    return [cfgmod.Provider(name="p1", base_url="https://x",
                            api_key_env="K1", model="m")]


def test_the_dataclass_default_is_a_cap_of_four(tmp_path):
    """The path every direct construction takes, tests included."""
    cfg = cfgmod.Config(telegram_token_env="X", allowed_users=[1],
                        providers=_providers(), data_dir=str(tmp_path))
    assert cfg.max_workers == 4
    assert effective_workers(cfg) == 4


def test_the_yaml_path_defaults_to_four_too(tmp_path, monkeypatch):
    """limits.workers absent is not "no cap": it is 4, the same number."""
    monkeypatch.setenv("K1", "test")
    path = os.path.join(str(tmp_path), "config.yaml")
    with open(path, "w", encoding="utf-8") as f:
        f.write("telegram:\n  token_env: X\n  allowed_users: [1]\n"
                "data: " + str(tmp_path) + "\n"
                "providers:\n  - name: p1\n    base_url: https://x\n"
                "    api_key_env: K1\n    model: m\n")
    cfg = cfgmod.load(path)
    assert cfg.max_workers == 4, cfg.max_workers
    assert effective_workers(cfg) == 4


def test_the_docstring_names_the_default_the_code_uses():
    """The prose is the third answer, and it was wrong. A docstring that
    calls 0 the default is how this row was argued twice; the sentence is
    pinned here so it cannot drift again."""
    doc = effective_workers.__doc__ or ""
    assert "0 means no fixed cap" in doc          # the opt-out still says so
    assert "(the default)" not in doc, doc
    assert "4" in doc, doc
