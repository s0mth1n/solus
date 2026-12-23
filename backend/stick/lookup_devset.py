"""A lookup-routing dev set, written from the class table in stick/lookup.py.

Never from the 50-question exam: an item carries the class the table gives it,
the band for L, and the boundary that decides it, so a disagreement is a
disagreement with a stated reason. Phrasing varies on purpose, because the
class has to survive rephrasing, not the wording.
"""

ITEMS = [
    {"ask": "what's diesel going for in pune", "class": 'L', "band": 'intraday', "why": "a pump's price, owned outside, moves without telling us; no time word needed"},
    {"ask": 'diesel rate', "class": 'L', "band": 'intraday', "why": 'same class as the sentence above, phrased as a noun'},
    {"ask": 'is it raining right now', "class": 'L', "band": 'daily', "why": 'weather is a live value; the time word is freshness, not the classifier'},
    {"ask": 'how much is gold per gram today', "class": 'L', "band": 'intraday', "why": 'a market value with a clock and no notification channel'},
    {"ask": 'which flights are running pune to delhi tomorrow', "class": 'L', "band": 'daily', "why": "status and fares are live; tomorrow's schedule is not in any store"},
    {"ask": "what's the hdfc savings account rate", "class": 'L', "band": 'quarterly', "why": 'a published rate: live by default, slow band'},
    {"ask": 'who is the coach of the indian team now', "class": 'L', "band": 'event', "why": 'a role holder, until the next event, unknowable in advance'},
    {"ask": "what's the capital of australia today", "class": 'S', "why": 'a time word on a stable fact is a freshness request, not a class'},
    {"ask": 'how many days until the 25th', "class": 'S', "why": 'arithmetic on a date he gave: no live value anywhere in it'},
    {"ask": 'how does a diesel engine work', "class": 'S', "why": 'settled explanation, nothing to retrieve'},
    {"ask": 'what did i pay for diesel last week', "class": 'R', "why": 'his own record: a web answer would answer a different question'},
    {"ask": 'what did you say the rate was', "class": 'R', "why": 'our own past answer, answered as what we said'},
    {"ask": 'when is my gst filing due', "class": 'R', "why": 'his deadline as he told us; the statutory date beside it is L'},
]
