"""Write a .pptx with the standard library only.

PORTED, NOT WRITTEN (main 12-17). The shape is Agent Zero's, taken from
plugins/_office/helpers/pptx_writer.py at agent0ai/agent-zero (225 lines,
standard library only: zipfile plus xml.sax.saxutils.escape). Their names are
kept - pptx_from_slides, slides_from_text, normalize_slides, _clean_slide_line,
the per-part XML builders and _zip_map - so a later reader can diff this against
their file instead of working out which of two writers is which.

One deliberate difference: they try python-pptx first and fall back to their own
OOXML. We do not carry python-pptx and will not add a dependency to a box whose
requirements do not have it, so pptx_from_slides goes straight to the OOXML
builder here. Their fallback is the part we keep; their first attempt is the
part we drop, and that is the whole diff in behaviour.

The reader that checks it is docread._zip_member_text over ppt/slides/slideN.xml,
which predates this writer and was not written to agree with it.
"""
import io
import json
import os
import re
import zipfile
from typing import Any
from xml.sax.saxutils import escape

A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"

MAX_SLIDES = 200


def pptx_from_text(title: str, content: str) -> bytes:
    return pptx_from_slides(slides_from_text(title, content))


def slides_from_text(title: str, content: str) -> list:
    normalized = normalize_slides(content)
    document_title = str(title or "Presentation").strip() or "Presentation"
    if not normalized:
        return [{"title": document_title, "bullets": []}]

    text = str(content or "")
    if len(normalized) == 1 and "---" not in text:
        slide = normalized[0]
        slide_title = str(slide.get("title") or "").strip()
        if slide_title and slide_title.casefold() != document_title.casefold():
            return [{"title": document_title,
                     "bullets": [slide_title, *slide.get("bullets", [])]}]
    return normalized


def normalize_slides(value: Any) -> list:
    if value is None:
        return []
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return []
        if stripped.startswith("[") or stripped.startswith("{"):
            return normalize_slides(json.loads(stripped))
        chunks = re.split(r"(?m)^\s*---+\s*$", stripped)
        result = []
        for chunk in chunks:
            lines = [_clean_slide_line(line) for line in chunk.splitlines()
                     if line.strip()]
            lines = [line for line in lines if line]
            if lines:
                result.append({"title": lines[0], "bullets": lines[1:]})
        return result
    if isinstance(value, dict):
        return [_slide_from_mapping(value)]
    if isinstance(value, list):
        result = []
        for item in value:
            if isinstance(item, dict):
                result.append(_slide_from_mapping(item))
            elif isinstance(item, str):
                result.extend(normalize_slides(item))
            elif isinstance(item, (list, tuple)):
                lines = [_clean_slide_line(part) for part in item
                         if str(part).strip()]
                if lines:
                    result.append({"title": lines[0], "bullets": lines[1:]})
            else:
                result.append({"title": str(item), "bullets": []})
        return result
    return [{"title": str(value), "bullets": []}]


def pptx_from_slides(slides: list) -> bytes:
    normalized = normalize_slides(slides)
    if not normalized:
        normalized = [{"title": "Presentation", "bullets": []}]
    return _pptx_from_slides_ooxml(normalized)


def _slide_from_mapping(value: dict) -> dict:
    title = _clean_slide_line(value.get("title") or value.get("heading")
                              or "Slide")
    bullets = value.get("bullets")
    if bullets is None:
        body = value.get("body") or value.get("content") or ""
        bullets = [_clean_slide_line(line) for line in str(body).splitlines()
                   if line.strip()]
    elif isinstance(bullets, str):
        bullets = [_clean_slide_line(line) for line in bullets.splitlines()
                   if line.strip()]
    else:
        bullets = [_clean_slide_line(item) for item in bullets]
    return {"title": title or "Slide",
            "bullets": [bullet for bullet in bullets if bullet]}


def _clean_slide_line(value: Any) -> str:
    line = str(value or "").strip()
    line = re.sub(r"^\s{0,3}#{1,6}\s+", "", line)
    line = re.sub(r"^\s*(?:[-*\u2022]|\d+[.)])\s+", "", line)
    return line.strip()


def _pptx_from_slides_ooxml(slides: list) -> bytes:
    files: dict = {
        "[Content_Types].xml": _pptx_content_types(len(slides)),
        "_rels/.rels": (
            '<?xml version="1.0" encoding="UTF-8"?>'
            f'<Relationships xmlns="{REL_NS}">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/'
            'relationships/officeDocument" '
            'Target="ppt/presentation.xml"/>'
            "</Relationships>"
        ),
        "ppt/_rels/presentation.xml.rels": _pptx_presentation_rels(len(slides)),
        "ppt/presentation.xml": _pptx_presentation_xml(len(slides)),
    }
    for index, slide in enumerate(slides, start=1):
        files[f"ppt/slides/slide{index}.xml"] = _pptx_slide_xml(slide)
    return _zip_map(files)


def _pptx_content_types(count: int) -> str:
    overrides = [
        '<Override PartName="/ppt/presentation.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.'
        'presentationml.presentation.main+xml"/>'
    ]
    for index in range(1, count + 1):
        overrides.append(
            f'<Override PartName="/ppt/slides/slide{index}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.'
            'presentationml.slide+xml"/>'
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<Types xmlns="{CT_NS}">'
        '<Default Extension="rels" ContentType="application/vnd.'
        'openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        + "".join(overrides)
        + "</Types>"
    )


def _pptx_presentation_rels(count: int) -> str:
    rels = []
    for index in range(1, count + 1):
        rels.append(
            f'<Relationship Id="rId{index}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/'
            'relationships/slide" '
            f'Target="slides/slide{index}.xml"/>'
        )
    return ('<?xml version="1.0" encoding="UTF-8"?>'
            f'<Relationships xmlns="{REL_NS}">' + "".join(rels)
            + "</Relationships>")


def _pptx_presentation_xml(count: int) -> str:
    slide_ids = "".join(
        f'<p:sldId id="{255 + index}" r:id="rId{index}"/>'
        for index in range(1, count + 1))
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<p:presentation xmlns:p="{P_NS}" xmlns:r="{R_NS}">'
        f"<p:sldIdLst>{slide_ids}</p:sldIdLst>"
        '<p:sldSz cx="9144000" cy="5143500"/>'
        "</p:presentation>"
    )


def _pptx_slide_xml(slide: dict) -> str:
    title = str(slide.get("title") or "Slide")
    bullets = [str(item) for item in slide.get("bullets") or []]
    paragraphs = [title, *bullets]
    text = "".join(f"<a:p><a:r><a:t>{escape(item)}</a:t></a:r></a:p>"
                   for item in paragraphs)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<p:sld xmlns:a="{A_NS}" xmlns:p="{P_NS}">'
        "<p:cSld><p:spTree>"
        '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/>'
        "</p:nvGrpSpPr>"
        "<p:grpSpPr/>"
        '<p:sp><p:nvSpPr><p:cNvPr id="2" name="Content"/><p:cNvSpPr/>'
        "<p:nvPr/></p:nvSpPr>"
        f"<p:txBody><a:bodyPr/><a:lstStyle/>{text}</p:txBody>"
        "</p:sp>"
        "</p:spTree></p:cSld>"
        "</p:sld>"
    )


def _zip_map(files_map: dict) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for name, value in files_map.items():
            z.writestr(name,
                       value.encode("utf-8") if isinstance(value, str)
                       else value)
    return buffer.getvalue()


def write_pptx(path: str, title: str, content: str) -> dict:
    """Write a deck to path. Same contract as sheetwrite.write_xlsx: a dict,
    never an exception, and nothing left behind when it fails."""
    slides = slides_from_text(title, content)
    if len(slides) > MAX_SLIDES:
        return {"ok": False,
                "error": f"that is {len(slides)} slides and this writes at "
                         f"most {MAX_SLIDES}"}
    body = pptx_from_slides(slides)
    tmp = f"{path}.tmp"
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(tmp, "wb") as f:
            f.write(body)
        os.replace(tmp, path)
    except OSError as e:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return {"ok": False, "error": f"the file could not be written: {e}"}
    return {"ok": True, "path": path, "bytes": os.path.getsize(path),
            "slides": len(slides)}
