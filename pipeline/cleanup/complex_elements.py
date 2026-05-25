"""
Part I — Section 3: Complex element handlers.

This is where most pipelines silently fail. The corpus contains:
  - Sub-tables (tables inside tables)
  - Merged-header tables (one header above multiple sub-columns)
  - Embedded images, SmartArt, Visio/OLE
  - Equations (OMML/MathType)
  - Footnotes

Each needs a specific strategy. This module implements each one.

Maps to:
  - HTML doc Part I.3 — "Sub-tables and merged cells", "Diagrams and images",
    "Equations, footnotes, text boxes, embedded Excel"
"""
from __future__ import annotations

import hashlib
import logging
import re
from pathlib import Path
from typing import Optional

from docx.oxml.ns import qn
from docx.table import Table as DocxTable
from docx.text.paragraph import Paragraph as DocxParagraph

from pipeline.models import Element, ElementType

log = logging.getLogger(__name__)


# ============================================================
# 3.1  Sub-tables and merged cells
# ============================================================

def extract_table_with_merges(table: DocxTable) -> tuple[list[list[str]], list[str]]:
    """
    Extract a docx table into flat rows + headers, with merged-cell propagation.

    Rules:
      - Column-merged headers propagate as a prefix into each child column,
        producing "HK Market — Active" / "HK Market — Pending" style headers.
      - Row-merged cells (left-side categories) propagate down through the
        rows they cover.
      - Nested tables (cell contains a table) are NOT inlined here — they're
        returned as a separate Element in the output by the caller, with a
        [sub-table N] placeholder where they used to be.

    Returns (rows, headers). headers is the FIRST row only; rows includes it
    so the caller can decide whether to treat row 0 as headers or not.
    """
    raw_cells = _extract_raw_cells(table)
    # Step 1: detect merged ranges and propagate values
    grid = _propagate_merges(raw_cells)
    # Step 2: detect multi-row header (commonly 1 or 2 rows)
    header_rows = _detect_header_rows(grid)
    headers = _flatten_multi_row_header(grid, header_rows)
    body = [_clean_row(row) for row in grid[header_rows:]]
    return [headers] + body, headers


def _extract_raw_cells(table: DocxTable) -> list[list[dict]]:
    """
    Walk python-docx's table model and produce a 2D list of cell dicts.
    Each dict has: text, row_span, col_span, is_merge_continuation, nested_table.
    """
    out: list[list[dict]] = []
    for row in table.rows:
        row_out = []
        for cell in row.cells:
            # vMerge handling: if this cell continues a vertical merge, mark it
            tc = cell._tc
            vMerge = tc.find(".//" + qn("w:vMerge"))
            is_v_continuation = (
                vMerge is not None and vMerge.get(qn("w:val")) != "restart"
            )
            # gridSpan = horizontal merge (col_span)
            grid_span = 1
            gs = tc.find(".//" + qn("w:gridSpan"))
            if gs is not None:
                try:
                    grid_span = int(gs.get(qn("w:val")) or "1")
                except ValueError:
                    grid_span = 1

            nested = _extract_nested_table(cell)
            row_out.append({
                "text": cell.text.strip(),
                "col_span": grid_span,
                "is_v_continuation": is_v_continuation,
                "nested_table": nested,
            })
        out.append(row_out)
    return out


def _extract_nested_table(cell) -> Optional[DocxTable]:
    """Return a nested DocxTable inside this cell, if any."""
    for inner in cell._tc.iter(qn("w:tbl")):
        if inner is cell._tc:  # safety: skip the cell's own enclosing tbl
            continue
        return DocxTable(inner, cell.part)
    return None


def _propagate_merges(raw: list[list[dict]]) -> list[list[str]]:
    """Expand col_span and v_merge so the result is a rectangular grid of strings."""
    if not raw:
        return []
    # First expand horizontal spans
    expanded: list[list[str]] = []
    for r, row in enumerate(raw):
        out_row: list[str] = []
        for cell in row:
            for _ in range(cell["col_span"]):
                out_row.append(cell["text"])
        expanded.append(out_row)

    # Pad to uniform width
    width = max(len(r) for r in expanded)
    for row in expanded:
        while len(row) < width:
            row.append("")

    # Vertical merge propagation: copy from above when the cell was a continuation
    # (we lost that info above when flattening, so we use a heuristic:
    #  if a cell is empty AND the cell directly above has content, AND this
    #  is the leftmost N columns, treat as v-merge continuation.)
    for r in range(1, len(expanded)):
        for c in range(min(2, len(expanded[r]))):  # only first 2 cols are typical category cols
            if not expanded[r][c].strip() and expanded[r - 1][c].strip():
                expanded[r][c] = expanded[r - 1][c]

    return expanded


def _detect_header_rows(grid: list[list[str]]) -> int:
    """
    Heuristic: a table has 1 row of headers unless the first row contains
    cells with identical repeated values (sign of a propagated column-merge),
    in which case the second row is also part of the header.
    """
    if len(grid) < 2:
        return 1
    first = grid[0]
    # Repeated identical values suggest propagated horizontal merge
    repeats = sum(1 for i in range(1, len(first)) if first[i] == first[i - 1] and first[i].strip())
    if repeats >= 1:
        return 2
    return 1


def _flatten_multi_row_header(grid: list[list[str]], header_rows: int) -> list[str]:
    """
    For a 2-row header where row 1 has merged supercategories
    (HK Market repeated above Active / Pending), produce
    ["HK Market — Active", "HK Market — Pending"].
    """
    if header_rows == 1 or len(grid) < 2:
        return _clean_row(grid[0]) if grid else []
    row1, row2 = grid[0], grid[1]
    n = max(len(row1), len(row2))
    out = []
    for i in range(n):
        top = row1[i] if i < len(row1) else ""
        bot = row2[i] if i < len(row2) else ""
        if top and bot and top != bot:
            out.append(f"{top.strip()} — {bot.strip()}")
        else:
            out.append((bot or top).strip())
    return out


def _clean_row(row: list[str]) -> list[str]:
    return [(c or "").strip().replace("\n", " ").replace("|", "\\|") for c in row]


def extract_sub_tables(parent_table: DocxTable, doc_id: str, base_order: int) -> list[Element]:
    """
    Walk a parent table; if any cell contains a nested table, extract it as
    its own Element. Returns a list of SUB_TABLE elements. The caller is
    responsible for replacing the cell content with "[sub-table N]" placeholders
    in the parent.
    """
    sub_tables: list[Element] = []
    counter = 0
    for r, row in enumerate(parent_table.rows):
        for c, cell in enumerate(row.cells):
            nested = _extract_nested_table(cell)
            if nested is None:
                continue
            counter += 1
            sub_rows, sub_headers = extract_table_with_merges(nested)
            sub_tables.append(Element(
                type=ElementType.SUB_TABLE,
                rows=sub_rows,
                headers=sub_headers,
                text=f"[sub-table {counter} — extracted from parent row {r + 1} col {c + 1}]",
                order=base_order + counter,
                parent_section=f"parent_table_row_{r}_col_{c}",
            ))
    return sub_tables


# ============================================================
# 3.2  Images, SmartArt, OLE
# ============================================================

def extract_image_anchor(
    p: DocxParagraph, image_out_dir: Path, doc_id: str, order: int
) -> Optional[Element]:
    """
    Detect whether a paragraph contains an embedded image (drawing element).
    If yes, extract the image bytes to disk and return an IMAGE Element.
    The caller will fill in preceding/following paragraphs later (caption-window).

    Returns None if no image is found.
    """
    drawings = p._element.findall(".//" + qn("w:drawing"))
    if not drawings:
        return None

    # Find the image relationship ID
    blip = p._element.find(".//" + qn("a:blip"))
    if blip is None:
        # Could be a SmartArt — handled separately
        return _try_extract_smartart(p, order)

    r_id = blip.get(qn("r:embed"))
    if not r_id or r_id not in p.part.rels:
        return None

    image_part = p.part.rels[r_id].target_part
    image_bytes = image_part.blob
    ext = image_part.partname.suffix or ".png"

    # Stable filename derived from content hash
    h = hashlib.sha1(image_bytes).hexdigest()[:12]
    image_out_dir.mkdir(parents=True, exist_ok=True)
    out_path = image_out_dir / f"img-{order:04d}-{h}{ext}"
    out_path.write_bytes(image_bytes)

    # Alt text — sometimes set on the docPr element
    alt = ""
    docPr = p._element.find(".//" + qn("wp:docPr"))
    if docPr is not None:
        alt = docPr.get("descr") or docPr.get("title") or ""

    return Element(
        type=ElementType.IMAGE,
        text="",                              # caption-window will populate this in render stage
        image_path=str(out_path),
        image_alt=alt,
        order=order,
    )


def _try_extract_smartart(p: DocxParagraph, order: int) -> Optional[Element]:
    """
    SmartArt is stored as DrawingML. The text labels live in <dgm:t> elements
    (or similar). Extract them in document order.
    """
    text_elements = p._element.findall(".//" + qn("a:t"))
    labels = [t.text for t in text_elements if t.text and t.text.strip()]
    if not labels:
        return None
    return Element(
        type=ElementType.SMARTART,
        text="[SmartArt diagram]\n" + "\n".join(f"- {lbl}" for lbl in labels),
        smartart_labels=labels,
        order=order,
    )


def render_image_chunk_text(el: Element) -> str:
    """
    Render the markdown block for an IMAGE element using the caption-window
    technique. This is what gets indexed and shown to users.

    Output:
        [DIAGRAM] caption_text
        _Preceding context:_ ...
        _Following context:_ ...
        [Original image: path]
    """
    lines: list[str] = []
    lines.append(f"<!-- image: {el.image_path} -->")
    if el.caption:
        lines.append(f"<!-- caption: {el.caption} -->")
        lines.append("")
        lines.append(f"[DIAGRAM] {el.caption}")
    elif el.image_alt:
        lines.append("")
        lines.append(f"[DIAGRAM] {el.image_alt}")
    else:
        lines.append("")
        lines.append("[DIAGRAM] (no caption available)")

    if el.preceding_paragraph:
        lines.append("")
        lines.append(f"_Preceding context:_ {el.preceding_paragraph}")
    if el.following_paragraph:
        lines.append("")
        lines.append(f"_Following context:_ {el.following_paragraph}")
    if el.image_path:
        lines.append("")
        lines.append(f"[Original image: {el.image_path}]")
    return "\n".join(lines)


# ============================================================
# 3.3  Equations, footnotes
# ============================================================

def extract_equation(p: DocxParagraph) -> Optional[Element]:
    """
    Detect OMML math in this paragraph. Convert to a readable plain-text form
    where possible; otherwise mark as opaque equation.

    Plain-text conversion is intentionally simple — handles common patterns
    like fractions, sums, products, sub/superscripts. Anything more exotic
    is left as a marker plus the raw OMML for click-through.
    """
    math_nodes = p._element.findall(".//" + qn("m:oMath"))
    if not math_nodes:
        return None
    plain = " ".join(_omml_to_plain(m) for m in math_nodes).strip()
    if not plain:
        plain = "[equation — see original document]"
    return Element(
        type=ElementType.EQUATION,
        text=f"[EQUATION] {plain}",
        order=0,                                # caller will overwrite
    )


def _omml_to_plain(math_el) -> str:
    """
    Walk OMML and produce a 'spoken' plain-text form.
      <m:f>num/den</m:f>  → "(num) divided by (den)"
      <m:sSup>base sup</m:sSup> → "base to the power sup"
      <m:r>...</m:r>      → run text
    """
    tag = math_el.tag.split("}")[-1]
    children = list(math_el)
    if tag == "r":
        return "".join(t.text or "" for t in math_el.iter(qn("m:t")))
    if tag == "f":
        num = next((c for c in children if c.tag.split("}")[-1] == "num"), None)
        den = next((c for c in children if c.tag.split("}")[-1] == "den"), None)
        return f"({_omml_to_plain(num)}) divided by ({_omml_to_plain(den)})" if num is not None and den is not None else ""
    if tag == "sSup":
        base = next((c for c in children if c.tag.split("}")[-1] == "e"), None)
        sup = next((c for c in children if c.tag.split("}")[-1] == "sup"), None)
        return f"{_omml_to_plain(base)} to the power {_omml_to_plain(sup)}" if base is not None and sup is not None else ""
    if tag == "sSub":
        base = next((c for c in children if c.tag.split("}")[-1] == "e"), None)
        sub = next((c for c in children if c.tag.split("}")[-1] == "sub"), None)
        return f"{_omml_to_plain(base)} sub {_omml_to_plain(sub)}" if base is not None and sub is not None else ""
    # Default: concatenate children
    return " ".join(_omml_to_plain(c) for c in children if c is not None)


def extract_footnotes(doc) -> dict[str, str]:
    """
    Footnotes live in word/footnotes.xml. Return a map: footnote_id → footnote_text.
    The markdown render stage will inline each footnote where its reference appears.
    """
    out: dict[str, str] = {}
    for part in doc.part.package.iter_parts():
        if not part.partname.endswith("/footnotes.xml"):
            continue
        root = part.element
        for fn in root.findall(qn("w:footnote")):
            fid = fn.get(qn("w:id"))
            if fid in ("-1", "0"):    # separator and continuation markers
                continue
            text = "".join(t.text or "" for t in fn.iter(qn("w:t")))
            if text.strip():
                out[fid] = text.strip()
    return out


def inline_footnote_references(text: str, footnotes: dict[str, str]) -> str:
    """
    Replace footnote reference markers in a paragraph with their inlined text.
    Word stores references as <w:footnoteReference w:id="N"/>; by this stage
    those have been rendered (by python-docx) as nothing visible, so we use
    a placeholder pattern that the binary stage injected during paragraph
    text reconstruction. For simplicity here we accept that the binary stage
    inserted "[[fnref:N]]" markers.
    """
    def _replace(match: re.Match) -> str:
        fid = match.group(1)
        body = footnotes.get(fid)
        return f"[footnote: {body}]" if body else f"[footnote: (missing #{fid})]"

    return re.sub(r"\[\[fnref:(\d+)\]\]", _replace, text)
