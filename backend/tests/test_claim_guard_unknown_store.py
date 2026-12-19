"""The claim guard speaks for the store only when the store spoke.

Measured live on the lane head with the real NIM model (12-15): the message
"actually i meant the rivers of europe, not india" hit the memory prestep's
1.5s cap, the guard treated the unknown outcome as "the store did not
change", and the owner's whole answer was replaced by "That change did not
save on my side - memory still holds the old version." A cap or an error is
not evidence about the store, so a reply that claims nothing keeps its words;
a reply that claims a change still gets the failure line.
"""
from test_core import make_app

PLAIN = "The rivers of Europe shaped trade, borders and flood control."
CLAIMING = "I've updated your memory: you meant the rivers of Europe."


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "x"}] * 3})
    srv.stop()
    return app


def test_an_unknown_store_leaves_a_plain_answer_alone(tmp_path):
    app = _app(tmp_path)
    mid = 7
    app._claim_by_msg[mid] = {"kind": "correction", "changed": False,
                              "ok": False, "gone": 0, "unknown": True}
    assert app._claim_guard(PLAIN, mid) == PLAIN


def test_an_unknown_store_still_withdraws_a_claim(tmp_path):
    app = _app(tmp_path)
    mid = 8
    app._claim_by_msg[mid] = {"kind": "correction", "changed": False,
                              "ok": False, "gone": 0, "unknown": True}
    out = app._claim_guard(CLAIMING, mid)
    assert "did not save on my side" in out, out
    # THE SENTENCE IS NOT THE FACT (12-19): the fact is that the guard stood
    # the claim down. The claiming sentence is gone from the answer, and the
    # same reply with no claim behind it is left exactly as it was.
    assert CLAIMING not in out, out
    assert app._claim_guard(CLAIMING, 9999) == CLAIMING, (
        "the guard rewrote an answer that had no claim behind it")


def test_a_known_no_change_still_replaces_a_plain_correction_answer(tmp_path):
    app = _app(tmp_path)
    mid = 9
    app._claim_by_msg[mid] = {"kind": "correction", "changed": False,
                              "ok": True, "gone": 0}
    out = app._claim_guard(PLAIN, mid)
    assert "did not save on my side" in out, out
