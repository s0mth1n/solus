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

## The prompt experiment (run live, same audio, four hints)

`backend/scripts/asr_prompt_probe.py` sends the Hinglish fixture again with
different hints. Measured, in order:

| hint | words right |
|---|---|
| the English hint in use today | 40% |
| a generic Hinglish instruction ("transcribe Hindi and English mixed") | 27% |
| a Devanagari instruction | 33% |
| a hint that lists the words that got mangled | 87% |

The instruction does not help: telling it "Hinglish" made it worse. The
**words** help. To check that the 87% was not just the test sentence leaking
into the prompt, the same audio was run with a generic Hinglish vocabulary -
common words only (kal, aaj, shaam, subah, baje, paanch ... bhej dena, phone
karna hai, yaad rakhna) and no words unique to this sentence:

    Kaal shaam ko paanch baah suresh ko phone karna hai, ar usko invoice bhej dena.
    87% of words right

So the fix is the hint, not the engine. The time, the verb and the object all
survive; what is left is "baah" for "baje", "ar" for "aur", and a lowercased
name - ordinary small errors rather than the meaning being gone.

Two limits on that claim: one Hinglish fixture is not a corpus, and the
generic vocabulary was chosen by someone who had already seen the failure, so
a second, unseen Hinglish recording is needed before the hint is called done.
The prompt in `solus/asr.py` is unchanged in this commit: swapping it breaks
four assertions in `test_asr.py` and six in `test_voice_in.py` that pin the
old text, and a red branch is worth less than a measured one.

## The leak test, and why the 87% does not stand

The vocabulary that produced 87% contained words from the sentence being
transcribed: paanch, baje, shaam, kal, bhej dena, phone karna hai. That is the
answer, handed to the transcriber.

Run again with a vocabulary that shares no word with the audio's truth - aaj,
subah, chhe, saat, aath, nau, dus, bol dena, le aana, de dena, yaad rakhna,
abhi, baad mein, jaldi, theek hai:

| hint | words right |
|---|---|
| the English hint in use today | 40% |
| the vocabulary hint, no word from the audio | 47% |
| the vocabulary hint, with the sentence's own words in it | 87% |

So the mechanism is priming, and it does not generalise past the words you
feed it. 87% was leakage; 47% is the honest number for a vocabulary hint on
this fixture. That is not a reason to swap the prompt: 40 to 47 is inside the
noise of a single sentence, and the parts that matter - "baje", "phone karna
hai" - are still wrong.

What this means for the row: the prompt is not the fix after all, and the
engine question is open. It also means the rule "a test that fails if the hint
contains a word from the audio being transcribed" is the right rule, because
it catches exactly the mistake I nearly shipped.

## A fresh baseline on audio it was not tuned on (synthetic, labelled)

No number measured before the leak test is trustworthy, including the 40%:
the hint in use named Suresh, so part of the answer was in the prompt.

A new sentence, generated with the local TTS engine because no human voice was
available, so it is SYNTHETIC and a weaker test than a real recording - a
robot voice is not an accent. Fixture:
`tests/fixtures/voice/unseen-synthetic.ogg`. It carries a name, a number and a
place, none of which appear in the hint.

    truth: Kal dopahar teen baje Priya ko Pune ke office mein milna hai, invoice le aana.

| hint | words right | transcript |
|---|---|---|
| the neutral hint now shipped | 13% | Kaal dopa haarteen baashe priyako kopiwa, ufas meen milna hai, in voice leana. |
| the trimmed vocabulary | 27% | Kaldopahar tinba shepriyako kopi'a, ufis mein milna hai, in voice le aana. |

Both are unusable. The name came back as "priyako", the place as "ufas"/"ufis",
and the number and the time are gone. The vocabulary doubles the score and it
is still nowhere near a transcript a turn can act on.

Three things follow, and the first is the important one:

1. On audio it was not tuned on, this engine is not good enough for Hinglish,
   and a vocabulary hint does not fix it. The 27% is not an improvement to
   celebrate; it is two failures.
2. The synthetic sample limits what can be concluded: whisper degrades on TTS
   voices, so part of this may be the robot, not the accent. A human recording
   of the same sentence is the next measurement, and the numbers above are the
   baseline it should be compared against.
3. The engine question is open again. Sarvam stays the first to try when a key
   is available; nothing here justifies another prompt.

## The same sentence in a second voice: the 13% was the robot

The synthetic baseline above used the local onnx voice. Re-run through
`edge` with an Indian English voice (`en-IN-NeerjaNeural`), same sentence,
same service, same hints. Fixture: `tests/fixtures/voice/unseen-indian-tts.ogg`.

| voice and hint | transcript | content |
|---|---|---|
| local onnx, neutral hint | Kaal dopa haarteen baashe priyako kopiwa, ufas meen milna hai, in voice leana. | destroyed |
| edge en-IN, neutral hint | कल दौपहर 3 बजे प्रिया को पूने के ऑफिस में मिलना है, इनवॉयस ले आना. | correct, in Devanagari |
| edge en-IN, trimmed vocabulary | कल दौपहर तीन बजे प्रिया को पूने के ऑफिस में मिलना है. इनवॉयस ले आना. | correct, in Devanagari |
| edge en-IN, no hint | कल दोपहर तीन बजे प्रिया को पूने के ओफिस में मिलना है, इनवॉइस ले आना. | correct, in Devanagari |
| edge en-US, neutral hint | Kaldopahar teen by Apriya Kaopuna Co-Office Main Milna High, Invoice Luana. | mangled |

Read it plainly:

- **The 13% was the robot, not the accent.** The same sentence through a real
  Indian English voice comes back correct - name, place, time and object all
  there - with no hint at all. The local onnx voice is the weak link, and the
  word-accuracy number against it was measuring a synthetic voice that whisper
  cannot hear, not the accent he speaks in.
- **The accent changes the script.** With an Indian English voice the answer
  is Devanagari; with an American voice it is mangled Latin. A Latin-only word
  metric scores the correct Devanagari transcript at minus 47%, which is why
  the numbers in this document are only comparable within one voice and one
  script.
- **The hint is not doing work any more.** No hint, neutral hint and the
  vocabulary all produce the same correct content on this voice. That closes
  the prompt line for good: it mattered when the audio was bad.

What this does not settle: these are two synthetic voices, not his voice. It
moves the question from "is the engine good enough for the accent" to "does it
transcribe his own recording as well as it transcribes an Indian English TTS
voice", which his ten-second recording answers directly. And it raises a new
one that needs deciding before any of this ships: if the transcript arrives in
Devanagari, does the turn handle it - the person record, the date parsing and
the tool arguments are all written for Latin words.

## How long a voice note takes (measured 2026-12-16, real box, real key)

A 62-second Hinglish note (edge `en-IN-NeerjaNeural`, encoded as Telegram
sends it: opus in ogg, 130 KB, 32 kbps), transcribed by the code in this repo
against Groq's `whisper-large-v3` with the built-in Hinglish prompt:

| run | seconds |
|-----|---------|
| 1   | 1.46    |
| 2   | 1.55    |
| 3   | 1.64    |

Mean **1.55 s** for a minute of speech, so the transcription leg is not what
he waits on. It also came back as Devanagari with the names and the times
intact ("कल शाम को 5 बजे सुरेश को फोन करना है"), which is the input the
Devanagari path in `dates.py` is built for.

The reply leg could not be measured here: this box holds no chat provider
key, and the Groq key it does hold is not authorized for chat models (a
`llama-3.1-8b-instant` call returns 403). A full round-trip figure needs a
box with the product's real chat provider, and the number above is the half
that is ours to measure without one.
