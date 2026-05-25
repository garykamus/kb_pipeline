"""
Stage 3 — Render AnnotatedDoc → raw markdown.

This bridges the binary-extraction stage (Part I.2) and the markdown-cleanup
stage (Part I.4). Each Element renders to markdown using its annotations.

Maps to:
  - HTML doc Part IV Stage 3 — "AnnotatedDoc → raw markdown"
"""
from __future__ import annotations

from pipeline.models import AnnotatedDoc, Element, ElementType
from pipeline.cleanup.complex_elements import (
    render_image_chunk_text,
    inline_footnote_references,
)


def render_to_markdown(adoc: AnnotatedDoc) -> str:
    """
    Render every Element to markdown in document order, joining with double
    newlines (paragraph boundaries) and preserving heading hierarchy.
    """
    parts: list[str] = []
    for el in adoc.elements:
        rendered = _render_element(el, adoc.comments)
        if rendered:
            parts.append(rendered)
    return "\n\n".join(parts) + "\n"


def _render_element(el: Element, comments: list[dict]) -> str:
    t = el.type
    if t == ElementType.HEADING:
        level = el.heading_level or 1
        return ("#" * level) + " " + el.text
    if t == ElementType.PARAGRAPH:
        return _render_with_hyperlinks(el)
    if t == ElementType.CAPTION:
        # Captions become italic + bracketed marker so they're searchable but visible
        return f"_Caption:_ {el.text}"
    if t == ElementType.QUOTE:
        return "\n".join(f"> {line}" for line in el.text.split("\n"))
    if t == ElementType.LIST_ITEM:
        return f"- {el.text}"
    if t == ElementType.TABLE:
        body = el.text or ""
        if el.caption:
            return f"_Table: {el.caption}_\n\n{body}"
        return body
    if t == ElementType.SUB_TABLE:
        # Sub-tables render as their own heading + body block
        body = el.text or ""
        return f"### {el.text}\n\n{body}"
    if t == ElementType.IMAGE:
        return render_image_chunk_text(el)
    if t == ElementType.SMARTART:
        return el.text
    if t == ElementType.EQUATION:
        return el.text
    if t == ElementType.OLE_OBJECT:
        return f"[OLE object — opaque embedded content, see original at {el.image_path}]"
    if t == ElementType.FOOTNOTE:
        return f"[footnote: {el.text}]"
    if t == ElementType.TEXT_BOX:
        return f"_(textbox)_ {el.text}"
    return el.text or ""


def _render_with_hyperlinks(el: Element) -> str:
    """If a paragraph carries hyperlinks, render them inline as [text](url)."""
    text = el.text
    if not el.hyperlinks:
        return text
    # We don't know the exact positions; append as a trailing block instead
    # of trying to splice into the text (which would be lossy without char offsets).
    # The text usually still contains the visible anchor text — that's enough for retrieval.
    links_section = " ".join(f"[{link['text']}]({link['url']})" for link in el.hyperlinks)
    return f"{text}\n\n_Links:_ {links_section}"
