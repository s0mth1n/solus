"""A config change is a new generation; a running turn keeps its own.

The mechanism is Hermes' (gateway/session_policy_refresh.py at f19ebcf4): a
config-derived setting that changes is committed as a new generation at a
boundary, a turn already running keeps the generation it was admitted under,
and an explicit pick for the turn beats the generation.

These tests drive the module directly and then the real turn path, so the
claim is not only that the model behaves but that a turn in flight cannot have
its model or approval mode changed under it.

WHY THE BITE IS A MUTATION AND NOT A REVERT. solus/generations.py is imported
at module import, so deleting the file fails collection rather than a test -
a reader who reverts it learns nothing about behaviour, only that an import
broke. The guard that actually bites is
test_two_turns_open_means_the_commit_waits_for_both: drop the `self._open`
condition from Generations.close and it reds, while the single-turn case still
passes, because one open turn closing is also the last one. That asymmetry is
why the two-turn case is the pinned one.
"""
import asyncio

from solus import generations as G
from solus.config import Provider
from tests.test_fixes import make_app, run
import pytest


@pytest.fixture(autouse=True)
def _provider_keys(monkeypatch):
    """The provider key this file names is set here, not inherited from
    the shell (tests/test_test_env_hygiene.py, 12-19)."""
    monkeypatch.setenv("A_KEY", "x")
    monkeypatch.setenv("B_KEY", "x")


def _cfg(**kw):
    class C:
        approval_mode = "smart"
        providers = [Provider(name="a", base_url="u1", api_key_env="A_KEY",
                              model="m-one"),
                     Provider(name="b", base_url="u2", api_key_env="B_KEY",
                              model="m-two")]
    c = C()
    for k, v in kw.items():
        setattr(c, k, v)
    return c


def test_a_change_is_a_new_generation_and_an_unchanged_file_is_not(tmp_path):
    p = tmp_path / "config.yaml"
    p.write_text("approval_mode: smart\n")
    gens = G.Generations()
    live = gens.seed(_cfg())
    assert live.rev == 1
    assert gens.observe(str(p), lambda path: _cfg()) is None   # same values
    p.write_text("approval_mode: manual\n")
    new = gens.observe(str(p), lambda path: _cfg(approval_mode="manual"))
    assert new is not None and new.rev == 2 and new.approval_mode == "manual"
    # a second look at the same bytes is not a third generation
    assert gens.observe(str(p), lambda path: _cfg(approval_mode="manual")) is None


def test_a_turn_keeps_the_generation_it_was_admitted_under(tmp_path):
    p = tmp_path / "config.yaml"
    p.write_text("approval_mode: smart\n")
    cfg = _cfg()
    gens = G.Generations()
    gens.seed(cfg)
    turn = gens.open()                       # admitted on rev 1
    assert turn.rev == 1 and turn.approval_mode == "smart"
    p.write_text("approval_mode: off\n")
    gens.observe(str(p), lambda path: _cfg(approval_mode="off"))
    # the turn in flight still sees its own generation, and the config is
    # untouched while it runs
    assert turn.approval_mode == "smart"
    assert cfg.approval_mode == "smart"
    assert gens.pending is not None and gens.pending.rev == 2
    # ... and the commit happens when the last turn closes
    applied = gens.close(apply=lambda g: G.apply_generation(cfg, g))
    assert applied is not None and applied.rev == 2
    assert cfg.approval_mode == "off"
    assert gens.live.rev == 2


def test_two_turns_open_means_the_commit_waits_for_both(tmp_path):
    """THE GUARD. Mutation that reds it: remove `self._open or` from
    Generations.close, and the commit lands while a second turn is still
    running - the config changes under work in progress, which is the defect
    the generation model exists to prevent."""
    p = tmp_path / "config.yaml"
    p.write_text("approval_mode: smart\n")
    cfg = _cfg()
    gens = G.Generations()
    gens.seed(cfg)
    gens.open()
    gens.open()
    p.write_text("approval_mode: off\n")
    gens.observe(str(p), lambda path: _cfg(approval_mode="off"))
    assert gens.close(apply=lambda g: G.apply_generation(cfg, g)) is None
    assert cfg.approval_mode == "smart"
    assert gens.close(apply=lambda g: G.apply_generation(cfg, g)) is not None
    assert cfg.approval_mode == "off"


def test_an_explicit_pick_beats_the_generation():
    gens = G.Generations()
    gens.seed(_cfg())
    gen = gens.open(pick="m-two")
    assert gen.providers[0][3] == "m-two"
    assert [p[3] for p in gen.providers] == ["m-two", "m-one"]
    # a pick nobody offers is ignored rather than invented
    plain = gens.open(pick="m-nine")
    assert [p[3] for p in plain.providers] == ["m-one", "m-two"]


def test_a_broken_config_does_not_become_a_generation(tmp_path):
    p = tmp_path / "config.yaml"
    p.write_text("approval_mode: smart\n")
    gens = G.Generations()
    gens.seed(_cfg())
    p.write_text("::: not yaml :::\n")

    def bad(path):
        raise ValueError("bad config")
    try:
        gens.observe(str(p), bad)
    except ValueError:
        pass
    assert gens.pending is None and gens.live.rev == 1


def test_the_real_turn_path_admits_and_closes_a_generation(tmp_path):
    app, srv = make_app(tmp_path, [])
    try:
        run(app.handle({"text": "hello", "message_id": 1}))
        gens = app.__dict__.get("_generations")
        assert gens is not None, "the app has no generation model wired"
        assert gens.live is not None
        assert gens.open_turns == 0, "a turn did not close its generation"
    finally:
        srv.stop()
