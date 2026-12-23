"""A check that cannot be taken is not a failure, and an empty notice is not
a message.

On his box a boot at 12:36:13 UTC sent two messages in the same second: a
363-character warning that the shell's confinement "could not be checked on
this machine (this check runs as solus, not as stick-shell)" and, beside it,
a message with no body at all. The same boot logged
"[sandbox] bubblewrap=yes case=proven shell=sandboxed probe=passed", and a
command through the product's own run path returned sandbox_state passed as
stick-shell. So the warning was false: doctor ran as the service user, could
not drop to the shell user, and reported the check it could not take as a
failed self-check - which is what woke him (main 12-16).
"""

import asyncio
import os
import pwd
import types

from test_core import make_app, run


def test_a_check_that_cannot_drop_is_a_skip_not_a_fail(monkeypatch):
    from stick import doctor

    class _Cfg:
        data_dir = ""

    real_pw = pwd.getpwnam

    def _pw(name):
        # the shell user exists and is somebody else, so the check would have
        # to drop - and this process is not root, so it cannot
        return types.SimpleNamespace(pw_uid=os.geteuid() + 1, pw_name=name)

    monkeypatch.setattr(doctor, "_target_user",
                        lambda cfg=None: ("stick-shell", "STICK_SHELL_USER"))
    monkeypatch.setattr(pwd, "getpwnam", _pw)
    try:
        rep = doctor.confinement_report(_Cfg())
    finally:
        monkeypatch.setattr(pwd, "getpwnam", real_pw)
    assert rep["level"] == "skip", rep["line"]
    assert rep["level"] != "fail"
    assert "could not be checked from here" in rep["line"], rep["line"]
    assert rep["confined"] is False


def test_an_empty_notice_is_never_sent(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})

    async def go():
        await app._say("")
        await app._say("   \n ")
        await app._say(None)
        await asyncio.sleep(0.1)

    try:
        run(go())
        said = [b for k, b in app.tg.sent if k == "text"]
    finally:
        srv.stop()
    assert said == [], said
