-- ============================================================
-- server/schema.sql
-- ============================================================
-- The complete SQLite schema for Approach 5 (Phase 2).
-- For Approach 1 (Phase 4), nothing here changes — Qdrant is added
-- alongside, with the same chunk_ids as primary key references.
--
-- Maps to: previous design doc Part IV.4 (Indexing — the actual SQL schema).
-- ============================================================


-- ============================================================
-- documents — one row per source document
-- ============================================================
CREATE TABLE IF NOT EXISTS documents (
    doc_id           TEXT PRIMARY KEY,
    title            TEXT NOT NULL,
    market           TEXT,
    doc_type         TEXT,
    year             INTEGER,
    version          TEXT,
    status           TEXT,                                -- active | archived | draft
    review_status    TEXT,
    language         TEXT DEFAULT 'en',
    source_path      TEXT NOT NULL,
    source_mtime     TEXT,                                -- ISO datetime
    content_hash     TEXT,
    effective_date   TEXT,                                -- ISO datetime
    effective_date_confidence  REAL DEFAULT 0.0,
    confidence       TEXT,                                -- JSON: per-field confidences
    change_id        TEXT,
    -- Domain fields (Part III.4) stored as JSON arrays
    feature_codes        TEXT,                            -- JSON array
    system_components    TEXT,                            -- JSON array
    regulations          TEXT,                            -- JSON array
    product_types        TEXT,                            -- JSON array
    impacted_markets     TEXT,                            -- JSON array
    actor_roles          TEXT,                            -- JSON array
    data_entities        TEXT,                            -- JSON array
    -- Lineage
    supersedes           TEXT,                            -- JSON array of doc_ids
    superseded_by        TEXT,                            -- single doc_id
    references_docs      TEXT,                            -- JSON array of doc_ids
    -- Quality
    extraction_warnings  TEXT,                            -- JSON array of strings
    ocr_confidence       REAL,
    extracted_at         TEXT DEFAULT CURRENT_TIMESTAMP
);

-- Composite indexes for the common filter combinations from the MCP layer
CREATE INDEX IF NOT EXISTS idx_docs_market_year   ON documents(market, year);
CREATE INDEX IF NOT EXISTS idx_docs_market_type   ON documents(market, doc_type);
CREATE INDEX IF NOT EXISTS idx_docs_type_year     ON documents(doc_type, year);
CREATE INDEX IF NOT EXISTS idx_docs_status        ON documents(status);
CREATE INDEX IF NOT EXISTS idx_docs_change_id     ON documents(change_id);
CREATE INDEX IF NOT EXISTS idx_docs_hash          ON documents(content_hash);


-- ============================================================
-- chunks — the canonical chunk table
-- ============================================================
CREATE TABLE IF NOT EXISTS chunks (
    chunk_id            TEXT PRIMARY KEY,
    doc_id              TEXT NOT NULL REFERENCES documents(doc_id) ON DELETE CASCADE,
    position            INTEGER NOT NULL,
    chunk_type          TEXT,                             -- section | window | whole_doc | inferred | table_row | image_caption | parent | child
    heading_path        TEXT,                             -- JSON array
    heading_path_text   TEXT,                             -- flattened: "Doc > Section X"
    text                TEXT NOT NULL,
    section_summary     TEXT,
    token_count         INTEGER,
    -- Content-shape (Part III.3)
    has_table           INTEGER DEFAULT 0,                -- bool 0/1
    has_image_ref       INTEGER DEFAULT 0,
    has_code            INTEGER DEFAULT 0,
    has_list            INTEGER DEFAULT 0,
    has_formula         INTEGER DEFAULT 0,
    density_score       REAL DEFAULT 0.0,
    contains_acronyms   TEXT,                             -- JSON array
    contains_codes      TEXT,                             -- JSON array
    -- Lineage
    resolved_refs       TEXT,                             -- JSON array
    parent_chunk_id     TEXT,
    variant_of          TEXT,                             -- canonical chunk in cluster
    created_from        TEXT
);

CREATE INDEX IF NOT EXISTS idx_chunks_doc          ON chunks(doc_id, position);
CREATE INDEX IF NOT EXISTS idx_chunks_parent       ON chunks(parent_chunk_id);
CREATE INDEX IF NOT EXISTS idx_chunks_variant      ON chunks(variant_of);
CREATE INDEX IF NOT EXISTS idx_chunks_type         ON chunks(chunk_type);


-- ============================================================
-- chunks_fts — full-text index over chunk text + heading path
-- ============================================================
-- Notice: we index BOTH the chunk text AND its heading_path_text together
-- in one FTS table. A search for "validation" matches chunks where the
-- body mentions validation OR whose heading_path mentions validation.
-- The Porter stemmer handles grammatical variation (validate / validates
-- / validating / validation all collapse to one stem).
-- ============================================================
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    text,
    heading_path_text,
    section_summary,
    content='chunks',
    content_rowid='rowid',
    tokenize='porter unicode61 remove_diacritics 1'
);

-- Triggers keep the FTS index in sync with chunks
CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
    INSERT INTO chunks_fts(rowid, text, heading_path_text, section_summary)
    VALUES (new.rowid, new.text, new.heading_path_text, new.section_summary);
END;

CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
    INSERT INTO chunks_fts(chunks_fts, rowid, text, heading_path_text, section_summary)
    VALUES ('delete', old.rowid, old.text, old.heading_path_text, old.section_summary);
END;

CREATE TRIGGER IF NOT EXISTS chunks_au AFTER UPDATE ON chunks BEGIN
    INSERT INTO chunks_fts(chunks_fts, rowid, text, heading_path_text, section_summary)
    VALUES ('delete', old.rowid, old.text, old.heading_path_text, old.section_summary);
    INSERT INTO chunks_fts(rowid, text, heading_path_text, section_summary)
    VALUES (new.rowid, new.text, new.heading_path_text, new.section_summary);
END;


-- ============================================================
-- headings_fts — heading-only index (the boost path)
-- ============================================================
-- This is the heart of "Approach 5 beats naive BM25." BM25 over short
-- heading strings has much higher signal density than BM25 over chunk
-- bodies. Indexing it separately lets us weight heading-hits 2x in the
-- query layer.
-- ============================================================
CREATE VIRTUAL TABLE IF NOT EXISTS headings_fts USING fts5(
    heading_path_text,
    chunk_id UNINDEXED,
    tokenize='porter unicode61 remove_diacritics 1'
);


-- ============================================================
-- synonyms — query-side expansion (Part II Technique 7)
-- ============================================================
CREATE TABLE IF NOT EXISTS synonyms (
    term       TEXT PRIMARY KEY,
    expansions TEXT NOT NULL                              -- JSON array
);


-- ============================================================
-- corpus_meta — info about the build itself (single-row table)
-- ============================================================
-- Useful for the MCP server to expose "corpus loaded at ..., contains N
-- documents, M chunks" without scanning the whole DB.
-- ============================================================
CREATE TABLE IF NOT EXISTS corpus_meta (
    id              INTEGER PRIMARY KEY CHECK (id = 1),
    loaded_at       TEXT NOT NULL,
    doc_count       INTEGER NOT NULL,
    chunk_count     INTEGER NOT NULL,
    schema_version  INTEGER NOT NULL DEFAULT 1
);
