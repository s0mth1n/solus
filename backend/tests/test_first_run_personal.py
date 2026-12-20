"""Row 105: a new user is walked into something useful on the first turn.

The machine setup (who may talk to it, provider, key, channel) already ran
in chat. What it never asked was the four things that make the box HIS:
name, timezone, quiet hours, approval mode - so the first real turn had no
idea who it was talking to or when to stay quiet. Those four are asked by
the code, one per message, and written to the config the next boot reads.
"""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from solus import firstrun  # noqa: E402


class _Cfg:
    def __init__(self):
        self.data_dir = tempfile.mkdtemp()
        self.timezone = "Asia/Calcutta"
        self.quiet_start, self.quiet_end = 23, 7
        self.approval_mode = "smart"
        self.name = ""
        self.allowed_users = []
        self.app_api = True
        self.telegram_on = False
        self.providers = []
        self._loaded_from = os.path.join(self.data_dir, "config.yaml")


class _App:
    def __init__(self):
        self.cfg = _Cfg()
        self._setup_mode = True


def _through_technical(app):
    for a in ("app", "groq", "sk-" + "x" * 30):
        firstrun.turn(app, a)


def test_the_four_personal_questions_are_asked_in_order(tmp_path):
    app = _App()
    _through_technical(app)
    seen = []
    for answer in ("Cormac", "Asia/Kolkata", "22-6", "manual"):
        out = firstrun.turn(app, answer)
        seen.append(out)
    assert "call you" in seen[0].lower() or "timezone" in seen[0].lower(), seen
    assert "timezone" in seen[0].lower(), seen[0]
    assert "quiet" in seen[1].lower(), seen[1]
    assert "ask before" in seen[2].lower(), seen[2]
    assert seen[3].startswith("Setup done"), seen[3]
    st = firstrun.load(app.cfg.data_dir)
    assert st["name"] == "Cormac"
    assert st["timezone"] == "Asia/Kolkata"
    assert (st["quiet_start"], st["quiet_end"]) == (22, 6)
    assert st["approval_mode"] == "manual"
    assert st["done"] is True
    # the running process follows what was just written
    assert app.cfg.name == "Cormac"
    assert app.cfg.timezone == "Asia/Kolkata"
    assert (app.cfg.quiet_start, app.cfg.quiet_end) == (22, 6)
    assert app.cfg.approval_mode == "manual"
    assert app._setup_mode is False


def test_the_answers_reach_the_config_the_next_boot_reads(tmp_path):
    app = _App()
    _through_technical(app)
    for answer in ("Cormac", "Europe/London", "23-7", "off"):
        firstrun.turn(app, answer)
    text = open(app.cfg._loaded_from).read()
    assert "timezone: Europe/London" in text, text
    assert "quiet_start: 23" in text and "quiet_end: 7" in text, text
    assert 'name: "Cormac"' in text, text
    assert "approval_mode: off" in text, text


def test_the_zone_question_does_not_invent_a_box_reading(monkeypatch,
                                                          tmp_path):
    """A box that states no zone has no reading to show him (main 12-20).

    firstrun._host_timezone falls back to the owner's zone so the question can
    offer him something, but the question used to say "This box says
    Asia/Calcutta" on a box that had said nothing at all. The guess is still
    offered; it is no longer dressed as the box's own answer.
    """
    monkeypatch.setattr(firstrun, "_ZONE_FILE", str(tmp_path / "absent"))
    monkeypatch.delenv("TZ", raising=False)
    assert firstrun._box_timezone() == ""
    key, q = firstrun.personal({"name": "Cormac"})
    assert key == "timezone", (key, q)
    assert "could not read one from this box" in q, q
    assert "This box says" not in q, q
    # THE OFFER IS THE POINT, NOT THE APOLOGY (main 12-20). The sentence that
    # names the guess is what makes "ok" one word here as it is on a box that
    # states a zone; without it the wording could go away and every test in
    # this file would still pass, which is what the reviewer found on #350.
    #
    # THE WHOLE SENTENCE, NOT THE VALUE (main 12-20, second look): "Asia/
    # Calcutta" is in this question's own examples, so asserting that the
    # guess appears in it passed even when the sentence named a different
    # zone - he would be shown UTC and "ok" would keep Asia/Calcutta. The
    # guess has to be the one in the offer.
    assert f"I would assume {firstrun._host_timezone()} -" in q, q
    # and the guess first-run would keep on "ok" is still there to confirm
    assert firstrun._host_timezone() == "Asia/Calcutta"


def test_a_bad_timezone_is_asked_again_and_nothing_is_stored(tmp_path):
    app = _App()
    _through_technical(app)
    firstrun.turn(app, "Cormac")
    out = firstrun.turn(app, "Atlantis/Nowhere")
    assert "IANA" in out, out
    assert "timezone" not in firstrun.load(app.cfg.data_dir), \
        firstrun.load(app.cfg.data_dir)
    assert "quiet" in firstrun.turn(app, "Asia/Kolkata").lower()


def test_quiet_hours_none_is_an_answer(tmp_path):
    app = _App()
    _through_technical(app)
    firstrun.turn(app, "Cormac")
    firstrun.turn(app, "Asia/Kolkata")
    out = firstrun.turn(app, "none")
    st = firstrun.load(app.cfg.data_dir)
    assert (st["quiet_start"], st["quiet_end"]) == (0, 0)
    assert "ask before" in out.lower(), out


def test_a_bad_approval_mode_is_asked_again(tmp_path):
    app = _App()
    _through_technical(app)
    for answer in ("Cormac", "Asia/Kolkata", "23-7"):
        firstrun.turn(app, answer)
    out = firstrun.turn(app, "sometimes")
    assert out == 'Say "smart", "manual" or "off".', out
    assert firstrun.load(app.cfg.data_dir).get("done") is None


def test_the_app_only_path_is_not_stuck_on_the_first_question(tmp_path):
    """allowed_users is stored as an empty list for an app-only box, and an
    empty list is falsy - so the first question repeated for ever and setup
    could not finish without Telegram."""
    app = _App()
    out = firstrun.turn(app, "app")
    assert "provider" in out.lower(), out


def test_one_message_answers_one_question(tmp_path):
    """The message that set the channel was also being stored as his name."""
    app = _App()
    firstrun.turn(app, "app")
    st = firstrun.load(app.cfg.data_dir)
    assert "name" not in st, st


def test_the_boxes_own_guess_is_offered_and_one_word_keeps_it(tmp_path):
    """Row 105 says ask. Asking is not the same as ignoring the box: the
    guess is named in the question and "ok" keeps it, so the answer is his
    either way."""
    app = _App()
    _through_technical(app)
    out = firstrun.turn(app, "Cormac")
    # THE GUESS IS NAMED, NOT THE SENTENCE (main 12-20): this asserted the
    # literal "This box says", which a box with no /etc/timezone cannot say
    # honestly, so the test was about the box's wording rather than about the
    # offer. What row 105 needs is the guess named and one word keeping it.
    assert firstrun._host_timezone() in out, out
    assert "say \"ok\" to keep" in out, out
    firstrun.turn(app, "ok")
    firstrun.turn(app, "ok")
    st = firstrun.load(app.cfg.data_dir)
    assert st["timezone"] == firstrun._host_timezone()
    assert (st["quiet_start"], st["quiet_end"]) == (23, 7)


def test_a_personal_answer_never_reopens_the_machine_questions(tmp_path):
    """Every personal answer is stored and the next question follows; the
    approval answer used to be stored as approval_mode and then asked again
    for ever."""
    app = _App()
    _through_technical(app)
    said = [firstrun.turn(app, a) for a in
            ("Cormac", "Asia/Kolkata", "23-7", "off")]
    assert "ask before" in said[2].lower(), said[2]
    assert said[3].startswith("Setup done"), said[3]
    assert firstrun.load(app.cfg.data_dir)["approval_mode"] == "off"
