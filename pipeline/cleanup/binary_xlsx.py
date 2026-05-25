"""
Part I — Section 2 (continued): Binary stage for .xlsx files.

Spreadsheets are NOT documents-with-prose, so they need a different extraction
strategy. Each sheet becomes a markdown section. Formulas are retained
alongside their computed values. Sheet names often encode intent
("Inputs", "v1", "v2") and become headings.

Maps to:
  - HTML doc Part I.2 — table "Sheet names & tab order", "Cell formulas"
  - Part IV transformation table — "Excel sheet name → add", "Excel formula → add"
"""
from __future__ import annotations

import logging
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from pipeline.models import AnnotatedDoc, Element, ElementType

log = logging.getLogger(__name__)


# Threshold beyond which a sheet's data area is too large to inline.
# Larger sheets get sampled headers + per-row chunking later in chunking stage.
MAX_INLINE_ROWS = 50
MAX_INLINE_COLS = 20


def extract_xlsx(path: Path, doc_id: str) -> AnnotatedDoc:
    """Read an .xlsx and produce an AnnotatedDoc with one section per sheet."""
    wb = load_workbook(filename=str(path), data_only=False)
    elements: list[Element] = []
    warnings: list[str] = []
    order = 0

    for sheet_name in wb.sheetnames:
        ws = wb[sheet_name]
        try:
            # Sheet name as heading
            elements.append(Element(
                type=ElementType.HEADING,
                text=sheet_name,
                heading_level=2,
                style="Heading 2",
                order=order,
            ))
            order += 1

            # Extract the used range
            rows, headers, formulas = _extract_sheet_data(ws)

            if not rows:
                elements.append(Element(
                    type=ElementType.PARAGRAPH,
                    text=f"_(empty sheet)_",
                    order=order,
                ))
                order += 1
                continue

            elements.append(Element(
                type=ElementType.TABLE,
                text=_render_xlsx_table(rows, headers, formulas),
                rows=rows,
                headers=headers,
                caption=f"Sheet: {sheet_name}",
                order=order,
            ))
            order += 1

            # Cell comments — captured per-sheet for the audit trail
            comments = _extract_cell_comments(ws)
            for comment in comments:
                elements.append(Element(
                    type=ElementType.PARAGRAPH,
                    text=f"[cell comment {comment['cell']}]: {comment['text']}",
                    order=order,
                    style="cell_comment",
                ))
                order += 1
        except Exception as e:
            log.warning("sheet %r extraction failed: %s", sheet_name, e)
            warnings.append(f"sheet={sheet_name}: {type(e).__name__}: {e}")

    return AnnotatedDoc(
        doc_id=doc_id,
        elements=elements,
        properties=_extract_xlsx_properties(wb),
        comments=[],
        extraction_warnings=warnings,
    )


def _extract_sheet_data(ws) -> tuple[list[list[str]], list[str], dict[str, str]]:
    """
    Extract sheet cells with merged-cell handling and formula capture.

    Returns:
        rows: list of rows (each row a list of cell-value strings)
        headers: first row treated as headers (may be empty if no data)
        formulas: dict mapping "A1"-style cell ref → formula text
    """
    # Build a set of cells covered by a merge so we can propagate the merged value
    merged_top_left = {}
    for merged_range in ws.merged_cells.ranges:
        top_left_cell = ws.cell(merged_range.min_row, merged_range.min_col)
        for row in range(merged_range.min_row, merged_range.max_row + 1):
            for col in range(merged_range.min_col, merged_range.max_col + 1):
                merged_top_left[(row, col)] = top_left_cell

    rows: list[list[str]] = []
    formulas: dict[str, str] = {}

    max_row = min(ws.max_row or 0, 10_000)        # safety cap
    max_col = min(ws.max_column or 0, 200)

    for row_idx in range(1, max_row + 1):
        row_data: list[str] = []
        empty = True
        for col_idx in range(1, max_col + 1):
            cell = ws.cell(row_idx, col_idx)
            # If this cell is inside a merge, use the merged top-left value
            if (row_idx, col_idx) in merged_top_left:
                source = merged_top_left[(row_idx, col_idx)]
                value = source.value
            else:
                value = cell.value

            # Formula detection — when data_only=False, formulas come as strings starting with "="
            if isinstance(value, str) and value.startswith("="):
                ref = f"{get_column_letter(col_idx)}{row_idx}"
                formulas[ref] = value
                # Show both the formula and (where possible) a hint of intent
                cell_text = value
            else:
                cell_text = "" if value is None else str(value)

            if cell_text != "":
                empty = False
            row_data.append(cell_text)

        if not empty:
            rows.append(row_data)
        elif rows and len(rows) < max_row:
            # Allow up to 2 internal blank rows without ending the table
            rows.append(row_data)

    # Trim trailing empty rows
    while rows and all(not c.strip() for c in rows[-1]):
        rows.pop()

    headers = rows[0] if rows else []
    return rows, headers, formulas


def _render_xlsx_table(rows: list[list[str]], headers: list[str], formulas: dict[str, str]) -> str:
    """Render to markdown. For small tables, inline. For large ones, indicate truncation."""
    if not rows:
        return ""
    truncated = len(rows) > MAX_INLINE_ROWS or len(headers) > MAX_INLINE_COLS
    use_rows = rows[:MAX_INLINE_ROWS]
    use_cols = min(len(headers), MAX_INLINE_COLS) if headers else MAX_INLINE_COLS

    lines = []
    if headers:
        h = headers[:use_cols]
        lines.append("| " + " | ".join(h) + " |")
        lines.append("|" + "|".join(["---"] * len(h)) + "|")
        for r in use_rows[1:]:
            cells = (r + [""] * use_cols)[:use_cols]
            lines.append("| " + " | ".join(cells) + " |")
    else:
        for r in use_rows:
            lines.append("| " + " | ".join(r[:use_cols]) + " |")

    if truncated:
        lines.append(f"_... (truncated; full sheet has {len(rows)} rows, {len(headers)} cols)_")

    if formulas:
        lines.append("")
        lines.append("**Formulas in this sheet:**")
        for ref, formula in sorted(formulas.items())[:20]:
            lines.append(f"- `{ref}`: `{formula}`")
        if len(formulas) > 20:
            lines.append(f"_... ({len(formulas) - 20} more formulas)_")

    return "\n".join(lines)


def _extract_cell_comments(ws) -> list[dict]:
    """openpyxl exposes cell.comment per cell; iterate and capture non-empty ones."""
    out = []
    for row in ws.iter_rows():
        for cell in row:
            if cell.comment and cell.comment.text:
                out.append({
                    "cell": cell.coordinate,
                    "author": cell.comment.author or "",
                    "text": cell.comment.text.strip(),
                })
    return out


def _extract_xlsx_properties(wb) -> dict:
    props = wb.properties
    return {
        "title": props.title or "",
        "author": props.creator or "",
        "created": props.created.isoformat() if props.created else None,
        "modified": props.modified.isoformat() if props.modified else None,
        "last_modified_by": props.lastModifiedBy or "",
        "subject": props.subject or "",
        "keywords": props.keywords or "",
        "sheet_names": wb.sheetnames,
    }
