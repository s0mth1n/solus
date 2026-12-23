"""Google Docs: a document's words, and a document's shape.

Two tools, both reads: docs_read (the document as text) and docs_structure
(the document as it is built - headings, lists, tables, links - so a reader
can see the shape instead of a wall of sentences). Nothing here edits a
document, so nothing here is shown on an approval card.

Ported from taylorwilsdon/google_workspace_mcp (MIT, Copyright (c) Taylor
Wilsdon):

- gdocs/docs_plain_text.py, render_doc_to_plain_text and its renderer: every
  element that carries words or meaning gets an annotation rather than
  disappearing (a link keeps its destination, a person chip its address, an
  image its title, a footnote its text), tables keep their rows and cells, and
  tabs, headers and footers are labelled.
- gdocs/docs_markdown.py, convert_doc_to_markdown: the heading map (Title and
  Heading 1-6), ordered and unordered lists with their nesting and their
  running counters, checklists, tables with a header separator, bold / italic
  / strikethrough / code runs, links joined across styled runs, smart chips,
  footnotes, and pending suggestions marked inline.
- gdocs/docs_links.py, resolve_link_target and text_run_link: one place that
  decides whether a link is a URL, a heading, a bookmark or a tab, so both
  renderers agree about it.
- gdocs/docs_tools.py, the document fetch: includeTabsContent=True so a
  multi-tab document is read whole, and a URL is accepted where an id is.

The google-api-python-client service objects are replaced by gauth.call
against the same REST endpoint. Text colours and comments are not ported.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import quote

from . import gauth

API = gauth.DOCS_API + "/documents"

# what one read hands the model, and the offset that reads on from there
BODY_CAP = 8000

MONO_FONTS = {"Courier New", "Consolas", "Roboto Mono", "Source Code Pro"}

HEADING_MAP = {
    "TITLE": "#",
    "SUBTITLE": "##",
    "HEADING_1": "#",
    "HEADING_2": "##",
    "HEADING_3": "###",
    "HEADING_4": "####",
    "HEADING_5": "#####",
    "HEADING_6": "######",
}

SUGGESTION_INSERT = ("{++", "++}")
SUGGESTION_DELETE = ("{--", "--}")
SUGGESTION_LEGEND = (
    "> Pending suggestions are marked inline: {++inserted text++}, "
    "{--deleted text--}. Suggested formatting is shown as if accepted.\n\n")
_SUGGESTION_KEYS = ("suggestedInsertionIds", "suggestedDeletionIds",
                    "suggestedTextStyleChanges")

TAB_HEADER = "\n--- TAB: {name} (ID: {tab_id}) ---\n"
_TRAILING_NEWLINES = re.compile(r"(\n+)$")
_STRUCTURAL_KEYS = {"startIndex", "endIndex", "suggestedInsertionIds",
                    "suggestedDeletionIds"}
_PARAGRAPH_KEYS = _STRUCTURAL_KEYS | {"suggestedTextStyleChanges"}


class DocsError(ValueError):
    """A refusal that is safe to show the model."""


def _q(value: str) -> str:
    return quote(str(value), safe="")


# ---------- link targets (ported: gdocs/docs_links.py) ----------

@dataclass(frozen=True)
class LinkTarget:
    kind: str                      # url | heading | bookmark | tab | unknown
    value: str | None = None
    tab_id: str | None = None


def _as_string(value) -> str | None:
    if value is None or value == "":
        return None
    return str(value)


def _internal_target(target) -> tuple:
    if isinstance(target, dict):
        return _as_string(target.get("id")), _as_string(target.get("tabId"))
    return _as_string(target), None


def resolve_link_target(link) -> LinkTarget | None:
    """URL, then heading, then bookmark, then tab. `headingId` and
    `bookmarkId` are the legacy spellings of the nested targets."""
    if not link:
        return None
    url = link.get("url")
    if url:
        return LinkTarget("url", str(url))
    heading_id, heading_tab = _internal_target(link.get("heading"))
    if not heading_id:
        heading_id = _as_string(link.get("headingId"))
        heading_tab = heading_tab or _as_string(link.get("tabId"))
    if heading_id:
        return LinkTarget("heading", heading_id, heading_tab)
    bookmark_id, bookmark_tab = _internal_target(link.get("bookmark"))
    if not bookmark_id:
        bookmark_id = _as_string(link.get("bookmarkId"))
        bookmark_tab = bookmark_tab or _as_string(link.get("tabId"))
    if bookmark_id:
        return LinkTarget("bookmark", bookmark_id, bookmark_tab)
    tab_id = _as_string(link.get("tabId"))
    if tab_id:
        return LinkTarget("tab", tab_id)
    return LinkTarget("unknown")


def text_run_link(elements: list, index: int):
    """The link of the paragraph element at `index`, if it is a text run."""
    if 0 <= index < len(elements):
        return elements[index].get("textRun", {}).get("textStyle", {}).get("link")
    return None


# ---------- plain text (ported: gdocs/docs_plain_text.py) ----------

def render_plain_text(doc: dict, current_tab_id: str | None = None) -> str:
    """The document as text, keeping the annotations that carry meaning."""
    return _PlainText().document(doc, current_tab_id)


class _PlainText:
    def document(self, doc: dict, current_tab_id: str | None = None) -> str:
        parts = [self._context(doc, current_tab_id)]
        for tab in doc.get("tabs", []) or []:
            parts.append(self._tab(tab))
        return "".join(parts)

    def _tab(self, tab: dict, level: int = 0) -> str:
        out: list = []
        document_tab = tab.get("documentTab")
        if document_tab is not None:
            props = tab.get("tabProperties", {}) or {}
            title = props.get("title", "Untitled Tab")
            tab_id = props.get("tabId", "unknown")
            out.append(TAB_HEADER.format(name="    " * level + str(title),
                                         tab_id=tab_id))
            out.append(self._context(document_tab, tab_id))
        for child in tab.get("childTabs", []) or []:
            out.append(self._tab(child, level + 1))
        return "".join(out)

    def _context(self, context: dict, current_tab_id: str | None) -> str:
        referenced: set = set()
        parts: list = [self._segment((context.get("body") or {}).get(
            "content", []), context, current_tab_id, referenced)]
        for header_id, header in (context.get("headers") or {}).items():
            parts.append(f"\n--- HEADER: {header_id} ---\n")
            parts.append(self._segment(header.get("content", []), context,
                                       current_tab_id, referenced))
        for footer_id, footer in (context.get("footers") or {}).items():
            parts.append(f"\n--- FOOTER: {footer_id} ---\n")
            parts.append(self._segment(footer.get("content", []), context,
                                       current_tab_id, referenced))
        positioned = context.get("positionedObjects") or {}
        loose = [oid for oid in positioned if oid not in referenced]
        if loose:
            parts.append("\n--- UNRESOLVED POSITIONED OBJECTS ---\n")
            for oid in loose:
                parts.append(f"{oid}: {self._object(oid, positioned, 'Positioned object')}\n")
        return "".join(parts)

    def _segment(self, content: list, context: dict,
                 current_tab_id: str | None, referenced: set,
                 active_footnotes: set | None = None) -> str:
        refs: list = []
        rendered = self._elements(content, context, current_tab_id,
                                  referenced, refs)
        active = set(active_footnotes or ())
        for footnote_id in refs:
            if footnote_id in active:
                continue
            footnote = (context.get("footnotes") or {}).get(footnote_id)
            if not footnote:
                continue
            text = self._segment(footnote.get("content", []), context,
                                 current_tab_id, referenced,
                                 active | {footnote_id}).strip()
            if rendered and not rendered.endswith("\n"):
                rendered += "\n"
            rendered += f"Footnote {footnote_id}: {text}\n"
        return rendered

    def _elements(self, elements: list, context: dict,
                  current_tab_id: str | None, referenced: set,
                  refs: list) -> str:
        parts: list = []
        for position, element in enumerate(elements or []):
            if "paragraph" in element:
                text = self._paragraph(element.get("paragraph", {}), context,
                                       current_tab_id, referenced, refs)
                if text:
                    parts.append(text)
            elif "table" in element:
                if parts and not parts[-1].endswith("\n"):
                    parts.append("\n")
                parts.append(self._table(element.get("table", {}), context,
                                         current_tab_id, referenced, refs))
            elif "tableOfContents" in element:
                parts.append(self._elements(
                    (element.get("tableOfContents") or {}).get("content", []),
                    context, current_tab_id, referenced, refs))
            elif "sectionBreak" in element:
                # every body opens with one; only a later one is the author's
                if position > 0:
                    parts.append("[Section Break]\n")
            else:
                kind = _variant(element, _STRUCTURAL_KEYS)
                if kind:
                    parts.append(f"[Unsupported Google Docs element: {kind}]")
        return "".join(parts)

    def _paragraph(self, paragraph: dict, context: dict,
                   current_tab_id: str | None, referenced: set,
                   refs: list) -> str:
        parts: list = []
        elements = paragraph.get("elements", []) or []
        for position, element in enumerate(elements):
            if "textRun" in element:
                run = element.get("textRun", {}) or {}
                content = str(run.get("content", "")).replace(
                    "\ue907", "[Smart Chip: details unavailable from Docs API]")
                link = (run.get("textStyle") or {}).get("link")
                if link and text_run_link(elements, position + 1) == link:
                    parts.append(content)
                else:
                    parts.append(self._linked(content, link, current_tab_id))
            elif "person" in element:
                props = (element["person"] or {}).get("personProperties", {})
                name = props.get("name", "")
                email = props.get("email", "")
                if name and email:
                    parts.append(f"{name} <{email}>")
                elif name or email:
                    parts.append(name or f"<{email}>")
                else:
                    parts.append("[Person chip: details unavailable]")
            elif "richLink" in element:
                props = (element["richLink"] or {}).get("richLinkProperties", {})
                title = props.get("title", "")
                uri = props.get("uri", "")
                if title and uri:
                    parts.append(f"{title} ({uri})")
                elif title or uri:
                    parts.append(title or uri)
                else:
                    parts.append("[Rich link: details unavailable]")
            elif "dateElement" in element:
                props = (element["dateElement"] or {}).get(
                    "dateElementProperties", {})
                parts.append(props.get("displayText")
                             or props.get("timestamp")
                             or "[Date: details unavailable]")
            elif "dropdown" in element:
                props = (element["dropdown"] or {}).get("dropdownProperties", {})
                parts.append(props.get("displayValue")
                             or "[Dropdown: details unavailable]")
            elif "inlineObjectElement" in element:
                oid = (element["inlineObjectElement"] or {}).get(
                    "inlineObjectId", "")
                parts.append(self._object(oid, context.get("inlineObjects", {}),
                                          "Inline object"))
            elif "positionedObjectElement" in element:
                oid = (element["positionedObjectElement"] or {}).get(
                    "positionedObjectId", "")
                referenced.add(oid)
                parts.append(self._object(
                    oid, context.get("positionedObjects", {}),
                    "Positioned object"))
            elif "footnoteReference" in element:
                fid = (element["footnoteReference"] or {}).get("footnoteId", "")
                if fid:
                    if fid not in refs:
                        refs.append(fid)
                    parts.append(f"[Footnote: {fid}]")
            elif "pageBreak" in element:
                parts.append("[Page Break]")
            elif "columnBreak" in element:
                parts.append("[Column Break]")
            elif "horizontalRule" in element:
                parts.append("[Horizontal Rule]")
            elif "autoText" in element:
                parts.append("[Auto text: %s]" % (element["autoText"] or {}).get(
                    "type", "UNKNOWN"))
            elif "equation" in element:
                parts.append("[Equation]")
            else:
                kind = _variant(element, _PARAGRAPH_KEYS)
                if kind:
                    parts.append(f"[Unsupported Google Docs element: {kind}]")
        text = "".join(parts)
        positioned = paragraph.get("positionedObjectIds", []) or []
        if positioned:
            trailing = ""
            match = _TRAILING_NEWLINES.search(text)
            if match:
                trailing = match.group(1)
                text = text[: match.start()]
            for oid in positioned:
                referenced.add(oid)
                marker = self._object(oid, context.get("positionedObjects", {}),
                                      "Positioned object")
                sep = " " if text and not text.endswith((" ", "\t")) else ""
                text += sep + marker
            text += trailing
        return text

    def _table(self, table: dict, context: dict, current_tab_id: str | None,
               referenced: set, refs: list) -> str:
        rows: list = []
        for row in table.get("tableRows", []) or []:
            cells: list = []
            for cell in row.get("tableCells", []) or []:
                text = self._elements(cell.get("content", []), context,
                                      current_tab_id, referenced, refs).strip()
                cells.append(" ".join(line.strip()
                                      for line in text.splitlines()
                                      if line.strip()))
            rows.append("\t".join(cells))
        return "\n".join(rows) + ("\n" if rows else "")

    def _linked(self, content: str, link, current_tab_id: str | None) -> str:
        target = resolve_link_target(link)
        if not target or not content:
            return content
        trailing = ""
        match = _TRAILING_NEWLINES.search(content)
        if match:
            trailing = match.group(1)
            content = content[: match.start()]
        if not content:
            return trailing
        return self._annotate(content, target, current_tab_id) + trailing

    @staticmethod
    def _annotate(label: str, target: LinkTarget,
                  current_tab_id: str | None) -> str:
        if target.kind == "url":
            return f"{label} ({target.value})"
        if target.kind in ("heading", "bookmark"):
            tab_id = target.tab_id or current_tab_id
            tab_part = f", tab: {tab_id}" if tab_id else ""
            return f"{label} [{target.kind}: {target.value}{tab_part}]"
        if target.kind == "tab":
            return f"{label} [tab: {target.value}]"
        return f"{label} [link target unavailable]"

    @staticmethod
    def _object(object_id: str, objects: dict, kind: str) -> str:
        obj = objects.get(object_id, {}) if object_id else {}
        key = ("inlineObjectProperties" if kind == "Inline object"
               else "positionedObjectProperties")
        embedded = (obj.get(key) or {}).get("embeddedObject", {}) or {}
        title = embedded.get("title") or embedded.get("description") or ""
        uri = (embedded.get("imageProperties") or {}).get("sourceUri")
        if title and uri:
            return f"[Image: {title}; URI: {uri}]"
        if title:
            return f"[Image: {title}]"
        if uri:
            return f"[Image; URI: {uri}]"
        return f"[{kind} {object_id or 'ID'}: details unavailable]"


def _variant(element: dict, ignored: set) -> str | None:
    return next((key for key in element if key not in ignored), None)


# ---------- structure (ported: gdocs/docs_markdown.py) ----------

def render_structure(doc: dict) -> str:
    """The document as its own structure: headings, lists, tables, links."""
    tabs = doc.get("tabs", []) or []
    if tabs:
        body = _tabs_to_markdown(tabs)
    else:
        body = _body_to_markdown(doc)
    rendered: list = []
    _collect_tabs(tabs, rendered)
    if any(_has_suggestions([tab_doc.get("body"), tab_doc.get("footnotes")])
           for _, tab_doc in (rendered or [("", doc)])):
        return SUGGESTION_LEGEND + body
    return body


def _has_suggestions(node) -> bool:
    if isinstance(node, dict):
        if any(node.get(key) for key in _SUGGESTION_KEYS):
            return True
        return any(_has_suggestions(v) for v in node.values())
    if isinstance(node, list):
        return any(_has_suggestions(item) for item in node)
    return False


def _collect_tabs(tabs: list, result: list) -> None:
    for tab in tabs or []:
        props = tab.get("tabProperties", {}) or {}
        doc_tab = tab.get("documentTab", {}) or {}
        if doc_tab:
            result.append((props.get("title", "Untitled Tab"), doc_tab))
        _collect_tabs(tab.get("childTabs", []), result)


def _tabs_to_markdown(tabs: list) -> str:
    docs: list = []
    _collect_tabs(tabs, docs)
    if len(docs) == 1:
        return _body_to_markdown(docs[0][1])
    sections = [f"# {title}\n\n{_body_to_markdown(tab_doc)}"
                for title, tab_doc in docs]
    return "\n".join(sections).rstrip("\n") + "\n"


def _body_to_markdown(doc: dict) -> str:
    """One document body (or documentTab) as markdown."""
    content = (doc.get("body") or {}).get("content", [])
    lists_meta = doc.get("lists", {}) or {}
    footnotes_meta = doc.get("footnotes", {}) or {}
    inline_objects = doc.get("inlineObjects", {}) or {}

    lines: list = []
    counters: dict = {}
    columns: dict = {}
    prev_was_list = False
    footnote_defs: list = []

    for position, element in enumerate(content or []):
        if "paragraph" in element:
            para = element["paragraph"]
            text = _paragraph_text(para, footnotes_meta, inline_objects,
                                   footnote_defs)
            bullet = para.get("bullet")
            if bullet:
                list_id = bullet["listId"]
                nesting = bullet.get("nestingLevel", 0)
                for key in [k for k in counters
                            if k[0] == list_id and k[1] > nesting]:
                    del counters[key]
            if not text.strip():
                prev_was_list = False
                continue
            if bullet:
                if _is_checklist(lists_meta, list_id, nesting):
                    checked = _is_checked(para)
                    box = "[x]" if checked else "[ ]"
                    default_indent = "  " * nesting
                    cb_text = (_paragraph_text(para, footnotes_meta,
                                               inline_objects, footnote_defs,
                                               skip_strikethrough=True)
                               if checked else text)
                    marker, item = "- ", f"{box} {cb_text}"
                elif _is_ordered(lists_meta, list_id, nesting):
                    key = (list_id, nesting)
                    counters[key] = counters.get(key, 0) + 1
                    count = counters[key]
                    if count > 1 and columns and max(columns) < nesting:
                        lines.append("")
                    default_indent = "   " * nesting
                    marker, item = f"{count}. ", text
                else:
                    default_indent = "  " * nesting
                    marker, item = "- ", text
                for level in [lv for lv in columns if lv > nesting]:
                    del columns[level]
                parent_column = next((columns[lv]
                                      for lv in range(nesting - 1, -1, -1)
                                      if lv in columns), None)
                indent = (" " * parent_column if parent_column is not None
                          else default_indent)
                columns[nesting] = len(indent) + len(marker)
                lines.append(f"{indent}{marker}{item}")
                prev_was_list = True
            else:
                columns.clear()
                if prev_was_list:
                    counters.clear()
                    lines.append("")
                    prev_was_list = False
                style = para.get("paragraphStyle", {}) or {}
                prefix = HEADING_MAP.get(style.get("namedStyleType",
                                                   "NORMAL_TEXT"), "")
                if prefix:
                    lines.append(f"{prefix} {text}")
                    lines.append("")
                else:
                    lines.append(text)
                    lines.append("")
        elif "table" in element:
            columns.clear()
            if prev_was_list:
                counters.clear()
                lines.append("")
                prev_was_list = False
            lines.append(_table_markdown(element["table"], footnotes_meta,
                                         inline_objects, footnote_defs))
            lines.append("")
        elif "sectionBreak" in element and position > 0:
            lines.append("[Section Break]")
            lines.append("")

    if footnote_defs:
        lines.append("")
        for fn_id, fn_text in footnote_defs:
            lines.append(f"[^{fn_id}]: {fn_text}")
    return "\n".join(lines).rstrip("\n") + "\n"


def _paragraph_text(para: dict, footnotes_meta: dict, inline_objects: dict,
                    footnote_defs: list, skip_strikethrough: bool = False,
                    active_footnotes: set | None = None) -> str:
    """One paragraph's elements as inline markdown."""
    parts: list = []
    elements = para.get("elements", []) or []
    link_start = 0
    for position, elem in enumerate(elements):
        if "textRun" in elem:
            group = _link_group(elements, position)
            link = group[0] if group else None
            if _link_group(elements, position - 1) != group:
                link_start = len(parts)
            parts.append(_text_run(elem["textRun"], skip_strikethrough))
            if link and _link_group(elements, position + 1) != group:
                parts[link_start:] = [_mark_suggested(
                    _apply_link("".join(parts[link_start:]), link),
                    elem["textRun"])]
                link_start = len(parts)
            elif not link:
                parts[-1] = _mark_suggested(parts[-1], elem["textRun"])
            continue
        if "person" in elem:
            carrier = elem["person"]
            props = carrier.get("personProperties", {}) or {}
            name = props.get("name", "")
            email = props.get("email", "")
            part = f"[{name or email}](mailto:{email})" if email \
                else (name or "")
        elif "richLink" in elem:
            carrier = elem["richLink"]
            props = carrier.get("richLinkProperties", {}) or {}
            title = props.get("title", "")
            uri = props.get("uri", "")
            if title and uri:
                part = f"[{title}]({uri})"
            else:
                part = uri or title or ""
        elif "dateElement" in elem:
            carrier = elem["dateElement"]
            props = carrier.get("dateElementProperties", {}) or {}
            part = props.get("displayText", "")
            if not part and props.get("timestamp"):
                try:
                    part = datetime.fromisoformat(
                        str(props["timestamp"]).replace("Z", "+00:00")
                    ).strftime("%Y-%m-%d")
                except (ValueError, TypeError):
                    part = str(props["timestamp"])
        elif "dropdown" in elem:
            carrier = elem["dropdown"]
            part = (carrier.get("dropdownProperties") or {}).get(
                "displayValue", "")
        elif "inlineObjectElement" in elem:
            carrier = elem["inlineObjectElement"]
            part = _inline_object(carrier, inline_objects)
        elif "footnoteReference" in elem:
            carrier = elem["footnoteReference"]
            part = _footnote_reference(carrier, footnotes_meta,
                                       inline_objects, footnote_defs,
                                       active_footnotes)
        elif "horizontalRule" in elem:
            carrier = elem["horizontalRule"]
            part = "\n---\n"
        elif "autoText" in elem:
            carrier = elem["autoText"]
            kind = carrier.get("type", "")
            part = {"PAGE_NUMBER": "[Page #]",
                    "PAGE_COUNT": "[Page Count]"}.get(kind, "")
        elif "pageBreak" in elem:
            carrier = elem["pageBreak"]
            part = "[Page Break]"
        elif "columnBreak" in elem:
            carrier = elem["columnBreak"]
            part = "[Column Break]"
        elif "equation" in elem:
            carrier = elem["equation"]
            part = "[Equation]"
        else:
            continue
        parts.append(_mark_suggested(part, carrier))
    return "".join(parts).strip()


def _mark_suggested(text: str, carrier: dict) -> str:
    if not text:
        return text
    if carrier.get("suggestedDeletionIds"):
        text = f"{SUGGESTION_DELETE[0]}{text}{SUGGESTION_DELETE[1]}"
    if carrier.get("suggestedInsertionIds"):
        text = f"{SUGGESTION_INSERT[0]}{text}{SUGGESTION_INSERT[1]}"
    return text


def _link_group(elements: list, index: int):
    """The effective link and suggestion ids of the run at `index`, so
    neighbouring runs of one link are rendered as one link."""
    if 0 <= index < len(elements) and "textRun" in elements[index]:
        run = elements[index]["textRun"]
        return (_effective_style(run).get("link"),
                tuple(run.get("suggestedInsertionIds", ())),
                tuple(run.get("suggestedDeletionIds", ())))
    return None


def _text_run(text_run: dict, skip_strikethrough: bool = False) -> str:
    style = _effective_style(text_run)
    text = str(text_run.get("content", "")).rstrip("\n")
    text = text.replace("\ue907", "[Smart Chip]")
    if not text:
        return ""
    return _apply_style(text, style, skip_strikethrough)


def _effective_style(text_run: dict) -> dict:
    """The run's text style with pending style suggestions applied: only the
    fields a suggestion flags are taken from it."""
    style = dict(text_run.get("textStyle", {}) or {})
    for change in (text_run.get("suggestedTextStyleChanges") or {}).values():
        suggested = change.get("textStyle", {}) or {}
        for key, flagged in (change.get("textStyleSuggestionState")
                             or {}).items():
            if not flagged or not key.endswith("Suggested"):
                continue
            field = key[: -len("Suggested")]
            if field in suggested:
                style[field] = suggested[field]
            else:
                style.pop(field, None)
    return style


def _apply_style(text: str, style: dict,
                 skip_strikethrough: bool = False) -> str:
    """One run's text with its markers. The run's own leading and trailing
    spaces stay outside the markers: `**Pack **` is not bold in markdown at
    all, because a closing marker may not follow a space."""
    lead = text[:len(text) - len(text.lstrip(" \t"))]
    trail = text[len(text.rstrip(" \t")):]
    core = text.strip(" \t")
    if not core:
        return text
    font = (style.get("weightedFontFamily") or {}).get("fontFamily", "")
    if font in MONO_FONTS:
        delim = "`" * (max((len(run) for run in re.findall(r"`+", core)),
                           default=0) + 1)
        if core.startswith("`") or core.endswith("`"):
            core = f" {core} "
        core = f"{delim}{core}{delim}"
    bold = style.get("bold", False)
    italic = style.get("italic", False)
    if bold and italic:
        core = f"***{core}***"
    elif bold:
        core = f"**{core}**"
    elif italic:
        core = f"*{core}*"
    if style.get("strikethrough", False) and not skip_strikethrough:
        core = f"~~{core}~~"
    return f"{lead}{core}{trail}"


def _apply_link(text: str, link: dict) -> str:
    target = resolve_link_target(link)
    if not text or not target:
        return text
    if target.kind == "url":
        dest = str(target.value or "")
        if re.search(r"[\s()<>\\]", dest):
            dest = "<" + quote(dest, safe="/:?#[]@!$&'()*+,;=%") + ">"
        return f"[{text}]({dest})"
    if target.kind in ("heading", "bookmark"):
        tab_part = f", tab: {target.tab_id}" if target.tab_id else ""
        return f"{text} [{target.kind}: {target.value}{tab_part}]"
    if target.kind == "tab":
        return f"{text} [tab: {target.value}]"
    return text


def _inline_object(element: dict, inline_objects: dict) -> str:
    oid = element.get("inlineObjectId", "")
    if not inline_objects or oid not in inline_objects:
        return ""
    props = (inline_objects[oid].get("inlineObjectProperties") or {}).get(
        "embeddedObject", {}) or {}
    title = props.get("title", "") or props.get("description", "")
    uri = (props.get("imageProperties") or {}).get("contentUri", "")
    if uri:
        return f"![{title}]({uri})"
    return f"[Image: {title}]" if title else "[Image]"


def _footnote_reference(ref: dict, footnotes_meta: dict, inline_objects: dict,
                        footnote_defs: list,
                        active_footnotes: set | None = None) -> str:
    fn_id = ref.get("footnoteId", "")
    if not fn_id:
        return ""
    if footnotes_meta and footnote_defs is not None \
            and fn_id in footnotes_meta:
        if fn_id not in {fid for fid, _ in footnote_defs}:
            active = set(active_footnotes or ())
            if fn_id not in active:
                active.add(fn_id)
                text = _footnote_content(
                    footnotes_meta[fn_id].get("content", []), footnotes_meta,
                    inline_objects, footnote_defs, active)
                footnote_defs.append((fn_id, _mark_suggested(text, ref)))
    return f"[^{fn_id}]"


def _footnote_content(content: list, footnotes_meta: dict,
                      inline_objects: dict, footnote_defs: list,
                      active_footnotes: set | None = None) -> str:
    parts: list = []
    for element in content or []:
        if "paragraph" in element:
            text = _paragraph_text(element["paragraph"], footnotes_meta,
                                   inline_objects, footnote_defs,
                                   active_footnotes=active_footnotes)
            if text.strip():
                parts.append(text.strip())
        elif "table" in element:
            table = _table_markdown(element["table"], footnotes_meta,
                                    inline_objects, footnote_defs,
                                    active_footnotes)
            if table.strip():
                parts.append(table.replace("\n", " "))
    return " ".join(parts)


def _is_ordered(lists_meta: dict, list_id: str, nesting: int) -> bool:
    levels = ((lists_meta.get(list_id) or {}).get("listProperties")
              or {}).get("nestingLevels", []) or []
    if nesting < len(levels):
        return (levels[nesting].get("glyphType", "")
                not in ("", "GLYPH_TYPE_UNSPECIFIED"))
    return False


def _is_checklist(lists_meta: dict, list_id: str, nesting: int) -> bool:
    """A checklist level is GLYPH_TYPE_UNSPECIFIED with no glyph symbol: the
    UI draws an interactive box there instead of a character."""
    levels = ((lists_meta.get(list_id) or {}).get("listProperties")
              or {}).get("nestingLevels", []) or []
    if nesting < len(levels):
        level = levels[nesting]
        return (level.get("glyphType", "") in ("", "GLYPH_TYPE_UNSPECIFIED")
                and "glyphSymbol" not in level)
    return False


def _is_checked(para: dict) -> bool:
    """A checked checklist item is the one whose first run is struck through."""
    for elem in para.get("elements", []) or []:
        if "textRun" in elem:
            if elem["textRun"].get("content", "").strip():
                return bool(elem["textRun"].get("textStyle", {}).get(
                    "strikethrough", False))
    return False


def _table_markdown(table: dict, footnotes_meta: dict, inline_objects: dict,
                    footnote_defs: list,
                    active_footnotes: set | None = None) -> str:
    rows = table.get("tableRows", []) or []
    if not rows:
        return ""
    out: list = []
    for i, row in enumerate(rows):
        cells = [_cell_text(cell, footnotes_meta, inline_objects,
                            footnote_defs, active_footnotes)
                 for cell in row.get("tableCells", []) or []]
        out.append("| " + " | ".join(cells) + " |")
        if i == 0:
            out.append("| " + " | ".join("---" for _ in cells) + " |")
    return "\n".join(out)


def _cell_text(cell: dict, footnotes_meta: dict, inline_objects: dict,
               footnote_defs: list,
               active_footnotes: set | None = None) -> str:
    parts: list = []
    for element in cell.get("content", []) or []:
        if "paragraph" in element:
            text = _paragraph_text(element["paragraph"], footnotes_meta,
                                   inline_objects, footnote_defs,
                                   active_footnotes=active_footnotes)
            if text.strip():
                parts.append(text.strip())
    return " ".join(parts).replace("|", "\\|")


# ---------- the document, and the tools ----------

def doc_id(value: str) -> str:
    """A document id from an id or from a docs.google.com URL."""
    raw = str(value or "").strip()
    if not raw:
        raise DocsError("docs_read needs document_id (from drive_search, or "
                        "the document's own link).")
    match = re.search(r"/document/(?:u/\d+/)?d/([A-Za-z0-9_-]+)", raw)
    if match:
        return match.group(1)
    match = re.search(r"[?&]id=([A-Za-z0-9_-]+)", raw)
    if match:
        return match.group(1)
    if re.search(r"\s", raw):
        raise DocsError(f"{raw[:60]!r} is not a document id. Use the id from "
                        "drive_search, or the document's link.")
    return raw


async def _fetch(document: str) -> tuple:
    did = doc_id(document)
    doc = await gauth.call("GET", f"{API}/{_q(did)}",
                           params={"includeTabsContent": "true"})
    if not isinstance(doc, dict) or not doc:
        raise DocsError(f"Google returned nothing for document {did}.")
    return did, doc


def _page(text: str, offset: int) -> str:
    body = text[offset:offset + BODY_CAP]
    if len(text) > offset + BODY_CAP:
        body += (f"\n[... {len(text) - offset - BODY_CAP} more characters; "
                 f"call again with offset={offset + BODY_CAP} to read on]")
    elif offset:
        body += "\n[... end of the document]"
    return body


def _offset(args) -> int:
    try:
        return max(0, int(args.get("offset") or 0))
    except (TypeError, ValueError):
        return 0


def _header(doc: dict, did: str, what: str) -> list:
    title = str(doc.get("title") or "(no title)")
    return [f'Document: "{title}" (id {did}, {what})',
            f"Link: https://docs.google.com/document/d/{did}/edit"]


async def docs_create(args, ctx, app=None) -> str:
    """Create a Google Doc with a title and text in it, and return its link.

    The write scopes are checked before the call: a token that is read-only
    for Docs gets the consent link and one sentence, never a 403 handed to him
    as a failure.
    """
    refusal = gauth.write_refusal("creating a Google Doc")
    if refusal:
        return refusal
    title = str(args.get("title") or "").strip() or "Untitled"
    body = str(args.get("body") or "")
    created = await gauth.call("POST", API, json={"title": title})
    doc_id = str(created.get("documentId") or "")
    if not doc_id:
        return ("Google did not return a document id, so I cannot confirm the "
                "Doc was created.")
    if body:
        await gauth.call(
            "POST", f"{API}/{doc_id}:batchUpdate",
            json={"requests": [{"insertText": {"location": {"index": 1},
                                               "text": body}}]})
    try:
        got = await gauth.call("GET", f"{API}/{doc_id}")
    except gauth.GoogleError as e:
        return (f'created the Doc "{title}" (id {doc_id}) but reading it back '
                f"failed ({e.msg}); check Drive before relying on it.")
    text = render_plain_text(got)
    link = f"https://docs.google.com/document/d/{doc_id}/edit"
    if body.strip() and body.strip()[:40] not in text:
        return f'created the Doc "{title}" but its text does not read back: {link}'
    return f'created "{title}" with {len(body)} characters: {link}'


async def docs_read(args, ctx, app=None) -> str:
    gauth.require()
    did, doc = await _fetch(args.get("document_id"))
    text = render_plain_text(doc).strip()
    body = _page(text, _offset(args)) if text else "(this document has no text)"
    from . import tools as _t
    return _t.wrap_untrusted("\n".join(_header(doc, did, "read as text"))
                             + "\n\n" + body, f"google doc {did}")


async def docs_structure(args, ctx, app=None) -> str:
    gauth.require()
    did, doc = await _fetch(args.get("document_id"))
    text = render_structure(doc).strip()
    body = _page(text, _offset(args)) if text \
        else "(this document has no text)"
    from . import tools as _t
    return _t.wrap_untrusted(
        "\n".join(_header(doc, did, "read as its structure: headings, "
                                    "lists, tables, links"))
        + "\n\n" + body, f"google doc {did}")
