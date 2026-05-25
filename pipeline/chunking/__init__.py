"""Pipeline chunking — Part II.

Apply the four-strategy base chunker, then the appropriate set of advanced
techniques based on the pipeline phase (Approach 5 first, Approach 1 later).
"""
from __future__ import annotations

from typing import Literal

from pipeline.chunking.base_chunker import chunk_document, estimate_tokens
from pipeline.chunking.text_techniques import (
    add_contextual_prefix_batch,
    extract_resolved_refs,
    expand_glossary_batch,
    Glossary,
)
from pipeline.chunking.structural_techniques import (
    explode_tables_to_row_chunks,
    extract_image_chunks,
)
from pipeline.chunking.post_techniques import (
    make_parent_child,
    deduplicate_chunks,
)
from pipeline.models import Chunk, DocMetadata


Phase = Literal["phase_1", "phase_2", "phase_4"]


def chunk_with_techniques(
    md: str,
    doc_meta: DocMetadata,
    phase: Phase = "phase_2",
    glossary: Glossary | None = None,
) -> list[Chunk]:
    """
    Top-level chunking entry point.

    Phase 1 (ingestion): base chunker + contextual prefix + table-row + image-caption
    Phase 2 (FTS + MCP): + glossary expansion + cross-reference metadata
    Phase 4 (hybrid):    + parent-child + dedup

    All techniques from earlier phases continue to apply.
    """
    # Stage A — base chunker (always)
    chunks = chunk_document(md, doc_meta)

    # Stage B — Phase 1 techniques: structural enrichment
    chunks = explode_tables_to_row_chunks(chunks, doc_meta)
    chunks = extract_image_chunks(chunks, doc_meta)

    # Stage C — Phase 2 techniques: text enrichment
    if phase in ("phase_2", "phase_4"):
        if glossary is not None:
            chunks = expand_glossary_batch(chunks, glossary)
        chunks = [extract_resolved_refs(c) for c in chunks]

    # Stage D — Contextual prefix is added LAST among text edits so it sees
    # the final text. Always applied.
    chunks = add_contextual_prefix_batch(chunks, doc_meta)

    # Stage E — Phase 4 techniques: post-processing
    if phase == "phase_4":
        chunks = make_parent_child(chunks)
        chunks = deduplicate_chunks(chunks)

    # Drop chunks below minimum viable size
    chunks = [c for c in chunks if c.token_count >= 10]

    # Renumber positions consistently after all techniques have run
    for new_pos, c in enumerate(chunks):
        c.position = new_pos
        c.chunk_id = f"{doc_meta.doc_id}:chunk:{new_pos:04d}"
    return chunks


__all__ = [
    "chunk_with_techniques",
    "chunk_document",
    "estimate_tokens",
    "Glossary",
    "make_parent_child",
    "deduplicate_chunks",
]
