# Drop a real Hinglish voice note here

This folder is for recordings, not code. Put a note in it and run:

    cd backend && python3 scripts/voice_roundtrip.py --front-door

It prints, for every note here, what each configured engine heard word for
word, where the engines disagree, and what the product would say.

What belongs here: a **real** note from him - a Telegram voice note
(ogg/opus) is the ideal input, because that is the container the product
actually receives. Synthetic audio proves the command works; it proves nothing
about the accent, and the offline engine's Hinglish gap was measured on real
recordings (docs/ASR-LOCAL.md).

Nothing in the suite reads this folder, so a note left here cannot break a
test run, and it is not committed unless someone adds it deliberately.
