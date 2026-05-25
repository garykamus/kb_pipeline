"""
Part I — Section 2: Binary-stage cleanup (BEFORE markdown).

The .docx binary contains structural metadata that markdown destroys forever:
paragraph style names, merged cell ranges, embedded image anchors, hyperlink
targets, comments, revisions. This module extracts those FIRST, into an
AnnotatedDoc, so the markdown rendering stage in Part IV can use the
annotations to make better decisions instead of guessing from plain text.

Maps to:
  - HTML doc Part I.2 — "What we extract from the binary that markdown
    converters drop"
  - The algorithm pseudo-code "extract_with_annotations / extract_docx"
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Iterator

from docx import Document as DocxDocument
from docx.oxml.ns import qn
from docx.table import Table as DocxTable
from docx.text.paragraph import Paragraph as DocxParagraph

from pipeline.models import AnnotatedDoc, Element, ElementType
from pipeline.cleanup.complex_elements import (
    extract_table_with_merges,
    extract_image_anchor,
    extract_equation,
)

log = logging.getLogger(__name__)


# ---------- public API ----------

def extract_docx(path: Path, doc_id: str, image_out_dir: Path) -> AnnotatedDoc:
    """
    Read a .docx and return an AnnotatedDoc — ordered list of elements,
    plus document properties, comments, and revisions.

    Critical: preserves document body order. The order of paragraphs/tables/
    images in the source is the order they appear in `elements`.
    """
    doc = DocxDocument(str(path))
    elements: list[Element] = []
    warnings: list[str] = []

    for order, raw in enumerate(_iter_body_elements(doc)):
        try:
            el = _classify_element(raw, doc, order, image_out_dir, doc_id)
            if el is not None:
                elements.append(el)
        except Exception as e:                                    # never let one bad element kill ingestion
            log.warning("element extraction failed at order=%d: %s", order, e)
            warnings.append(f"order={order}: {type(e).__name__}: {e}")

    # Post-process: attach captions and surrounding paragraphs to images
    _attach_image_context(elements)

    return AnnotatedDoc(
        doc_id=doc_id,
        elements=elements,
        properties=_extract_properties(doc),
        comments=_extract_comments(doc),
        revisions=_extract_revisions(doc),
        extraction_warnings=warnings,
    )


# ---------- internals ----------

def _iter_body_elements(doc: DocxDocument) -> Iterator:
    """
    Iterate body in document order, yielding Paragraph or Table objects.

    `python-docx`'s default iteration (doc.paragraphs / doc.tables) doesn't
    preserve interleaving between paragraphs and tables. We walk the body
    XML directly, but construct each Paragraph/Table with a proper parent
    that has a `.part` attribute (doc.element.body lacks it in current
    versions of python-docx — pass `doc` instead).
    """
    body = doc.element.body
    for child in body.iterchildren():
        tag = child.tag.split("}")[-1]
        if tag == "p":
            yield DocxParagraph(child, doc)
        elif tag == "tbl":
            yield DocxTable(child, doc)
        # Other tags (sectPr, sdt, ...) are layout, not content — skip


def _classify_element(
    raw, doc: DocxDocument, order: int, image_out_dir: Path, doc_id: str
) -> Element | None:
    """Convert a raw oxml element into a typed Element. None to skip."""
    if isinstance(raw, DocxParagraph):
        return _classify_paragraph(raw, order, image_out_dir, doc_id)
    if isinstance(raw, DocxTable):
        rows, headers = extract_table_with_merges(raw)
        return Element(
            type=ElementType.TABLE,
            text=_render_table_inline(rows, headers),
            rows=rows,
            headers=headers,
            order=order,
        )
    return None


def _classify_paragraph(p: DocxParagraph, order: int, image_out_dir: Path, doc_id: str) -> Element | None:
    """
    A paragraph might be: a real paragraph, a heading, a caption, a quote,
    a list item, or a wrapper around an embedded image / equation / OLE.
    Style name is the primary signal.
    """
    # 1. Embedded image?
    img_anchor = extract_image_anchor(p, image_out_dir, doc_id, order)
    if img_anchor is not None:
        return img_anchor

    # 2. Equation?
    eq = extract_equation(p)
    if eq is not None:
        return eq

    # 3. Empty?
    text = p.text or ""
    if not text.strip():
        return None

    # 4. Style-based classification
    style_name = (p.style.name if p.style else "Normal") or "Normal"
    hyperlinks = _extract_hyperlinks(p)

    if style_name.startswith("Heading"):
        return Element(
            type=ElementType.HEADING,
            text=text.strip(),
            style=style_name,
            heading_level=_heading_level(style_name),
            order=order,
            hyperlinks=hyperlinks,
        )

    if style_name == "Caption":
        return Element(
            type=ElementType.CAPTION,
            text=text.strip(),
            style=style_name,
            order=order,
        )

    if style_name in ("Quote", "Intense Quote", "Block Text"):
        return Element(
            type=ElementType.QUOTE,
            text=text.strip(),
            style=style_name,
            order=order,
            hyperlinks=hyperlinks,
        )

    if style_name in ("List Bullet", "List Number", "List Paragraph"):
        return Element(
            type=ElementType.LIST_ITEM,
            text=text.strip(),
            style=style_name,
            order=order,
            hyperlinks=hyperlinks,
        )

    # 5. Default: paragraph
    return Element(
        type=ElementType.PARAGRAPH,
        text=text.strip(),
        style=style_name,
        order=order,
        hyperlinks=hyperlinks,
    )


def _heading_level(style_name: str) -> int:
    """'Heading 1' → 1, 'Heading 2' → 2 ..."""
    try:
        return int(style_name.split()[-1])
    except (ValueError, IndexError):
        return 1


def _extract_hyperlinks(p: DocxParagraph) -> list[dict[str, str]]:
    """Find hyperlink elements in this paragraph; return list of {text, url}."""
    result = []
    rels = p.part.rels
    for hyperlink in p._element.findall(qn("w:hyperlink")):
        r_id = hyperlink.get(qn("r:id"))
        if r_id and r_id in rels:
            url = rels[r_id].target_ref
            text = "".join(t.text or "" for t in hyperlink.iter(qn("w:t")))
            if text.strip():
                result.append({"text": text.strip(), "url": url})
    return result


def _render_table_inline(rows: list[list[str]], headers: list[str]) -> str:
    """Produce markdown table text — used when the table fits in one chunk."""
    if not headers and not rows:
        return ""
    header_row = headers or rows[0]
    body_rows = rows if not headers else rows[1:]
    lines = [
        "| " + " | ".join(header_row) + " |",
        "|" + "|".join(["---"] * len(header_row)) + "|",
    ]
    for r in body_rows:
        # Pad short rows; truncate long ones to header width
        padded = (r + [""] * len(header_row))[: len(header_row)]
        lines.append("| " + " | ".join(padded) + " |")
    return "\n".join(lines)


def _attach_image_context(elements: list[Element]) -> None:
    """
    For each IMAGE element, look at the elements immediately before and after.
    Capture the preceding paragraph (lead-in) and the following paragraph
    (follow-up). If the preceding element is a CAPTION, use that as caption.
    This is the caption-window technique from Part I.3.
    """
    for i, el in enumerate(elements):
        if el.type != ElementType.IMAGE:
            continue
        # Preceding caption?
        if i > 0 and elements[i - 1].type == ElementType.CAPTION:
            el.caption = elements[i - 1].text
        # Preceding paragraph (skip captions, headings)
        for j in range(i - 1, -1, -1):
            if elements[j].type in (ElementType.PARAGRAPH, ElementType.LIST_ITEM):
                el.preceding_paragraph = elements[j].text
                break
            if elements[j].type == ElementType.HEADING:
                break  # don't cross heading boundary
        # Following paragraph
        for j in range(i + 1, len(elements)):
            if elements[j].type in (ElementType.PARAGRAPH, ElementType.LIST_ITEM):
                el.following_paragraph = elements[j].text
                break
            if elements[j].type == ElementType.HEADING:
                break


def _extract_properties(doc: DocxDocument) -> dict:
    """Document properties — author, dates, revision count — useful for metadata."""
    cp = doc.core_properties
    return {
        "title": cp.title or "",
        "author": cp.author or "",
        "created": cp.created.isoformat() if cp.created else None,
        "modified": cp.modified.isoformat() if cp.modified else None,
        "last_modified_by": cp.last_modified_by or "",
        "revision": cp.revision,
        "version": cp.version or "",
        "subject": cp.subject or "",
        "keywords": cp.keywords or "",
    }


def _extract_comments(doc: DocxDocument) -> list[dict]:
    """
    Comments live in word/comments.xml. python-docx doesn't expose them
    natively in older versions; walk the package directly.
    """
    comments_part = None
    for part in doc.part.package.iter_parts():
        if part.partname.endswith("/comments.xml"):
            comments_part = part
            break
    if comments_part is None:
        return []

    out = []
    root = comments_part.element
    for c in root.findall(qn("w:comment")):
        out.append({
            "id": c.get(qn("w:id")),
            "author": c.get(qn("w:author")),
            "date": c.get(qn("w:date")),
            "text": "".join(t.text or "" for t in c.iter(qn("w:t"))),
        })
    return out


def _extract_revisions(doc: DocxDocument) -> list[dict]:
    """
    Tracked changes (revisions). Returns inserted/deleted text spans so we
    can audit who changed what and when.
    """
    body = doc.element.body
    out = []
    for ins in body.iter(qn("w:ins")):
        out.append({
            "type": "insert",
            "author": ins.get(qn("w:author")),
            "date": ins.get(qn("w:date")),
            "text": "".join(t.text or "" for t in ins.iter(qn("w:t"))),
        })
    for dele in body.iter(qn("w:del")):
        out.append({
            "type": "delete",
            "author": dele.get(qn("w:author")),
            "date": dele.get(qn("w:date")),
            "text": "".join(t.text or "" for t in dele.iter(qn("w:delText"))),
        })
    return out
