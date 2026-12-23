"""A process that dies with a fatal signal leaves a stack (#538).

The five SIGBUS readings (#282) had no stack at all. A fatal signal kills the
process before any handler in this program can run, a core is the only record,
and the host pipes cores to apport, which is not installed - so there was
nothing to read and every reading cost a theory.

`faulthandler` is armed before the crash and writes from inside the signal, but
only where it is armed, and the worker is a separate process whose environment
is scrubbed (shellrun.scrub_env keeps only ENV_ALLOW), so arming the app alone
leaves the child blind - the #535 shape.

These tests start real processes and read the file. They do not call the
arming function in this process, because a module the suite imports must not
install a signal handler in the test process.
"""
import os
import signal
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # backend/
PY = sys.executable

CONFIG = """\
paths:
  data: {data}
providers:
  - name: p1
    base_url: http://127.0.0.1:9/v1
    api_key_env: STICK_P1_KEY
    model: test-model
services:
  app_api: true
allowed_users: []
telegram_token_env: STICK_TG_TOKEN
"""


def _env(**extra):
    env = dict(os.environ, PYTHONPATH=HERE, PYTHONDONTWRITEBYTECODE="1")
    env.pop("STICK_FAULTHANDLER", None)
    env.update({k: v for k, v in extra.items() if v is not None})
    return env


def _read(path):
    try:
        with open(str(path), encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def _wait_for(path, needle, timeout=30.0):
    end = time.time() + timeout
    while time.time() < end:
        text = _read(path)
        if needle in text:
            return text
        time.sleep(0.05)
    return _read(path)


def _config(tmp_path):
    data = tmp_path / "data"
    cfg = tmp_path / "config.yaml"
    cfg.write_text(CONFIG.format(data=data))
    return cfg, data


def test_a_process_that_dies_of_a_fatal_signal_leaves_a_stack(tmp_path):
    data = tmp_path / "data"
    driver = (
        "import os, signal\n"
        "from stick import crashdump\n"
        "crashdump.arm(os.environ['STICK_TEST_DATA'], 'driver')\n"
        "os.kill(os.getpid(), signal.SIGBUS)\n"
    )
    proc = subprocess.run([PY, "-c", driver], cwd=HERE,
                          env=_env(STICK_TEST_DATA=str(data)),
                          capture_output=True, text=True, timeout=120)
    text = _read(data / "crash.log")
    assert text, ("no crash.log was written: nothing armed a handler for a "
                  "fatal signal")
    # faulthandler spells the signal the way the C library does
    assert "Bus error" in text, text
    assert "Fatal Python error" in text, text
    assert "line " in text, "the dump named the signal but no frame:\n" + text
    assert proc.returncode != 0, proc.returncode


def test_the_app_arms_it_on_its_start_path(tmp_path):
    cfg, data = _config(tmp_path)
    proc = subprocess.Popen([PY, "-m", "stick", str(cfg)], cwd=str(tmp_path),
                            env=_env(), stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)
    try:
        text = _wait_for(data / "crash.log", "crashdump_armed")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=30)
    assert text, ("the app started and wrote no crash.log header: the arming "
                  "is not on the path the installed app takes")
    assert '"who": "app"' in text, text


def test_the_worker_arms_it_itself(tmp_path):
    cfg, data = _config(tmp_path)
    proc = subprocess.run([PY, "-m", "stick.workerd", "1"], cwd=str(tmp_path),
                          env=_env(STICK_WORKER_CONFIG=str(cfg)),
                          capture_output=True, text=True, timeout=120)
    text = _read(data / "crash.log")
    assert text, ("the worker started and wrote no crash.log header: the "
                  "child arms nothing of its own, and its environment is "
                  "scrubbed so it inherits nothing")
    assert '"who": "worker:1"' in text, text
    assert "crashdump_armed" in text, proc.stdout + proc.stderr


def test_the_switch_turns_it_off(tmp_path):
    cfg, data = _config(tmp_path)
    proc = subprocess.Popen([PY, "-m", "stick", str(cfg)], cwd=str(tmp_path),
                            env=_env(STICK_FAULTHANDLER="0"),
                            stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)
    try:
        proc.wait(timeout=45)
    except subprocess.TimeoutExpired:
        pass
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=30)
    text = _read(data / "crash.log")
    assert "crashdump_armed" not in text, (
        "STICK_FAULTHANDLER=0 still armed the dump:\n" + text)
