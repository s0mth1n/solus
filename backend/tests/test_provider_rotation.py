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

from solus import providerenv, redact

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


def test_an_unrotated_saved_key_still_loses_to_the_environment(tmp_path, monkeypatch):
    """The rule that was there before is deliberate: a key in the real
    environment is the deployment's, and the app does not overrule it."""
    d = str(tmp_path)
    providerenv.ProviderEnv(d).set(NAME, NEW)
    monkeypatch.setenv(NAME, OLD)
    providerenv.ProviderEnv(d).load_into_env()
    assert os.environ[NAME] == OLD
