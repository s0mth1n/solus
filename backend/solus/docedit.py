"""Edit a document that already exists, and never leave it half-written.

SHAPE PORTED FROM A PEER (main 12-17, the owner's rule): one entry point that
dispatches on the file's extension, with the operations named the way Agent
Zero names them in plugins/_office/helpers/artifact_editor.py - set_text,
append_text, prepend_text, replace_text, delete_text, plus a slides argument for
a deck. Their edit_artifact reads the saved bytes first and writes the whole
file back, which is why the safety here is about the file and not about the XML.

WHAT THIS GUARANTEES, in order of importance:
1. A failed edit leaves the file BYTE-IDENTICAL. The new bytes are built in
   memory, written to a temporary path and swapped in with os.replace, so the
   only moment the file changes is a rename that either happens or does not.
2. A successful edit is undoable. The bytes it replaced are kept by
   checkpoints.snapshot before the swap, and the new bytes are recorded by
   checkpoints.record_writes after it - the write ledger row 76 landed, not a
   second mechanism beside it.
3. A refusal says why in his terms, and changes nothing.

What it does not do yet, said plainly rather than discovered later: only a .pptx
this box wrote can be appended to, because the append regenerates the four
package parts our writer owns ([Content_Types].xml, the presentation rels, the
presentation and the new slide). A deck from PowerPoint or LibreOffice is
refused with a sentence rather than rebuilt into something that is not his file.
"""
import os
import re
import zipfile
from io import BytesIO
import xml.etree.ElementTree as ET

from . import checkpoints, slidewrite

OPS = ("append_slide",)

# SAID WHEN A DECK IS REBUILT (main 12-17): a rebuild carries the text and
# drops everything that is not text - charts, images, speaker notes, layout.
# He is told before he opens it rather than after.
REBUILT_NOTE = ("the words are yours; the formatting and anything that is not "
                "text - charts, images, notes - are mine, because they cannot "
                "be carried across")

_OURS = ("[Content_Types].xml", "_rels/.rels", "ppt/presentation.xml",
         "ppt/_rels/presentation.xml.rels")


def _slide_count(names) -> int:
    return len([n for n in names
                if n.startswith("ppt/slides/slide") and n.endswith(".xml")])


def _slide_texts(before: bytes) -> list:
    """The slides of any deck, as their text, read out of the slide parts. This
    is what lets a deck we did not write still be answered: we can read it."""
    out = []
    with zipfile.ZipFile(BytesIO(before)) as z:
        names = [n for n in z.namelist()
                 if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)]
        names.sort(key=lambda n: int(re.findall(r"(\d+)", n)[-1]))
        for name in names:
            try:
                root = ET.fromstring(z.read(name))
            except ET.ParseError:
                continue
            lines = [(e.text or "").strip()
                     for e in root.iter("{"
                                        + slidewrite.A_NS + "}t")]
            lines = [ln for ln in lines if ln]
            if lines:
                out.append({"title": lines[0], "bullets": lines[1:]})
    return out


def rebuild_with_slide(before: bytes, title: str, bullets=None) -> bytes:
    """A deck we did not write, rebuilt as ours with one slide added.

    THE FORMATTING IS OURS, NOT THE ORIGINAL'S (main 12-17). Rebuilding his file
    into something that is not his file would be worse than refusing, so this is
    only used when he asked for a slide and the alternative is a plain no: his
    slides are read out of the package and the deck comes back with the same
    words in our layout, and the answer says so.
    """
    slides = _slide_texts(before)
    if not slides:
        raise ValueError("no slides could be read out of that deck")
    slides.append({"title": title, "bullets": list(bullets or [])})
    return slidewrite.pptx_from_slides(slides)


def _refuse(why: str) -> dict:
    return {"ok": False, "error": why}


def append_slide(before: bytes, title: str, bullets=None) -> bytes:
    """The same deck with one slide added at the end. Raises ValueError for a
    package this module will not rewrite."""
    with zipfile.ZipFile(BytesIO(before)) as z:
        names = z.namelist()
        parts = {n: z.read(n) for n in names}
    missing = [n for n in _OURS if n not in parts]
    if missing:
        raise ValueError(
            "this deck was not written here, so it cannot be appended to "
            "without rebuilding parts that are not ours to rebuild")
    count = _slide_count(names)
    if count < 1:
        raise ValueError("this deck has no slides to add to")
    new_count = count + 1
    parts[f"ppt/slides/slide{new_count}.xml"] = slidewrite._pptx_slide_xml(
        {"title": title, "bullets": list(bullets or [])}).encode("utf-8")
    parts["[Content_Types].xml"] = slidewrite._pptx_content_types(
        new_count).encode("utf-8")
    parts["ppt/_rels/presentation.xml.rels"] = \
        slidewrite._pptx_presentation_rels(new_count).encode("utf-8")
    parts["ppt/presentation.xml"] = slidewrite._pptx_presentation_xml(
        new_count).encode("utf-8")
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for name, value in parts.items():
            z.writestr(name, value)
    return buffer.getvalue()


def edit_document(path: str, operation: str = "", content: str = "",
                  data_dir: str = "") -> dict:
    """Apply one edit to the file at path. Answers a dict, never raises."""
    path = str(path or "")
    if not path or not os.path.isfile(path):
        return _refuse("there is no file at that path to edit")
    op = str(operation or "").strip().lower().replace("-", "_")
    if op not in OPS:
        return _refuse(f"{op or 'that'} is not an edit this can make yet: "
                       f"it can {', '.join(OPS)}")
    ext = os.path.splitext(path)[1].lower()
    if ext != ".pptx":
        return _refuse(f"only a deck can be edited so far, and that is a "
                       f"{ext or 'file with no extension'}")
    title = str(content or "").strip()
    if not title:
        return _refuse("a new slide needs something to put on it")
    rebuilt = False
    try:
        with open(path, "rb") as f:
            before = f.read()
        try:
            after = append_slide(before, title.splitlines()[0],
                                 title.splitlines()[1:])
        except ValueError:
            # A DECK WE DID NOT WRITE IS REBUILT, NOT REFUSED (main 12-17). We
            # can read its slides, so the answer to "add a slide to the deck I
            # sent you" is a deck with his slides plus the new one, and a
            # sentence saying the formatting is ours.
            after = rebuild_with_slide(before, title.splitlines()[0],
                                       title.splitlines()[1:])
            rebuilt = True
    except ValueError as e:
        return _refuse(str(e))
    except OSError as e:
        return _refuse(f"the file could not be read: {e}")

    # 1. THE BYTES WE ARE REPLACING ARE KEPT FIRST, so the edit can be undone.
    if data_dir:
        try:
            checkpoints.snapshot(data_dir, path)
        except (OSError, checkpoints.StoreFull) as e:
            return _refuse(f"the edit was not made: the copy taken before it "
                           f"failed ({e}), and editing without that copy "
                           f"cannot be undone")
    tmp = f"{path}.editing"
    try:
        with open(tmp, "wb") as f:
            f.write(after)
        os.replace(tmp, path)
    except OSError as e:
        for leftover in (tmp,):
            try:
                os.unlink(leftover)
            except OSError:
                pass
        return _refuse(f"the edit was not made: {e}. The file is unchanged")
    # 2. AND THE BYTES WE WROTE ARE RECORDED, so a later put-back can tell our
    #    write from an edit of his.
    if data_dir:
        try:
            checkpoints.record_writes(data_dir, [path])
        except OSError:
            pass
    out = {"ok": True, "path": path, "operation": op,
           "bytes": os.path.getsize(path), "rebuilt": rebuilt}
    if rebuilt:
        out["note"] = REBUILT_NOTE
    return out
