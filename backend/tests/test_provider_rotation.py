"""A credential that lives in two places, rotated in one of them.

The app saves a key in provider_env.json and puts it in the process
environment. The deploy environment can also carry one. Today the environment
always wins at startup ("unless the real environment has one"), so a rotation
made in the app is silently undone by the next restart, and a key that came
from the environment is never registered for redaction - it can be echoed by
any tool that prints it.
"""
import json
import os

from stick import providerenv, redact

NAME = "XAI_API_KEY"
OLD = "xai-old-0000000001"
NEW = "xai-new-0000000002"


def _env_path(d):
    return os.path.join(d, "provider_env.json")


def test_a_rotation_survives_a_restart_that_still_carries_the_old_key(tmp_path, monkeypatch):
    d = str(tmp_path)
    monkeypatch.setenv(NAME, OLD)
    providerenv.ProviderEnv(d).set(NAME, NEW)
    # the deploy environment is not ours to edit; the next start still sees OLD
    monkeypatch.setenv(NAME, OLD)
    providerenv.ProviderEnv(d).load_into_env()
    assert os.environ[NAME] == NEW, "the rotation was undone by the environment"
    assert json.load(open(_env_path(d)))[NAME] == NEW


def test_the_old_value_is_still_scrubbed_after_a_rotation(tmp_path, monkeypatch):
    d = str(tmp_path)
    monkeypatch.setenv(NAME, OLD)
    pe = providerenv.ProviderEnv(d)
    pe.load_into_env()
    pe.set(NAME, NEW)
    assert OLD not in redact.redact(f"key was {OLD}"), "the old key is readable again"
    assert NEW not in redact.redact(f"key is {NEW}")


def test_a_key_from_the_environment_is_registered_for_redaction(tmp_path, monkeypatch):
    d = str(tmp_path)
    monkeypatch.setenv(NAME, OLD)
    providerenv.ProviderEnv(d).load_into_env()
    assert OLD not in redact.redact(f"key is {OLD}"), "an env key was never registered"


def test_a_saved_key_from_before_this_change_still_loses_to_the_environment(
        tmp_path, monkeypatch):
    """The old rule stays for old stores.

    A store written before rotations were recorded carries no marker, and the
    deployment's key still wins for it - that is the behaviour every existing
    install has, and changing it silently would swap a working credential for
    one nobody chose. Only a value the app set from now on carries the marker.
    """
    d = str(tmp_path)
    with open(_env_path(d), "w") as f:
        json.dump({NAME: NEW}, f)
    monkeypatch.setenv(NAME, OLD)
    providerenv.ProviderEnv(d).load_into_env()
    assert os.environ[NAME] == OLD
    assert NEW not in redact.redact(f"key is {NEW}"), "a saved key is still scrubbed"
