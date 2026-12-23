"""The key the example documents reaches the lane, the environment wins over
it, and a load with no key clears an override an earlier load set."""
import json
import os

from stick import config
from stick import embedding as embed


def setup_function(_):
    embed.set_model_dir(None)
    if hasattr(config, "_EMBED_OVERRIDE"):
        config._EMBED_OVERRIDE[0] = False
    os.environ.pop("SOLUS_EMBED_MODEL", None)


def _model_dir(path):
    path.mkdir()
    (path / "model.onnx").write_bytes(b"onnx")
    (path / "tokenizer.json").write_text("{}")
    return path


def _config(tmp_path, name="config.json", embed_path=None):
    data = {"paths": {"data": str(tmp_path / "data")},
            "services": {"app_api": True},
            "providers": [{"name": "p", "base_url": "https://p.test/v1",
                           "model": "m", "api_key_env": "P_KEY"}]}
    if embed_path is not None:
        data["memory"] = {"embed_model_path": str(embed_path)}
    path = tmp_path / name
    path.write_text(json.dumps(data))
    return path


def test_the_documented_key_sets_the_lane_model_dir(tmp_path):
    model = _model_dir(tmp_path / "mini")
    cfg = config.load(str(_config(tmp_path, embed_path=model)))
    assert cfg.embed_model_path == str(model)
    assert embed._model_dir() == str(model)


def test_an_empty_key_leaves_the_environment_in_charge(tmp_path, monkeypatch):
    model = _model_dir(tmp_path / "from-env")
    monkeypatch.setenv("SOLUS_EMBED_MODEL", str(model))
    cfg = config.load(str(_config(tmp_path)))
    assert cfg.embed_model_path == ""
    assert embed._model_dir() == str(model)


def test_the_environment_wins_over_the_key(tmp_path, monkeypatch):
    keyed = _model_dir(tmp_path / "from-config")
    fromenv = _model_dir(tmp_path / "from-env")
    monkeypatch.setenv("SOLUS_EMBED_MODEL", str(fromenv))
    config.load(str(_config(tmp_path, embed_path=keyed)))
    assert embed._model_dir() == str(fromenv)


def test_a_later_load_without_the_key_clears_the_override(tmp_path):
    model = _model_dir(tmp_path / "mini")
    config.load(str(_config(tmp_path, "a.json", embed_path=model)))
    assert embed._model_dir() == str(model)
    config.load(str(_config(tmp_path, "b.json")))
    assert embed._model_dir() is None
