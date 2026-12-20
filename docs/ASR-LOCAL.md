# Voice notes read on the box (the offline engine)

`solus/asr.py` has two ways to turn a voice note into text, and the difference
is where the audio goes.

- **The free endpoint (the default).** With a Groq key configured, a note is
  uploaded to Groq's free `whisper-large-v3` with the built-in Hinglish hint.
  This is the default because it reads his accented Hinglish far better than a
  small local model does. It also means **the audio leaves the box**; that is
  the one thing the owner has to know, and it is said once, in one line, when
  voice notes go live.
- **The offline engine.** `asr_engine: local` reads the note on this box with
  ffmpeg plus sherpa-onnx and a whisper model. Nothing is uploaded and no key
  is needed. With `asr_engine` empty it is used only when there is no key to
  upload with and the model is installed, so a box with no network still hears
  a note.

## Measured footprint (2026-12-18, 1-core box, sherpa-onnx 2.0.4 wheel)

| | whisper tiny.en int8 |
|---|---|
| on disk | 103 MB (encoder 12.9 + decoder 89.9 + tokens) |
| peak RSS | 260 MB |
| 5.02 s of real ogg/opus speech | 0.25 s to read (RTF 0.05), 0.41 s to load |

On the half-core box that is roughly half a second per five-second note, and
260 MB is half of the 512 MB it has. So: one model in memory at a time, loaded
in a thread, and the local voice model for replies is never resident at the
same time as the recogniser. A box also running a browser will not fit both.

## What it hears

The fixtures in `backend/tests/fixtures/voice` are real recordings.

| fixture | cloud whisper-large-v3 (recorded 12-16) | local tiny.en (measured 12-18) |
|---|---|---|
| `en-flight.ogg` | "Remind me to call Suresh tomorrow at 7.40 pm about the 4850 rupee invoice." | "Remind me to call Suresh tomorrow at 7.40pm, about the 4,850 rupee invoice." |
| `hinglish-call.ogg` | "Kal sham ko panch ba ha-Suresh ko fon kan hai, ar usko invoice beddana." | "Cal Cham Co. Panch Bahasuresh Co. Phonakai, or Asco Invoice Beddana." |
| `hindi-call.ogg` | (see `recorded.json`) | "and their keys at the area." |

Plain English is as good as the cloud. Hinglish and Hindi are not, which is why
the offline engine is the fallback and not the default.

One thing the offline engine cannot do at all: say which part of a transcript it
was unsure of. sherpa-onnx hands back one text with no per-segment numbers, so
the rule that drops a segment the model disowned (docs/LONG-VOICE.md) is the
cloud path's only, and a note read on the box still carries whatever tail the
model wrote on its trailing silence.

## The Hinglish post-pass: a measured dead end (2026-12-18)

sherpa's whisper takes no prompt, so the offline path cannot be nudged the way
the upload path is. The next idea is always the same one: leave the recogniser
alone and post-process what it produced, rewriting the tokens a small model got
wrong back into words a vocabulary knows. Measured, it does not work. The
numbers are here so the next person starts from them instead of spending the
afternoon.

Scored against what `hinglish-call.ogg` actually says - "Kal shaam ko paanch
baje Suresh ko phone karna hai, aur usko invoice bhej dena" - as word-level F1
over the sentence (multiplicity kept), with a character-similarity figure
beside it. Both were produced by
`python3 backend/scripts/measure_hinglish_postpass.py`, which prints this table.

| transcript | F1 | char sim |
|---|---|---|
| cloud `whisper-large-v3` - the bar, one recorded sample (12-16) | 0.467 | 0.863 |
| local `tiny.en`, as it comes out | 0.077 | 0.738 |
| + post-pass, 191-word vocabulary, near-phonetic matching | 0.214 | 0.690 |
| + post-pass, 191-word vocabulary, exact key only | 0.214 | 0.699 |
| + post-pass, this tree's `asr_hinglish_vocab.txt` (12 words) | 0.077 | 0.738 |

Two readings of that table matter.

**The vocabulary is not the problem, so a bigger list is not the fix.** The
191-word run is deliberately generous: sixteen times the file in the tree, and
holding most of the words the recording actually says, which is the answer
handed to the rewriter. It would fail `tests/test_asr_hint_leak.py` if it were
a runtime hint, and that is why its score is the honest ceiling. Even then it
reaches 0.214 against a bar of 0.467, and it scores *below* the untouched
transcript on character similarity, because its rewrites change words that were
already right. With the vocabulary the tree actually ships, not one token
changes: 0.077, the raw transcript.

**What the recogniser never produced cannot be rewritten back.** "Phonakai"
holds no recoverable "karna hai". "Beddana" is one token where the audio said
two ("bhej dena"). The word after "Panch" is gone. A pass over the output can
only map the tokens it was given, and the information is not in them.

So the offline path stays an English path. A Hinglish note read on the box will
be badly misheard, and the fix, if anyone wants one, is a better model - a
multilingual whisper large enough to hear the words - rather than a better
rewrite. The cloud endpoint is the only Hinglish route, which is why it is the
default.

One hazard outlived the experiment and is now a test: the prototype rebuilt
each token from its letters, so "7.40pm" became "pm" and the time he has to act
on was gone with no error and no trace. Every function that rewrites a
transcript or a reply has to pass a token holding a digit through untouched
(`tests/test_a_normaliser_keeps_the_numbers.py`).

## Installing the model

    python3 backend/scripts/get_asr_model.py            # into <data>/asr
    python3 backend/scripts/get_asr_model.py --dir DIR  # or somewhere else

Then either set `asr_engine: local` in the config, or leave it out and let the
engine be chosen when there is no key. `asr_local_dir` points at the folder if
it is not `<paths.data>/asr`.

The runtime is sherpa-onnx (Apache-2.0, installed as the optional package, no
source vendored) and the weights are OpenAI's whisper (MIT). `get_voice.py` is
the same shape for the reply voice.
