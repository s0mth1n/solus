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
PHONE = "REDACTED"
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
