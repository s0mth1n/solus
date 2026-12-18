import json
import os

from solus import doctor
from test_appapi import make, req
from test_core import make_app, run


def _ids(d, level=None):
    return {c["id"] for c in d["checks"] if level in (None, c["level"])}


def test_status_fields_and_error_redaction(tmp_path):
    app, srv = make_app(tmp_path, [])
    app.trace("worker_error", err="boom with sk-abcdefghijklmnopqrstuvwxyz123456 inside")
    app.trace("fine_event", ok=True)
    app.trace("mcp_call", server="s", ok=False)
    st = doctor.status(app)
    for k in ("version", "build", "uptime_s", "providers", "queue", "storage",
              "last_errors", "paused", "heartbeat_minutes"):
        assert k in st
    assert st["queue"]["running_workers"] == 0
    assert st["storage"]["db_bytes"] > 0
    evs = [e["event"] for e in st["last_errors"]]
    assert evs[:2] == ["mcp_call", "worker_error"] and "fine_event" not in evs
    assert "sk-abcdefghijklmnop" not in json.dumps(st)
    srv.stop()


def test_doctor_flags_misconfig(tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, [])
    app.cfg.heartbeat_minutes = 0
    d = doctor.doctor(app)
    assert "heartbeat" in _ids(d, "warn")
    app.cfg.heartbeat_minutes = 30
    assert "heartbeat" in _ids(doctor.doctor(app), "ok")
    # missing key
    prov = app.cfg.providers[0]
    monkeypatch.delenv(prov.api_key_env, raising=False)
    d = doctor.doctor(app)
    assert f"key:{prov.name}" in _ids(d, "warn") and "providers" in _ids(d, "fail")
    assert not d["ok"]
    # token file readable by others
    tok = os.path.join(app.cfg.data_dir, "app_token")
    open(tok, "w").write("x")
    os.chmod(tok, 0o644)
    assert "perm:app_token" in _ids(doctor.doctor(app), "fail")
    os.chmod(tok, 0o600)
    assert "perm:app_token" not in _ids(doctor.doctor(app))
    # non-loopback bind
    class A:
        host = "0.0.0.0"
    app.appapi = A()
    assert "app_bind" in _ids(doctor.doctor(app), "fail")
    # unapproved mcp.json
    class M:
        locked = True
    app.mcp = M()
    assert "mcp_pin" in _ids(doctor.doctor(app), "warn")
    srv.stop()


def test_accessibility_check(tmp_path):
    app, srv = make_app(tmp_path, [])
    app.cfg.phone_enabled = True
    d = doctor.doctor(app)
    assert {"accessibility", "accessibility_bind"} & _ids(d)
    srv.stop()


def test_endpoints_and_diagnostics_have_no_secrets(tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, [])
    monkeypatch.setenv(app.cfg.providers[0].api_key_env, "sk-supersecretvalue1234567890abcdef")

    async def go():
        api, _ = make(tmp_path, on_diag=app._app_diag)
        await api.start()
        s, b = await req(api, "GET", "/v1/status")
        assert s == 200 and "uptime_s" in json.loads(b)
        s, b = await req(api, "GET", "/v1/doctor")
        assert s == 200 and "checks" in json.loads(b)
        s, b = await req(api, "GET", "/v1/diagnostics")
        d = json.loads(b)
        assert s == 200 and {"status", "doctor", "config", "errors"} <= set(d)
        assert "supersecretvalue" not in b.decode()
        assert d["config"]["providers"][0]["key_set"] is True
        s, _ = await req(api, "POST", "/v1/status")
        assert s in (404, 405)
        s, _ = await req(api, "GET", "/v1/status", token="bad")
        assert s in (401, 403)
        await api.stop()
        api2, _ = make(tmp_path)
        await api2.start()
        s, _ = await req(api2, "GET", "/v1/doctor")
        assert s == 404
        await api2.stop()
    run(go())
    srv.stop()


def test_redact_shapes():
    from solus.redact import redact
    gh = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
    cases = {
        "https://user:hunter2pw@h.example/x": "hunter2pw",
        f"https://{gh}@github.com/o/r.git": gh,
        "https://api.example.com/v1?key=SUPERKEY123&x=1": "SUPERKEY123",
        "GET /a?access_token=tok_abc123xyz": "tok_abc123xyz",
        "Cookie: session=abcdef123456; theme=dark": "abcdef123456",
        "Set-Cookie: sid=zzz999; Path=/": "zzz999",
        "session=abcd1234 and tok=q9w8e7": "abcd1234",
        "password=abc": "abc",
        "passwd: 'x1'": "x1",
        f"token {gh}": gh,
        "github_pat_" + "A" * 30: "A" * 30,
    }
    for text, secret in cases.items():
        out = redact(text)
        assert secret not in out, (text, out)
    assert redact("https://api.example.com/v1/chat") == "https://api.example.com/v1/chat"
    assert "a@b.com" in redact("mail a@b.com")


def test_last_errors_allowlist_and_base_url(tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, [])
    app.trace("worker_exception", id=4, title="Pay Alice 500", tool_args={"to": "bob"},
              error="ValueError: bad file /home/u/secret/plan.txt at https://x.example/p?key=ZZZ999")
    st = doctor.status(app)
    e = st["last_errors"][0]
    assert set(e) <= {"ts", "event", "id", "ok", "err_class", "err"}
    blob = json.dumps(st)
    for leak in ("Pay Alice", "bob", "/home/u", "ZZZ999", "plan.txt"):
        assert leak not in blob, leak
    assert e["err_class"] == "ValueError" and e["id"] == 4
    app.cfg.providers[0].base_url = "https://user:pw123456@host.example:8443/v1?key=QQQ111#frag"
    cfgd = doctor.diagnostics(app)["config"]["providers"][0]["base_url"]
    assert cfgd == "https://host.example:8443/v1"
    srv.stop()


def test_diagnostics_never_contains_key_values(tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, [])
    val = "sk-LIVEKEYVALUE0123456789abcdefXYZ"
    monkeypatch.setenv(app.cfg.providers[0].api_key_env, val)
    app.trace("llm_error", err=f"401 for key {val}")
    d = json.dumps(doctor.diagnostics(app))
    assert val not in d and "LIVEKEYVALUE" not in d
    srv.stop()


def test_permissions_cover_all_private_files_and_data_dir(tmp_path):
    app, srv = make_app(tmp_path, [])
    data = app.cfg.data_dir
    for name in ("secrets.json", "telegram_pairing.json", "solus.db", "log.jsonl", "mcp.json"):
        p = os.path.join(data, name)
        open(p, "w").write("{}")
        os.chmod(p, 0o640)
    os.chmod(data, 0o755)
    d = doctor.doctor(app)
    fails = _ids(d, "fail")
    assert {"perm:secrets.json", "perm:telegram_pairing.json"} <= fails
    assert {"perm:solus.db", "perm:log.jsonl"} <= _ids(d, "warn")
    assert "perm:mcp.json" not in _ids(d)          # config, not a secret
    assert "perm:data_dir" in _ids(d, "warn")
    os.chmod(data, 0o700)
    assert "perm:data_dir" not in _ids(doctor.doctor(app))
    srv.stop()


def test_bind_check_uses_the_real_socket(tmp_path):
    app, srv = make_app(tmp_path, [])

    class Sock:
        def getsockname(self):
            return ("0.0.0.0", 1)

    class Srv:
        sockets = [Sock()]

    class A:
        host = "127.0.0.1"          # config says loopback, socket says otherwise
        _server = Srv()
    app.appapi = A()
    assert "app_bind" in _ids(doctor.doctor(app), "fail")

    class Sock2(Sock):
        def getsockname(self):
            return ("127.0.0.1", 1)
    Srv.sockets = [Sock2()]
    assert "app_bind" in _ids(doctor.doctor(app), "ok")
    srv.stop()


def test_default_install_has_no_red_permission_checks(tmp_path):
    app, srv = make_app(tmp_path, [])
    d = doctor.doctor(app)
    assert not [c for c in d["checks"] if c["id"].startswith("perm:")
                and c["level"] == "fail"], d["checks"]
    srv.stop()


def test_the_doctor_says_which_providers_declare_a_window(tmp_path):
    """A provider with no declared context is never fitted (12-19).

    The system message is fitted to the window the provider declares; a zero
    is not a big number, it is no guard at all, and nothing said so.
    """
    from solus import doctor
    from test_core import make_app
    app, srv = make_app(tmp_path, [])
    try:
        for p in app.cfg.providers:
            p.context = 131072
        d = doctor.doctor(app)
        got = [c for c in d["checks"] if c["id"] == "window"]
        assert got and got[0]["level"] == "ok", got
        # one provider with no declared window, named
        app.cfg.providers[0].context = 0
        d = doctor.doctor(app)
        got = [c for c in d["checks"] if c["id"] == "window"]
        assert got and got[0]["level"] == "warn", got
        assert app.cfg.providers[0].name in got[0]["message"], got
        assert "not fitted" in got[0]["message"], got
    finally:
        srv.stop()
