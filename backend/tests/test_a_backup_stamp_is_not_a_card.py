"""A backup's time stamp is not hidden as a card number (it was, whenever its
digits passed Luhn: the restore list showed a name he could not pick)."""
from stick import redact

NAME = "pre-migration-tasks.ack_sent-20261223-093638.db"   # passes Luhn


def test_the_stamp_in_a_backup_name_stays():
    assert redact._luhn_ok("20261223093638"), "the example no longer shows it"
    assert redact.redact(NAME) == NAME
    assert redact.log_text(NAME) == NAME


def test_a_card_is_still_hidden():
    for card in ("4111111111111111", "4111-1111-1111-1111",
                 "3782 822463 10005", "3056-930902-5904"):
        assert "[redacted]" in redact.redact("pay with " + card), card
        assert "[redacted]" in redact.log_text("pay with " + card), card


def test_a_stamp_with_an_impossible_date_is_judged_as_digits():
    # not a date, so the card rule decides as before
    assert not redact._is_stamp("20261399-093638")
