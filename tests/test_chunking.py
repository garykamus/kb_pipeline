"""
Tests for Part II — chunking strategies and techniques.

Each test demonstrates one piece of the documented behavior. They double
as executable specification of what each function does.
"""
from __future__ import annotations

from pipeline.chunking.base_chunker import (
    chunk_document, find_pseudo_headings, parse_sections, count_proper_headings,
)
from pipeline.chunking.text_techniques import (
    Glossary, add_contextual_prefix, expand_glossary, extract_resolved_refs,
)
from pipeline.chunking.structural_techniques import (
    explode_tables_to_row_chunks, _find_markdown_tables,
)
from pipeline.chunking.post_techniques import (
    deduplicate_chunks, make_parent_child, _shingles, _minhash_signature,
)
from pipeline.models import Chunk, ChunkType, DocMetadata


def _make_meta(doc_id="test-doc", title="Test Doc", market="HK", doc_type="spec", year=2023):
    return DocMetadata(
        doc_id=doc_id, title=title, market=market, doc_type=doc_type, year=year,
        confidence={"market": 0.95, "doc_type": 0.9, "year": 0.85},
        source_path=f"/lan/{doc_id}.docx",
    )


# ============================================================
# Strategy 1 — heading-based
# ============================================================

def test_heading_based_chunking():
    # Doc must exceed WHOLE_DOC_THRESHOLD (400 tokens ≈ 1600 chars) to hit Strategy 1
    section_body = "This section explains the validation rules. " * 30
    md = f"""# Main Title

Introduction paragraph that sets the scene for what follows.

## Section A

{section_body}

## Section B

{section_body}

## Section C

{section_body}
"""
    chunks = chunk_document(md, _make_meta())
    assert len(chunks) >= 3
    # Each chunk should have its own heading path
    paths = [c.heading_path_text for c in chunks]
    assert any("Section A" in p for p in paths)
    assert any("Section B" in p for p in paths)
    assert any("Section C" in p for p in paths)


def test_parse_sections_handles_prelude():
    md = """Prelude text before any heading.

# Heading 1

Body of heading 1."""
    sections = parse_sections(md)
    assert sections[0]["heading_path"] == []                  # prelude
    assert sections[1]["heading_path"] == ["Heading 1"]


# ============================================================
# Strategy 2 — pseudo-heading inference
# ============================================================

def test_pseudo_heading_detection():
    md = """Some intro.

1.2 Validation Rules

The validation rules apply when...

FUND SWITCHING

This section explains fund switching.

**Background**

Background text here."""
    pseudo_lines = find_pseudo_headings(md)
    # All three pseudo-heading patterns should be picked up
    assert len(pseudo_lines) >= 3


# ============================================================
# Strategy 4 — whole doc
# ============================================================

def test_whole_doc_for_tiny():
    md = "A short memo with one paragraph and no headings."
    chunks = chunk_document(md, _make_meta())
    assert len(chunks) == 1
    assert chunks[0].chunk_type == ChunkType.WHOLE_DOC


# ============================================================
# Technique 01 — contextual prefix
# ============================================================

def test_contextual_prefix_includes_high_confidence_fields():
    chunk = Chunk(
        chunk_id="test:0001", doc_id="test", position=0,
        chunk_type=ChunkType.SECTION,
        heading_path=["Test Doc", "Section A"],
        heading_path_text="Test Doc > Section A",
        text="Original chunk text.",
        token_count=4,
    )
    meta = _make_meta()
    enriched = add_contextual_prefix(chunk, meta)
    assert enriched.text.startswith("[")
    assert "doc: Test Doc" in enriched.text
    assert "market: HK" in enriched.text
    assert "section: Section A" in enriched.text
    # The original body is preserved
    assert "Original chunk text." in enriched.text


def test_contextual_prefix_excludes_low_confidence_fields():
    meta = _make_meta()
    meta.confidence = {"market": 0.3, "doc_type": 0.9, "year": 0.85}
    chunk = Chunk(
        chunk_id="test:0001", doc_id="test", position=0,
        chunk_type=ChunkType.SECTION,
        heading_path=["Test Doc"], heading_path_text="Test Doc",
        text="Body.", token_count=1,
    )
    enriched = add_contextual_prefix(chunk, meta, confidence_threshold=0.6)
    assert "market" not in enriched.text                       # below threshold
    assert "type: spec" in enriched.text                        # above threshold


# ============================================================
# Technique 02 — table-row chunking
# ============================================================

def test_wide_table_explodes_to_row_chunks():
    # 6-row table → should be exploded
    table_md = """| Job ID    | Schedule | Library | Description |
|-----------|----------|---------|-------------|
| SETBAT_HK | 23:00    | ORDLIB  | Settle HK   |
| SETBAT_SG | 01:00    | ORDLIB  | Settle SG   |
| FXBAT_HK  | 22:30    | FXLIB   | FX rates    |
| FXBAT_SG  | 23:30    | FXLIB   | FX rates    |
| AMLBAT_HK | 00:30    | AMLLIB  | AML batch   |
| AMLBAT_SG | 02:30    | AMLLIB  | AML batch   |"""
    base_chunk = Chunk(
        chunk_id="test:0001", doc_id="test", position=0,
        chunk_type=ChunkType.SECTION,
        heading_path=["Test", "Batch Jobs"],
        heading_path_text="Test > Batch Jobs",
        text=table_md, token_count=40,
    )
    result = explode_tables_to_row_chunks([base_chunk], _make_meta())
    # Original + 6 row chunks
    assert len(result) == 7
    row_chunks = [c for c in result if c.chunk_type == ChunkType.TABLE_ROW]
    assert len(row_chunks) == 6
    # Each row chunk should mention the headers
    for rc in row_chunks:
        assert "Schedule" in rc.text or "Job ID" in rc.text


def test_small_table_left_alone():
    table_md = """| Key | Value |
|-----|-------|
| a   | 1     |
| b   | 2     |"""
    base_chunk = Chunk(
        chunk_id="test:0001", doc_id="test", position=0,
        chunk_type=ChunkType.SECTION,
        heading_path=["Test"], heading_path_text="Test",
        text=table_md, token_count=10,
    )
    result = explode_tables_to_row_chunks([base_chunk], _make_meta())
    # 4-row threshold, 2-row table → no explosion
    assert len(result) == 1


# ============================================================
# Technique 04 — cross-reference resolution metadata
# ============================================================

def test_resolved_refs_populated():
    chunk = Chunk(
        chunk_id="test:0001", doc_id="test", position=0,
        chunk_type=ChunkType.SECTION,
        heading_path=["Test"], heading_path_text="Test",
        text="See Section 4.2 (Cross-fund Validation Rules) and Appendix B (Glossary).",
        token_count=15,
    )
    enriched = extract_resolved_refs(chunk)
    # Refs are lowercased for normalization
    assert "4.2" in enriched.resolved_refs
    assert "b" in enriched.resolved_refs


# ============================================================
# Technique 07 — glossary expansion
# ============================================================

def test_glossary_expands_first_occurrence():
    glossary = Glossary({
        "AML": {"expansion": "Anti-Money Laundering"},
        "NAV": {"expansion": "Net Asset Value"},
    })
    chunk = Chunk(
        chunk_id="test:0001", doc_id="test", position=0,
        chunk_type=ChunkType.SECTION,
        heading_path=["Test"], heading_path_text="Test",
        text="The AML screening completes before NAV calculation.",
        token_count=10,
    )
    enriched = expand_glossary(chunk, glossary)
    assert "AML (Anti-Money Laundering)" in enriched.text
    assert "NAV (Net Asset Value)" in enriched.text


def test_glossary_skips_already_expanded():
    glossary = Glossary({"AML": {"expansion": "Anti-Money Laundering"}})
    chunk = Chunk(
        chunk_id="test:0001", doc_id="test", position=0,
        chunk_type=ChunkType.SECTION,
        heading_path=["Test"], heading_path_text="Test",
        text="AML (Anti-Money Laundering) screening is required for all clients.",
        token_count=12,
    )
    enriched = expand_glossary(chunk, glossary)
    # No double-expansion
    assert enriched.text.count("Anti-Money Laundering") == 1


def test_ambiguous_term_not_auto_expanded():
    glossary = Glossary({
        "FX": {"expansion": "Foreign Exchange", "ambiguous": True},
        "AML": {"expansion": "Anti-Money Laundering"},
    })
    chunk = Chunk(
        chunk_id="test:0001", doc_id="test", position=0,
        chunk_type=ChunkType.SECTION,
        heading_path=["Test"], heading_path_text="Test",
        text="FX rates and AML screening run in the batch.",
        token_count=10,
    )
    enriched = expand_glossary(chunk, glossary)
    assert "Foreign Exchange" not in enriched.text             # ambiguous → skipped
    assert "Anti-Money Laundering" in enriched.text


# ============================================================
# Technique 06 — near-duplicate dedup
# ============================================================

def test_near_duplicate_clustering():
    base_meta = _make_meta()
    common_text = (
        "The fund switch validation must complete before the trade is settled. "
        "Validation runs against the latest market reference data. "
        "Failures are logged to the audit trail and the user is notified by email."
    )
    chunks = [
        Chunk(chunk_id=f"d{i}:0001", doc_id=f"d{i}", position=0,
              chunk_type=ChunkType.SECTION, heading_path=["X"], heading_path_text="X",
              text=common_text + f" (variant note {i})", token_count=50)
        for i in range(3)
    ]
    # Add one totally different chunk
    chunks.append(Chunk(
        chunk_id="d99:0001", doc_id="d99", position=0,
        chunk_type=ChunkType.SECTION, heading_path=["Y"], heading_path_text="Y",
        text="A completely different chunk about something else entirely.",
        token_count=12,
    ))
    deduped = deduplicate_chunks(chunks, threshold=0.85)
    variants = [c for c in deduped if c.variant_of is not None]
    canonicals = [c for c in deduped if c.variant_of is None]
    # At least 2 variants identified; the unrelated chunk stands alone
    assert len(variants) >= 2
    assert any(c.doc_id == "d99" and c.variant_of is None for c in canonicals)


def test_shingle_minhash_basic_jaccard():
    s1 = _shingles("the quick brown fox jumps over the lazy dog")
    s2 = _shingles("the quick brown fox jumps over the lazy dog")
    sig1 = _minhash_signature(s1)
    sig2 = _minhash_signature(s2)
    assert sig1 == sig2                                        # identical texts


# ============================================================
# Technique 05 — parent-child chunks
# ============================================================

def test_parent_child_split_for_large_chunks():
    long_text = " ".join([
        f"This is sentence number {i} explaining some concept in detail."
        for i in range(60)
    ])
    parent = Chunk(
        chunk_id="big:0001", doc_id="big", position=0,
        chunk_type=ChunkType.SECTION,
        heading_path=["Doc", "Sec"], heading_path_text="Doc > Sec",
        text=long_text, token_count=800,
    )
    result = make_parent_child([parent])
    parents = [c for c in result if c.chunk_type == ChunkType.PARENT]
    children = [c for c in result if c.chunk_type == ChunkType.CHILD]
    assert len(parents) == 1
    assert len(children) >= 2
    # All children point at the same parent
    for child in children:
        assert child.parent_chunk_id == parents[0].chunk_id
