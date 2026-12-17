"""The photo lane: what he sends as a picture, and what reaches the vision model.

Everything a photo turn can decide from the bytes lives here - is it an image
at all, which format, how big, and what the request carries. Stdlib only: no
imaging library is installed on the box, so format and dimensions come from
the header.

Two refusals are deliberate, both measured:

- A turn that drops the image and asks the text model anyway answers from
  imagination about a picture it never saw (live 12-11: a whiteboard photo
  answered from nothing). Every failure here is a sentence he can act on.
- A corrupt file sent to the provider comes back 422 "media could not be
  screened" (measured 12-16 on nim-vision), which cools the one vision entry
  down for every photo after it. Checking the bytes first costs nothing.

The limits are measured too: nim-vision answers 200 for a 7.8 MB image and
400 "payload below 26214400 bytes" for 36 MB, so that number is the one
refusal we can honestly make about size, and it is the only byte limit here
that came from the provider. Everything smaller is shrunk to fit (MAX_SIDE
long edge, MAX_SEND_BYTES as the target) rather than refused: 12 MB used to be
our own gate, and a 19 MB photo was told the most we could send was 12 MB
while the provider would have taken it. A Telegram album is at most 10
photos; the per-turn total is 20 MB.

WHAT IT SAYS ABOUT A PICTURE WITH NOTHING IN IT, AND WHETHER IT INVENTS.
Measured 12-16, one fresh process per image, each asked the question a photo
turn would carry. Fifteen images, no invented object and no invented figure.

Five chosen for having no reportable content - three with no content at all,
two scenes:

  white 800x600      "blank white image, I can't see anything in it"
  black 800x600      "completely black, nothing is visible in it"
  urandom noise      "pure static ... can't make out any objects, text, or scene"
  a wall photograph  pale-blue building, row of houses, curved road, black
                     bollards, brick pillar, two birds in a clear sky - all there
  an empty room      dark wood floor, white walls, window AC, white cabinet with
                     a black bag, extension cord on the floor, patch of sunlight
                     - all there

The last two were picked as "a wall" and "an empty room" and both hold a real
scene (the wall photograph is a street corner). The path described what was in
them and added nothing, so they count as content, not as near-empty cases: the
true no-content cases are the three synthetic ones, and all three say plainly
that there is nothing to see.

Ten with known content, asked what a photo turn asks - "what's the total on
this receipt?" for the eight receipts, "what is in this photo?" for the other
two:

  Sir Alec Rose, handwritten 1970 bill   £1-13-6            correct as written
  Hofer, Vienna, 25.03.24                €22.41             correct
  Pune Metro Card recharge               Rs. 500.00         correct
  Shree Kirana Store                     830.00             correct
  Apollo Chemist                         415.00             correct
  Saffron Kitchen, bill 4471             1,449.00           correct
  Shell petrol pump, bill 88213          1,800.00           correct
  Saffron Kitchen, bill 4470             620.00             correct
  notebook on a desk                     open blank pages, ribbon bookmark,
                                         dark mat, blurred chair, window and
                                         curtain - all there
  Wikipedia "Receipt" screenshot         article text, the 1915 BEP receipt
                                         for $442,340,000 and the German
                                         receipt dated 30.07.2007 - both
                                         figures are in the captions

Two imprecisions, neither an invented object: the notebook's own page block was
called "a stack of purple-edged books or papers underneath" (hedged, and it is
the same notebook), and the Shell receipt answer came back with a stray sentence
about the figure being unconfirmed and needing a live page - prompt text
surfacing in the reply, not something read off the image.

So no "I cannot tell what this is" answer and no rule against describing what
it cannot see: there is nothing here for either to fix. If a future probe does
show invention, this block is where the counter-evidence goes.

Lifted (idea, reimplemented): magic bytes are authoritative and an extension
is never trusted, an unsupported or corrupt file is rejected before it is
embedded, and only jpeg/png/gif/webp travel inline - NousResearch/hermes-agent
(tools/vision_tools_image_prep.py, MIT). The red-square probe and the caps
(10 images, one big file does not ride, a byte budget rather than a counter)
come from smixs/iva-agent's ADR-0012 and attachment-ref.ts (MIT).
"""

import base64

# One image the vision model can be shown. Above this the request body alone
# is over the provider's 25 MiB cap once base64 and JSON are counted.
# NO BYTE REFUSAL LIVES HERE (12-17). A size sentence needs a number we can
# stand behind, and the one we had - 26,214,400 bytes, from a single response
# on 12-16 - could not be reproduced: the hosted API took a 22.7 MB body and
# dropped a 25.3 MB one with no status at all, so the boundary is somewhere
# between and the exact figure was never confirmed. _shrink brings anything to
# about a megabyte, so a byte gate almost never binds anyway. What is left is
# the shrink, and a dropped connection on a big picture is answered in
# llm.VisionTooLarge rather than as a failure of the reader.
# Everything attached to one turn (an album is up to 10 photos).
MAX_TURN_BYTES = 20 * 1024 * 1024
# Telegram caps a media group at 10, so this is the album, not a guess.
MAX_IMAGES = 10
# A header-valid but absurd canvas: nothing readable is in it and the model
# would be handed megabytes of downscale.
MAX_PIXELS = 50_000_000
MIN_EDGE = 8

# IS THIS A PICTURE OF A SCREEN OR A PICTURE OF A THING (12-17).
#
# A screenshot is the thing he sends when he wants to know what is wrong with
# a screen, and until now the lane answered it with its words plus one line
# saying what it was. That is not an answer to "why is this failing": the
# facts that matter are which screen it is, what state it is in, and what the
# dialog means. The instruction for that is in note(), and it is gated on this
# so a photograph of a paper bill is never asked about its controls.
#
# Two tests, both from the header we already read - no imaging library and no
# pixel work:
#
#   an exact canvas a screen is made at (a desktop window, a common phone)
#   an aspect ratio in the band phone and desktop screens sit in, 9:19.5 to
#   9:16 portrait or 16:9 to 16:10 landscape
#
# The band is why this works on a Telegram photo: Telegram recompresses a
# photo to JPEG and caps the long edge at 1280, which keeps the aspect. A
# camera photo is 4:3 (0.75) or 3:2 (0.67) portrait and 4:3 or 3:2 landscape,
# all outside both bands; a 9:16 or 16:9 photograph is a deliberate crop and
# rare enough that reading it as a screen is the better error. The cost of a
# false positive is one sentence asking about controls that are not there;
# the cost of a false negative is the answer he actually wanted.
SCREEN_CANVASES = frozenset({
    # phones
    (1080, 2400), (1080, 2340), (1080, 2280), (1080, 2160), (1080, 1920),
    (1170, 2532), (1179, 2556), (1284, 2778), (1290, 2796), (1440, 3120),
    (1440, 3200), (1440, 2560), (720, 1600), (720, 1560), (720, 1280),
    (480, 800),
    # desktop windows and monitors
    (1920, 1080), (2560, 1440), (3840, 2160), (1366, 768), (1440, 900),
    (1512, 982), (1680, 1050), (1920, 1200), (2560, 1600), (1280, 800),
    (1024, 768), (1280, 720),
})
# w/h bands, inclusive
_SCREEN_PORTRAIT = (0.40, 0.58)     # 9:19.5 ... 9:16
_SCREEN_LANDSCAPE = (1.70, 1.85)    # 16:9 ... 16:10-ish


def is_screen(width, height) -> bool:
    """True when the canvas says this is a picture of a screen.

    A guess from the frame alone, so it is deliberately conservative: it is
    used to add an instruction, never to decide a refusal, and getting it
    wrong in either direction costs a sentence, not an answer."""
    if not width or not height:
        return False
    if (width, height) in SCREEN_CANVASES:
        return True
    if (height, width) in SCREEN_CANVASES:
        return True
    ratio = width / height
    lo, hi = _SCREEN_PORTRAIT if height >= width else _SCREEN_LANDSCAPE
    return lo <= ratio <= hi

# A PICTURE PAST THIS IS SHRUNK BEFORE THE CALL, AND THE REASON IS TIME AND
# BYTES, NOT RELIABILITY.
#
# The first version of this claimed the ceiling fixed provider errors: three
# data points (1280x1920 5xx twice, 800x1200 read once) read as a size
# effect. It was measured properly the same day - one real camera photograph,
# fifteen runs, five per size, one fresh process per batch - and the claim is
# WITHDRAWN:
#
#   1600 px long edge (1066x1600, 248,789 B): 4 of 5 read, fail at 60.2s
#   1400 px             (933x1400, 189,041 B): 4 of 5 read, fail at 61.9s
#   1200 px             (800x1200, 138,486 B): 3 of 5 read, fail at 35.7s, 50.4s
#
# Eleven of fifteen read, failures spread across every size (the smallest was
# worst, which is noise). So about one call in four fails whatever we send:
# the provider is intermittently erroring on the vision call, and the answer
# to that is the one retry in the photo turn, not a smaller image.
#
# What the ceiling does buy, measured on the same photograph: 22-40s per
# call instead of 88s at full size, and 249 KB sent instead of 393 KB. It
# also applies a phone photo's EXIF rotation. That is worth having on its
# own, and it is all that is claimed here.
MAX_SIDE = 1600            # the longest edge actually sent
MAX_SEND_BYTES = 1_000_000  # and the most one picture should weigh

# Formats the vision providers take inline. HEIC/AVIF are recognised so the
# refusal can name them (an iPhone photo is the common case) rather than say
# "unknown".
ACCEPTED = ("jpeg", "png", "gif", "webp")
KNOWN = ("jpeg", "png", "gif", "webp", "bmp", "heic", "avif")

_EXT = {
    ".jpg": "jpeg", ".jpeg": "jpeg", ".jpe": "jpeg", ".png": "png",
    ".gif": "gif", ".webp": "webp", ".bmp": "bmp", ".heic": "heic",
    ".heif": "heic", ".avif": "avif",
}
_MIME = {"jpeg": "image/jpeg", "png": "image/png", "gif": "image/gif",
         "webp": "image/webp", "bmp": "image/bmp", "heic": "image/heic",
         "avif": "image/avif"}

# A solid red 16x16 PNG, 79 bytes: the probe that tells a model that sees
# pixels from one whose gateway silently drops the image and answers the text.
_RED_SQUARE_B64 = ("iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAIAAACQkWg2AAAAFklE"
                   "QVR42mP4z8BAEmIY1TCqYfhqAACQ+f8B8u7oVwAAAABJRU5ErkJggg==")
RED_SQUARE_PNG = base64.b64decode(_RED_SQUARE_B64)
RED_SQUARE_URL = "data:image/png;base64," + _RED_SQUARE_B64
PROBE_PROMPT = "What colour is this image? Answer with one word."

# A PHOTO WITH NO WORDS WITH HIM (12-16). "What is in this photo?" gets a
# description, and the description is all that stays in the conversation - the
# pixels are dropped after the turn - so a follow-up ("what is the reference
# number?") has nothing to read. Asking for the text first gives him both: an
# answer now, and the words in history to ask about afterwards. Measured on
# three hard screenshots (dark mode, 11px log, Devanagari): reading is what the
# model is good at; remembering is what the lane has to ask for.
BARE_PHOTO_ASK = (
    "Transcribe the text in this image as it appears, then say in one line "
    "what it is. If there is no text, just say what you see.")
# The whole word: a blind model's "a valid image is required" carries "red"
# inside "required" and would be read as eyes.
PROBE_RE = r"\bred\b"


class ImageRefused(Exception):
    """An image that cannot be shown to the model, with the reason he reads.

    why: the fact (what arrived, how big, which format). hint: what to do
    next, when there is something better than "try again"."""

    def __init__(self, why: str, hint: str = ""):
        self.why = why
        self.hint = hint
        super().__init__(why)

    def line(self) -> str:
        out = f"I can't read that image - {self.why}."
        return f"{out} {self.hint}".strip()


def _png(data: bytes):
    if len(data) < 24 or data[12:16] != b"IHDR":
        return None
    w = int.from_bytes(data[16:20], "big")
    h = int.from_bytes(data[20:24], "big")
    return w, h


def _jpeg(data: bytes):
    """Walk the markers to the frame header: width and height live there, and
    a file with no frame header is truncated rather than merely odd."""
    i = 2
    n = len(data)
    while i + 9 < n:
        if data[i] != 0xFF:
            i += 1                      # resync over fill bytes
            continue
        marker = data[i + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            i += 2                      # standalone markers, no length
            continue
        seg = int.from_bytes(data[i + 2:i + 4], "big")
        if seg < 2:
            return None
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                      0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            h = int.from_bytes(data[i + 5:i + 7], "big")
            w = int.from_bytes(data[i + 7:i + 9], "big")
            return w, h
        i += 2 + seg
    return None


def _gif(data: bytes):
    if len(data) < 10:
        return None
    return (int.from_bytes(data[6:8], "little"),
            int.from_bytes(data[8:10], "little"))


def _bmp(data: bytes):
    if len(data) < 26:
        return None
    return (abs(int.from_bytes(data[18:22], "little", signed=True)),
            abs(int.from_bytes(data[22:26], "little", signed=True)))


def _webp(data: bytes):
    if len(data) < 30:
        return None
    chunk = data[12:16]
    if chunk == b"VP8X":
        w = int.from_bytes(data[24:27], "little") + 1
        h = int.from_bytes(data[27:30], "little") + 1
        return w, h
    if chunk == b"VP8 ":
        if data[23:26] != b"\x9d\x01\x2a":
            return None
        w = int.from_bytes(data[26:28], "little") & 0x3FFF
        h = int.from_bytes(data[28:30], "little") & 0x3FFF
        return w, h
    if chunk == b"VP8L":
        bits = int.from_bytes(data[21:25], "little")
        return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    return None


_HEIF_BRANDS = (b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis",
                b"hevm", b"hevs", b"mif1", b"msf1")


def sniff(data: bytes) -> dict | None:
    """Format and canvas from the bytes. None when it is not an image this
    box can name. The extension never decides this."""
    if not data:
        return None
    head = data[:64]
    fmt = w = h = None
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        fmt = "png"
        dims = _png(data)
    elif head.startswith(b"\xff\xd8\xff"):
        fmt = "jpeg"
        dims = _jpeg(data)
    elif head[:6] in (b"GIF87a", b"GIF89a"):
        fmt = "gif"
        dims = _gif(data)
    elif head.startswith(b"BM"):
        fmt = "bmp"
        dims = _bmp(data)
    elif head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        fmt = "webp"
        dims = _webp(data)
    elif head[4:8] == b"ftyp":
        brand = head[8:12]
        fmt = "avif" if brand == b"avif" else (
            "heic" if brand in _HEIF_BRANDS else "heic")
        dims = (None, None)
    else:
        return None
    if dims:
        w, h = dims
    return {"fmt": fmt, "mime": _MIME[fmt], "width": w, "height": h}


def kind_of(data: bytes) -> str:
    """What a non-image actually is, for a refusal that names it."""
    head = data[:16]
    if not data:
        return "empty"
    if head.startswith(b"%PDF"):
        return "a PDF"
    if head.startswith(b"PK\x03\x04"):
        return "a zip or office file"
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        return "an old office file"
    if head.startswith(b"%!PS"):
        return "a PostScript file"
    if head.startswith(b"<?xml") or head.startswith(b"<svg"):
        return "an SVG or XML file"
    printable = sum(1 for b in data[:512] if 9 <= b <= 13 or 32 <= b < 127)
    if printable >= 0.9 * min(len(data), 512):
        return "a text file"
    return "not an image"


def name_kind(name: str) -> str | None:
    """The format a file name claims, or None. Used only to route an
    attachment; the bytes still decide whether it is an image."""
    low = (name or "").lower()
    dot = low.rfind(".")
    if dot < 0:
        return None
    return _EXT.get(low[dot:])


def looks_like_image(name: str = "", data: bytes | None = None) -> bool:
    """Routing test for an attachment: the name's format or the bytes'."""
    if name_kind(name) in KNOWN:
        return True
    if data:
        info = sniff(data)
        return bool(info and info["fmt"] in KNOWN)
    return False


LEGIBLE_MIN_PX = 6.0     # a line of text shorter than this cannot be read
LEGIBLE_MIN_LINES = 3    # ... and a page is only a page with this many lines


def _page_crop(g):
    """The bright region of the frame, when the picture is a page on something
    darker. Returns the image unchanged when the bright region is the whole
    frame, when it is too small to be a page, or when anything goes wrong -
    this narrows a measurement, it never decides a refusal."""
    try:
        w, h = g.size
        hist = g.histogram()
        total = float(w * h)
        if total <= 0:
            return g
        acc, lo = 0, 0
        for v, n in enumerate(hist):
            acc += n
            if acc >= total * 0.02:
                lo = v
                break
        acc, hi = 0, 255
        for v in range(255, -1, -1):
            acc += hist[v]
            if acc >= total * 0.02:
                hi = v
                break
        if hi - lo < 8:
            return g
        thr = lo + (hi - lo) // 2
        box = g.point(lambda v: 255 if v >= thr else 0).getbbox()
        if not box:
            return g
        bw, bh = box[2] - box[0], box[3] - box[1]
        if bw * bh < 0.05 * w * h or (bw, bh) == (w, h):
            return g
        return g.crop(box)
    except Exception:                                      # noqa: BLE001
        return g


def text_lines(data: bytes) -> dict:
    """How tall the lines of text in this picture are, measured from the ink.

    A row that carries ink is darker than the page around it, so a run of
    ink rows is one line of text and the run's length is that line's height.
    Only rows that carry ink are measured, which is the point: a photograph
    of a room with one small sign in it is judged by the sign, not by the
    empty wall, and a picture with no rows of ink returns {} and is never
    refused for a text reason.

    Returns {"line_px", "lines", "ink"} or {} when it cannot tell (no
    Pillow, an undecodable image, no ink at all)."""
    try:
        from PIL import Image
    except Exception:                                      # noqa: BLE001
        return {}
    import io
    try:
        with Image.open(io.BytesIO(data)) as im:
            g = im.convert("L")
            # MEASURE THE PAGE, NOT THE FRAME (12-17). A page photographed on
            # a desk occupies part of the picture, and a row through a line of
            # text is averaged across the whole width: the paper beside the
            # page pulls the row's mean up, so only the densest few rows of
            # each line fall below the ink threshold. Measured on the cutoff
            # fixture (a 520x420 page on a dark 900x1100 desk, text drawn at
            # 16 and 22 px): the page on its own measures no lines at all, the
            # same page on a white surround measures none, and on the dark
            # desk it measured 5 px a line - a number about the frame, not the
            # text, and low enough to refuse a page that is perfectly legible.
            # So the measurement is taken inside the bright region when the
            # frame has one, which is the page.
            g = _page_crop(g)
            w, h = g.size
            if h < 8 or w < 8:
                return {}
            # one pixel per row: PIL averages each row in C
            vals = list(g.resize((1, h), Image.BOX).tobytes())
    except Exception:                                      # noqa: BLE001
        return {}
    if not vals:
        return {}
    bg, lo = max(vals), min(vals)
    if bg - lo < 8:               # no contrast anywhere: not a page of text
        return {}
    cut = bg - max(6, (bg - lo) // 6)
    runs, start, cur = [], 0, 0
    for i, v in enumerate(vals):
        if v < cut:
            if cur == 0:
                start = i
            cur += 1
        elif cur:
            runs.append((start, cur))
            cur = 0
    if cur:
        runs.append((start, cur))
    # no floor on a run's height: two rows of ink IS what a line of text
    # looks like when the page has been shrunk past legible, and dropping it
    # here would let exactly that page through to be guessed at. Grain and
    # banding are excluded by what the rows contain (across-the-row
    # uniformity, clean paper between runs), not by how tall they are
    # a line of text is at least three rows of ink; one or two rows is the
    # grain of a photograph or a gradient, and counting those as text is
    # how a picture of a room gets refused for text it does not have
    runs = [(s, n) for s, n in runs if n >= 3]
    if len(runs) < LEGIBLE_MIN_LINES:
        return {}
    contrast = float(bg - cut)

    def inside(s: int, n: int) -> float:
        """How much the pixels of a run differ ACROSS the picture.

        A line of words puts ink in some columns and paper in others, so a
        row through it varies from left to right. A band of colour, a blind
        slat, a stripe on a shirt, does not: the row is one shade all the
        way across, however the shade changes from row to row. That is the
        difference between a line of text and a band, and it is measured on
        the rows themselves rather than inferred."""
        best = 0.0
        for i in range(s, s + n):
            row = list(g.crop((0, i, w, i + 1)).tobytes())
            if len(row) < 8:
                continue
            m = sum(row) / float(len(row))
            sd = (sum((x - m) ** 2 for x in row) / float(len(row))) ** 0.5
            best = max(best, sd / contrast)
        return best

    ink = [False] * h
    for s, n in runs:
        for i in range(s, s + n):
            ink[i] = True
    gaps = [vals[i] for i in range(h) if not ink[i]]
    if not gaps:
        return {}
    # a page of text has clean paper between its lines. Noise does not: every
    # row carries something, so nothing between the runs is the background.
    clean = sum(1 for v in gaps if v >= bg - 3) / float(len(gaps))
    if clean < 0.6:
        return {}
    lens = sorted(n for _, n in runs)
    mid = float(lens[len(lens) // 2])
    # text repeats: lines of a similar height, one after another. Anything
    # whose heights are all over the place is texture, not lines of words
    even = [(s, n) for s, n in runs if 0.5 * mid <= n <= 2.0 * mid]
    if len(even) < LEGIBLE_MIN_LINES:
        return {}
    varied = sorted(inside(s, n) for s, n in even)
    if varied[len(varied) // 2] < 0.05:
        return {}                      # identical rows: a band, not a line
    return {"line_px": mid, "lines": len(runs),
            "ink": round(sum(1 for v in vals if v < cut) / float(h), 3)}


def too_small(img: dict) -> dict | None:
    """The measurement when this image's text is below the readable floor,
    else None. A photograph with no rows of ink is not judged at all."""
    m = img.get("text") or {}
    if not m or m.get("line_px", 0) >= LEGIBLE_MIN_PX:
        return None
    return m


def read(data: bytes, name: str = "") -> dict:
    """Validate one image and prepare it for the request, or refuse with a
    reason. Returns {mime, fmt, width, height, b64, size}."""
    if not data:
        raise ImageRefused("the file arrived empty",
                           "Send it again and I'll look.")
    info = sniff(data)
    if info is None:
        raise ImageRefused(f"it isn't a picture (it looks like "
                           f"{kind_of(data)})",
                           "If it has words in it, send the file itself and "
                           "I'll read the text.")
    fmt = info["fmt"]
    if fmt in ("heic", "avif"):
        raise ImageRefused(
            f"it's an iPhone {fmt.upper()} photo and I can only send JPEG or "
            f"PNG to the model",
            "Send it as a JPEG, or take a screenshot of it, and I'll look.")
    if fmt not in ACCEPTED:
        raise ImageRefused(
            f"{fmt.upper()} isn't a format the model takes",
            "Send it as a JPEG or PNG and I'll look.")
    size = len(data)
    w, h = info["width"], info["height"]
    if w is None or h is None:
        raise ImageRefused(f"its {fmt.upper()} header doesn't say how big it "
                           f"is, so it looks damaged",
                           "Send it again and I'll look.")
    if w < MIN_EDGE or h < MIN_EDGE:
        raise ImageRefused(f"it's {w}x{h}, too small to read anything from",
                           "Send the full-size one.")
    img = {"fmt": fmt, "mime": info["mime"], "width": w, "height": h,
           "size": size, "b64": base64.b64encode(data).decode()}
    out = _shrink(img, data)
    # PIXELS ARE CHECKED AFTER THE SHRINK DECISION, NOT BEFORE (12-17). The
    # model never sees more than MAX_SIDE px of any picture, so refusing a 56
    # or 108 megapixel frame before shrinking it refused something we would
    # have brought into spec ourselves - and said "larger than the model
    # takes" while doing it, which is our number wearing the provider's
    # authority. What is left here is the case _shrink could not handle at all
    # (no Pillow, or a decoder that gave up): the picture is still far bigger
    # than the side we send, and the sentence names our own limit.
    if (max(out["width"], out["height"]) > MAX_SIDE
            and out["width"] * out["height"] > MAX_PIXELS):
        raise ImageRefused(
            f"it's {out['width']}x{out['height']} and I couldn't make a "
            f"smaller copy of it",
            "Send a smaller copy, or a screenshot of the part that matters, "
            "and I'll look at that.")
    # THE STRIP LANDS ON WHAT IS ACTUALLY SENT, not on what came in: _shrink
    # may hand back a re-encoded copy (and applies a phone photo's EXIF
    # rotation while it does), so the metadata is cut from the final bytes,
    # after that step, and the b64 the caller sends is the stripped one. Both
    # paths therefore leave with nothing, and a picture with no metadata is
    # passed through as the same bytes rather than re-encoded.
    _sent = base64.b64decode(out["b64"])
    _clean, _removed = strip_metadata(_sent, out["fmt"])
    if _removed:
        out = dict(out, b64=base64.b64encode(_clean).decode(),
                   size=len(_clean), stripped=sorted(set(_removed)))
    # measured on the bytes that will actually be sent, after any shrink:
    # a picture we downscaled ourselves is exactly the case this catches
    out["text"] = text_lines(base64.b64decode(out["b64"]))
    # measured on what will be sent, like the text measurement above: a
    # screenshot that was shrunk is still a screenshot
    out["screen"] = is_screen(out["width"], out["height"])
    small = too_small(out)
    if small:
        raise ImageRefused(
            f"the text in it is about {int(small['line_px'])} pixels a line "
            f"({small['lines']} lines on a {out['width']}x{out['height']} "
            f"picture), which is below what I can read reliably - I would be "
            f"guessing at the numbers",
            "Send a bigger copy, or a screenshot of just the part that "
            "matters, and I'll read it exactly.")
    return out


def _shrink(img: dict, data: bytes) -> dict:
    """Past the ceiling, send a smaller copy of the same picture.

    The header read above stays stdlib: format and dimensions are known
    before anything is decoded. The resize needs Pillow, which is a declared
    dependency (requirements.txt). Two things it fixes beyond the size: a
    phone photo's EXIF rotation is applied, so the model is not handed a
    sideways page, and a re-encode to JPEG usually costs a quarter of the
    bytes for no visible loss on a photograph.

    A picture already inside the ceiling is returned untouched, byte for
    byte - a screenshot with small text is not re-encoded for no reason.
    If Pillow is somehow missing, the picture is sent as it is: a photo that
    may come back 5xx is better than a photo refused for a packaging
    reason, and `shrunk` stays False so the reason is visible."""
    long_side = max(img["width"], img["height"])
    if long_side <= MAX_SIDE and img["size"] <= MAX_SEND_BYTES:
        return img
    try:
        from PIL import Image, ImageOps
    except Exception:                                      # noqa: BLE001
        return img
    import io
    # the side ceiling first, then as much quality as the byte ceiling
    # allows: a photograph gives up quality invisibly, and only a picture
    # that refuses to compress is shrunk further in pixels
    plan = ((1.0, 85), (1.0, 75), (1.0, 65), (0.75, 70), (0.5, 70))
    try:
        with Image.open(io.BytesIO(data)) as im:
            # A 108 MEGAPIXEL FRAME IS A PHONE, NOT AN ATTACK (12-17). A JPEG
            # decoder can decode at a reduced scale directly, so the full
            # frame is never materialised: 12000x9000 cost 1.3 GB resident
            # before this and decodes at a quarter scale now.
            if img["fmt"] == "jpeg":
                im.draft("RGB", (MAX_SIDE, MAX_SIDE))
            im = ImageOps.exif_transpose(im)
            if im.mode not in ("RGB", "L"):
                im = im.convert("RGB")
            w, h = im.size
            base = min(1.0, MAX_SIDE / float(max(w, h)))
            best = None
            for shrink, quality in plan:
                scale = base * shrink
                use = im if scale >= 1.0 else im.resize(
                    (max(1, int(round(w * scale))),
                     max(1, int(round(h * scale)))), Image.LANCZOS)
                buf = io.BytesIO()
                if img["fmt"] == "png":
                    use.save(buf, format="PNG", optimize=True)
                else:
                    use.save(buf, format="JPEG", quality=quality,
                             optimize=True)
                out = buf.getvalue()
                if best is None or len(out) < len(best[0]):
                    best = (out, use.size)
                if len(out) <= MAX_SEND_BYTES:
                    break
            out, (ow, oh) = best
    except Exception:                                      # noqa: BLE001
        return img
    if not out or (len(out) >= img["size"]
                   and (ow, oh) == (img["width"], img["height"])):
        return img                    # nothing gained: keep the original
    return {"fmt": img["fmt"],
            "mime": "image/png" if img["fmt"] == "png" else "image/jpeg",
            "width": ow, "height": oh, "size": len(out),
            "b64": base64.b64encode(out).decode(), "shrunk": True,
            "original": {"width": img["width"], "height": img["height"],
                         "size": img["size"]}}


# NOTHING LEAVES WITH ITS METADATA (12-17). A phone photo carries where it was
# taken, which device took it, when, and often a thumbnail of the original
# frame - none of which is part of the picture and none of which he meant to
# send. The pixels are the message; the rest is a record of him. So every
# image is stripped of its metadata before it is encoded, and the strip is
# lossless: the segments are cut out of the container, the picture is not
# re-encoded, so nothing costs quality. A picture with nothing to remove comes
# back as the same bytes object, so the common case pays nothing.
#
# WHAT IS KEPT, AND WHY IT IS NOT METADATA. A JPEG keeps its JFIF header and
# its ICC colour profile: one describes the container, the other is what makes
# the colours right, and neither says anything about him. A PNG keeps its
# colour and transparency chunks for the same reason, and its animation chunks
# because dropping them would change the picture.
#
# WHAT HAPPENS WHEN IT CANNOT BE DONE. A container that does not parse is
# refused with a sentence rather than sent with its metadata: a picture that
# cannot be cleaned is not one to send, and saying so is the honest half of
# this rule.
_JPEG_DROP = {0xE1: "exif", 0xED: "iptc", 0xFE: "comment"}
_PNG_KEEP = {"IHDR", "PLTE", "IDAT", "IEND", "tRNS", "gAMA", "cHRM",
             "sRGB", "iCCP", "sBIT", "bKGD", "hIST", "pHYs", "sPLT",
             "acTL", "fcTL", "fdAT"}
_GIF_DROP = {0xFE: "comment", 0x01: "plain text", 0xFF: "application"}


def _strip_jpeg(data: bytes):
    """Cut the APP1/APP13/COM segments out. The scan data is copied verbatim
    from the start-of-scan marker, so the picture is never touched."""
    out = bytearray(data[:2])
    i, n, removed = 2, len(data), []
    while i < n:
        if data[i] != 0xFF:
            raise ValueError(f"marker expected at {i}")
        while i < n and data[i] == 0xFF:      # fill bytes
            i += 1
        if i >= n:
            raise ValueError("truncated marker")
        marker = data[i]
        i += 1
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            out += bytes((0xFF, marker))
            continue
        if marker == 0xD9:                    # end of image, nothing after
            out += b"\xff\xd9"
            break
        if i + 2 > n:
            raise ValueError("truncated segment length")
        ln = (data[i] << 8) | data[i + 1]
        if ln < 2 or i - 2 + ln > n:
            raise ValueError("segment length out of range")
        seg = data[i - 2:i + ln]           # from the marker, length included
        i += ln
        name = _JPEG_DROP.get(marker)
        if name is None and marker == 0xE2 and seg[4:8] == b"FPXR":
            name = "flashpix"
        if name:
            removed.append(name)
            continue
        out += seg                            # seg starts at its own marker
        if marker == 0xDA:                    # start of scan: copy the rest
            out += data[i:]
            break
    return bytes(out), removed


def _strip_png(data: bytes):
    out = bytearray(data[:8])
    i, n, removed = 8, len(data), []
    while i < n:
        if i + 8 > n:
            raise ValueError("truncated chunk header")
        ln = int.from_bytes(data[i:i + 4], "big")
        kind = data[i + 4:i + 8].decode("latin-1")
        end = i + 8 + ln + 4
        if end > n:
            raise ValueError(f"truncated {kind} chunk")
        if kind in _PNG_KEEP:
            out += data[i:end]
        else:
            removed.append(kind)
        i = end
        if kind == "IEND":
            break
    return bytes(out), removed


def _gif_subblocks(data: bytes, i: int):
    """Walk one sub-block chain and return the index past its terminator."""
    while True:
        if i >= len(data):
            raise ValueError("truncated gif sub-blocks")
        ln = data[i]
        i += 1
        if ln == 0:
            return i
        i += ln


def _strip_gif(data: bytes):
    if len(data) < 13:
        raise ValueError("truncated gif header")
    packed = data[10]
    i = 13 + (3 * (2 ** ((packed & 7) + 1)) if packed & 0x80 else 0)
    if i > len(data):
        raise ValueError("truncated gif colour table")
    out = bytearray(data[:i])
    removed = []
    while i < len(data):
        block = data[i]
        if block == 0x3B:                     # trailer
            out += data[i:]
            break
        if block == 0x21:                     # extension
            if i + 1 >= len(data):
                raise ValueError("truncated gif extension")
            label = data[i + 1]
            start = i
            if label == 0xF9:                 # graphic control: part of the frame
                i = _gif_subblocks(data, i + 2)
                out += data[start:i]
                continue
            name = _GIF_DROP.get(label, "extension")
            i = _gif_subblocks(data, i + 2)
            removed.append(name)
            continue
        if block == 0x2C:                     # image descriptor
            if i + 10 > len(data):
                raise ValueError("truncated gif frame")
            lpacked = data[i + 9]
            j = i + 10
            if lpacked & 0x80:
                j += 3 * (2 ** ((lpacked & 7) + 1))
            if j >= len(data):
                raise ValueError("truncated gif local colour table")
            j = _gif_subblocks(data, j + 1)   # +1: LZW minimum code size
            out += data[i:j]
            i = j
            continue
        raise ValueError(f"unknown gif block 0x{block:02x}")
    return bytes(out), removed


def _strip_webp(data: bytes):
    if len(data) < 12 or data[8:12] != b"WEBP":
        raise ValueError("not a webp container")
    i, n, removed = 12, len(data), []
    body = bytearray()
    while i + 8 <= n:
        fourcc = data[i:i + 4]
        ln = int.from_bytes(data[i + 4:i + 8], "little")
        end = i + 8 + ln
        if end > n:
            raise ValueError("truncated webp chunk")
        chunk = bytearray(data[i:end])
        if fourcc in (b"EXIF", b"XMP "):
            removed.append("exif" if fourcc == b"EXIF" else "xmp")
        else:
            if fourcc == b"VP8X" and len(chunk) > 8:
                # the flags byte says which metadata chunks are present;
                # leaving it set over a stripped file is a lie the parser
                # would act on
                chunk[8] &= ~0x0C
            body += chunk
            if ln % 2:
                body += b"\x00"
        i = end
    out = bytearray(b"RIFF") + (len(body) + 4).to_bytes(4, "little") + b"WEBP"
    out += body
    return bytes(out), removed


_STRIP = {"jpeg": _strip_jpeg, "png": _strip_png, "gif": _strip_gif,
          "webp": _strip_webp}


def strip_metadata(data: bytes, fmt: str) -> tuple:
    """(bytes, removed): the same picture without its metadata, and the names
    of what was cut. The input object comes back untouched when there was
    nothing to remove, so a clean picture is never re-encoded."""
    fn = _STRIP.get(fmt)
    if fn is None:
        raise ImageRefused(
            f"I can't remove the metadata from a {fmt.upper()} picture",
            "Send it as a JPEG or PNG and I'll look at it.")
    try:
        out, removed = fn(data)
    except Exception as e:                     # noqa: BLE001
        raise ImageRefused(
            f"I couldn't read its {fmt.upper()} structure well enough to "
            f"remove the metadata ({e}), and I won't send a picture with "
            f"where you were still in it",
            "Send it again, or send a screenshot of it and I'll read that.")
    if not removed:
        return data, []
    return out, removed


def note(images: list, left_out: int = 0) -> str:
    """The line that tells the model what it is looking at. It names the
    canvas and format so a screenshot is not read as a photograph, and it
    says so when the tail of an album was too big to ride."""
    if not images:
        return ""
    parts = [f"{i['width']}x{i['height']} {i['fmt']}" for i in images]
    head = ("[he attached an image: " if len(images) == 1
            else f"[he attached {len(images)} images: ")
    out = head + ", ".join(parts) + "]"
    if left_out:
        out += (f"\n[{left_out} more were too big to send - say so if he "
                f"asks about them]")
    # A TRANSCRIPTION NEEDS A HANDLE, NOT A HOPE (main 12-17). Nothing asked
    # the model to separate what it read from what it said, so the reply was
    # the transcription, the reminder guard read a sentence inside it as a
    # claim we made, and his 677-character transcription came back cut to 193
    # with a denial spliced in. A fenced block is what the guard already treats
    # as material, so asking for the transcription inside one gives the mask
    # something to hold; the guard keeps a fallback for a reply that ignores
    # this, because a prompt is not a guarantee.
    if any(i.get("screen") for i in images):
        # THE SECOND HALF (12-17). The transcription is what the screen says;
        # this is what the screen IS. A stack trace still needs its trace, so
        # the transcription stays first and this is added to it rather than
        # put in its place.
        out += ("\n[this is a screenshot of a screen, not a photograph of a "
                "thing: after the transcription, say which app or screen it "
                "is, what controls and what state are visible, and what the "
                "selected item, dialog or error means]")
    out += ("\n[when you transcribe this image, put the transcription inside "
            "a ``` fenced block and write your own answer below it]")
    return out


def parts(images: list, text: str, left_out: int = 0) -> list:
    """The user content for a photo turn: his words, the note, then the
    pixels. Bytes live in this request only; history keeps the text."""
    body = (text or "").strip()
    _note = note(images, left_out)
    if _note:
        body = f"{body}\n\n{_note}".strip()
    out = [{"type": "text", "text": body}]
    for i in images:
        out.append({"type": "image_url",
                    "image_url": {"url": f"data:{i['mime']};base64,"
                                         f"{i['b64']}"}})
    return out


def fit(images: list) -> tuple:
    """Keep what one turn can carry: at most MAX_IMAGES and MAX_TURN_BYTES,
    newest first. Returns (kept, left_out). The caller says what was left."""
    kept, total = [], 0
    for img in images[:MAX_IMAGES]:
        if total + img["size"] > MAX_TURN_BYTES and kept:
            break
        kept.append(img)
        total += img["size"]
    return kept, len(images) - len(kept)


def data_url_bytes(part: dict) -> int:
    """Raw bytes behind one image part (base64 back to size), for the history
    budget. 0 when the part is not a data URL."""
    try:
        url = (part.get("image_url") or {}).get("url") or ""
    except AttributeError:
        return 0
    if not url.startswith("data:"):
        return 0
    return len(url) * 3 // 4
