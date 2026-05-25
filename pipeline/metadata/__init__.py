"""Pipeline metadata — Part III."""
from pipeline.metadata.triangulator import (
    extract_metadata, triangulate, compile_rules, apply_rules,
    content_proposals, ExtractionInputs, Proposal, ResolvedField, Rule,
)
from pipeline.metadata.derived import enrich_derived, chunk_hash
from pipeline.metadata.domain import extract_all_domain_fields
from pipeline.metadata.lineage import (
    compute_effective_date,
    parse_content_date,
    build_version_chains,
    extract_doc_references,
    detect_review_status,
)

__all__ = [
    "extract_metadata", "triangulate", "compile_rules", "apply_rules",
    "content_proposals", "ExtractionInputs", "Proposal", "ResolvedField", "Rule",
    "enrich_derived", "chunk_hash",
    "extract_all_domain_fields",
    "compute_effective_date", "parse_content_date", "build_version_chains",
    "extract_doc_references", "detect_review_status",
]
