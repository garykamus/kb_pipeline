"""
Stage 7 — Database loader.

Reads the JSONL outputs from Stage 6 (chunks.jsonl + metadata.jsonl) and
populates kb.db. Idempotent: same inputs → same DB state. Treats the DB
as DERIVED state; if it ever corrupts, rebuild from Git.

Operations:
  1. Apply schema (idempotent via IF NOT EXISTS)
  2. Bulk-insert documents
  3. Bulk-insert chunks (FTS index populated by triggers)
  4. Bulk-insert headings into headings_fts
  5. Load synonyms from config
  6. Update corpus_meta

Maps to:
  - HTML doc Part IV Stage 7 ("Loader: JSONL → SQLite")
  - Approach 5 → 1 doc — kb.db single-file store
"""
from __future__ import annotations

import json
import logging
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Iterator, Optional

log = logging.getLogger(__name__)

SCHEMA_PATH = Path(__file__).parent.parent / "server" / "schema.sql"
SCHEMA_VERSION = 1
BATCH_SIZE = 500


# ============================================================
# Connection helpers
# ============================================================

def connect(db_path: Path, read_only: bool = False) -> sqlite3.Connection:
    """
    Connect with sensible defaults:
      - WAL mode for concurrent readers
      - foreign keys ON
      - row_factory=sqlite3.Row for named access
    """
    if read_only:
        uri = f"file:{db_path}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
    else:
        conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if not read_only:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def apply_schema(conn: sqlite3.Connection, schema_path: Path = SCHEMA_PATH) -> None:
    """Run the schema SQL — idempotent thanks to IF NOT EXISTS."""
    schema_sql = schema_path.read_text(encoding="utf-8")
    conn.executescript(schema_sql)
    conn.commit()


# ============================================================
# JSON helpers
# ============================================================

def _to_json(value) -> Optional[str]:
    """Serialise lists/dicts to JSON strings for storage."""
    if value is None:
        return None
    if isinstance(value, (list, dict)):
        return json.dumps(value, default=str)
    return value


def _from_json(value: Optional[str]):
    """Inverse of _to_json — used when reading back."""
    if value is None:
        return None
    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return value


def _bool_int(v) -> int:
    return 1 if v else 0


# ============================================================
# Document loading
# ============================================================

DOC_COLUMNS = [
    "doc_id", "title", "market", "doc_type", "year", "version", "status",
    "review_status", "language", "source_path", "source_mtime", "content_hash",
    "effective_date", "effective_date_confidence", "confidence", "change_id",
    "feature_codes", "system_components", "regulations", "product_types",
    "impacted_markets", "actor_roles", "data_entities",
    "supersedes", "superseded_by", "references_docs",
    "extraction_warnings", "ocr_confidence", "extracted_at",
]


def _doc_row(meta: dict) -> tuple:
    """Map a DocMetadata dict (from metadata.jsonl) to a tuple in DOC_COLUMNS order."""
    return (
        meta["doc_id"],
        meta["title"],
        meta.get("market"),
        meta.get("doc_type"),
        meta.get("year"),
        meta.get("version"),
        meta.get("status"),
        meta.get("review_status"),
        meta.get("language") or "en",
        meta.get("source_path"),
        meta.get("source_mtime"),
        meta.get("content_hash"),
        meta.get("effective_date"),
        meta.get("effective_date_confidence", 0.0),
        _to_json(meta.get("confidence")),
        meta.get("change_id"),
        _to_json(meta.get("feature_codes")),
        _to_json(meta.get("system_components")),
        _to_json(meta.get("regulations")),
        _to_json(meta.get("product_types")),
        _to_json(meta.get("impacted_markets")),
        _to_json(meta.get("actor_roles")),
        _to_json(meta.get("data_entities")),
        _to_json(meta.get("supersedes")),
        meta.get("superseded_by"),
        _to_json(meta.get("references_docs")),
        _to_json(meta.get("extraction_warnings")),
        meta.get("ocr_confidence"),
        meta.get("extracted_at") or datetime.now(timezone.utc).isoformat(),
    )


def load_documents(conn: sqlite3.Connection, metadata_jsonl: Path) -> int:
    """Bulk-load documents from metadata.jsonl. Returns count loaded."""
    placeholders = ", ".join(["?"] * len(DOC_COLUMNS))
    columns = ", ".join(DOC_COLUMNS)
    sql = f"INSERT OR REPLACE INTO documents ({columns}) VALUES ({placeholders})"

    count = 0
    batch: list[tuple] = []
    for meta in _iter_jsonl(metadata_jsonl):
        batch.append(_doc_row(meta))
        if len(batch) >= BATCH_SIZE:
            conn.executemany(sql, batch)
            count += len(batch)
            batch.clear()
    if batch:
        conn.executemany(sql, batch)
        count += len(batch)
    conn.commit()
    log.info("loaded %d documents", count)
    return count


# ============================================================
# Chunk loading
# ============================================================

CHUNK_COLUMNS = [
    "chunk_id", "doc_id", "position", "chunk_type",
    "heading_path", "heading_path_text", "text", "section_summary", "token_count",
    "has_table", "has_image_ref", "has_code", "has_list", "has_formula",
    "density_score", "contains_acronyms", "contains_codes",
    "resolved_refs", "parent_chunk_id", "variant_of", "created_from",
]


def _chunk_row(chunk: dict) -> tuple:
    """Map a Chunk dict (from chunks.jsonl) to a tuple in CHUNK_COLUMNS order."""
    return (
        chunk["chunk_id"],
        chunk["doc_id"],
        chunk["position"],
        chunk.get("chunk_type"),
        _to_json(chunk.get("heading_path")),
        chunk.get("heading_path_text"),
        chunk["text"],
        chunk.get("section_summary"),
        chunk.get("token_count") or 0,
        _bool_int(chunk.get("has_table")),
        _bool_int(chunk.get("has_image_ref")),
        _bool_int(chunk.get("has_code")),
        _bool_int(chunk.get("has_list")),
        _bool_int(chunk.get("has_formula")),
        float(chunk.get("density_score") or 0.0),
        _to_json(chunk.get("contains_acronyms")),
        _to_json(chunk.get("contains_codes")),
        _to_json(chunk.get("resolved_refs")),
        chunk.get("parent_chunk_id"),
        chunk.get("variant_of"),
        chunk.get("created_from"),
    )


def load_chunks(conn: sqlite3.Connection, chunks_jsonl: Path) -> int:
    """
    Bulk-load chunks from chunks.jsonl. The FTS index is populated
    automatically by the AFTER INSERT trigger. The headings_fts index
    is populated separately below.

    Returns count loaded.
    """
    placeholders = ", ".join(["?"] * len(CHUNK_COLUMNS))
    columns = ", ".join(CHUNK_COLUMNS)
    sql = f"INSERT OR REPLACE INTO chunks ({columns}) VALUES ({placeholders})"

    # Also populate headings_fts in the same pass
    heading_sql = "INSERT INTO headings_fts (heading_path_text, chunk_id) VALUES (?, ?)"

    count = 0
    chunk_batch: list[tuple] = []
    heading_batch: list[tuple] = []

    # Wipe the headings_fts table first — it's not auto-maintained by triggers
    # because it's keyed on chunk_id, not rowid. Rebuild from scratch.
    conn.execute("DELETE FROM headings_fts")

    for chunk in _iter_jsonl(chunks_jsonl):
        chunk_batch.append(_chunk_row(chunk))
        if chunk.get("heading_path_text"):
            heading_batch.append((chunk["heading_path_text"], chunk["chunk_id"]))
        if len(chunk_batch) >= BATCH_SIZE:
            conn.executemany(sql, chunk_batch)
            conn.executemany(heading_sql, heading_batch)
            count += len(chunk_batch)
            chunk_batch.clear()
            heading_batch.clear()
    if chunk_batch:
        conn.executemany(sql, chunk_batch)
        conn.executemany(heading_sql, heading_batch)
        count += len(chunk_batch)
    conn.commit()
    log.info("loaded %d chunks", count)
    return count


# ============================================================
# Synonyms (Part II Technique 7 — used at query time)
# ============================================================

def load_synonyms(conn: sqlite3.Connection, synonyms_config: dict) -> int:
    """
    Load synonym table from a config dict.

    synonyms_config: { "term": ["synonym1", "synonym2", ...], ... }
    """
    conn.execute("DELETE FROM synonyms")
    rows = [
        (term.lower(), json.dumps(expansions))
        for term, expansions in synonyms_config.items()
    ]
    conn.executemany(
        "INSERT INTO synonyms (term, expansions) VALUES (?, ?)", rows
    )
    conn.commit()
    log.info("loaded %d synonyms", len(rows))
    return len(rows)


# ============================================================
# Corpus meta (single-row table)
# ============================================================

def update_corpus_meta(conn: sqlite3.Connection) -> None:
    """Refresh the corpus_meta row with current document/chunk counts."""
    doc_count = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
    chunk_count = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    conn.execute(
        """
        INSERT OR REPLACE INTO corpus_meta (id, loaded_at, doc_count, chunk_count, schema_version)
        VALUES (1, ?, ?, ?, ?)
        """,
        (datetime.now(timezone.utc).isoformat(), doc_count, chunk_count, SCHEMA_VERSION),
    )
    conn.commit()


def get_corpus_meta(conn: sqlite3.Connection) -> Optional[dict]:
    """Read corpus_meta back as a dict."""
    row = conn.execute("SELECT * FROM corpus_meta WHERE id = 1").fetchone()
    return dict(row) if row else None


# ============================================================
# Full load
# ============================================================

def load_all(
    db_path: Path,
    chunks_jsonl: Path,
    metadata_jsonl: Path,
    synonyms_config: Optional[dict] = None,
    fresh: bool = False,
) -> dict:
    """
    Top-level loader. Run the full Stage 7.

    Args:
        db_path: where kb.db lives.
        chunks_jsonl / metadata_jsonl: produced by Stage 6.
        synonyms_config: optional {term: [expansions]} map.
        fresh: if True, delete kb.db first (full rebuild). Otherwise the
            INSERT OR REPLACE statements safely upsert.

    Returns: {"docs": N, "chunks": M, "synonyms": K}
    """
    if fresh and db_path.exists():
        db_path.unlink()

    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = connect(db_path, read_only=False)
    try:
        apply_schema(conn)
        n_docs = load_documents(conn, metadata_jsonl)
        n_chunks = load_chunks(conn, chunks_jsonl)
        n_syn = load_synonyms(conn, synonyms_config or {})
        update_corpus_meta(conn)
        # Optimise FTS index after bulk load — speeds up subsequent queries
        conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES ('optimize')")
        conn.execute("INSERT INTO headings_fts(headings_fts) VALUES ('optimize')")
        conn.commit()
        return {"docs": n_docs, "chunks": n_chunks, "synonyms": n_syn}
    finally:
        conn.close()


# ============================================================
# Helpers
# ============================================================

def _iter_jsonl(path: Path) -> Iterator[dict]:
    """Yield one parsed dict per line. Bad lines are logged and skipped."""
    with path.open("r", encoding="utf-8") as f:
        for lineno, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError as e:
                log.warning("%s:%d malformed JSON: %s", path, lineno, e)


# ============================================================
# CLI
# ============================================================

def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Load chunks + metadata into kb.db")
    parser.add_argument("--db", required=True, help="Path to kb.db")
    parser.add_argument("--chunks", required=True, help="Path to chunks.jsonl")
    parser.add_argument("--metadata", required=True, help="Path to metadata.jsonl")
    parser.add_argument("--synonyms", default=None, help="Path to synonyms YAML")
    parser.add_argument("--fresh", action="store_true",
                        help="Delete kb.db first and rebuild from scratch")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")

    synonyms_config: dict = {}
    if args.synonyms:
        import yaml
        with open(args.synonyms) as f:
            synonyms_config = yaml.safe_load(f) or {}

    result = load_all(
        db_path=Path(args.db),
        chunks_jsonl=Path(args.chunks),
        metadata_jsonl=Path(args.metadata),
        synonyms_config=synonyms_config,
        fresh=args.fresh,
    )
    print(f"Loaded: {result['docs']} docs, {result['chunks']} chunks, {result['synonyms']} synonyms")
    return 0


if __name__ == "__main__":
    sys.exit(main())
