"""One test per sink the literal scrub feeds, with a REGISTERED literal.

A key-shaped input (sk-..., ghp_...) is redacted by _CHAT_SHAPES and
secrets.scrub whether or not the literal loop ran. That is why the J1 proof
has to shut the shape gate as well, and why a per-sink test must register a
plain value: a registered literal is the only input that pins the loop
rather than the shape gate.

Chat and logs already have checks (J1, J2). These two sinks had none:
redact_credentials() is what tool results and egress pass through, and
redact() is the model path.
"""
from solus import redact

VALUE = "zzq-parity-sink-value-77"


def _masked_by(fn):
    """Register, scrub, and put the registry back exactly as it was.

    register_secret writes into the module-global _LITERALS, so a test that
    leaves its value behind would hand a later test a literal its author
    never asked for - and a bite that reds for that reason is a red nobody
    can trust. The snapshot restores the set itself, not just this value.
    """
    before = set(redact._LITERALS)
    redact.register_secret(VALUE)
    try:
        out = fn("the value was " + VALUE + " in it")
    finally:
        redact._LITERALS.clear()
        redact._LITERALS.update(before)
    assert VALUE not in out, out
    assert set(redact._LITERALS) == before, "the registry was not restored"


def test_a_registered_literal_is_masked_in_tool_results_and_egress():
    """redact_credentials(): the sink behind tool results and egress."""
    _masked_by(redact.redact_credentials)


def test_a_registered_literal_is_masked_on_the_model_path():
    """redact(): the sink behind model input."""
    _masked_by(redact.redact)
