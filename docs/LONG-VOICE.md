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

## The split, on the same note

`asr.transcribe_note` now cuts a note over `SPLIT_AFTER` (120 s) into equal
pieces of about a minute (`split_ogg`: ffmpeg's segment muxer with no
re-encode, or a pure-Python Ogg page splitter on a host with no ffmpeg - the
two produced pieces within 2% of each other's size on this note, 5 pieces
each), transcribes each, and joins them in order without repeating the words
at a seam (`join_seams`, which only drops a run of two or more words that
appears on both sides of a cut).

| | one upload | in 5 x 54 s pieces |
|---|---|---|
| Devanagari characters | 1624-2139 | 2816-2877 |
| characters per second of speech | 6.0-7.9 | **10.4-10.7** (complete) |
| distinctive words heard | 33-45 of 62 | **51 of 62** |
| seconds | 3.2-4.0 | 6.6-8.4 |

So the split recovers the transcript: the character rate is the complete rate
again, where one upload had lost a quarter to a half of the words.

## What the split does not fix, and one thing it costs

**The invented sentence stays.** Every split run on this note ended with a
sentence he never said ("Eksample, aaj office jaana, thoda late"), three of
three. It is the final piece: transcribed alone, the last 30 s of the note
ends with that sentence every time, character for character. Trimming the
note's trailing silence (0.97 s of it, measured) did not remove it, and
neither did cutting even pieces. One of three whole-file runs had it too, so
splitting does not create it, it makes it reliable. This is a different class
of defect from a missed word - a transcript that puts words in his mouth - and
it needs its own fix (whisper's per-segment `no_speech_prob`/`avg_logprob`
from `verbose_json` is the standard way to drop a segment the model was not
confident in).

**Five uploads are five requests.** On Groq's free tier the split multiplies
the request count per note, and repeated measurements ran into 429s: one run
heard 1 of 5 pieces, two heard none, and the retry policy gave up as designed.
On the free tier a long note can therefore come back partial for a reason that
has nothing to do with the audio. That is what the partial line is for - he is
told how many parts were heard and asked for the important part in text - but
a paid tier or a larger piece (90-120 s, which the character rate says still
arrives whole) would make it rarer.
