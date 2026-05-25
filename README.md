# Enterprise KB Pipeline — Reference Implementation

Working code for every section of the **Pipeline Deep Dive** (Parts I–IV)
plus Stage 7 (load + search) from the **Approach 5 → 1 deep dive**.

## Quick verification

```bash
pip install -e .
pip install pytest
pytest                                # 103 tests pass
```

Three end-to-end smoke tests exist:

- `tests/test_end_to_end.py` — pipeline only (.docx → chunks/metadata JSONL)
- `tests/test_load_search.py` — load + search isolation (uses fixture JSONL)
- `tests/test_full_pipeline.py` — **the full stack**: .docx → kb.db → SQL query → cited result

## Package layout

```
pipeline/
├── models.py                          Shared dataclasses (Element, Chunk, DocMetadata)
│
├── cleanup/                           PART I — Three-pass cleanup
│   ├── binary_docx.py                 I.2  Binary stage — .docx
│   ├── binary_xlsx.py                 I.2  Binary stage — .xlsx
│   ├── complex_elements.py            I.3  Sub-tables, images, equations, footnotes
│   ├── render_markdown.py             Stage 3 — AnnotatedDoc → markdown
│   ├── markdown_cleanup.py            I.4  The 8 markdown cleanup rules
│   └── boilerplate.py                 I.4  Frequency-based boilerplate detection
│
├── chunking/                          PART II — Strategies & techniques
│   ├── base_chunker.py                II.1 Four-strategy fallback chain
│   ├── text_techniques.py             II.2 Techniques 1, 4, 7 (prefix, xref, glossary)
│   ├── structural_techniques.py       II.2 Techniques 2, 3 (table-row, image-caption)
│   ├── post_techniques.py             II.2 Techniques 5, 6 (parent-child, dedup)
│   └── __init__.py                    II.3 Phase-aware orchestrator
│
├── metadata/                          PART III — Metadata enrichment
│   ├── triangulator.py                III.1 Multi-source triangulator
│   ├── derived.py                     III.2 Derived + III.3 content-shape
│   ├── domain.py                      III.4 Domain-specific (codes, regs, products...)
│   └── lineage.py                     III.5 Lineage + effective_date
│
├── transform/                         PART IV — Transformation contract
│   ├── crawler.py                     Stage 1 — crawler
│   └── orchestrator.py                Stages 2-7 with retain/enrich/drop/add
│
├── load.py                            STAGE 7 — bulk load JSONL → SQLite
└── run_all.py                         CLI entry point

server/
├── schema.sql                         STAGE 7 — SQLite schema with FTS5
└── search.py                          STAGE 7 — Approach 5 retrieval (weighted union)
```

## Section-to-code map

### Part I — Cleanup

| Section | Code location |
|---|---|
| **I.1** Three-pass cleanup model | `transform/orchestrator.py` runs all three: binary → markdown → chunk |
| **I.2** Binary-stage cleanup | `cleanup/binary_docx.py::extract_docx`, `cleanup/binary_xlsx.py::extract_xlsx` |
| **I.2** Document properties extraction | `cleanup/binary_docx.py::_extract_properties` |
| **I.2** Comments & tracked changes | `cleanup/binary_docx.py::_extract_comments`, `_extract_revisions` |
| **I.2** Hyperlink target capture | `cleanup/binary_docx.py::_extract_hyperlinks` |
| **I.3.1** Merged-cell flattening | `cleanup/complex_elements.py::extract_table_with_merges` |
| **I.3.1** Multi-row header detection | `cleanup/complex_elements.py::_detect_header_rows`, `_flatten_multi_row_header` |
| **I.3.1** Nested table extraction | `cleanup/complex_elements.py::extract_sub_tables` |
| **I.3.2** Caption-window for images | `cleanup/binary_docx.py::_attach_image_context` + `complex_elements.py::render_image_chunk_text` |
| **I.3.2** SmartArt label extraction | `cleanup/complex_elements.py::_try_extract_smartart` |
| **I.3.3** Equations (OMML → plain text) | `cleanup/complex_elements.py::extract_equation` + `_omml_to_plain` |
| **I.3.3** Footnotes | `cleanup/complex_elements.py::extract_footnotes`, `inline_footnote_references` |
| **I.4** Rule 1 — Whitespace normalisation | `cleanup/markdown_cleanup.py::normalize_whitespace` |
| **I.4** Rule 2 — Strip boilerplate | `cleanup/markdown_cleanup.py::strip_boilerplate` + `strip_page_artifacts` |
| **I.4** Rule 3 — Fix broken tables | `cleanup/markdown_cleanup.py::fix_broken_tables` |
| **I.4** Rule 4 — Promote pseudo-headings | `cleanup/markdown_cleanup.py::promote_pseudo_headings` |
| **I.4** Rule 5 — Demote false headings | Same function — `_looks_like_emphasis_not_heading` |
| **I.4** Rule 6 — Resolve cross-references | `cleanup/markdown_cleanup.py::build_heading_map` + `resolve_cross_references` |
| **I.4** Rule 7 — Drop unprintable | `cleanup/markdown_cleanup.py::strip_unprintable` |
| **I.4** Rule 8 — Normalise lists | `cleanup/markdown_cleanup.py::normalize_lists` |
| **I.4** Boilerplate frequency detection | `cleanup/boilerplate.py::detect_boilerplate` |
| **I.4** Quarterly boilerplate diff | `cleanup/boilerplate.py::diff_boilerplate` |

### Part II — Chunking

| Section | Code location |
|---|---|
| **II.1** Strategy 1 — heading-based | `chunking/base_chunker.py::_chunk_by_headings` |
| **II.1** Strategy 2 — structural inference | `chunking/base_chunker.py::find_pseudo_headings` + `_chunk_by_inferred` |
| **II.1** Strategy 3 — sliding window | `chunking/base_chunker.py::_chunk_by_window` |
| **II.1** Strategy 4 — whole-doc | `chunking/base_chunker.py::_chunk_whole_doc` |
| **II.1** Dispatcher | `chunking/base_chunker.py::chunk_document` |
| **II.2.1** Contextual prefix injection | `chunking/text_techniques.py::add_contextual_prefix` |
| **II.2.2** Table-row chunking | `chunking/structural_techniques.py::explode_tables_to_row_chunks` |
| **II.2.3** Caption-anchored image chunks | `chunking/structural_techniques.py::extract_image_chunks` |
| **II.2.4** Cross-reference metadata | `chunking/text_techniques.py::extract_resolved_refs` |
| **II.2.5** Parent-child chunks | `chunking/post_techniques.py::make_parent_child` |
| **II.2.6** Near-duplicate dedup | `chunking/post_techniques.py::deduplicate_chunks` (MinHash + LSH) |
| **II.2.7** Glossary expansion | `chunking/text_techniques.py::expand_glossary` + `Glossary` class |
| **II.3** Phase-aware orchestrator | `chunking/__init__.py::chunk_with_techniques` |

### Part III — Metadata

| Section | Code location |
|---|---|
| **III.1** Multi-source triangulator | `metadata/triangulator.py::triangulate` |
| **III.1** Folder-rule compilation | `metadata/triangulator.py::compile_rules`, `apply_rules` |
| **III.1** Content header scan | `metadata/triangulator.py::scan_content_header`, `content_proposals` |
| **III.1** LLM enrichment trigger | `metadata/triangulator.py::should_invoke_llm`, `build_llm_prompt` |
| **III.1** Top-level extractor | `metadata/triangulator.py::extract_metadata` |
| **III.2** Derived metadata | `metadata/derived.py::enrich_derived` |
| **III.3** Content-shape detection | `metadata/derived.py::_detect_table`, `_detect_image_ref`, etc. |
| **III.3** Acronym + code finding | `metadata/derived.py::_find_acronyms`, `_find_codes` |
| **III.3** Density score | `metadata/derived.py::_density_score` |
| **III.3** Per-chunk hash | `metadata/derived.py::chunk_hash` |
| **III.4** Feature codes | `metadata/domain.py::extract_feature_codes` |
| **III.4** System components | `metadata/domain.py::extract_system_components` |
| **III.4** Regulations | `metadata/domain.py::extract_regulations` |
| **III.4** Product types | `metadata/domain.py::extract_product_types` |
| **III.4** Change IDs | `metadata/domain.py::extract_change_id` |
| **III.4** Impacted markets | `metadata/domain.py::extract_impacted_markets` |
| **III.4** Actor roles | `metadata/domain.py::extract_actor_roles` |
| **III.4** Data entities | `metadata/domain.py::extract_data_entities` |
| **III.4** All-in-one orchestrator | `metadata/domain.py::extract_all_domain_fields` |
| **III.5** Effective date (3-source composite) | `metadata/lineage.py::compute_effective_date` |
| **III.5** Content date parsing | `metadata/lineage.py::parse_content_date` |
| **III.5** Version chains (supersedes) | `metadata/lineage.py::build_version_chains` |
| **III.5** Doc references | `metadata/lineage.py::extract_doc_references` |
| **III.5** Review status detection | `metadata/lineage.py::detect_review_status` |

### Part IV — Transformation contract

| Section | Code location |
|---|---|
| **IV** Retain/enrich/drop/add table | Implemented across every stage; orchestrated in `transform/orchestrator.py` |
| **IV** Stage 1 — Crawler | `transform/crawler.py::crawl` |
| **IV** Stage 1 — Hash-based dedup | `transform/crawler.py::_hash_first_bytes` + dedup loop |
| **IV** Stage 1 — Folder hints | `transform/crawler.py::parse_folder_hints` |
| **IV** Stage 2 — Binary extraction | `transform/orchestrator.py::run_binary_stage` |
| **IV** Stage 3 — Render to markdown | `transform/orchestrator.py::run_render_stage` |
| **IV** Stage 4 — Markdown cleanup | `transform/orchestrator.py::run_cleanup_stage` |
| **IV** Stage 5 — Chunking | `transform/orchestrator.py::run_chunk_stage` |
| **IV** Stage 6 — Metadata | `transform/orchestrator.py::run_metadata_stage` |
| **IV** Stage 7 — Bulk loader | `pipeline/load.py::load_all` |
| **IV** Stage 7 — Schema | `server/schema.sql` |
| **IV** Stage 7 — Search (weighted union) | `server/search.py::search_docs` |
| **IV** Stage 7 — Synonym expansion | `server/search.py::expand_query` |
| **IV** Stage 7 — fetch_doc / list_docs | `server/search.py::fetch_doc`, `list_docs` |
| **IV** Single-doc orchestrator | `transform/orchestrator.py::process_one` |
| **IV** Batch + corpus-wide post-passes | `transform/orchestrator.py::process_batch` |
| **IV** CLI entry point | `pipeline/run_all.py` |

## Configuration files

The pipeline reads three YAML configs (samples in `config/`):

| File | Purpose | Section |
|---|---|---|
| `path_rules.yaml` | Folder-pattern rules for metadata triangulator | III.1 source ① |
| `filename_rules.yaml` | Filename-pattern rules | III.1 source ② |
| `glossary.yaml` | Acronym expansions | II.2.7 |

A boilerplate set is built at runtime from the corpus itself (Part I.4) and
saved to `data/boilerplate.txt`.

## Running the pipeline end-to-end

```bash
# Phase 1 — discovery + boilerplate set built from the corpus
python -m pipeline.run_all \
    --roots /mnt/lan/specs /mnt/lan/changes \
    --output ./data \
    --phase phase_2 \
    --rebuild-boilerplate

# Phase 2 — load into kb.db
python -m pipeline.load \
    --db ./data/kb.db \
    --chunks ./data/chunks.jsonl \
    --metadata ./data/metadata.jsonl \
    --synonyms ./config/glossary.yaml \
    --fresh
```

Outputs:

```
data/
├── manifest.jsonl                    Stage 1 output
├── boilerplate.txt                   Corpus-wide boilerplate set
├── clean/{doc_id}.md                 Stage 4 output — Git-committable
├── images/{doc_id}/img-*.png         Stage 2 — extracted images
├── chunks.jsonl                      Stage 5 — Git-committable
├── metadata.jsonl                    Stage 6 — Git-committable
└── kb.db                             Stage 7 — derived, rebuildable
```

The MCP server (not in this package) imports `server.search.search_docs`,
`fetch_doc`, and `list_docs` and exposes them over MCP. The retrieval
contract is stable across Approach 5 and Approach 1 — only the internals
of `search_docs` change between them.

## Phase-aware behavior

The chunking orchestrator's `phase` parameter controls which techniques fire:

| Phase | Techniques applied |
|---|---|
| `phase_1` | Base chunker + Tech 1, 2, 3 (prefix, table-row, image-caption) |
| `phase_2` | + Tech 4, 7 (cross-ref, glossary) — **ship Approach 5 here** |
| `phase_4` | + Tech 5, 6 (parent-child, dedup) — **graduate to Approach 1 here** |

The MCP contract and SQLite schema are unchanged across phases. Only the
chunks they're built from become richer.

## Test coverage

**103 tests** covering:

- **Cleanup (18)** — every cleanup rule, boilerplate detection, table repair, cross-references
- **Chunking (15)** — all four strategies, all seven techniques, edge cases
- **Crawler (7)** — dedup, temp-file skip, extension filter, manifest round-trip
- **Metadata (32)** — triangulator math, derived fields, all domain extractors, version chains, effective date
- **Load + Search (19)** — schema apply, JSONL load, synonym expansion, heading-boost ranking, metadata filters, variant exclusion
- **Pipeline end-to-end (1)** — full pipeline against a synthesized .docx
- **Full stack (11)** — real .docx → kb.db → SQL query → cited result, verifying heading boost, synonym expansion, metadata triangulation, glossary expansion, and contextual prefixes all work together

