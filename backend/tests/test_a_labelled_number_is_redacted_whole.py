"""A labelled number written in groups is redacted whole (found under B16,
12-19).

redact() hides the value after a label ("card number is", "account number
is", "aadhaar is", "pin is"), and the value stopped at the first space. A
number written the way people write numbers - in groups - lost only its first
group: "my card number is 4111 1111 1111 1111" came out as "my card number is
[redacted] 1111 1111 1111", and the card pass after it could not see a card
in the twelve digits left. Measured on f730a30 in the stated-not-stored line
sent to his chat, which goes through Store.redact_text; the same function
scrubs history recall and the rows written to the messages table.
"""
import re

import pytest

from solus.redact import redact

LEAKS = [
    ("my card number is 4111 1111 1111 1111", "4111111111111111"),
    ("card number: 4111 1111 1111 1111 exp 12/29", "4111111111111111"),
    ("my account number is 1234 5678 9012 3456", "1234567890123456"),
    ("my aadhaar is 2345 6789 0123", "234567890123"),
    ("my pin is 1234 5678", "12345678"),
]


@pytest.mark.parametrize("text,number", LEAKS)
def test_no_group_of_a_labelled_number_survives(text, number):
    out = redact(text)
    groups = re.findall(r"\d{4}", number)
    left = [g for g in groups if g in out]
    assert not left, (out, left)
    assert "[redacted]" in out, out


@pytest.mark.parametrize("text,keep", [
    # the label's own value is still one token, and the words after it stay
    ("the gate code is 48291 and the wifi is slow", "and the wifi is slow"),
    ("passport number is K1234567 till 2031", "till 2031"),
    # a short number after a label is not a value (the 4+ rule holds)
    ("the code is 12 people long", "the code is 12 people long"),
])
def test_the_words_after_the_value_stay_readable(text, keep):
    assert keep in redact(text), redact(text)
