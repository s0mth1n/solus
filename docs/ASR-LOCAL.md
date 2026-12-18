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

## Installing the model

    python3 backend/scripts/get_asr_model.py            # into <data>/asr
    python3 backend/scripts/get_asr_model.py --dir DIR  # or somewhere else

Then either set `asr_engine: local` in the config, or leave it out and let the
engine be chosen when there is no key. `asr_local_dir` points at the folder if
it is not `<paths.data>/asr`.

The runtime is sherpa-onnx (Apache-2.0, installed as the optional package, no
source vendored) and the weights are OpenAI's whisper (MIT). `get_voice.py` is
the same shape for the reply voice.
