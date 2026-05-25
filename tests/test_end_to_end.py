"""
End-to-end integration test.

Creates a real .docx with headings, tables, lists, images metadata. Runs
the full pipeline. Verifies that chunks, metadata, and clean markdown are
all produced correctly.

This is the smoke test that the whole pipeline composes.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from docx import Document

from pipeline.chunking import Glossary
from pipeline.metadata import compile_rules
from pipeline.transform import (
    PipelineConfig, crawl, process_batch, write_chunks_jsonl,
    write_metadata_jsonl,
)


def _make_test_docx(out_path: Path) -> None:
    """Create a representative docx with the messy real-world features."""
    doc = Document()

    # Title and intro
    doc.add_heading("Fund Switch Validation v1.2", level=1)
    doc.add_paragraph("This specification describes the validation rules for fund switches in the HK market.")
    doc.add_paragraph("Document: Fund Switch Validation\nVersion: 1.2\nMarket: HK\nDate: 2023-06-14\nStatus: Approved")

    # Section with prose long enough to exceed whole-doc threshold
    doc.add_heading("1. Background", level=2)
    background = " ".join([
        "Fund switching allows clients to move holdings between funds within the same family.",
        "The AML screening must complete before any switch is finalised.",
        "Cross-fund validation runs synchronously and is described in section 3.",
        "Failures are logged to the audit trail under CR-2023-HK-447.",
    ]) * 8
    doc.add_paragraph(background)

    # Section with a table
    doc.add_heading("2. Validation Matrix", level=2)
    doc.add_paragraph("The following rules apply.")
    table = doc.add_table(rows=7, cols=4)
    table.style = "Table Grid"
    headers = ["Rule ID", "Description", "Severity", "Owner"]
    for i, h in enumerate(headers):
        table.cell(0, i).text = h
    rows = [
        ["V-001", "Funds must be active", "Error", "AML-Service"],
        ["V-002", "Source != Target fund", "Error", "ValidationEngine"],
        ["V-003", "Balance >= switch amount", "Error", "ValidationEngine"],
        ["V-004", "Daily limit not exceeded", "Warning", "RiskService"],
        ["V-005", "Currency matches", "Error", "FX-Service"],
        ["V-006", "AML status clean", "Error", "AML-Service"],
    ]
    for r, row in enumerate(rows, 1):
        for c, val in enumerate(row):
            table.cell(r, c).text = val

    # Cross-reference
    doc.add_heading("3. Cross-fund Validation Rules", level=2)
    doc.add_paragraph(
        "Per Section 2 above, the cross-fund check verifies the source and target funds are compatible. "
        "Per regulation SFC-2023-12, additional KYC checks apply for switches above HK$1M."
    )

    # Pseudo-heading style (bold-only paragraph)
    p = doc.add_paragraph()
    run = p.add_run("Background of cross-fund validation")
    run.bold = True
    doc.add_paragraph("The cross-fund logic was introduced in version 1.0 and refined in 1.2.")

    # All-caps pseudo-heading
    doc.add_paragraph("ROLLBACK BEHAVIOR")
    doc.add_paragraph("When validation fails, the system raises an exception and rolls back the transaction.")

    doc.save(str(out_path))


@pytest.fixture
def test_corpus(tmp_path: Path) -> Path:
    """Create a small test corpus with one realistic docx."""
    corpus_dir = tmp_path / "corpus" / "Specs" / "HK" / "2023"
    corpus_dir.mkdir(parents=True)
    _make_test_docx(corpus_dir / "FundSwitch_v1.2.docx")
    return tmp_path / "corpus"


def test_end_to_end(test_corpus: Path, tmp_path: Path) -> None:
    """Run the full pipeline against a real docx and verify outputs."""
    output_dir = tmp_path / "output"
    output_dir.mkdir()

    # Stage 1 — crawl
    entries = crawl([test_corpus])
    assert len(entries) == 1
    assert entries[0].ext == ".docx"
    assert entries[0].folder_hints["folder_path"]      # captured

    # Configure
    folder_rules = compile_rules([
        {"pattern": "/HK(/|$)", "extracts": {"market": "HK", "confidence": 0.95}},
        {"pattern": "/(20\\d{2})(/|$)", "extracts": {"year": "$1", "confidence": 0.85}},
        {"pattern": "/(Specs?)(/|$)", "extracts": {"doc_type": "spec", "confidence": 0.85}},
    ], source="folder")
    glossary = Glossary({"AML": {"expansion": "Anti-Money Laundering"}, "KYC": {"expansion": "Know Your Customer"}})

    config = PipelineConfig(
        output_root=output_dir,
        phase="phase_2",
        glossary=glossary,
        folder_rules=folder_rules,
        filename_rules=[],
        markets_list=["HK", "SG"],
        doc_types_list=["spec", "change_form"],
        system_components=["AML-Service", "ValidationEngine", "FX-Service", "RiskService"],
        regulations_dict=[],
        data_entities=[],
    )

    # Stages 2-6
    results = process_batch(entries, config)
    assert len(results) == 1
    result = results[0]

    # Check metadata triangulated correctly
    md = result.metadata
    assert md.market == "HK"
    assert md.year == 2023
    assert md.doc_type == "spec"
    assert md.version == "1.2"
    # Cross-source confirmation should give high confidence
    assert md.confidence.get("market", 0) > 0.5

    # Check domain extraction
    assert "AML-Service" in md.system_components
    assert "ValidationEngine" in md.system_components
    assert md.change_id == "CR-2023-HK-447"

    # Check effective date came from content
    assert md.effective_date is not None
    assert md.effective_date.year == 2023

    # Check chunks
    assert len(result.chunks) > 1
    # At least one chunk should be a table row (technique 2)
    chunk_types = {c.chunk_type for c in result.chunks}
    from pipeline.models import ChunkType
    assert ChunkType.TABLE_ROW in chunk_types

    # Glossary expansion should fire on AML
    all_text = "\n".join(c.text for c in result.chunks)
    assert "AML (Anti-Money Laundering)" in all_text

    # Contextual prefix should appear on chunks
    assert any(c.text.startswith("[doc:") for c in result.chunks)

    # Cross-reference resolution should fire
    assert any("Section 2" in c.text and "Validation Matrix" in c.text for c in result.chunks)

    # Clean markdown was written
    assert result.clean_md_path.exists()
    clean = result.clean_md_path.read_text()
    assert "Fund Switch Validation" in clean

    # Stage 7 — write JSONL
    chunks_path = output_dir / "chunks.jsonl"
    metadata_path = output_dir / "metadata.jsonl"
    write_chunks_jsonl([c for r in results for c in r.chunks], chunks_path)
    write_metadata_jsonl([r.metadata for r in results], metadata_path)
    assert chunks_path.exists()
    assert metadata_path.exists()
    # Verify chunks JSONL is valid
    import json
    lines = chunks_path.read_text().strip().split("\n")
    parsed = [json.loads(line) for line in lines]
    assert all("chunk_id" in c for c in parsed)
    assert all("text" in c for c in parsed)
