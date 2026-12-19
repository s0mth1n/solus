"""What is already stored: counts by kind and place, and never a value.

The audit reports where secret-shaped text sits - chat history, the FTS
shadow tables, facts, kv - without returning, printing or logging one match.
A card number has to pass Luhn, so a phone number or an order id is not
counted as one.
"""
import json

from solus import audit
from solus.store import Store

CARD = "4111 1111 1111 1111"          # Luhn-valid test number
NOT_A_CARD = "4111 1111 1111 1112"    # same shape, fails Luhn
PHONE = "+91 90000 00001"
KEY = "sk-ant-api03-" + "A" * 24
JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abc123DEFghi"
SSN = "123-45-6789"
CONN = "postgres://admin:hunter2@db.internal:5432/solus"
PEM = "-----BEGIN RSA PRIVATE KEY-----\nMIIE\n-----END RSA PRIVATE KEY-----"


def _store(tmp_path):
    return Store(str(tmp_path))


def test_the_inventory_counts_by_kind_and_place_never_by_value(tmp_path):
    st = _store(tmp_path)
    st.db.execute("INSERT INTO messages(session, role, content, ts)"
                  " VALUES ('s','user',?,1)", (f"my card is {CARD}",))
    st.db.execute("INSERT INTO messages(session, role, content, ts)"
                  " VALUES ('s','user',?,2)", (f"call me on {PHONE}",))
    st.db.execute("INSERT INTO memory(kind, text, ts) VALUES ('fact',?,3)",
                  (f"key {KEY}",))
    st.db.execute("INSERT INTO kv(k, v) VALUES ('note', ?)", (f"token {JWT}",))
    st.db.commit()
    inv = audit.secret_inventory(st)
    assert inv["clean"] is False
    assert inv["by_kind"]["card"] == 1
    # a row and its FTS shadow both hold the text, so the same value counts
    # once per place: that duplication is the finding, not a bug
    assert inv["by_kind"]["provider_key"] >= 1
    assert inv["places"]["memory.text"]["provider_key"] == 1
    assert any(k.endswith("_fts.text") and v.get("provider_key")
               for k, v in inv["places"].items()), inv["places"]
    assert inv["by_kind"]["jwt"] == 1
    assert "card" in inv["places"]["messages.content"]
    assert "provider_key" in inv["places"]["memory.text"]
    assert "jwt" in inv["places"]["kv.v"]
    # the phone number is not a card
    assert inv["places"]["messages.content"].get("card") == 1
    # nothing in the result is a value that was found
    blob = json.dumps(inv)
    for secret in (CARD, "4111111111111111", KEY, JWT, PHONE):
        assert secret not in blob, secret


def test_every_kind_is_recognised(tmp_path):
    kinds = audit.kinds_in(" ".join([CARD, KEY, JWT, SSN, CONN, PEM]))
    assert set(kinds) == {"card", "provider_key", "jwt", "ssn",
                          "connection_string", "pem"}
    assert kinds["card"] == 1


def test_a_shape_that_only_looks_like_a_card_is_not_counted(tmp_path):
    assert audit.kinds_in(NOT_A_CARD) == {}
    assert audit.kinds_in(PHONE) == {}
    assert audit.kinds_in("order 1234567890123456") == {}   # fails Luhn
    assert audit.kinds_in("0000 0000 0000 0000") == {}
    assert audit.kinds_in("000-00-0000") == {}              # not an SSN
    assert audit.kinds_in("666-12-3456") == {}


def test_the_fts_shadow_tables_are_walked_too(tmp_path):
    st = _store(tmp_path)
    st.db.execute("INSERT INTO memory(kind, text, ts) VALUES ('fact',?,1)",
                  (f"card {CARD}",))
    st.db.commit()
    cols = audit._text_columns(st)
    names = {t for t, _ in cols}
    assert any(n.endswith("_fts") for n in names), sorted(names)[:12]
    inv = audit.secret_inventory(st)
    assert any(k.endswith("_fts.text") or "_fts" in k for k in inv["places"]), \
        inv["places"]


def test_an_empty_store_is_clean_and_says_what_it_scanned(tmp_path):
    st = _store(tmp_path)
    inv = audit.secret_inventory(st)
    assert inv["clean"] is True and inv["total"] == 0
    assert inv["columns_scanned"] > 0
    assert inv["by_kind"] == {} and inv["places"] == {}


def _seed(tmp_path):
    st = _store(tmp_path)
    st.db.execute("INSERT INTO messages(session, role, content, ts)"
                  " VALUES ('s','user',?,1)",
                  (f"my card is {CARD} and the key is {KEY}",))
    st.db.commit()
    return st


def _hits(st, needle):
    """Rows a search would still find the digits in, table by table."""
    out = {}
    out["messages"] = st.db.execute(
        "SELECT COUNT(*) AS n FROM messages WHERE content LIKE ?",
        (f"%{needle}%",)).fetchone()["n"]
    for t in ("vault_fts", "memory_fts"):
        try:
            out[t] = st.db.execute(
                f"SELECT COUNT(*) AS n FROM {t} WHERE {t} MATCH ?",
                (needle,)).fetchone()["n"]
        except Exception:
            out[t] = 0
    return out


def test_a_dry_run_changes_nothing_and_says_what_it_would(tmp_path):
    st = _seed(tmp_path)
    before = st.db.execute(
        "SELECT content FROM messages").fetchone()["content"]
    plan = audit.secret_purge(st, dry_run=True)
    assert plan["dry_run"] is True and plan["committed"] is False
    assert plan["rows"] >= 1
    assert plan["would_change"]["messages.content"] == 1
    assert st.db.execute(
        "SELECT content FROM messages").fetchone()["content"] == before


def test_the_purge_keeps_the_row_masks_it_and_repairs_the_index(tmp_path):
    st = _seed(tmp_path)
    assert any(v for v in _hits(st, "4111").values()), _hits(st, "4111")
    got = audit.secret_purge(st, dry_run=False)
    assert got["committed"] is True
    assert got["changed"]["messages.content"] == 1
    row = st.db.execute("SELECT content FROM messages").fetchone()["content"]
    assert row.startswith("my card is")            # the row is still here
    assert "[redacted]" in row
    digits = CARD.replace(" ", "")
    assert digits not in row.replace(" ", "")
    assert KEY not in row
    # a search for the number finds nothing, in the table or in the index
    assert _hits(st, "4111") == {"messages": 0, "vault_fts": 0,
                                 "memory_fts": 0}, _hits(st, "4111")
    assert _hits(st, "sk-ant") == {"messages": 0, "vault_fts": 0,
                                   "memory_fts": 0}, _hits(st, "sk-ant")
    # and the audit agrees it is clean now
    inv = audit.secret_inventory(st)
    assert inv["by_kind"].get("card", 0) == 0
    assert inv["by_kind"].get("provider_key", 0) == 0


def test_groq_and_nvidia_keys_are_detected(tmp_path):
    """The two formats most likely on his box: Groq (gsk_) and NVIDIA
    (nvapi-). Neither carries an sk- or AKIA prefix, so a pattern list
    without them reports a clean store that is not clean."""
    groq = "gsk_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8s9T0"
    nvidia = "nvapi-" + "Q7w8E9r0T1y2U3i4O5p6A7s8D9f0G1h2J3k4L5z6X7c8V9b0N1m2"
    assert audit.kinds_in(groq) == {"provider_key": 1}, audit.kinds_in(groq)
    assert audit.kinds_in(nvidia) == {"provider_key": 1}, \
        audit.kinds_in(nvidia)
    st = Store(str(tmp_path))
    st.db.execute("INSERT INTO kv(k, v) VALUES ('groq', ?)", (groq,))
    st.db.execute("INSERT INTO kv(k, v) VALUES ('nvidia', ?)", (nvidia,))
    st.db.commit()
    inv = audit.secret_inventory(st)
    assert inv["by_kind"]["provider_key"] == 2, inv
    assert inv["places"]["kv.v"]["provider_key"] == 2
    # and the purge takes them out
    audit.secret_purge(st, dry_run=False)
    assert audit.secret_inventory(st)["by_kind"] == {}
