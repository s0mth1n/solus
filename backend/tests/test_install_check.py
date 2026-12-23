"""The install runs its evidence check, and only where a channel can reach.

THE SEVEN TESTS THAT USED TO LIVE HERE ARE GONE (12-18). They drove the
Telegram-era check: a Bot API stand-in, `evidence(..., api=...)`, a `turns`
table row reaching "answered", and sentences like "no turn was recorded" and
"no bot token". a4715b90 replaced that check with one that posts through the
app's own inbound handler over loopback and reads the answer back from the
app's record, and ab5b9619 put that design's tests in
tests/test_install_check_is_silent.py. Nothing in the check sends him a
message or opens the live store any more, so the seven were asserting a design
that had been removed: six died on `TypeError: evidence() got an unexpected
keyword argument 'api'`, and the seventh on text and a code the check no longer
produces ("no bot token" is now "no token", and an unprovable box is BLOCKED,
exit 3, not FAIL).

Two intents those tests carried were still worth having, and one of them was
not carried over:

  * a turn answered before ours is not our evidence - now pinned in the silent
    file, against the real app;
  * a refusal carries the app's own status - NOT pinned, because the check
    gets it wrong today: a wrong app token is reported as "the app API is not
    listening on ... (HTTPError)", which points the reader at a process that is
    running fine. That is a defect in the check, not in a test, and it is
    reported rather than papered over here.

What is left in this file is the deploy guard.
"""
import os


def test_the_install_runs_it_only_when_a_channel_can_reach_the_agent():
    """The step exists, and it is not run for a box whose channel is not
    reachable: that box is his token to fix, and the install already says so."""
    script = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "..", "deploy", "install.sh")
    text = open(script).read()
    assert "-m stick --install-check" in text, text[-400:]
    call = text.index("-m stick --install-check")
    guard = text.rindex('status:    ok', 0, call)
    assert call - guard < 400, "the check is not behind the channel guard"
