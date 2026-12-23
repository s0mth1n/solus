"""Every destination kind the shell egress port knows, one command each.

Ported from block/goose egress_inspector.rs (extract_destinations,
detect_direction, extract_domain_from_url). The port carries eleven kinds and
the existing test samples two of them (`"url" in kinds and "git_remote" in
kinds`), so a kind that fell out of the list would be quiet. This walks the
list the way test_gmail_html_text walks the block set: one case per kind, so a
dropped kind is red rather than missing.
"""

import pytest

from stick.egress import shell_destinations

CASES = [
    ("url", "curl -sS https://example.com/report"),
    ("git_remote", "git clone git@github.com:someone/repo.git"),
    ("s3_bucket", "aws s3 cp notes.txt s3://my-bucket/notes.txt"),
    ("gcs_bucket", "gsutil cp notes.txt gs://my-bucket/notes.txt"),
    ("scp_target", "scp notes.txt host.example.com:/tmp/notes.txt"),
    ("ssh_target", "ssh host.example.com"),
    ("docker_registry", "docker push registry.example.com/app:1"),
    ("generic_network", "nc files.example.com 21"),
    ("package_publish", "npm publish"),
    ("package_publish", "cargo publish"),
]


@pytest.mark.parametrize("kind,command", CASES)
def test_a_destination_of_each_kind_is_extracted(kind, command):
    kinds = [d["kind"] for d in shell_destinations(command)]
    assert kind in kinds, (command, kinds)


def test_every_destination_carries_a_domain():
    for _, command in CASES:
        for d in shell_destinations(command):
            assert d["domain"], d


def test_a_command_that_names_nothing_finds_nothing():
    assert shell_destinations("ls -la /tmp && echo hello") == []
