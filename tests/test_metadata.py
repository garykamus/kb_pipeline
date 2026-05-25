"""Tests for Part III — metadata extraction in all its flavors."""
from __future__ import annotations

from datetime import datetime

from pipeline.metadata.derived import (
    chunk_hash, enrich_derived,
    _detect_code, _detect_formula, _detect_image_ref,
    _detect_list, _detect_table, _density_score, _find_acronyms, _find_codes,
)
from pipeline.metadata.domain import (
    extract_change_id, extract_feature_codes, extract_impacted_markets,
    extract_product_types, extract_regulations, extract_system_components,
    extract_data_entities, extract_actor_roles,
)
from pipeline.metadata.lineage import (
    build_version_chains, compute_effective_date, detect_review_status,
    parse_base_and_version, parse_content_date,
)
from pipeline.metadata.triangulator import (
    Proposal, apply_rules, compile_rules, content_proposals, triangulate,
)
from pipeline.models import Chunk, ChunkType, DocMetadata


# ============================================================
# Section 1 — Triangulator
# ============================================================

def test_compile_and_apply_folder_rules():
    rules_yaml = [
        {"pattern": "/HK(/|$)", "extracts": {"market": "HK", "confidence": 0.95}},
        {"pattern": "/(20\\d{2})(/|$)", "extracts": {"year": "$1", "confidence": 0.85}},
    ]
    rules = compile_rules(rules_yaml, source="folder")
    proposals = apply_rules(rules, "/Specs/HK/2023/file")
    fields = {p.field for p in proposals}
    assert "market" in fields
    assert "year" in fields


def test_content_header_scan_finds_kv_block():
    md = """Document: Fund Switch Validation
Version: 1.2
Market: HK
Date: 2023-06-14
Status: Approved

Body of the document..."""
    proposals = content_proposals(md)
    fields = {p.field: p.value for p in proposals}
    assert fields["title"] == "Fund Switch Validation"
    assert fields["market"] == "HK"
    assert fields["version"] == "1.2"
    assert fields["status"] == "approved"
    assert fields["year"] == 2023


def test_triangulator_weights_diverse_sources():
    proposals = [
        Proposal(field="market", value="HK", confidence=0.95, source="folder"),
        Proposal(field="market", value="HK", confidence=0.85, source="filename"),
        Proposal(field="market", value="SG", confidence=0.7, source="content"),
    ]
    result = triangulate("market", proposals)
    assert result.value == "HK"                                 # 2 independent confirmations
    assert result.confidence > 0


def test_triangulator_handles_single_proposal():
    proposals = [Proposal(field="market", value="HK", confidence=0.95, source="folder")]
    result = triangulate("market", proposals)
    assert result.value == "HK"
    # No runner-up penalty when only one value seen
    assert result.confidence == 0.95


def test_triangulator_returns_none_for_unknown_field():
    proposals = [Proposal(field="market", value="HK", confidence=0.95, source="folder")]
    assert triangulate("doc_type", proposals) is None


# ============================================================
# Section 2 — Derived
# ============================================================

def test_detect_table_in_chunk():
    text = "Some intro.\n\n| A | B |\n|---|---|\n| 1 | 2 |"
    assert _detect_table(text) is True


def test_detect_no_table_in_plain_text():
    text = "There is no table here, just a vertical bar | in the middle of a sentence."
    assert _detect_table(text) is False


def test_detect_image_ref():
    assert _detect_image_ref("Some text\n[DIAGRAM] Caption here")
    assert _detect_image_ref("<!-- image: foo.png -->")
    assert not _detect_image_ref("Plain text no image")


def test_detect_code_block():
    assert _detect_code("```python\nprint('hello')\n```")
    assert _detect_code("Use the `extract_metadata()` function")
    assert not _detect_code("No code here just plain prose")


def test_detect_list():
    md = """Stuff.

- item 1
- item 2
- item 3

More stuff."""
    assert _detect_list(md) is True


def test_detect_formula():
    assert _detect_formula("[EQUATION] x equals y plus z")
    assert _detect_formula("price = quantity + fee")


def test_find_acronyms():
    text = "The AML system uses KYC checks before NAV calculation."
    acronyms = _find_acronyms(text)
    assert set(acronyms) >= {"AML", "KYC", "NAV"}


def test_find_codes():
    text = "Per rule V-001 and CR-2023-HK-447, the HK-FUND-007 spec applies."
    codes = _find_codes(text)
    assert "V-001" in codes
    assert "CR-2023-HK-447" in codes
    assert "HK-FUND-007" in codes


def test_density_score_higher_for_dense_text():
    dense = "John AML NAV 2023 HK-001 Manager Director Apple"
    sparse = "the of a in on and to for the of"
    assert _density_score(dense) > _density_score(sparse)


def test_enrich_derived_populates_fields():
    chunks = [
        Chunk(chunk_id="c1", doc_id="d", position=0, chunk_type=ChunkType.SECTION,
              heading_path=["X"], heading_path_text="X",
              text="| A | B |\n|---|---|\n| 1 | 2 |\n\nNote: AML-RULE-001 applies.",
              token_count=20),
    ]
    enrich_derived(chunks)
    c = chunks[0]
    assert c.has_table is True
    assert c.contains_codes == ["AML-RULE-001"]
    assert c.density_score > 0


def test_chunk_hash_is_stable_and_distinguishing():
    a = Chunk(chunk_id="x", doc_id="d", position=0, chunk_type=ChunkType.SECTION,
              heading_path=["P"], heading_path_text="P", text="Hello world", token_count=2)
    b = Chunk(chunk_id="y", doc_id="d", position=1, chunk_type=ChunkType.SECTION,
              heading_path=["P"], heading_path_text="P", text="Hello world", token_count=2)
    c = Chunk(chunk_id="z", doc_id="d", position=2, chunk_type=ChunkType.SECTION,
              heading_path=["P"], heading_path_text="P", text="Goodbye world", token_count=2)
    assert chunk_hash(a) == chunk_hash(b)                       # same content/path
    assert chunk_hash(a) != chunk_hash(c)                       # different text


# ============================================================
# Section 4 — Domain extraction
# ============================================================

def test_feature_codes_extracted():
    text = "Per FUND-SW-001 and VAL-RULE-014 the validation runs first."
    found = extract_feature_codes(text)
    assert "FUND-SW-001" in found
    assert "VAL-RULE-014" in found


def test_change_id_from_filename():
    assert extract_change_id("", "HK_CR-2023-HK-447_FundSwitch.docx") == "CR-2023-HK-447"


def test_change_id_from_content():
    text = "## Change Request CR-2024-SG-005\n\nDetails follow."
    assert extract_change_id(text) == "CR-2024-SG-005"


def test_system_components_dict_lookup():
    text = "The ValidationEngine calls the AML-Service after the MQ-Bridge dequeues."
    found = extract_system_components(text, ["ValidationEngine", "AML-Service", "MQ-Bridge", "UnusedComponent"])
    assert set(found) == {"ValidationEngine", "AML-Service", "MQ-Bridge"}


def test_regulations_pattern_match():
    text = "Per SFC-2023-12 and MAS Notice 626, the requirements apply."
    found = extract_regulations(text)
    assert "SFC-2023-12" in found
    assert any("MAS" in r for r in found)


def test_product_types_from_vocabulary():
    text = "The unit trust and ETF flows differ from structured note handling."
    found = extract_product_types(text)
    assert set(found) >= {"unit_trust", "etf", "structured_note"}


def test_impacted_markets():
    text = "The change affects HK and Singapore markets but not JP."
    found = extract_impacted_markets(text)
    assert set(found) >= {"HK", "SG", "JP"}


def test_actor_roles_normalized():
    text = "The BA writes the spec, the Developer codes it, QA tests it."
    found = extract_actor_roles(text)
    assert "BA" in found
    assert "Developer" in found
    assert "QA" in found


def test_data_entities():
    text = "Customers hold Accounts. Each Account has many Transactions."
    found = extract_data_entities(text, ["Customer", "Account", "Transaction", "Position"])
    assert set(found) >= {"Customer", "Account", "Transaction"}


# ============================================================
# Section 5 — Lineage
# ============================================================

def test_effective_date_picks_highest_confidence():
    content_d = datetime(2023, 6, 14)
    mtime = datetime(2024, 1, 1)
    date, conf = compute_effective_date(content_date=content_d, source_mtime=mtime)
    assert date == content_d                                    # content date is higher conf
    assert conf > 0


def test_effective_date_disagreement_penalty():
    content_d = datetime(2023, 6, 14)
    mtime = datetime(2024, 6, 14)                                # >90 days apart
    date, conf = compute_effective_date(content_date=content_d, source_mtime=mtime)
    # Penalty applied
    assert conf < 0.9


def test_effective_date_no_sources():
    date, conf = compute_effective_date()
    assert date is None
    assert conf == 0.0


def test_parse_content_date_multiple_formats():
    assert parse_content_date("Date: 2023-06-14") == datetime(2023, 6, 14)
    assert parse_content_date("Date: 14/06/2023") == datetime(2023, 6, 14)
    assert parse_content_date("Date: 14 June 2023") == datetime(2023, 6, 14)


def test_parse_base_and_version():
    assert parse_base_and_version("FundSwitch_v1.2.docx") == ("fundswitch", "1.2")
    assert parse_base_and_version("Fund Switch v2.docx") == ("fund_switch", "2")
    assert parse_base_and_version("NoVersion.docx") is None


def test_version_chains_link_supersedes():
    docs = [
        DocMetadata(doc_id="a", title="FundSwitch_v1.0", source_path="/x/FundSwitch_v1.0.docx"),
        DocMetadata(doc_id="b", title="FundSwitch_v1.2", source_path="/x/FundSwitch_v1.2.docx"),
        DocMetadata(doc_id="c", title="FundSwitch_v2.0", source_path="/x/FundSwitch_v2.0.docx"),
    ]
    build_version_chains(docs)
    # v1.0 superseded by v1.2; v1.2 by v2.0
    a, b, c = docs
    assert a.superseded_by == "b"
    assert b.superseded_by == "c"
    assert c.superseded_by is None
    # v2.0 supersedes both prior versions
    assert set(c.supersedes) == {"a", "b"}


def test_review_status_detection():
    assert detect_review_status("# Title\n\nDRAFT — for review") == "draft"
    assert detect_review_status("# Title\n\nAPPROVED") == "approved"
    assert detect_review_status("# Title\n\nThis is normal content.") is None
