"""Settings he changes from chat (12-16).

Through the real front door, against a real config file on disk: one
sentence changes a setting, the file ends up holding it, the answer says
what it was before, "undo that" puts it back, and a bad value is refused
with the real bound named.
"""
import json
import os

from tests.test_fixes import make_app, run

CONFIG = """paths:
  data: {data}
providers:
  - name: p1
    base_url: https://example.invalid/v1
    api_key_env: K1
    model: m1
telegram:
  enabled: false
  allowed_users: [1]
services:
  app_api: true
quiet_start: 23   # night
quiet_end: 7
heartbeat_minutes: 60
"""


def _boot(tmp_path, script):
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(CONFIG.format(data=tmp_path / "data"))
    (tmp_path / "data").mkdir(exist_ok=True)
    from stick import config as config_mod
    cfg = config_mod.load(str(cfg_path))
    app, srv = make_app(tmp_path, script)
    app.cfg = cfg                 # the file-backed config is the real one
    app.llm.cfg = cfg
    # no burst/chain hold: these tests are about the tool, not the merge
    cfg.burst_debounce = cfg.chain_hold = cfg.burst_max_wait = 0
    return app, srv, cfg_path


class _App:
    """The bits of the agent the tool needs: the approval card, plus the
    store/config the test reads back."""

    def __init__(self, granted=True, store=None, cfg=None):
        self.granted = granted
        self.asked = []
        self.store = store
        self.cfg = cfg

    async def _ask_request(self, summary, action_key="", **kw):
        self.asked.append(summary)
        return self.granted


def _turn(tmp_path, args, text, granted=True):
    """One tool call against a real config file on disk: the same path the
    front takes once the model has chosen the call."""
    from stick import config as config_mod
    from stick import settings as S
    from stick import tools
    from stick.store import Store
    cfg_path = tmp_path / "config.yaml"
    if not cfg_path.exists():
        cfg_path.write_text(CONFIG.format(data=tmp_path / "data"))
        (tmp_path / "data").mkdir(exist_ok=True)
    cfg = config_mod.load(str(cfg_path))
    store = Store(cfg.data_dir)
    app = _App(granted, store, cfg)
    ctx = tools.ToolContext(cfg, store)
    out = run(tools.run_tool("set_setting", args, ctx, app=app))
    return out, app, cfg_path, app.asked


def test_five_changes_in_a_row_and_the_files_afterwards(tmp_path):
    # 1. quiet hours: config.yaml
    out, app, cfg_path, _ = _turn(
        tmp_path, {"action": "set", "key": "quiet_hours", "value": "22-06"},
        "quiet hours 10pm to 6am")
    assert "Quiet hours is now 22:00 to 06:00" in out and "23:00 to 07:00" in out
    text = cfg_path.read_text()
    assert "quiet_start: 22" in text and "quiet_end: 6" in text
    assert "# night" in text                       # the comment survives
    # 2. voice: the store (a file too)
    out, app, cfg_path, _ = _turn(tmp_path, {"action": "set", "key": "voice",
                                             "value": "off"}, "voice off")
    assert "Voice replies is now off" in out
    assert "Voice replies is now off (it was on)" in out
    assert app.store.kv_get("voice_out") == "off"
    # 3. model preference
    out, app, _, _ = _turn(tmp_path, {"action": "set", "key": "model",
                                      "value": "p1"}, "use p1")
    assert "chat model is now p1" in out
    assert json.loads(app.store.kv_get("chat_settings"))["model"] == "p1"
    # 4. the daily cap
    out, app, _, _ = _turn(tmp_path, {"action": "set", "key": "cap",
                                      "value": "2.50"}, "cap me at 2.50 a day")
    assert "$2.50 a day" in out and "no cap" in out
    assert float(app.store.kv_get("budget_usd")) == 2.5
    # 5. shell: off with no card (it narrows), back on only behind one
    out, app, _, asked = _turn(tmp_path, {"action": "set", "key": "shell",
                                          "value": "off"}, "turn the shell off")
    assert "shell is now off" in out and asked == []
    out, app, _, asked = _turn(tmp_path, {"action": "set", "key": "shell",
                                          "value": "on"}, "turn the shell on")
    assert "shell is now on" in out and len(asked) == 1
    assert "shell" in asked[0]
    with open(os.path.join(app.cfg.data_dir, "services.json")) as f:
        assert json.load(f)["shell"] is True


def test_browser_and_allowlist_say_they_need_a_restart(tmp_path):
    out, _, _, asked = _turn(tmp_path, {"action": "set", "key": "browser",
                                        "value": "on"}, "turn the browser on")
    assert "browser is now on" in out and "after a restart" in out
    assert len(asked) == 1
    out, _, cfg_path, asked = _turn(
        tmp_path, {"action": "set", "key": "allowlist",
                   "value": "1, 424242"}, "let 424242 talk to you too")
    assert "after a restart" in out and "1, 424242" in out
    assert "allowed_users: [1, 424242]" in cfg_path.read_text()
    assert len(asked) == 1 and "424242" in asked[0]


def test_a_denied_card_changes_nothing(tmp_path):
    out, app, _, asked = _turn(tmp_path, {"action": "set", "key": "shell",
                                          "value": "on"}, "turn the shell on",
                               granted=False)
    assert out.startswith("denied")
    assert not os.path.exists(os.path.join(app.cfg.data_dir, "services.json"))


def test_a_refusal_names_the_real_bound(tmp_path):
    out, _, _, asked = _turn(tmp_path, {"action": "set", "key": "quiet_hours",
                                        "value": "25-07"}, "quiet 25 to 7")
    assert out.startswith("error") and "0-23" in out
    out, _, _, _ = _turn(tmp_path, {"action": "set", "key": "model",
                                    "value": "gpt-9"}, "use gpt-9")
    assert out.startswith("error") and "p1" in out
    out, _, _, _ = _turn(tmp_path, {"action": "set", "key": "nonsense",
                                    "value": "x"}, "set nonsense")
    assert out.startswith("error") and "unknown setting" in out
    assert asked == []


def test_undo_puts_the_file_back(tmp_path):
    """The change through the tool, the undo through the real front door:
    "undo that" is answered by the agent itself, not by the model."""
    from stick import config as config_mod
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(CONFIG.format(data=tmp_path / "data"))
    (tmp_path / "data").mkdir(exist_ok=True)
    cfg = config_mod.load(str(cfg_path))
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}], "worker": []})
    app.cfg = cfg
    app.llm.cfg = cfg
    cfg.burst_debounce = cfg.chain_hold = cfg.burst_max_wait = 0
    from stick import tools
    ctx = tools.ToolContext(cfg, app.store)
    run(tools.run_tool("set_setting", {"action": "set", "key": "quiet_hours",
                                       "value": "22-06"}, ctx, app=_App()))
    assert "quiet_start: 22" in cfg_path.read_text()

    async def go():
        await app.handle({"text": "undo that", "message_id": 2})
    run(go())
    srv.stop()
    text = cfg_path.read_text()
    assert "quiet_start: 23" in text and "quiet_end: 7" in text


def test_an_instance_with_no_config_file_refuses_instead_of_holding_it_in_memory(tmp_path):
    from stick import settings as S
    app, srv = make_app(tmp_path, [])
    app.cfg._loaded_from = ""            # nothing to write
    res = S.apply(app.cfg, app.store, "quiet_hours", "22-06")
    srv.stop()
    assert res["ok"] is False and "config file" in res["error"]
    assert app.cfg.quiet_start == 23     # not changed in memory either
