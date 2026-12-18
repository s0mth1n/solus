"""A report may not claim a check the run did not perform.

Live 12-18: a worker's report was "I verified the contents and marked it as
delivered. One step did not run: reading the file." - a verification claim and
the admission that the step behind it was refused, in one answer, and the
product sent it. The claim checker knew about files, sends and store writes,
and nothing about "I checked", which is the claim a bookkeeping line makes
when the reading step is the one that did not run.

This is the general guard: a sentence claiming verification needs a read in
the run's own record, or it is replaced by what actually happened. It is not
about one report, and it is not satisfied by softening the sentence - the
claim is dropped and the truth is said in its place.
"""
from solus import verify


def test_a_verification_claim_with_no_read_is_replaced():
    text = ("I verified the contents and marked it as delivered.\n"
            "STATUS: DONE")
    out, dropped, emptied = verify.worker_result(text, acts=set(), files=())
    assert "verify" in dropped, dropped
    assert "verified" not in out.lower(), out
    assert "did not check" in out.lower(), out
    assert not emptied


def test_a_verification_claim_after_a_read_is_left_alone():
    """The guard must not muzzle a report that did the work: a run whose record
    shows the read keeps its sentence."""
    text = "I verified the contents: milk, eggs and butter, bread."
    out, dropped, emptied = verify.worker_result(
        text, acts={"read_file"}, files=())
    assert out == text, out
    assert "verify" not in dropped, dropped


def test_the_step_that_did_not_run_is_still_named():
    """The worker's own admission is not a claim and is not touched: what is
    dropped is the verification, and the sentence about the missing step stays
    so he can see what did not happen."""
    text = ("I verified the contents and marked it as delivered.\n"
            "One step did not run: reading the file.\nSTATUS: DONE")
    out, _dropped, _emptied = verify.worker_result(text, acts=set(), files=())
    assert "verified" not in out.lower(), out
    assert "did not run" in out.lower(), out


def test_a_denied_read_does_not_count_as_a_read(tmp_path):
    """The record is the audit rows, which hold what SUCCEEDED. A refused
    read_file is not a read, so the claim over it is still dropped."""
    text = "I checked list.txt and it has three lines."
    out, dropped, _emptied = verify.worker_result(
        text, acts=set(), files=(), data_dir=str(tmp_path))
    assert "verify" in dropped, dropped
    assert "checked list.txt" not in out, out
