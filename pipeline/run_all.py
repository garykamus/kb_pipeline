"""
Top-level pipeline entry point. Wires everything together.

Usage:
    python -m pipeline.run_all \\
        --roots /mnt/lan/specs /mnt/lan/changes \\
        --output ./data \\
        --phase phase_2

Output layout:
    data/
      manifest.jsonl              ← crawler output
      raw/                        ← (optional) raw markdown
      clean/{doc_id}.md           ← cleaned markdown (Git-committable)
      images/{doc_id}/img-*.png   ← extracted images
      chunks.jsonl                ← all chunks ready for DB load
      metadata.jsonl              ← all DocMetadata ready for DB load
"""
from __future__ import annotations

import argparse
import logging
from pathlib import Path

import yaml

from pipeline.chunking import Glossary
from pipeline.cleanup import detect_boilerplate, save_boilerplate
from pipeline.metadata import compile_rules
from pipeline.transform import (
    PipelineConfig,
    crawl,
    process_batch,
    read_manifest,
    write_chunks_jsonl,
    write_manifest,
    write_metadata_jsonl,
)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the KB ingestion pipeline.")
    parser.add_argument("--roots", nargs="+", required=True, help="LAN root paths to crawl")
    parser.add_argument("--output", required=True, help="Output directory (data/)")
    parser.add_argument("--config", default="config", help="Config dir")
    parser.add_argument("--phase", default="phase_2", choices=["phase_1", "phase_2", "phase_4"])
    parser.add_argument("--rebuild-boilerplate", action="store_true",
                        help="Recompute boilerplate set from this corpus (Phase 0 / quarterly)")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    log = logging.getLogger("run_all")

    roots = [Path(r) for r in args.roots]
    output_root = Path(args.output)
    config_dir = Path(args.config)

    # -------- Stage 1: crawl --------
    log.info("Stage 1 — crawling...")
    manifest_path = output_root / "manifest.jsonl"
    if manifest_path.exists():
        log.info("manifest exists; re-using %s", manifest_path)
        entries = read_manifest(manifest_path)
    else:
        entries = crawl(roots)
        write_manifest(entries, manifest_path)
    log.info("manifest contains %d entries", len(entries))

    # -------- Phase 0: build boilerplate set (optional) --------
    boilerplate_path = output_root / "boilerplate.txt"
    if args.rebuild_boilerplate or not boilerplate_path.exists():
        log.info("rebuilding boilerplate set from corpus...")
        boilerplate = _build_boilerplate(entries, output_root)
        save_boilerplate(boilerplate, boilerplate_path)

    # -------- Load configs --------
    folder_rules = _load_rules(config_dir / "path_rules.yaml", "folder")
    filename_rules = _load_rules(config_dir / "filename_rules.yaml", "filename")
    glossary = _load_glossary(config_dir / "glossary.yaml")

    config = PipelineConfig(
        output_root=output_root,
        boilerplate_file=boilerplate_path,
        phase=args.phase,
        glossary=glossary,
        folder_rules=folder_rules,
        filename_rules=filename_rules,
        # Provide your dictionaries here:
        markets_list=["HK", "SG", "MY", "JP", "TH"],
        doc_types_list=["spec", "change_form", "design_doc", "requirement", "procedure", "test_plan"],
        system_components=[],
        regulations_dict=[],
        data_entities=[],
        llm_call=None,                                       # plug in your LLM client here
    )

    # -------- Stages 2-6: process every doc --------
    log.info("Stages 2-6 — processing %d docs (phase=%s)...", len(entries), args.phase)
    results = process_batch(entries, config)
    log.info("processed %d docs successfully", len(results))

    # -------- Stage 7: write canonical outputs --------
    log.info("Stage 7 — writing chunks and metadata...")
    all_chunks = [c for r in results for c in r.chunks]
    metadatas = [r.metadata for r in results]
    write_chunks_jsonl(all_chunks, output_root / "chunks.jsonl")
    write_metadata_jsonl(metadatas, output_root / "metadata.jsonl")
    log.info("wrote %d chunks across %d docs", len(all_chunks), len(results))


def _load_rules(path: Path, source: str):
    """Compile YAML rules into Rule objects."""
    if not path.exists():
        return []
    with path.open() as f:
        data = yaml.safe_load(f)
    return compile_rules(data.get("rules", []), source=source)


def _load_glossary(path: Path):
    """Load the glossary YAML into a Glossary object."""
    if not path.exists():
        return None
    with path.open() as f:
        data = yaml.safe_load(f)
    return Glossary(data.get("terms", {}))


def _build_boilerplate(entries, output_root):
    """
    Walk every file in the manifest, extract paragraphs, run detection.
    Returns the boilerplate set; caller is responsible for saving it.
    """
    from pipeline.transform.orchestrator import run_binary_stage, run_render_stage
    from pipeline.transform import PipelineConfig

    tmp_config = PipelineConfig(output_root=output_root, phase="phase_1")
    docs = []
    for entry in entries:
        try:
            adoc = run_binary_stage(entry, tmp_config)
            md = run_render_stage(adoc)
            paragraphs = [p.strip() for p in md.split("\n\n") if p.strip()]
            docs.append((entry.doc_id, paragraphs))
        except Exception:
            continue
    return detect_boilerplate(docs)


if __name__ == "__main__":
    main()
