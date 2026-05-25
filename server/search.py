"""
Approach 5 retrieval — the actual SQL that runs behind search_docs.

Two-tier strategy:
  1. headings_fts hit, scored at 2x BM25
  2. chunks_fts hit, scored at 1x BM25
  3. union the two lists, take max score per chunk, sort, return top K.

Synonym expansion happens server-side: the agent's query is expanded
using the synonyms table before being passed to FTS5.

Maps to:
  - Approach 5 → 1 deep dive: "The actual search query" + "weighted union"
  - Pipeline deep dive: Stage 5 chunking + Part II Technique 7 (glossary at index)
                        + this is the query-time twin (synonyms at search)
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
from dataclasses import dataclass
from typing import Any, Optional

log = logging.getLogger(__name__)


HEADING_BOOST_WEIGHT = 2.0
DEFAULT_TOP_K = 8
SEARCH_POOL_SIZE = 30                 # how many to fetch from each FTS side before merging


# ============================================================
# Result shape
# ============================================================

@dataclass
class SearchHit:
    chunk_id: str
    doc_id: str
    title: str
    heading_path_text: str
    snippet: str
    score: float
    source: str                       # "heading" | "content" | "both"
    # Useful extras for the agent's downstream reasoning
    market: Optional[str] = None
    doc_type: Optional[str] = None
    year: Optional[int] = None
    chunk_type: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "chunk_id": self.chunk_id,
            "doc_id": self.doc_id,
            "title": self.title,
            "heading_path": self.heading_path_text,
            "snippet": self.snippet,
            "score": round(self.score, 4),
            "source": self.source,
            "market": self.market,
            "doc_type": self.doc_type,
            "year": self.year,
            "chunk_type": self.chunk_type,
        }


# ============================================================
# Query expansion using the synonyms table
# ============================================================

# FTS5 query syntax — words separated by spaces are AND'd; OR is explicit.
# We expand each term to a grouped OR clause: "fund switch" → ("fund" AND
# "switch") OR ("fund conversion") OR ("switching funds").

_WORD_RE = re.compile(r"\w+(?:'\w+)?")        # alphanumeric tokens


def expand_query(conn: sqlite3.Connection, query: str) -> str:
    """
    Expand the user query using the synonyms table.

    Returns an FTS5-compatible query string. Multi-word synonyms are
    grouped with quotes. The result for "fund switching" with synonyms
    {"fund switching": ["fund switch", "fund conversion"]} becomes:

        "fund switching" OR "fund switch" OR "fund conversion"

    For single words with no synonyms, returns them verbatim.
    """
    if not query.strip():
        return ""

    syn_map = _load_synonym_map(conn)

    # Try the full phrase first
    q_lower = query.lower().strip()
    if q_lower in syn_map:
        terms = [q_lower] + syn_map[q_lower]
        return " OR ".join(_quote_if_phrase(t) for t in terms)

    # Otherwise tokenise and expand each individual term
    tokens = _WORD_RE.findall(query)
    if not tokens:
        return _escape_fts5(query)

    expanded_parts: list[str] = []
    for token in tokens:
        token_lower = token.lower()
        synonyms = syn_map.get(token_lower)
        if synonyms:
            options = [token_lower] + synonyms
            expanded_parts.append("(" + " OR ".join(_quote_if_phrase(o) for o in options) + ")")
        else:
            expanded_parts.append(_escape_fts5(token))
    return " AND ".join(expanded_parts)


def _load_synonym_map(conn: sqlite3.Connection) -> dict[str, list[str]]:
    """Load the synonyms table into a {term: [expansions]} dict."""
    cur = conn.execute("SELECT term, expansions FROM synonyms")
    out: dict[str, list[str]] = {}
    for row in cur:
        try:
            out[row["term"]] = json.loads(row["expansions"])
        except (json.JSONDecodeError, TypeError):
            continue
    return out


def _quote_if_phrase(term: str) -> str:
    """Multi-word terms must be quoted in FTS5; single words shouldn't be."""
    term = term.strip()
    if " " in term or "-" in term:
        # Escape internal double quotes
        return '"' + term.replace('"', '""') + '"'
    return _escape_fts5(term)


def _escape_fts5(term: str) -> str:
    """FTS5 treats some characters as syntax. Quote anything ambiguous."""
    if any(c in term for c in '":()*-'):
        return '"' + term.replace('"', '""') + '"'
    return term


# ============================================================
# The two-tier search
# ============================================================

def search_docs(
    conn: sqlite3.Connection,
    query: str,
    *,
    market: Optional[str] = None,
    doc_type: Optional[str] = None,
    year: Optional[int] = None,
    status: Optional[str] = None,
    top_k: int = DEFAULT_TOP_K,
    include_variants: bool = False,
) -> list[SearchHit]:
    """
    The retrieval entry point that the MCP server's search_docs tool calls.

    Steps:
      1. Expand query via synonyms.
      2. Run headings_fts query (boosted) AND chunks_fts query (base) in parallel.
      3. Merge by chunk_id with max score (heading wins ties).
      4. Filter out variants of dedup clusters unless include_variants.
      5. Return top K hits with snippets.
    """
    expanded = expand_query(conn, query)
    if not expanded:
        return []

    log.debug("query: %r → expanded: %r", query, expanded)

    # Filter clauses applied to BOTH queries
    filter_sql, filter_params = _build_filters(market, doc_type, year, status, include_variants)

    heading_rows = _query_headings(conn, expanded, filter_sql, filter_params)
    content_rows = _query_content(conn, expanded, filter_sql, filter_params)

    merged = _merge_by_chunk(heading_rows, content_rows)

    # Sort by score descending, keep top K
    merged.sort(key=lambda h: -h.score)
    return merged[:top_k]


def _build_filters(
    market: Optional[str], doc_type: Optional[str], year: Optional[int],
    status: Optional[str], include_variants: bool,
) -> tuple[str, list[Any]]:
    """Build the WHERE-clause fragment + parameters for metadata filters."""
    parts: list[str] = []
    params: list[Any] = []
    if market:
        parts.append("d.market = ?")
        params.append(market)
    if doc_type:
        parts.append("d.doc_type = ?")
        params.append(doc_type)
    if year is not None:
        parts.append("d.year = ?")
        params.append(year)
    if status:
        parts.append("d.status = ?")
        params.append(status)
    if not include_variants:
        parts.append("c.variant_of IS NULL")
    return (" AND " + " AND ".join(parts)) if parts else "", params


# ----------------------------------------------------------------
# Heading-side query
# ----------------------------------------------------------------

_HEADING_SQL = """
SELECT
    h.chunk_id              AS chunk_id,
    c.doc_id                AS doc_id,
    d.title                 AS title,
    c.heading_path_text     AS heading_path_text,
    c.chunk_type            AS chunk_type,
    d.market                AS market,
    d.doc_type              AS doc_type,
    d.year                  AS year,
    snippet(headings_fts, 0, '[[', ']]', '...', 16) AS hsnippet,
    -bm25(headings_fts)     AS raw_score          -- bm25 returns negative; invert
FROM headings_fts h
JOIN chunks c ON c.chunk_id = h.chunk_id
JOIN documents d ON d.doc_id = c.doc_id
WHERE headings_fts MATCH ?
{filter_sql}
ORDER BY bm25(headings_fts)
LIMIT ?
"""


def _query_headings(conn, expanded: str, filter_sql: str, filter_params: list) -> list[dict]:
    sql = _HEADING_SQL.format(filter_sql=filter_sql)
    params = [expanded] + filter_params + [SEARCH_POOL_SIZE]
    try:
        return [dict(r) for r in conn.execute(sql, params)]
    except sqlite3.OperationalError as e:
        log.warning("headings_fts query failed for %r: %s", expanded, e)
        return []


# ----------------------------------------------------------------
# Content-side query
# ----------------------------------------------------------------

_CONTENT_SQL = """
SELECT
    c.chunk_id              AS chunk_id,
    c.doc_id                AS doc_id,
    d.title                 AS title,
    c.heading_path_text     AS heading_path_text,
    c.chunk_type            AS chunk_type,
    d.market                AS market,
    d.doc_type              AS doc_type,
    d.year                  AS year,
    snippet(chunks_fts, 0, '[[', ']]', '...', 24) AS csnippet,
    -bm25(chunks_fts)       AS raw_score
FROM chunks_fts cf
JOIN chunks c ON c.rowid = cf.rowid
JOIN documents d ON d.doc_id = c.doc_id
WHERE chunks_fts MATCH ?
{filter_sql}
ORDER BY bm25(chunks_fts)
LIMIT ?
"""


def _query_content(conn, expanded: str, filter_sql: str, filter_params: list) -> list[dict]:
    sql = _CONTENT_SQL.format(filter_sql=filter_sql)
    params = [expanded] + filter_params + [SEARCH_POOL_SIZE]
    try:
        return [dict(r) for r in conn.execute(sql, params)]
    except sqlite3.OperationalError as e:
        log.warning("chunks_fts query failed for %r: %s", expanded, e)
        return []


# ----------------------------------------------------------------
# Merge
# ----------------------------------------------------------------

def _merge_by_chunk(heading_rows: list[dict], content_rows: list[dict]) -> list[SearchHit]:
    """
    Combine heading hits (weight 2x) and content hits (weight 1x).
    For chunks hit on both sides, keep the higher weighted score AND tag
    as source="both" so the agent knows confidence is higher.
    """
    by_id: dict[str, SearchHit] = {}

    for row in heading_rows:
        cid = row["chunk_id"]
        score = (row["raw_score"] or 0) * HEADING_BOOST_WEIGHT
        by_id[cid] = SearchHit(
            chunk_id=cid,
            doc_id=row["doc_id"],
            title=row["title"],
            heading_path_text=row["heading_path_text"] or "",
            snippet=row["hsnippet"] or "",
            score=score,
            source="heading",
            market=row["market"],
            doc_type=row["doc_type"],
            year=row["year"],
            chunk_type=row["chunk_type"],
        )

    for row in content_rows:
        cid = row["chunk_id"]
        content_score = row["raw_score"] or 0
        existing = by_id.get(cid)
        if existing is None:
            by_id[cid] = SearchHit(
                chunk_id=cid,
                doc_id=row["doc_id"],
                title=row["title"],
                heading_path_text=row["heading_path_text"] or "",
                snippet=row["csnippet"] or "",
                score=content_score,
                source="content",
                market=row["market"],
                doc_type=row["doc_type"],
                year=row["year"],
                chunk_type=row["chunk_type"],
            )
        else:
            # Hit on both sides — combine. Take the boosted heading score
            # but prefer the content snippet (better context for the agent).
            existing.source = "both"
            existing.score = max(existing.score, content_score) + 0.5 * min(existing.score, content_score)
            if row["csnippet"]:
                existing.snippet = row["csnippet"]

    return list(by_id.values())


# ============================================================
# Lookup helpers used by other MCP tools
# ============================================================

def fetch_doc(conn: sqlite3.Connection, doc_id: str) -> Optional[dict]:
    """fetch_doc MCP tool — return doc metadata + all chunks for the doc."""
    doc_row = conn.execute("SELECT * FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()
    if not doc_row:
        return None
    chunks = conn.execute(
        "SELECT chunk_id, position, heading_path_text, text, chunk_type "
        "FROM chunks WHERE doc_id = ? ORDER BY position",
        (doc_id,),
    ).fetchall()
    return {
        "doc": _doc_row_to_dict(doc_row),
        "chunks": [dict(c) for c in chunks],
    }


def list_docs(
    conn: sqlite3.Connection,
    *,
    market: Optional[str] = None,
    doc_type: Optional[str] = None,
    year: Optional[int] = None,
    limit: int = 50,
) -> list[dict]:
    """list_docs MCP tool — enumerate documents matching filters."""
    where: list[str] = []
    params: list[Any] = []
    if market:
        where.append("market = ?")
        params.append(market)
    if doc_type:
        where.append("doc_type = ?")
        params.append(doc_type)
    if year is not None:
        where.append("year = ?")
        params.append(year)
    where_sql = ("WHERE " + " AND ".join(where)) if where else ""
    params.append(limit)
    rows = conn.execute(
        f"SELECT doc_id, title, market, doc_type, year, version, status FROM documents {where_sql} LIMIT ?",
        params,
    ).fetchall()
    return [dict(r) for r in rows]


def _doc_row_to_dict(row: sqlite3.Row) -> dict:
    """Convert documents row, parsing JSON fields back into structures."""
    d = dict(row)
    for key in (
        "confidence", "feature_codes", "system_components", "regulations",
        "product_types", "impacted_markets", "actor_roles", "data_entities",
        "supersedes", "references_docs", "extraction_warnings",
    ):
        if d.get(key):
            try:
                d[key] = json.loads(d[key])
            except (json.JSONDecodeError, TypeError):
                pass
    return d
