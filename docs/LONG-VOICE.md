# A long voice note (measured 2026-12-16, real box, real key)

The note: 65 different Hinglish errands, spoken by edge `en-IN-NeerjaNeural`,
encoded the way Telegram sends it (opus in ogg, 32 kbps). Four and a half
minutes of speech, 950 KB, no repeated sentence anywhere, so nothing can be
lost to a repetition collapsing.

Measured with the code in this repo against Groq's `whisper-large-v3` with the
built-in Hinglish prompt, three runs per length.

## Latency is not the constraint

| audio | bytes | seconds to transcribe (3 runs) | mean |
|-------|-------|-------------------------------|------|
| 62 s  | 130 KB | 1.46, 1.55, 1.64 | **1.55 s** |
| 270 s | 950 KB | 3.23, 4.02, 3.78 | **3.68 s** |
| 810 s | 2.85 MB | 7.34, 7.37, 8.24 | **7.65 s** |

Thirteen and a half minutes of speech comes back in under eight seconds, well
inside a turn. The audio caps are not the ceiling either: 810 s is 2.85 MB
against a 25 MB upload limit and a 900 s duration cap.

## What the transcript carries is the constraint

Devanagari characters per second of audio, same voice, same key, cut from the
same recording. A complete transcript runs at about **10.6 characters per
second** of speech.

| audio | characters | per second | of what was said |
|-------|-----------|------------|------------------|
| 30 s  | 325  | 10.8 | complete |
| 60 s  | 629  | 10.5 | complete |
| 120 s | 1279 | 10.7 | complete |
| 180 s | 1786 | 9.9  | about 93% |
| 270 s | 1624 / 1773 / 2139 | 6.0 / 6.6 / 7.9 | **57-75%** |

Checked a second way, by counting which of the 62 distinctive words of the
script appear in the transcript (both the Latin and the Devanagari spellings,
because whisper writes some words in each): 33/62, 35/62, 45/62 at four and a
half minutes, against 26/26 in the two-minute slice.

So **the practical ceiling is about two minutes, and it is not enforced
anywhere**. Past it the note is transcribed partly, silently, by a varying
amount, and the answer is built on that partial transcript as if it were the
whole note. One of the three runs also ended with a sentence he never said
("Eksample, aaj office jaana, thoda late"), which is whisper filling the tail
of the audio it did not finish.

## Sending it in pieces recovers some of it, not all

The same 270 s note cut with ffmpeg and sent piece by piece, joined after:

| pieces | total seconds | distinctive words heard |
|--------|---------------|-------------------------|
| 3 x 90 s | 6.59 | 47/62 (76%) |
| 5 x 60 s | 21.17 | 50/62 (81%) |

Better than the 57-75% a single upload gets, still short of complete: a cut
lands inside a sentence and the halves either side lose words, and the last
short piece produced the invented sentence again.

## What this means for the product

- A note under about two minutes is transcribed completely today. Nothing to
  fix.
- A longer note is currently answered from a partial transcript with no sign
  that anything was missed. That is the defect, and it is silent: he cannot
  tell a summary of what he said from a summary of what was heard.
- The two ways out, both needing a decision: cut the note into pieces of about
  a minute and join the transcripts (proven to help, 81%, needs an audio
  splitter on the box - ffmpeg, or Ogg page splitting in pure Python), or
  refuse a note past the length that is known to arrive whole and say so.
