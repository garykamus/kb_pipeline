"""
Part II — Techniques 2, 3: structural techniques that PRODUCE NEW CHUNKS.

  - Technique 02 — Table-row chunking: wide tables emit one chunk per row
  - Technique 03 — Caption-anchored image chunks: diagrams become first-class

These run as a post-processing pass AFTER the base chunker. They scan each
existing chunk for tables/images and, when found, emit additional chunks
alongside the original.
"""
from __future__ import annotations

import re
from dataclasses import replace

from pipeline.chunking.base_chunker import estimate_tokens
from pipeline.models import Chunk, ChunkType, DocMetadata


# ============================================================
# Technique 02 — Table-row chunking
# ============================================================

TABLE_ROW_CHUNK_MIN_ROWS = 5         # only fragment if ≥5 data rows
MAX_CELLS_PER_ROW_CHUNK = 12         # wider rows split into field groups


def explode_tables_to_row_chunks(
    chunks: list[Chunk], doc_meta: DocMetadata
) -> list[Chunk]:
    """
    For every chunk containing a wide markdown table, emit additional
    per-row chunks. Keep the original chunk too — it's useful when the
    user asks ABOUT the table as a whole.
    """
    out: list[Chunk] = []
    next_position = max((c.position for c in chunks), default=-1) + 1
    for chunk in chunks:
        out.append(chunk)
        tables = _find_markdown_tables(chunk.text)
        for tbl in tables:
            if len(tbl["body_rows"]) < TABLE_ROW_CHUNK_MIN_ROWS:
                continue
            for row_chunks in _row_to_chunks(tbl, chunk, doc_meta, next_position):
                out.append(row_chunks)
                next_position += 1
    return out


def _find_markdown_tables(text: str) -> list[dict]:
    """
    Locate markdown tables in text. Return list of {headers, body_rows, caption}.
    A markdown table = lines starting with '|' with a separator line after the
    header.
    """
    tables: list[dict] = []
    lines = text.split("\n")
    i = 0
    while i < len(lines):
        if not lines[i].strip().startswith("|"):
            i += 1
            continue
        # Check next line is a separator
        if i + 1 >= len(lines) or not re.match(r"^\s*\|?[-:|\s]+\|", lines[i + 1] or ""):
            i += 1
            continue
        # Look back for a "Table: ..." caption
        caption = None
        if i > 0:
            cap_match = re.match(r"^_Table:\s*(.*)_\s*$", lines[i - 1].strip())
            if cap_match:
                caption = cap_match.group(1).strip()
        # Collect rows
        headers = _parse_md_row(lines[i])
        j = i + 2
        body: list[list[str]] = []
        while j < len(lines) and lines[j].strip().startswith("|"):
            body.append(_parse_md_row(lines[j]))
            j += 1
        tables.append({"headers": headers, "body_rows": body, "caption": caption})
        i = j
    return tables


def _parse_md_row(line: str) -> list[str]:
    stripped = line.strip().strip("|")
    return [cell.strip() for cell in stripped.split("|")]


def _row_to_chunks(
    tbl: dict, parent: Chunk, doc_meta: DocMetadata, start_position: int
) -> list[Chunk]:
    """Emit one chunk per row, carrying headers + caption as context."""
    headers = tbl["headers"]
    caption = tbl["caption"]
    body = tbl["body_rows"]
    total = len(body)
    out: list[Chunk] = []
    for r, row in enumerate(body, 1):
        if len(row) > MAX_CELLS_PER_ROW_CHUNK:
            sub_chunks = _split_wide_row(row, headers, r, total, caption, parent, doc_meta, start_position + len(out))
            out.extend(sub_chunks)
            continue
        # Build the chunk text: prefix + key=value list
        prefix_parts = []
        if caption:
            prefix_parts.append(caption)
        prefix_parts.append(f"row {r} of {total}")
        if parent.heading_path:
            prefix_parts.append(f"section: {parent.heading_path[-1]}")
        prefix = "[Table — " + " | ".join(prefix_parts) + "]"

        body_lines = []
        for h, v in zip(headers, row):
            if v.strip():
                body_lines.append(f"{h}: {v}")
        text = prefix + "\n" + "\n".join(body_lines)

        out.append(Chunk(
            chunk_id=f"{doc_meta.doc_id}:chunk:{start_position + len(out):04d}",
            doc_id=doc_meta.doc_id,
            position=start_position + len(out),
            chunk_type=ChunkType.TABLE_ROW,
            heading_path=parent.heading_path + [f"row {r}"],
            heading_path_text=parent.heading_path_text + f" > row {r}",
            text=text,
            token_count=estimate_tokens(text),
            has_table=True,
            created_from="technique_2_table_row",
        ))
    return out


def _split_wide_row(
    row: list[str], headers: list[str], r: int, total: int,
    caption: str | None, parent: Chunk, doc_meta: DocMetadata, base_position: int,
) -> list[Chunk]:
    """For rows with too many columns, split into field groups."""
    out: list[Chunk] = []
    # First column is treated as the key column (Job ID, Customer ID, etc.)
    key_col = headers[0] if headers else "row"
    key_val = row[0] if row else f"row_{r}"
    pairs = list(zip(headers[1:], row[1:]))
    group_size = MAX_CELLS_PER_ROW_CHUNK - 1
    groups = [pairs[i:i + group_size] for i in range(0, len(pairs), group_size)]
    for g_idx, group in enumerate(groups):
        prefix = f"[Table {caption or ''} — row {r} of {total}, fields {g_idx + 1} of {len(groups)} | {key_col}: {key_val}]"
        body_lines = [f"{h}: {v}" for h, v in group if v.strip()]
        text = prefix + "\n" + "\n".join(body_lines)
        out.append(Chunk(
            chunk_id=f"{doc_meta.doc_id}:chunk:{base_position + g_idx:04d}",
            doc_id=doc_meta.doc_id,
            position=base_position + g_idx,
            chunk_type=ChunkType.TABLE_ROW,
            heading_path=parent.heading_path + [f"row {r}", f"fields {g_idx + 1}"],
            heading_path_text=parent.heading_path_text + f" > row {r} > fields {g_idx + 1}",
            text=text,
            token_count=estimate_tokens(text),
            has_table=True,
            created_from="technique_2_table_row_wide",
        ))
    return out


# ============================================================
# Technique 03 — Caption-anchored image chunks
# ============================================================

# Image markers placed by render_image_chunk_text() in cleanup.complex_elements
_DIAGRAM_PATTERN = re.compile(
    r"<!-- image: (?P<path>[^\n]+?) -->"
    r"(?:\s*<!-- caption: (?P<caption>[^\n]+?) -->)?"
    r"(?P<body>.*?)(?=<!-- image:|\Z)",
    re.DOTALL,
)


def extract_image_chunks(
    chunks: list[Chunk], doc_meta: DocMetadata
) -> list[Chunk]:
    """
    Scan chunks for [DIAGRAM] blocks (placed by the binary stage) and emit
    them as standalone IMAGE_CAPTION chunks. Keep the original chunk in
    place — the surrounding paragraphs may have other content too.
    """
    out: list[Chunk] = []
    next_position = max((c.position for c in chunks), default=-1) + 1
    for chunk in chunks:
        out.append(chunk)
        matches = list(_DIAGRAM_PATTERN.finditer(chunk.text))
        if not matches:
            continue
        for m in matches:
            image_path = m.group("path").strip()
            caption = (m.group("caption") or "").strip()
            body = m.group("body").strip()
            # The body already includes "[DIAGRAM] caption" + lead-in + follow-up
            # from cleanup.complex_elements.render_image_chunk_text
            text = body or f"[DIAGRAM] {caption}"
            out.append(Chunk(
                chunk_id=f"{doc_meta.doc_id}:chunk:{next_position:04d}",
                doc_id=doc_meta.doc_id,
                position=next_position,
                chunk_type=ChunkType.IMAGE_CAPTION,
                heading_path=chunk.heading_path,
                heading_path_text=chunk.heading_path_text,
                text=text,
                token_count=estimate_tokens(text),
                has_image_ref=True,
                created_from="technique_3_image_caption",
            ))
            next_position += 1
    return out
