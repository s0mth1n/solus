"""Does a stored secret reach the model through the recall paths?

The store masks nothing on read: a fact is handed back as he said it, and
that is deliberate - the model needs his own gate code to answer a question
about it. So the question is not whether recall returns the value, it is
whether the value leaves the device for a provider. Two layers, measured
here:

1. the recall paths themselves return the stored text verbatim (recall,
   recall_answer, recall_why, render_recall_why, memory_dump, pinned rows,
   the conflict path). Nothing masks it there.
2. every provider call scrubs the whole message list on the way out
   (llm._egress -> redact.scrub_messages), system prompt included, so a
   credential shape or a registered secret never reaches a provider.

The tests below plant a canary in the store, build the message list exactly
the way the front prompt does, and assert the canary is gone from what would
be sent. The last test pins what deliberately stays: a prose value he typed
himself ("the gate code is 48291") is not a credential, and scrubbing it made
the model blind to the one number the message was about.
"""

from solus.redact import scrub_messages
from solus.store import Store, render_recall_why

NOW = 1_800_000_000.0
DAY = 86400.0
CANARY = "ghp_9fKq2LmZpR4tXv7Bn8Ws3Yc6Jd1Hg5Ae0Ui2"
AWS = "AKIAIOSFODNN7EXAMPLE"


def _add(st, text, days, trust="owner"):
    rid = st.remember("fact", text, source="chat", trust=trust)
    st.db.execute("UPDATE memory SET ts=? WHERE id=?", (NOW - days * DAY, rid))
    st.db.commit()
    return rid


def _prompt_payload(lines):
    """The shape agent._front_messages builds: every memory line as a bullet
    in the system message, then the scrub that runs before a provider call."""
    system = "You are Instinct.\n\nWhat I remember:\n" + "\n".join(
        f"- {m}" for m in lines) + "\n"
    payload = [{"role": "system", "content": system},
               {"role": "user", "content": "what is my deploy token"}]
    scrubbed, changed = scrub_messages(payload)
    return payload, scrubbed, changed


def _lines(st, query):
    """Every recall path the front prompt or the why-view can draw from."""
    out = []
    out += st.recall(query, now=NOW)
    out += st.recall_answer(query, now=NOW)
    why = st.recall_why(query, now=NOW)
    out += why["lines"]
    out.append(render_recall_why(why))
    out += [str(r) for r in st.memory_dump(15)]
    return out


def test_the_recall_paths_hand_back_the_row_and_egress_scrubs_it(tmp_path):
    st = Store(str(tmp_path))
    _add(st, f"the deploy token is {CANARY}", 2)
    _add(st, f"the aws key is {AWS}", 3)

    lines = _lines(st, "deploy token")
    assert any(CANARY in ln for ln in lines), lines

    raw, scrubbed, changed = _prompt_payload(lines)
    assert CANARY in raw[0]["content"]
    assert CANARY not in scrubbed[0]["content"]
    assert AWS not in scrubbed[0]["content"]
    assert changed >= 1


def test_a_pinned_row_does_not_ride_out_on_the_pin(tmp_path):
    st = Store(str(tmp_path))
    rid = _add(st, f"the deploy token is {CANARY}", 2)
    st.memory_pin(rid, True)
    lines = _lines(st, "deploy token")
    assert any(CANARY in ln for ln in lines), lines
    _raw, scrubbed, _n = _prompt_payload(lines)
    assert CANARY not in scrubbed[0]["content"]


def test_the_conflict_path_does_not_carry_the_old_value_out(tmp_path):
    st = Store(str(tmp_path))
    _add(st, f"the deploy token is {CANARY}", 5)
    _add(st, "the deploy token is swordfish9", 1)
    why = st.recall_why("deploy token", now=NOW)
    lines = list(why["lines"]) + [render_recall_why(why)]
    _raw, scrubbed, _n = _prompt_payload(lines)
    assert CANARY not in scrubbed[0]["content"]


def test_a_group_turn_never_writes_the_secret_to_private_memory(tmp_path):
    from solus import groups
    st = Store(str(tmp_path))
    groups.enable(st, 7, title="family", triggers=["919000000001"])
    tok = groups.set_current(7, owner=True, from_id="919000000001",
                             from_name="tester")
    try:
        got = st.remember("fact", f"the deploy token is {CANARY}",
                          source="chat", trust="owner")
    finally:
        groups.reset(tok)
    assert got == 0, got
    assert not any(CANARY in ln for ln in _lines(st, "deploy token"))


def test_a_prose_value_he_typed_still_reaches_the_model(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "the gate code is 48291", 2)
    lines = st.recall("gate code", now=NOW)
    _raw, scrubbed, _n = _prompt_payload(lines)
    assert "48291" in scrubbed[0]["content"], scrubbed[0]["content"]


def test_the_real_provider_request_never_carries_the_canary(tmp_path):
    """Driven through an actual turn against a mock provider, not a
    hand-built payload. The mock records the body it received, so this goes
    red if the front prompt stops being assembled through the recall path or
    if the egress scrub stops running before a provider call - the two things
    the hand-built payload above cannot see. Verified by disabling
    llm._egress: this test fails, and passes again when it is restored."""
    from tests.test_core import make_app, run

    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}] * 4})
    app.store.remember("fact", f"the deploy token is {CANARY}",
                       source="chat", trust="owner")
    run(app.handle({"text": "what is my deploy token", "message_id": 1}))
    srv.stop()
    assert srv.requests, "no provider call was made at all"
    blob = "\n".join(str(r) for r in srv.requests)
    assert CANARY not in blob, blob[:600]
    assert any(CANARY in ln
               for ln in app.store.recall_answer("deploy token"))
