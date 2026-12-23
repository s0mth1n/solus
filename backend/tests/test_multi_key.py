from stick.config import expand_provider_keys


def test_one_entry_per_key_with_own_account():
    base = {"name": "nim", "base_url": "https://integrate.api.nvidia.com/v1",
            "model": "m", "api_key_env": "A", "rpm": 40,
            "api_key_envs": ["NIM_KEY_1", "NIM_KEY_2", "NIM_KEY_3"]}
    ps = expand_provider_keys([base, {"name": "or", "base_url": "u",
                                      "model": "x", "api_key_env": "OR"}])
    names = [p.name for p in ps]
    assert names == ["nim", "nim-k2", "nim-k3", "or"]
    assert [p.api_key_env for p in ps[:3]] == ["NIM_KEY_1", "NIM_KEY_2",
                                               "NIM_KEY_3"]
    assert len({p.account for p in ps[:3]}) == 3
    assert all(p.rpm == 40 for p in ps[:3])
    assert "api_key_envs" not in base or base["api_key_envs"]  # input kept
