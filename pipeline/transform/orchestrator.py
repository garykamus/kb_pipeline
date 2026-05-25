"""
Part IV — The transformation orchestrator.

Runs the 7 stages end-to-end. For every element type, it makes the explicit
retain / enrich / drop / add decision from the transformation contract.

Maps to:
  - HTML doc Part IV.1 (retain/enrich/drop/add table)
  - HTML doc Part IV.2 (stage-by-stage transformation)

Pipeline stages:
  1. Crawl                  — manifest of files
  2. Binary extraction      — AnnotatedDoc per file
  3. Markdown rendering     — AnnotatedDoc → raw markdown
  4. Markdown cleanup       — 8 rules + cross-ref resolution
  5. Chunking               — base chunker + Part II techniques
  6. Metadata extraction    — multi-source triangulator + domain enrichment
  7. Load                   — write to SQLite/Qdrant

The orchestrator is idempotent: running it twice with the same inputs
produces the same outputs.
"""
from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable, Optional

from pipeline.chunking import Glossary, chunk_with_techniques
from pipeline.chunking.text_techniques import Glossary as GlossaryClass
from pipeline.cleanup import (
    cleanup_markdown,
    extract_docx,
    extract_xlsx,
    load_boilerplate,
    render_to_markdown,
)
from pipeline.metadata import (
    ExtractionInputs,
    Rule,
    enrich_derived,
    compile_rules,
    compute_effective_date,
    detect_review_status,
    extract_all_domain_fields,
    extract_doc_references,
    extract_metadata,
    parse_content_date,
)
from pipeline.metadata.lineage import build_version_chains
from pipeline.models import AnnotatedDoc, Chunk, DocMetadata
from pipeline.transform.crawler import ManifestEntry, derive_doc_id

log = logging.getLogger(__name__)


# ============================================================
# Pipeline configuration
# ============================================================

@dataclass
class PipelineConfig:
    # Paths
    output_root: Path                                       # data/ root
    boilerplate_file: Optional[Path] = None
    images_dir_name: str = "images"
    clean_md_dir_name: str = "clean"
    raw_md_dir_name: str = "raw"
    # Chunking
    phase: str = "phase_2"
    glossary: Optional[Glossary] = None
    # Metadata rules (compiled from YAML)
    folder_rules: list[Rule] = field(default_factory=list)
    filename_rules: list[Rule] = field(default_factory=list)
    # LLM enrichment — caller supplies the function so we don't lock to a vendor
    llm_call: Optional[Callable[[str], dict]] = None
    markets_list: list[str] = field(default_factory=list)
    doc_types_list: list[str] = field(default_factory=list)
    # Domain dictionaries
    system_components: list[str] = field(default_factory=list)
    regulations_dict: list[str] = field(default_factory=list)
    data_entities: list[str] = field(default_factory=list)
    # Known doc IDs map for cross-doc references
    known_doc_id_map: dict[str, str] = field(default_factory=dict)
    # Version history map
    version_history: Optional[dict[str, datetime]] = None


@dataclass
class PipelineResult:
    """The output of processing one document. Suitable for direct DB load."""
    doc_id: str
    clean_md_path: Path                                    # where the cleaned markdown was written
    chunks: list[Chunk]
    metadata: DocMetadata
    warnings: list[str] = field(default_factory=list)


# ============================================================
# Stage 2 — binary extraction (dispatcher by extension)
# ============================================================

def run_binary_stage(entry: ManifestEntry, config: PipelineConfig) -> AnnotatedDoc:
    """Read the binary file into an AnnotatedDoc. Picks the right extractor."""
    path = Path(entry.source_path)
    image_out_dir = config.output_root / config.images_dir_name / entry.doc_id
    if entry.ext == ".docx":
        return extract_docx(path, entry.doc_id, image_out_dir)
    if entry.ext == ".xlsx":
        return extract_xlsx(path, entry.doc_id)
    if entry.ext == ".doc":
        # Production: convert via LibreOffice headless first. Here we mark warning.
        raise NotImplementedError("Convert .doc → .docx upstream (libreoffice --headless --convert-to docx)")
    if entry.ext == ".xls":
        raise NotImplementedError("Convert .xls → .xlsx upstream")
    raise ValueError(f"Unsupported extension: {entry.ext}")


# ============================================================
# Stage 3 — markdown rendering
# ============================================================

def run_render_stage(adoc: AnnotatedDoc) -> str:
    """AnnotatedDoc → raw markdown."""
    return render_to_markdown(adoc)


# ============================================================
# Stage 4 — markdown cleanup
# ============================================================

def run_cleanup_stage(raw_md: str, boilerplate: set[str]) -> dict:
    """Apply the 8 markdown rules. Returns the cleaned markdown + extras."""
    return cleanup_markdown(raw_md, boilerplate)


# ============================================================
# Stage 5 — chunking
# ============================================================

def run_chunk_stage(
    clean_md: str, doc_meta: DocMetadata, config: PipelineConfig
) -> list[Chunk]:
    """Run base chunker + advanced techniques per phase."""
    chunks = chunk_with_techniques(
        clean_md, doc_meta, phase=config.phase, glossary=config.glossary
    )
    chunks = enrich_derived(chunks)
    return chunks


# ============================================================
# Stage 6 — metadata
# ============================================================

def run_metadata_stage(
    entry: ManifestEntry, adoc: AnnotatedDoc, clean_md: str, config: PipelineConfig,
) -> DocMetadata:
    """
    Run the multi-source triangulator + content scan + domain extraction +
    lineage. Returns a fully-populated DocMetadata.
    """
    # Multi-source triangulator (sources ①②③, optionally ④)
    inputs = ExtractionInputs(
        source_path=entry.source_path,
        filename=entry.filename,
        folder_path_segments=entry.folder_hints.get("folder_path", []),
        md_text=clean_md,
    )
    resolved = extract_metadata(
        inputs,
        folder_rules=config.folder_rules,
        filename_rules=config.filename_rules,
        llm_call=config.llm_call,
        markets_list=config.markets_list,
        doc_types_list=config.doc_types_list,
    )

    # Domain enrichment
    domain = extract_all_domain_fields(
        clean_md,
        filename=entry.filename,
        system_components_dict=config.system_components,
        regulations_dict=config.regulations_dict,
        data_entities_dict=config.data_entities,
    )

    # Lineage
    references = extract_doc_references(clean_md, config.known_doc_id_map)

    # Dates
    content_date = parse_content_date(clean_md)
    source_mtime = datetime.fromisoformat(entry.mtime.rstrip("Z"))
    version_date = None
    if config.version_history and "version" in resolved:
        version_date = config.version_history.get(str(resolved["version"].value))
    effective_date, eff_conf = compute_effective_date(content_date, source_mtime, version_date)

    # Review status
    review_status = detect_review_status(clean_md)

    # Title — prefer extracted, fall back to filename
    title_resolved = resolved.get("title")
    title = title_resolved.value if title_resolved else _title_from_filename(entry.filename)

    # Build the metadata record
    return DocMetadata(
        doc_id=entry.doc_id,
        title=title,
        market=_value_or_none(resolved.get("market")),
        doc_type=_value_or_none(resolved.get("doc_type")),
        year=_int_or_none(resolved.get("year")),
        version=_value_or_none(resolved.get("version")),
        status=_value_or_none(resolved.get("status")) or review_status,
        review_status=review_status,
        language=adoc.properties.get("language", "en"),
        source_path=entry.source_path,
        source_mtime=source_mtime,
        content_hash=entry.content_hash,
        confidence={k: round(v.confidence, 3) for k, v in resolved.items()},
        references_docs=references,
        effective_date=effective_date,
        effective_date_confidence=eff_conf,
        extraction_warnings=adoc.extraction_warnings,
        **domain,                                            # feature_codes, regulations, etc.
    )


def _value_or_none(r):
    return r.value if r is not None else None


def _int_or_none(r):
    if r is None:
        return None
    try:
        return int(r.value)
    except (ValueError, TypeError):
        return None


def _title_from_filename(filename: str) -> str:
    """Strip extension, replace separators with spaces."""
    import re
    stem = re.sub(r"\.[^.]+$", "", filename)
    return re.sub(r"[_-]+", " ", stem).strip()


# ============================================================
# Stage 7 — IO (write Git-canonical files; DB load is in a separate module)
# ============================================================

def write_clean_md(doc_id: str, clean_md: str, config: PipelineConfig) -> Path:
    """Write the cleaned markdown — the Git-canonical artifact."""
    out_dir = config.output_root / config.clean_md_dir_name
    out_path = out_dir / f"{doc_id}.md"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(clean_md, encoding="utf-8")
    return out_path


def write_chunks_jsonl(chunks: list[Chunk], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for c in chunks:
            d = asdict(c)
            d["chunk_type"] = c.chunk_type.value          # enum → string
            f.write(json.dumps(d) + "\n")


def write_metadata_jsonl(metas: Iterable[DocMetadata], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for m in metas:
            d = asdict(m)
            # Serialise datetime fields
            if d.get("source_mtime"):
                d["source_mtime"] = m.source_mtime.isoformat() if m.source_mtime else None
            if d.get("effective_date"):
                d["effective_date"] = m.effective_date.isoformat() if m.effective_date else None
            d["extracted_at"] = m.extracted_at.isoformat()
            f.write(json.dumps(d, default=str) + "\n")


# ============================================================
# Single-doc orchestrator
# ============================================================

def process_one(entry: ManifestEntry, config: PipelineConfig) -> PipelineResult:
    """
    Run stages 2-6 for a single manifest entry and write the cleaned markdown.
    Returns the result; the caller is responsible for batching DB writes.
    """
    warnings: list[str] = []
    # Stage 2 — binary
    adoc = run_binary_stage(entry, config)
    warnings.extend(adoc.extraction_warnings)

    # Stage 3 — render
    raw_md = run_render_stage(adoc)

    # Stage 4 — cleanup
    boilerplate = (load_boilerplate(config.boilerplate_file) if config.boilerplate_file else set())
    cleaned = run_cleanup_stage(raw_md, boilerplate)
    clean_md = cleaned["markdown"]

    # Stage 7a — write cleaned markdown (so it's reviewable on Git)
    clean_md_path = write_clean_md(entry.doc_id, clean_md, config)

    # Stage 6 — metadata (needs cleaned markdown)
    metadata = run_metadata_stage(entry, adoc, clean_md, config)

    # Stage 5 — chunking
    chunks = run_chunk_stage(clean_md, metadata, config)

    # Attach resolved_refs from cleanup stage to per-chunk metadata (already
    # done inside extract_resolved_refs, but we can also attach the doc-wide
    # ones for completeness)
    return PipelineResult(
        doc_id=entry.doc_id,
        clean_md_path=clean_md_path,
        chunks=chunks,
        metadata=metadata,
        warnings=warnings,
    )


def process_batch(
    entries: Iterable[ManifestEntry], config: PipelineConfig
) -> list[PipelineResult]:
    """
    Run process_one for every entry. Two corpus-wide post-passes follow:
      - version-chain inference (supersedes / superseded_by)
      - (in a later pass) referenced_by_docs from references_docs
    """
    results: list[PipelineResult] = []
    for i, entry in enumerate(entries):
        try:
            result = process_one(entry, config)
            results.append(result)
            if i % 100 == 0 and i > 0:
                log.info("processed %d docs", i)
        except Exception as e:
            log.exception("failed to process %s: %s", entry.doc_id, e)

    # Corpus-wide post-pass: version chains
    build_version_chains(r.metadata for r in results)

    return results
