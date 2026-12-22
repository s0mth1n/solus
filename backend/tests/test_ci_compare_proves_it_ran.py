"""The CI gate proves it ran the suite, rather than reporting no new failures.

A compare step that reads a junit report and finds nothing in it says "no new
failures" - which is exactly what a collection crash, a missing file or a
broken import also say. These pin the three ways it could have passed on
nothing.
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "ci_compare.py")


def _run(tmp_path, junit_body=None, known_body="a\nb\n"):
    junit = tmp_path / "junit.xml"
    if junit_body is not None:
        junit.write_text(junit_body)
    known = tmp_path / "known.txt"
    if known_body is not None:
        known.write_text(known_body)
    # AN EMPTY MUST-RUN LIST, SAID EXPLICITLY (12-21): these tests are about
    # the floor and the red comparison, and the default path is the real list,
    # whose entries are not in these two-case reports.
    must = tmp_path / "must.txt"
    must.write_text("")
    return subprocess.run([sys.executable, SCRIPT, str(junit), str(known),
                           "2", str(must)],
                          capture_output=True, text=True,
                          env={**os.environ, "CI_COLLECTED_FLOOR": "2"})


def test_an_empty_report_is_not_a_pass(tmp_path):
    out = _run(tmp_path, '<?xml version="1.0"?><testsuites><testsuite tests="0"/></testsuites>')
    assert out.returncode == 2, out.stdout + out.stderr
    assert "below the floor" in out.stdout


def test_a_missing_report_is_not_a_pass(tmp_path):
    out = _run(tmp_path, None)
    assert out.returncode == 2, out.stdout + out.stderr
    assert "did not run" in out.stdout


def test_a_missing_known_red_list_is_not_a_pass(tmp_path):
    body = ('<?xml version="1.0"?><testsuites><testsuite tests="2">'
            '<testcase classname="tests.test_a" name="test_b"/>'
            '<testcase classname="tests.test_a" name="test_c"/></testsuite></testsuites>')
    out = _run(tmp_path, body, known_body=None)
    assert out.returncode != 0, out.stdout + out.stderr
    assert "known-red list is missing" in (out.stdout + out.stderr)


def test_a_real_report_with_a_new_failure_still_fails(tmp_path):
    body = ('<?xml version="1.0"?><testsuites><testsuite tests="2">'
            '<testcase classname="tests.test_a" name="test_b"><failure/></testcase>'
            '<testcase classname="tests.test_a" name="test_c"/></testsuite></testsuites>')
    out = _run(tmp_path, body)
    assert out.returncode == 1, out.stdout + out.stderr
    assert "NEW FAILURE" in out.stdout
