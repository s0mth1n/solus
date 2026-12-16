# How well it hears him: measured, not assumed

Two real ogg recordings, both from a speaker who mixes Indian English with
Hinglish, run through the request this code builds (Groq whisper-large-v3,
Hinglish prompt, no forced language). The responses are in
`backend/tests/fixtures/voice/recorded.json`; `backend/scripts/asr_accuracy.py`
reproduces the table below.

| case | what he said | what came back | words right | numbers |
|---|---|---|---|---|
| English with accent, a name and a number | Remind me to call Suresh tomorrow at 7:40 pm about the 4,850 rupee invoice. | Remind me to call Suresh tomorrow at 7.40 pm about the 4850 rupee invoice. | 88% (2 errors in 16) | kept |
| Hinglish, a name and a time of day | Kal shaam ko paanch baje Suresh ko phone karna hai, aur usko invoice bhej dena. | Kal sham ko panch ba ha-Suresh ko fon kan hai, ar usko invoice beddana. | 40% (9 errors in 15) | kept |

## Where it drops

English with an accent is usable: the name survives, both numbers survive, and
the two "errors" are typography (7.40 for 7:40) rather than meaning.

Hinglish is not usable. Nine words in fifteen are wrong, and the damage lands
on exactly the parts a turn acts on:

- the time: "paanch baje" (five o'clock) became "panch ba" - the hour is gone
- the action: "phone karna hai" (I have to call) became "fon kan hai"
- the object: "bhej dena" (send it) became "beddana"
- "shaam" (evening) became "sham"

The name Suresh survived both cases, which is the one mercy: a follow-up
against the wrong person is the failure this project works hardest to avoid,
and the transcriber does not cause it here.

## The gap in this measurement

Neither fixture contains a place. A sentence with a name, a number **and** a
place was asked for and is not in the set, so place accuracy is untested, not
passing. Recording one is the next step for this row.

## What I would try instead of tuning prompts

The engine is whisper-large-v3. It is a strong English model with a prompt
hint, and the hint is already doing its job (without it the same audio came
back as "Cal sham co panch bahasuresh co phone conai"). More prompt work is
tuning around the engine's limit, not fixing it.

1. **Sarvam AI (Saarika / Saariga)** - built for Indic languages and
   code-mixed Hindi-English, which is precisely this failure. First choice.
2. **Deepgram Nova-3** - multilingual with strong code-switching behaviour.
3. **ElevenLabs Scribe** - good on names and numbers in accented speech.

Any of them needs the same measurement run against these fixtures plus a place
sentence before it replaces whisper, and the comparison should use this script,
not an impression.
