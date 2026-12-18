"""The install's no-op rule asks the process, not the files (main 12-18).

Measured on the box: the deploy wrapper checked out 804f7907, install.sh
compared that code with itself, concluded nothing had changed and left the old
process on e2e8a82d running while printing success. Only infra reading the
running sha from health caught it, and what it hides is a box that looks fine
until it goes deaf again.

So the rule asks the running process which build it is on - the app API's
/v1/health, answered out of the running process's own buildinfo - and compares
that with the commit on disk. The box here has a real API on a real port with
the real token file, so the case exercises the same route the deploy uses, and
each case turns that API's answer:

  reports an older build  -> restart, and name both builds
  reports this code       -> no restart
  on and nothing answers  -> restart: the files cannot vouch for the process
  app API off in config   -> no restart, and say the files are all it checked

The box's own install runs step 9 for real (systemd, the journal, the soak) at
over 95 s a run, which is why these take the SOLUS_TEST_FAST path; both paths
carry the same rule, must_restart_for_build.
"""
import http.server
import json
import os
import subprocess
import textwrap
import threading

from install_vps_support import *  # noqa: F401,F403


class _Api:
    """The app API as the install sees it: /v1/health with a bearer token."""

    def __init__(self):
        self.build = ""
        self.seen = []
        api = self

        class _H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):               # noqa: N802 - http.server API
                api.seen.append((self.path,
                                 self.headers.get("Authorization", "")))
                body = json.dumps({"ok": True, "build": api.build}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.srv = http.server.HTTPServer(("127.0.0.1", 0), _H)
        self.port = self.srv.server_address[1]
        self.thread = threading.Thread(target=self.srv.serve_forever,
                                       daemon=True)
        self.thread.start()

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()


def _box(tmp_path):
    repo = _repo(tmp_path, with_package=True)
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    _small_host_shim(bin_dir)
    _zfs_swap_shims(bin_dir)
    log = tmp_path / "systemctl.log"
    _shim(bin_dir, "systemctl", textwrap.dedent(f"""\
        #!/bin/sh
        echo "$@" >> {log}
        exit 0
    """))
    return repo, _env(tmp_path, repo, bin_dir), log


def _head_short(repo):
    return subprocess.run(["git", "-C", str(repo), "rev-parse", "--short",
                           "HEAD"], capture_output=True, text=True,
                          check=True).stdout.strip()


def _install(env):
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True, timeout=180)
    return r.returncode, r.stdout + r.stderr


def _point_the_box_at(tmp_path, api, on=True):
    """The box's config and token file, as a box that exposes the app API has
    them. The install writes app_api: false by default and leaves an existing
    config alone, so a box that turned it on is this edit plus the token the
    app writes when it first serves."""
    cfg = tmp_path / "root/etc/solus/config.yaml"
    text = cfg.read_text()
    assert "app_api: false" in text, text
    if on:
        text = text.replace("app_api: false", "app_api: true")
        if "app_port:" not in text:
            text = text.replace("  app_api: true",
                                "  app_api: true\n  app_port: %d" % api.port)
        cfg.write_text(text)
    data = tmp_path / "root/var/lib/solus/data"
    data.mkdir(parents=True, exist_ok=True)
    (data / "app_token").write_text("tok-123", encoding="utf-8")


def test_an_install_restarts_a_process_that_reports_an_older_build(tmp_path):
    """The defect, exactly: the files are right and the process is not.

    The first install puts the box up. The second finds the same code on disk
    and an API that says the process is on something else, which is what a
    deploy that checked out without restarting leaves behind. It must restart,
    and it must name the two builds that disagreed instead of reporting
    success over a stale process.
    """
    repo, env, log = _box(tmp_path)
    code, out = _install(env)
    assert code == 0, out
    assert "restart solus" in log.read_text(), out      # a first install starts it

    api = _Api()
    try:
        _point_the_box_at(tmp_path, api)
        api.build = "0" * 7
        log.write_text("")
        code, out = _install(env)
        assert code == 0, out
        assert api.seen and api.seen[0][0] == "/v1/health", api.seen
        assert api.seen[0][1] == "Bearer tok-123", api.seen
        assert "restart solus" in log.read_text(), out
        assert "0" * 7 in out, out                  # the build it reported
        assert _head_short(repo) in out, out        # and the one on disk
        assert "nothing changed: not restarting it" not in out, out
    finally:
        api.stop()


def test_an_install_leaves_a_process_that_reports_this_code_alone(tmp_path):
    """The other direction: a restart here is an interruption to a working
    agent for no gain, so a no-op has to stay a no-op when the process really
    is on the code on disk."""
    repo, env, log = _box(tmp_path)
    code, out = _install(env)
    assert code == 0, out

    api = _Api()
    try:
        _point_the_box_at(tmp_path, api)
        api.build = _head_short(repo)
        log.write_text("")
        code, out = _install(env)
        assert code == 0, out
        assert "nothing changed: not restarting it" in out, out
        assert "restart solus" not in log.read_text(), out
    finally:
        api.stop()


def test_an_install_restarts_when_the_api_is_on_and_says_nothing(tmp_path):
    """Silence from an API the box turned on is a fault, not a build. The files
    cannot vouch for the process there, so the run restarts and says why: the
    alternative is the defect, a green result over whatever happens to run."""
    repo, env, log = _box(tmp_path)
    code, out = _install(env)
    assert code == 0, out

    api = _Api()
    try:
        _point_the_box_at(tmp_path, api)
        api.stop()                       # the API is on in config and dead
        log.write_text("")
        code, out = _install(env)
        assert code == 0, out
        assert "restart solus" in log.read_text(), out
        assert "could not be asked" in out, out
    finally:
        pass


def test_an_install_does_not_restart_a_box_that_turns_the_api_off(tmp_path):
    """A box whose config says services.app_api: false - the install's own
    default - has no route to ask over, and no restart creates one.
    Interrupting a working agent there would buy nothing, so the files stay the
    evidence and the run says so plainly rather than letting the no-op look
    like proof."""
    repo, env, log = _box(tmp_path)
    code, out = _install(env)
    assert code == 0, out

    log.write_text("")
    code, out = _install(env)                   # app_api: false, as written
    assert code == 0, out
    assert "nothing changed: not restarting it" in out, out
    assert "restart solus" not in log.read_text(), out
    assert "the app API is off" in out, out
    assert "the files are all this run can check" in out, out
