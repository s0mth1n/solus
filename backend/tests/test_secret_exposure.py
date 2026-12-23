"""Does any current secret value sit somewhere it should not? The check an
audit does by hand, done on the machine: the journal's command lines, the
product's log, the store, the out folder and the backups.

It must never print the value - that would put it in the very place the check
looks - and a check that could not run is not a pass.
"""
from stick import doctor

SECRET = "gsk_" + "k" * 40


class _Cfg:
    def __init__(self, data_dir=""):
        self.data_dir = data_dir


def _clean_journal(monkeypatch):
    monkeypatch.setattr(doctor, "_journal_hits",
                        lambda *a, **k: ({}, "this boot"))


def test_a_secret_in_the_log_is_reported_by_location_and_never_by_value(
        tmp_path, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", SECRET)
    _clean_journal(monkeypatch)
    data = tmp_path / "data"
    data.mkdir()
    (data / "log.jsonl").write_text(
        '{"event":"call","args":"%s"}\n' % SECRET, encoding="utf-8")
    rep = doctor.secret_exposure(_Cfg(str(data)))
    assert rep["level"] == "warn", rep
    assert any("log.jsonl" in f for f in rep["found"]), rep["found"]
    assert SECRET not in rep["line"]
    assert all(SECRET not in f for f in rep["found"])


def test_a_command_line_in_the_journal_is_named_as_the_place(tmp_path,
                                                             monkeypatch):
    monkeypatch.setenv("STICK_TG_TOKEN", "12345:" + "a" * 35)
    monkeypatch.setattr(doctor, "_journal_hits",
                        lambda *a, **k: ({"the journal: a command line": 2},
                                         "this boot"))
    rep = doctor.secret_exposure(_Cfg(str(tmp_path)))
    assert rep["level"] == "warn"
    assert any("command line" in f for f in rep["found"]), rep["found"]
    assert "this boot" in rep["line"]


def test_a_clean_box_says_what_window_it_covered(tmp_path, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", SECRET)
    _clean_journal(monkeypatch)
    data = tmp_path / "data"
    data.mkdir()
    (data / "log.jsonl").write_text('{"event":"fine"}\n', encoding="utf-8")
    rep = doctor.secret_exposure(_Cfg(str(data)))
    assert rep["level"] == "ok", rep
    assert "this boot" in rep["line"] and "data folder" in rep["line"]


def test_a_journal_that_cannot_be_read_is_not_a_pass(tmp_path, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", SECRET)
    monkeypatch.setattr(doctor, "_journal_hits",
                        lambda *a, **k: (None, "the journal could not be read"))
    rep = doctor.secret_exposure(_Cfg(str(tmp_path)))
    assert rep["level"] == "warn", rep
    assert "could not be looked for" in rep["line"]
    assert "not known to be clean" in rep["line"]


def test_nothing_to_look_for_is_said_plainly(tmp_path, monkeypatch):
    for name in ("GROQ_API_KEY", "STICK_TG_TOKEN", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(doctor, "_env_file", lambda: str(tmp_path / "none"))
    monkeypatch.setenv("STICK_GIT_TOKEN_FILE", str(tmp_path / "none-token"))
    monkeypatch.setattr(doctor, "STICK_GIT_TOKEN_FILE", "", raising=False)
    rep = doctor.secret_exposure(_Cfg(str(tmp_path)))
    assert rep["level"] in ("skip", "ok", "warn"), rep
    assert SECRET not in rep["line"]


def test_the_line_has_no_unfilled_placeholder(tmp_path, monkeypatch):
    """Seen on his VPS: the found branch printed a literal '{fwindow}'
    because the window sentence was not an f-string."""
    monkeypatch.setenv("GROQ_API_KEY", SECRET)
    monkeypatch.setattr(doctor, "_journal_hits",
                        lambda *a, **k: ({"the journal: a command line": 2},
                                         "this boot"))
    rep = doctor.secret_exposure(_Cfg(str(tmp_path)))
    assert "{" not in rep["line"] and "}" not in rep["line"], rep["line"]
    assert "this boot" in rep["line"] and "data folder" in rep["line"]


def test_with_no_data_folder_the_line_says_so_instead_of_going_blank(
        tmp_path, monkeypatch):
    """Seen on his VPS: called without a config the window sentence ended
    'and .' because nothing had named a data folder."""
    monkeypatch.setenv("GROQ_API_KEY", SECRET)
    _clean_journal(monkeypatch)
    rep = doctor.secret_exposure(_Cfg(""))
    assert rep["level"] == "ok", rep
    assert "no data folder was named" in rep["line"], rep["line"]
    assert "and ." not in rep["line"], rep["line"]
