"""Three readers that answered "there is none" when they had not managed to look.

An unreadable writes ledger read as "this task wrote nothing", an unreadable
backups folder read as "no restore point was taken", and an unreadable tasks
directory read as "no tasks". Each now raises Unreadable for a store that is
there and cannot be read, keeps the empty answer for a store that genuinely is
not there, and the answer surfaces say which of the two it is.
"""

import json
import os

import pytest

from solus import backupcheck, checkpoints, tools
from solus.unreadable import Unreadable


def _no_listdir(monkeypatch, err, only):
    """Fail listdir for one folder only: patching it globally breaks pytest's
    own tmp_path cleanup, which is a test bug that looks like a product bug."""
    real = os.listdir

    def boom(path="."):
        if str(path).startswith(str(only)):
            raise err
        return real(path)

    monkeypatch.setattr(os, "listdir", boom)


def test_an_unreadable_ledger_is_not_an_empty_one(tmp_path, monkeypatch):
    d = str(tmp_path)
    path = checkpoints._ledger_path(d)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("{ this is not json")
    with pytest.raises(Unreadable):
        checkpoints._read_ledger(d)


def test_a_ledger_that_was_never_written_is_still_empty(tmp_path):
    assert checkpoints._read_ledger(str(tmp_path)) == {}


def test_an_unreadable_tasks_folder_is_not_no_tasks(tmp_path, monkeypatch):
    os.makedirs(checkpoints._tasks_dir(str(tmp_path)), exist_ok=True)
    _no_listdir(monkeypatch, PermissionError(13, "Permission denied"),
                checkpoints._tasks_dir(str(tmp_path)))
    with pytest.raises(Unreadable):
        checkpoints.list_tasks(str(tmp_path))


def test_a_tasks_folder_that_was_never_made_is_still_empty(tmp_path):
    assert checkpoints.list_tasks(str(tmp_path)) == []


def test_an_unreadable_backups_folder_is_not_no_restore_point(tmp_path,
                                                             monkeypatch):
    os.makedirs(os.path.join(str(tmp_path), "backups"), exist_ok=True)
    _no_listdir(monkeypatch, PermissionError(13, "Permission denied"),
                os.path.join(str(tmp_path), "backups"))
    with pytest.raises(Unreadable):
        backupcheck.restore_points(str(tmp_path))


def test_a_backups_folder_that_was_never_made_is_still_empty(tmp_path):
    assert backupcheck.restore_points(str(tmp_path)) == []


def test_verify_does_not_raise_when_the_folder_cannot_be_read(tmp_path,
                                                             monkeypatch):
    """A restore check reports; it does not explode."""
    os.makedirs(os.path.join(str(tmp_path), "backups"), exist_ok=True)
    _no_listdir(monkeypatch, PermissionError(13, "Permission denied"),
                os.path.join(str(tmp_path), "backups"))
    out = backupcheck.verify(str(tmp_path))
    assert out["ok"] is False
    assert out["count"] == 0


class Ctx:
    def __init__(self, data):
        self._data = data

    def data_path(self, _rel):
        return self._data


def test_the_undo_tool_says_it_could_not_read_the_record(tmp_path,
                                                        monkeypatch):
    os.makedirs(checkpoints._tasks_dir(str(tmp_path)), exist_ok=True)
    _no_listdir(monkeypatch, PermissionError(13, "Permission denied"),
                checkpoints._tasks_dir(str(tmp_path)))
    man, why = tools._task_cp_pick(Ctx(str(tmp_path)), "last")
    assert man is None
    assert "could not read" in why
    assert "nothing to undo" not in why.lower()


def test_the_undo_tool_still_says_nothing_to_undo_when_it_looked(tmp_path):
    """The other direction: an empty record is still an honest 'nothing'."""
    man, why = tools._task_cp_pick(Ctx(str(tmp_path)), "last")
    assert man is None
    assert "nothing to undo" in why.lower()
