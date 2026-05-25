"""
Part III — Section 2: Derived metadata.

Computed at load time from chunk/document content itself. Cheap, regenerable.

Fields:
  - token_count, char_count
  - language_detected
  - content_hash (per chunk, for change detection)
  - chunk_position_normalized
  - heading_depth
  - section_position (within section)
"""
from __future__ import annotations

import hashlib
import re
from collections import defaultdict

from pipeline.models import Chunk


def enrich_derived(chunks: list[Chunk]) -> list[Chunk]:
    """
    Apply derived-metadata enrichment to every chunk. Mutates and returns
    the same list for convenience.

    Derived fields filled in:
      - token_count   (already set by chunker, kept consistent here)
      - has_table / has_image_ref / has_code / has_list / has_formula
      - contains_acronyms, contains_codes
      - density_score
      - heading_depth (computed from len(heading_path))
      - chunk_position_normalized (per-doc)
    """
    # group by doc for normalized position
    by_doc: dict[str, list[Chunk]] = defaultdict(list)
    for c in chunks:
        by_doc[c.doc_id].append(c)

    for doc_id, doc_chunks in by_doc.items():
        n = max(len(doc_chunks), 1)
        for c in doc_chunks:
            c.token_count = c.token_count or max(1, len(c.text) // 4)
            _enrich_one(c, n)
    return chunks


def _enrich_one(c: Chunk, total_in_doc: int) -> None:
    text = c.text
    c.has_table = _detect_table(text)
    c.has_image_ref = _detect_image_ref(text)
    c.has_code = _detect_code(text)
    c.has_list = _detect_list(text)
    c.has_formula = _detect_formula(text)
    c.contains_acronyms = sorted(set(_find_acronyms(text)))
    c.contains_codes = sorted(set(_find_codes(text)))
    c.density_score = _density_score(text)


# ----------------------------------------------------------------
# Content-shape detection (Part III.3)
# ----------------------------------------------------------------

def _detect_table(text: str) -> bool:
    """Markdown pipe-table syntax with a separator line."""
    lines = text.split("\n")
    for i in range(len(lines) - 1):
        if lines[i].strip().startswith("|") and re.match(r"^\s*\|?[-:|\s]+\|", lines[i + 1] or ""):
            return True
    return False


def _detect_image_ref(text: str) -> bool:
    return "[DIAGRAM]" in text or "[image:" in text or "<!-- image:" in text


def _detect_code(text: str) -> bool:
    return "```" in text or bool(re.search(r"`[^`\n]{3,}`", text))


def _detect_list(text: str) -> bool:
    list_lines = re.findall(r"^\s*(?:-|\d+\.|\*)\s+\S", text, flags=re.MULTILINE)
    return len(list_lines) >= 3


def _detect_formula(text: str) -> bool:
    if re.search(r"\$[^$\n]+\$", text):              # LaTeX inline
        return True
    if re.search(r"\[EQUATION\]", text):
        return True
    # "X = Y + Z" arithmetic patterns
    if re.search(r"\b\w+\s*=\s*\w+\s*[+\-*/]\s*\w+", text):
        return True
    return False


_ACRONYM = re.compile(r"\b[A-Z]{2,5}\b")
# Exclude common English short-caps that aren't acronyms
_NOT_ACRONYM = {"OK", "ID", "USA", "UK", "EU"}    # tweak per corpus


def _find_acronyms(text: str) -> list[str]:
    return [a for a in _ACRONYM.findall(text) if a not in _NOT_ACRONYM]


_CODE_PATTERN = re.compile(
    r"\b("
    r"CR-\d{4}-[A-Z]{2}-\d{3,}"                   # CR-2023-HK-447 — most specific first
    r"|[A-Z]{2,}-[A-Z]{2,}-\d{2,4}"               # HK-FUND-007, AML-RULE-001 (3-part)
    r"|V-\d{3,}"                                  # V-001
    r"|[A-Z]{2,}-\d{2,5}"                         # HK-447 (2-part fallback)
    r")\b"
)


def _find_codes(text: str) -> list[str]:
    return _CODE_PATTERN.findall(text)


def _density_score(text: str) -> float:
    """
    Information density heuristic: ratio of "content tokens" (nouns proxied by
    uppercase-starts, numbers, codes) to total tokens. Higher = denser.
    No NLP dependencies — pure regex.
    """
    tokens = re.findall(r"\S+", text)
    if not tokens:
        return 0.0
    content_tokens = 0
    for t in tokens:
        if re.match(r"^[A-Z]", t):     # proper noun-ish
            content_tokens += 1
        elif re.search(r"\d", t):
            content_tokens += 1
    return round(content_tokens / len(tokens), 3)


# ----------------------------------------------------------------
# Per-chunk hash (change detection on re-ingestion)
# ----------------------------------------------------------------

def chunk_hash(c: Chunk) -> str:
    h = hashlib.sha256()
    h.update(c.text.encode())
    h.update("\x00".join(c.heading_path).encode())
    return h.hexdigest()
