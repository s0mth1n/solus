"""The line that takes a claim back is owed to the answer, not a substitute.

The memory-claim guard stripped the sentences that named the change and
rejoined the survivors with single spaces, so a correction to one sentence
flattened every newline in the reply; and an answer whose every sentence named
the change was replaced by "That change did not save on my side" outright. The
line is true and it is owed. It is not the answer.

Measured here: what he receives, and the shape it arrives in.
"""
from test_core import make_app

# one claiming sentence, then a list that has nothing to do with the claim
ANSWER = ("I've updated your memory: the electrician is coming at 4pm on "
          "Sunday.\n"
          "\n"
          "- the boiler service is booked for the 21st\n"
          "- the keys go back on the 30th\n")


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "x"}] * 3})
    srv.stop()
    return app


def test_the_list_survives_the_withdrawal_and_keeps_its_lines(tmp_path):
    app = _app(tmp_path)
    mid = 11
    app._claim_by_msg[mid] = {"kind": "correction", "changed": False,
                              "ok": True, "gone": 0}
    out = app._claim_guard(ANSWER, mid)
    assert "did not save on my side" in out, out
    # the sentences that claimed nothing are still there, line for line
    assert "- the boiler service is booked for the 21st" in out, out
    assert "- the keys go back on the 30th" in out, out
    assert ("- the boiler service is booked for the 21st\n"
            "- the keys go back on the 30th") in out, out
    # the claim itself is gone
    assert "I've updated your memory" not in out, out
    # and the line is said once
    assert out.count("did not save on my side") == 1, out


def test_a_forget_line_keeps_an_unrelated_paragraph(tmp_path):
    app = _app(tmp_path)
    mid = 12
    app._claim_by_msg[mid] = {"kind": "forget", "changed": False,
                              "ok": False, "gone": 0}
    body = ("I've deleted that from memory.\n"
            "\n"
            "The van is booked for Monday at 9.\n")
    out = app._claim_guard(body, mid)
    assert "did not delete on my side" in out, out
    assert "The van is booked for Monday at 9." in out, out
    assert "I've deleted that from memory" not in out, out
