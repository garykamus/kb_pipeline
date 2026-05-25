"""
Tests for Stage 7 — database load + Approach 5 search.

These tests build a small kb.db from fixture JSONL and run real FTS5
queries against it, verifying:
  - Schema applies cleanly
  - Documents and chunks load correctly
  - Synonyms drive query expansion
  - Heading-boost weighting actually moves results
  - Metadata filters narrow the result set
  - fetch_doc and list_docs work
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from pipeline.load import (
    apply_schema, connect, get_corpus_meta, load_all,
    load_chunks, load_documents, load_synonyms, update_corpus_meta,
)
from server.search import (
    SearchHit, expand_query, fetch_doc, list_docs, search_docs,
)


# ============================================================
# Fixtures
# ============================================================

def _write_metadata(path: Path, docs: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for d in docs:
            f.write(json.dumps(d) + "\n")


def _write_chunks(path: Path, chunks: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for c in chunks:
            f.write(json.dumps(c) + "\n")


def _make_test_corpus(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Build a 3-doc fixture corpus with diverse content for retrieval tests."""
    metadata_path = tmp_path / "metadata.jsonl"
    chunks_path = tmp_path / "chunks.jsonl"
    db_path = tmp_path / "kb.db"

    docs = [
        {
            "doc_id": "hk/specs/fund_switch_v1_2",
            "title": "Fund Switch Validation v1.2",
            "market": "HK",
            "doc_type": "spec",
            "year": 2023,
            "version": "1.2",
            "status": "active",
            "source_path": "/lan/Specs/HK/2023/FundSwitch_v1.2.docx",
            "content_hash": "sha256:aaa",
            "confidence": {"market": 0.95, "doc_type": 0.85, "year": 0.85},
        },
        {
            "doc_id": "sg/specs/aml_screening_v2_0",
            "title": "AML Screening Requirements v2.0",
            "market": "SG",
            "doc_type": "spec",
            "year": 2024,
            "version": "2.0",
            "status": "active",
            "source_path": "/lan/Specs/SG/2024/AMLScreening_v2.0.docx",
            "content_hash": "sha256:bbb",
            "confidence": {"market": 0.95, "doc_type": 0.85, "year": 0.9},
        },
        {
            "doc_id": "hk/changes/cr_2023_hk_447",
            "title": "Change Request CR-2023-HK-447",
            "market": "HK",
            "doc_type": "change_form",
            "year": 2023,
            "version": "1.0",
            "status": "approved",
            "change_id": "CR-2023-HK-447",
            "source_path": "/lan/Changes/HK/CR-2023-HK-447.docx",
            "content_hash": "sha256:ccc",
            "confidence": {"market": 0.95, "doc_type": 0.95, "year": 0.85, "change_id": 0.95},
        },
    ]
    _write_metadata(metadata_path, docs)

    chunks = [
        # HK fund switch — chunk with "validation" in BOTH heading and body
        {
            "chunk_id": "hk/specs/fund_switch_v1_2:chunk:0000",
            "doc_id": "hk/specs/fund_switch_v1_2",
            "position": 0,
            "chunk_type": "section",
            "heading_path": ["Fund Switch Validation v1.2", "Cross-fund Validation Rules"],
            "heading_path_text": "Fund Switch Validation v1.2 > Cross-fund Validation Rules",
            "text": "When the source and target funds differ, the cross-fund validation runs. Both funds must be active and have matching currency.",
            "token_count": 30,
        },
        # HK fund switch — chunk where heading mentions audit but body doesn't
        {
            "chunk_id": "hk/specs/fund_switch_v1_2:chunk:0001",
            "doc_id": "hk/specs/fund_switch_v1_2",
            "position": 1,
            "chunk_type": "section",
            "heading_path": ["Fund Switch Validation v1.2", "Audit Trail"],
            "heading_path_text": "Fund Switch Validation v1.2 > Audit Trail",
            "text": "Every event is recorded with timestamp, user, and outcome.",
            "token_count": 14,
        },
        # SG AML — different market, same "validation" keyword
        {
            "chunk_id": "sg/specs/aml_screening_v2_0:chunk:0000",
            "doc_id": "sg/specs/aml_screening_v2_0",
            "position": 0,
            "chunk_type": "section",
            "heading_path": ["AML Screening Requirements v2.0", "Background"],
            "heading_path_text": "AML Screening Requirements v2.0 > Background",
            "text": "AML screening runs before the validation pipeline completes. Both checks are mandatory before settlement.",
            "token_count": 22,
        },
        # HK change form — mentions fund switching from a different angle
        {
            "chunk_id": "hk/changes/cr_2023_hk_447:chunk:0000",
            "doc_id": "hk/changes/cr_2023_hk_447",
            "position": 0,
            "chunk_type": "section",
            "heading_path": ["CR-2023-HK-447", "Description"],
            "heading_path_text": "CR-2023-HK-447 > Description",
            "text": "This change request modifies the fund switching workflow to add cross-fund checks.",
            "token_count": 18,
        },
    ]
    _write_chunks(chunks_path, chunks)
    return db_path, chunks_path, metadata_path


# ============================================================
# Schema + load
# ============================================================

def test_schema_applies_cleanly(tmp_path):
    db = tmp_path / "kb.db"
    conn = connect(db)
    apply_schema(conn)
    # Verify every expected table exists
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    expected = {"documents", "chunks", "synonyms", "corpus_meta"}
    assert expected.issubset(tables)
    # FTS virtual tables also present
    fts_tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE name LIKE '%_fts'")}
    assert "chunks_fts" in fts_tables
    assert "headings_fts" in fts_tables
    conn.close()


def test_schema_is_idempotent(tmp_path):
    """Running schema twice doesn't error."""
    db = tmp_path / "kb.db"
    conn = connect(db)
    apply_schema(conn)
    apply_schema(conn)                                          # second run
    apply_schema(conn)                                          # and a third
    conn.close()


def test_load_all_smoke(tmp_path):
    db_path, chunks_path, meta_path = _make_test_corpus(tmp_path)
    result = load_all(db_path, chunks_path, meta_path, fresh=True)
    assert result["docs"] == 3
    assert result["chunks"] == 4
    # Verify counts via SQL
    conn = connect(db_path, read_only=True)
    assert conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 3
    assert conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == 4
    assert conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0] == 4
    assert conn.execute("SELECT COUNT(*) FROM headings_fts").fetchone()[0] == 4
    meta = get_corpus_meta(conn)
    assert meta["doc_count"] == 3
    assert meta["chunk_count"] == 4
    conn.close()


def test_load_is_idempotent(tmp_path):
    """Re-loading the same JSONL doesn't duplicate rows (INSERT OR REPLACE)."""
    db_path, chunks_path, meta_path = _make_test_corpus(tmp_path)
    load_all(db_path, chunks_path, meta_path, fresh=True)
    # Run again WITHOUT fresh
    result = load_all(db_path, chunks_path, meta_path, fresh=False)
    assert result["docs"] == 3
    assert result["chunks"] == 4
    conn = connect(db_path, read_only=True)
    assert conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 3
    assert conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == 4
    conn.close()


def test_load_handles_json_fields(tmp_path):
    """JSON-serialised fields round-trip through the loader correctly."""
    db_path, chunks_path, meta_path = _make_test_corpus(tmp_path)
    load_all(db_path, chunks_path, meta_path, fresh=True)
    conn = connect(db_path, read_only=True)
    row = conn.execute("SELECT confidence FROM documents WHERE doc_id = ?",
                       ("hk/specs/fund_switch_v1_2",)).fetchone()
    conf = json.loads(row["confidence"])
    assert conf["market"] == 0.95
    conn.close()


# ============================================================
# Synonyms + query expansion
# ============================================================

def test_load_synonyms(tmp_path):
    db = tmp_path / "kb.db"
    conn = connect(db)
    apply_schema(conn)
    n = load_synonyms(conn, {
        "fund switching": ["fund switch", "fund conversion"],
        "aml": ["anti-money laundering", "money laundering check"],
    })
    assert n == 2
    rows = list(conn.execute("SELECT term, expansions FROM synonyms"))
    assert len(rows) == 2
    conn.close()


def test_expand_query_with_phrase_synonyms(tmp_path):
    db = tmp_path / "kb.db"
    conn = connect(db)
    apply_schema(conn)
    load_synonyms(conn, {"fund switching": ["fund switch", "fund conversion"]})
    expanded = expand_query(conn, "fund switching")
    # Should produce: "fund switching" OR "fund switch" OR "fund conversion"
    assert '"fund switching"' in expanded
    assert '"fund switch"' in expanded
    assert '"fund conversion"' in expanded
    assert " OR " in expanded
    conn.close()


def test_expand_query_with_no_synonyms(tmp_path):
    db = tmp_path / "kb.db"
    conn = connect(db)
    apply_schema(conn)
    expanded = expand_query(conn, "validation")
    assert "validation" in expanded
    conn.close()


def test_expand_query_per_token_when_phrase_unknown(tmp_path):
    db = tmp_path / "kb.db"
    conn = connect(db)
    apply_schema(conn)
    load_synonyms(conn, {"aml": ["anti-money laundering"]})
    expanded = expand_query(conn, "AML screening")
    # Phrase "AML screening" not in syn map → tokenize, expand "aml" only
    assert "aml" in expanded.lower()
    assert "anti-money laundering" in expanded.lower()
    assert "screening" in expanded.lower()
    conn.close()


# ============================================================
# Search end-to-end
# ============================================================

def test_search_finds_content_match(tmp_path):
    db_path, chunks_path, meta_path = _make_test_corpus(tmp_path)
    load_all(db_path, chunks_path, meta_path, fresh=True)
    conn = connect(db_path, read_only=True)
    hits = search_docs(conn, "validation", top_k=10)
    assert len(hits) > 0
    # All HK fund switch + AML chunks mention validation
    doc_ids = {h.doc_id for h in hits}
    assert "hk/specs/fund_switch_v1_2" in doc_ids
    conn.close()


def test_search_heading_boost_outranks_content(tmp_path):
    """
    Two chunks contain 'audit'. Only one has 'audit' in its heading. The
    heading-bearing chunk should rank higher because the heading-side query
    is weighted 2x.
    """
    db_path = tmp_path / "kb.db"
    meta_path = tmp_path / "metadata.jsonl"
    chunks_path = tmp_path / "chunks.jsonl"

    _write_metadata(meta_path, [{
        "doc_id": "d1", "title": "Test Doc",
        "market": "HK", "doc_type": "spec", "year": 2023, "version": "1.0",
        "status": "active", "source_path": "/x", "content_hash": "h",
        "confidence": {},
    }])
    _write_chunks(chunks_path, [
        {
            "chunk_id": "d1:c0",
            "doc_id": "d1",
            "position": 0,
            "chunk_type": "section",
            "heading_path": ["Test Doc", "Audit Trail"],
            "heading_path_text": "Test Doc > Audit Trail",
            "text": "All events are recorded with timestamp and user.",
        },
        {
            "chunk_id": "d1:c1",
            "doc_id": "d1",
            "position": 1,
            "chunk_type": "section",
            "heading_path": ["Test Doc", "Background"],
            "heading_path_text": "Test Doc > Background",
            "text": "An audit confirmed correctness in 2022.",
        },
    ])
    load_all(db_path, chunks_path, meta_path, fresh=True)
    conn = connect(db_path, read_only=True)
    hits = search_docs(conn, "audit", top_k=10)
    assert len(hits) == 2
    # The heading-bearing chunk should rank first
    assert hits[0].chunk_id == "d1:c0"
    # It should be tagged as having hit on both sides
    assert hits[0].source in ("heading", "both")
    conn.close()


def test_search_market_filter_narrows_results(tmp_path):
    db_path, chunks_path, meta_path = _make_test_corpus(tmp_path)
    load_all(db_path, chunks_path, meta_path, fresh=True)
    conn = connect(db_path, read_only=True)

    all_hits = search_docs(conn, "validation", top_k=10)
    hk_hits = search_docs(conn, "validation", market="HK", top_k=10)

    # HK-filtered hits ⊆ all hits, and exclude SG docs
    assert len(hk_hits) < len(all_hits)
    for h in hk_hits:
        assert h.market == "HK"
    conn.close()


def test_search_doc_type_and_year_filters(tmp_path):
    db_path, chunks_path, meta_path = _make_test_corpus(tmp_path)
    load_all(db_path, chunks_path, meta_path, fresh=True)
    conn = connect(db_path, read_only=True)

    hits = search_docs(conn, "fund", doc_type="change_form", year=2023, top_k=10)
    assert len(hits) >= 1
    for h in hits:
        assert h.doc_type == "change_form"
        assert h.year == 2023
    conn.close()


def test_search_with_synonym_expansion(tmp_path):
    db_path, chunks_path, meta_path = _make_test_corpus(tmp_path)
    load_all(db_path, chunks_path, meta_path, fresh=True, synonyms_config={
        "fund switching": ["fund switch"],
    })
    conn = connect(db_path, read_only=True)
    # The user types "fund switching" — the corpus uses "fund switching"
    # AND "fund switch" interchangeably. Synonym expansion should catch both.
    hits = search_docs(conn, "fund switching", top_k=10)
    doc_ids = {h.doc_id for h in hits}
    assert "hk/changes/cr_2023_hk_447" in doc_ids       # mentions "fund switching"
    conn.close()


def test_snippet_contains_highlight_markers(tmp_path):
    db_path, chunks_path, meta_path = _make_test_corpus(tmp_path)
    load_all(db_path, chunks_path, meta_path, fresh=True)
    conn = connect(db_path, read_only=True)
    hits = search_docs(conn, "validation", top_k=5)
    assert hits
    # FTS5 snippet() should bracket matched terms with [[ ]]
    assert any("[[" in h.snippet and "]]" in h.snippet for h in hits)
    conn.close()


# ============================================================
# fetch_doc + list_docs
# ============================================================

def test_fetch_doc_returns_metadata_and_chunks(tmp_path):
    db_path, chunks_path, meta_path = _make_test_corpus(tmp_path)
    load_all(db_path, chunks_path, meta_path, fresh=True)
    conn = connect(db_path, read_only=True)
    result = fetch_doc(conn, "hk/specs/fund_switch_v1_2")
    assert result is not None
    assert result["doc"]["title"] == "Fund Switch Validation v1.2"
    assert result["doc"]["market"] == "HK"
    assert len(result["chunks"]) == 2
    # Chunks returned in document order
    assert result["chunks"][0]["position"] == 0
    assert result["chunks"][1]["position"] == 1
    conn.close()


def test_fetch_doc_missing_returns_none(tmp_path):
    db_path, chunks_path, meta_path = _make_test_corpus(tmp_path)
    load_all(db_path, chunks_path, meta_path, fresh=True)
    conn = connect(db_path, read_only=True)
    assert fetch_doc(conn, "does/not/exist") is None
    conn.close()


def test_list_docs_with_filters(tmp_path):
    db_path, chunks_path, meta_path = _make_test_corpus(tmp_path)
    load_all(db_path, chunks_path, meta_path, fresh=True)
    conn = connect(db_path, read_only=True)
    hk_docs = list_docs(conn, market="HK")
    assert len(hk_docs) == 2
    for d in hk_docs:
        assert d["market"] == "HK"
    sg_specs = list_docs(conn, market="SG", doc_type="spec")
    assert len(sg_specs) == 1
    assert sg_specs[0]["title"] == "AML Screening Requirements v2.0"
    conn.close()


# ============================================================
# Variants are excluded by default
# ============================================================

def test_variants_excluded_unless_requested(tmp_path):
    """Chunks marked variant_of are excluded from default search."""
    db_path = tmp_path / "kb.db"
    meta_path = tmp_path / "metadata.jsonl"
    chunks_path = tmp_path / "chunks.jsonl"

    _write_metadata(meta_path, [{
        "doc_id": "d1", "title": "Test", "market": "HK",
        "doc_type": "spec", "year": 2023, "version": "1.0", "status": "active",
        "source_path": "/x", "content_hash": "h", "confidence": {},
    }])
    _write_chunks(chunks_path, [
        {"chunk_id": "d1:c0", "doc_id": "d1", "position": 0, "chunk_type": "section",
         "heading_path": ["Test"], "heading_path_text": "Test",
         "text": "validation rules", "variant_of": None},
        {"chunk_id": "d1:c1", "doc_id": "d1", "position": 1, "chunk_type": "section",
         "heading_path": ["Test"], "heading_path_text": "Test",
         "text": "validation rules variant copy", "variant_of": "d1:c0"},
    ])
    load_all(db_path, chunks_path, meta_path, fresh=True)
    conn = connect(db_path, read_only=True)
    default_hits = search_docs(conn, "validation", top_k=10)
    all_hits = search_docs(conn, "validation", top_k=10, include_variants=True)
    assert len(default_hits) == 1
    assert default_hits[0].chunk_id == "d1:c0"
    assert len(all_hits) == 2
    conn.close()
